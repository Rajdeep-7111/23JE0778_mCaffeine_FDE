"""Run the PDF reader and the checks on every sample and write outputs/<name>.json in the brief's format.

    python scripts/read_samples.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from potrack.checks import LineValues, POValues, run_checks  # noqa: E402
from potrack.reading.reader import read_pdf  # noqa: E402
from potrack.values import rupees  # noqa: E402


def summarise(path: Path, ocr: bool) -> dict:
    result = read_pdf(path.read_bytes(), ocr=ocr)
    p = result.parsed
    lines = [LineValues(l.sku, l.description, l.quantity, l.unit_price_paise, l.line_total_paise) for l in p.lines]
    report = run_checks(POValues(p.po_number, p.po_date, p.vendor_name, p.total_paise, lines), duplicate=False)
    calculated = sum(l.line_total_paise or 0 for l in p.lines) if p.lines else None
    return {
        "po_number": p.po_number,
        "po_date": p.po_date.isoformat() if p.po_date else None,
        "vendor_name": p.vendor_name,
        "line_items": [{"sku": l.sku, "description": l.description,
                        "quantity": None if l.quantity is None else format(l.quantity.normalize(), "f"),
                        "unit_price": rupees(l.unit_price_paise), "line_total": rupees(l.line_total_paise)}
                       for l in p.lines],
        "document_total": rupees(p.total_paise),
        "calculated_total": rupees(calculated),
        "totals_match": None if calculated is None or p.total_paise is None else abs(calculated - p.total_paise) <= 100,
        "extraction_method": result.method,
        "summary": result.summary,
        "warnings": result.warnings,
        "quality_tests": result.checks,
        "checks": {c.key: {"result": c.state, "messages": c.messages} for c in report.checks},
    }


def main() -> None:
    out = ROOT / "outputs"
    out.mkdir(exist_ok=True)
    for pdf in sorted((ROOT / "samples").glob("*.pdf")):
        runs = [("", True)] + ([("_ocr_off", False)] if "garbled" in pdf.stem else [])
        for suffix, ocr in runs:
            data = summarise(pdf, ocr)
            (out / f"{pdf.stem}{suffix}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"{pdf.stem}{suffix:9} {data['extraction_method']:10} {data['po_number']} "
                  f"total={data['document_total']} calc={data['calculated_total']} match={data['totals_match']}")


if __name__ == "__main__":
    main()
