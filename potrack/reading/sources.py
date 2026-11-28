"""Getting words out of a PDF: from its text layer (pdfplumber) or by OCR (pypdfium2 + Tesseract)."""
from __future__ import annotations

import io
import logging
import shutil

import pdfplumber

from .words import Word

log = logging.getLogger("potrack.reading")

OCR_DPI = 300
_PX_TO_PT = 72 / OCR_DPI


class BadPdf(Exception):
    """The file could not be opened as a PDF at all (corrupt, encrypted, not a PDF)."""


def text_layer_words(pdf_bytes: bytes, max_pages: int) -> tuple[list[Word], int]:
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            words: list[Word] = []
            for number, page in enumerate(pdf.pages[:max_pages], start=1):
                for w in page.extract_words(x_tolerance=1.5, y_tolerance=2.5, keep_blank_chars=False):
                    words.append(Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"], page=number))
            return words, page_count
    except Exception as exc:  # pdfminer raises many different types for broken files
        raise BadPdf(str(exc)) from exc


def ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


class PageImages:
    """Renders each page once at 300 dpi, so a second OCR pass doesn't pay for rendering again."""

    def __init__(self, pdf_bytes: bytes, max_pages: int):
        import pypdfium2

        doc = pypdfium2.PdfDocument(pdf_bytes)
        try:
            self.images = [doc[i].render(scale=OCR_DPI / 72, grayscale=True).to_pil()
                           for i in range(min(len(doc), max_pages))]
        finally:
            doc.close()


def ocr_words(pages: PageImages, psm: int) -> list[Word]:
    """Run Tesseract on every page and return word boxes converted to PDF points.

    psm 11 (sparse text) gives every word its own box, including the shaded table-header row that
    the paragraph modes skip on sample 4. psm 3 (automatic layout) is used as a second pass: it
    reads the boxed bold "Grand Total" line that sparse mode misses. Our own row grouping
    (words.build_rows) rebuilds the lines either way, exactly as for the text layer.
    """
    import pytesseract

    words: list[Word] = []
    for index, image in enumerate(pages.images):
        data = pytesseract.image_to_data(
            image, config=f"--psm {psm} --oem 1", output_type=pytesseract.Output.DICT, timeout=60
        )
        for i, raw in enumerate(data["text"]):
            text = (raw or "").strip()
            conf = float(data["conf"][i])
            if not text or conf < 0:
                continue
            left, top = data["left"][i] * _PX_TO_PT, data["top"][i] * _PX_TO_PT
            words.append(Word(
                text, left, left + data["width"][i] * _PX_TO_PT,
                top, top + data["height"][i] * _PX_TO_PT, page=index + 1, conf=conf,
            ))
    return words


def merge_words(primary: list[Word], extra: list[Word]) -> list[Word]:
    """Add words from a second OCR pass that don't overlap a word we already have."""
    def overlaps(a: Word, b: Word) -> bool:
        if a.page != b.page:
            return False
        w = min(a.x1, b.x1) - max(a.x0, b.x0)
        h = min(a.bottom, b.bottom) - max(a.top, b.top)
        return w > 0 and h > 0 and w * h > 0.3 * min((a.x1 - a.x0) * a.height, (b.x1 - b.x0) * b.height)

    merged = list(primary)
    for word in extra:
        if not any(overlaps(word, have) for have in primary):
            merged.append(word)
    return merged
