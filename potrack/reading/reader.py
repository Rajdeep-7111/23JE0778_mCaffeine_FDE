"""One entry point: PDF bytes in, what we could read (and how) out.

    text layer --readable--> parse                       method = "text_layer"
        | not readable
        v
    OCR (if enabled) --readable--> parse + warnings      method = "ocr"
        | not readable / OCR off / Tesseract missing
        v
    empty form + plain-language reason                   method = "none"
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from ..settings import settings
from .po_parser import ParsedPO, parse_rows
from .quality import Quality, assess
from .sources import BadPdf, PageImages, merge_words, ocr_available, ocr_words, text_layer_words
from .words import build_rows

log = logging.getLogger("potrack.reading")

LOW_CONFIDENCE = 80.0

__all__ = ["BadPdf", "ReadResult", "read_pdf"]


@dataclass
class ReadResult:
    method: str                      # text_layer | ocr | none
    parsed: ParsedPO
    summary: str                     # one sentence for the PO page
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, dict] = field(default_factory=dict)  # quality test results per source
    page_count: int = 0
    seconds: float = 0.0

    def audit_record(self) -> dict:
        p = self.parsed
        return {
            "method": self.method,
            "summary": self.summary,
            "warnings": self.warnings,
            "quality": self.checks,
            "page_count": self.page_count,
            "seconds": round(self.seconds, 2),
            "po_number": p.po_number,
            "po_date": p.po_date.isoformat() if p.po_date else None,
            "vendor_name": p.vendor_name,
            "document_total_paise": p.total_paise,
            "line_items": [
                {"sku": l.sku, "description": l.description,
                 "quantity": str(l.quantity) if l.quantity is not None else None,
                 "unit_price_paise": l.unit_price_paise, "line_total_paise": l.line_total_paise,
                 "ocr_min_confidence": l.min_conf}
                for l in p.lines
            ],
        }


def _try(words) -> tuple[ParsedPO, Quality]:
    rows = build_rows(words)
    parsed = parse_rows(rows)
    text = " ".join(w.text for w in words)
    return parsed, assess(text, parsed)


def read_pdf(pdf_bytes: bytes, *, ocr: bool | None = None) -> ReadResult:
    started = time.perf_counter()
    use_ocr = settings.ocr_enabled if ocr is None else ocr

    words, page_count = text_layer_words(pdf_bytes, settings.max_pages)
    parsed, quality = _try(words)
    checks = {"text_layer": quality.as_dict()}
    warnings: list[str] = []
    if page_count > settings.max_pages:
        warnings.append(f"Only the first {settings.max_pages} of {page_count} pages were read.")

    if quality.readable:
        filled = len([v for v in (parsed.po_number, parsed.po_date, parsed.vendor_name, parsed.total_paise) if v is not None])
        summary = (f"{filled} of 4 header fields and {len(parsed.lines)} line item{'s' if len(parsed.lines) != 1 else ''} "
                   "were filled in from the PDF's text. Compare them with the original before submitting.")
        result = ReadResult("text_layer", parsed, summary, warnings + parsed.notes, checks)
    else:
        why = quality.reason
        result = None
        if use_ocr and ocr_available():
            try:
                pages = PageImages(pdf_bytes, settings.max_pages)
                words = ocr_words(pages, psm=11)
                ocr_parsed, ocr_quality = _try(words)
                if ocr_parsed.total_paise is None or not ocr_parsed.lines:
                    # Second pass in a different layout mode; keep only the words it adds.
                    ocr_parsed, ocr_quality = _try(merge_words(words, ocr_words(pages, psm=3)))
                checks["ocr"] = ocr_quality.as_dict()
                if ocr_quality.readable:
                    low = sorted(name.replace("_", " ") for name, c in ocr_parsed.confidence.items() if c < LOW_CONFIDENCE)
                    low += [f"line {i}" for i, l in enumerate(ocr_parsed.lines, 1)
                            if l.min_conf is not None and l.min_conf < LOW_CONFIDENCE]
                    ocr_warn = ["Read by OCR from the page image: check every value against the PDF before submitting."]
                    if low:
                        ocr_warn.append("OCR was unsure about: " + ", ".join(low) + ".")
                    result = ReadResult(
                        "ocr", ocr_parsed,
                        f"The text inside this PDF couldn't be used: {why}. The page image was read with OCR instead.",
                        warnings + ocr_warn + ocr_parsed.notes, checks,
                    )
                else:
                    why = f"{why}, and OCR couldn't read it either ({ocr_quality.reason})"
            except Exception:  # OCR is best effort; manual entry is always possible
                log.exception("OCR failed")
                why = f"{why}, and OCR failed"
        elif use_ocr:
            log.warning("OCR is enabled but Tesseract is not installed")
        if result is None:
            result = ReadResult(
                "none", ParsedPO(),
                f"This PDF can't be read automatically: {why}. Please type the details from the PDF into the form.",
                warnings, checks,
            )

    result.page_count = page_count
    result.seconds = time.perf_counter() - started
    log.info("pdf read method=%s pages=%s lines=%s seconds=%.2f",
             result.method, page_count, len(result.parsed.lines), result.seconds)
    return result
