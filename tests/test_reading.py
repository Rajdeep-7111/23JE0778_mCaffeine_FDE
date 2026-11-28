"""PDF reading and value parsing, against the four sample PDFs from the brief."""
from datetime import date
from decimal import Decimal

import pytest

from potrack.checks import FAIL, PASS, WARN, LineValues, POValues, run_checks
from potrack.reading.reader import read_pdf
from potrack.reading.sources import ocr_available
from potrack.values import parse_date, parse_money, parse_quantity, po_number_key, show_money

from .conftest import sample


@pytest.mark.parametrize("raw", ["₹1,24,500.00", "Rs. 124500", "INR 1,24,500", "124,500", "Rs 1,24,500/-", "124500.00"])
def test_money_formats_all_parse_to_the_same_paise(raw):
    assert parse_money(raw) == 12_450_000


@pytest.mark.parametrize("raw", ["", "abc", "12.3.4", "-500", "₹"])
def test_bad_money_is_rejected(raw):
    assert parse_money(raw) is None


@pytest.mark.parametrize("raw", ["15-11-2026", "15/11/2026", "15.11.2026", "15 Nov 2026", "15-Nov-2026",
                                 "15th November 2026", "2026-11-15", "15-11-26"])
def test_dates_are_day_month_year(raw):
    assert parse_date(raw) == date(2026, 11, 15)


def test_impossible_date_is_rejected():
    assert parse_date("31-02-2026") is None
    assert parse_date("13/13/2026") is None


def test_quantity_and_po_number_key():
    assert parse_quantity("1,200") == Decimal("1200")
    assert parse_quantity("2.5") == Decimal("2.5")
    assert po_number_key(" po 2026–001 ") == "PO2026-001"
    assert po_number_key("PO-2026-001") == po_number_key("po-2026-001")


def test_indian_money_display():
    assert show_money(12_450_000) == "₹1,24,500.00"
    assert show_money(25_420_000) == "₹2,54,200.00"
    assert show_money(9_500) == "₹95.00"


def test_sample_1_digital_reads_header_and_all_lines():
    r = read_pdf(sample("sample_1_digital"))
    p = r.parsed
    assert r.method == "text_layer"
    assert (p.po_number, p.po_date, p.vendor_name, p.total_paise) == ("PO-2026-001", date(2026, 11, 15), "ABC Industries", 25_420_000)
    assert [l.sku for l in p.lines] == ["MC-001", "MC-014", "HY-203", "MC-027", "HY-118"]
    # The description that wraps onto a second line is joined back together.
    assert p.lines[3].description == "Coffee Body Scrub with Arabica Extract and Walnut Shell 250g"
    assert (p.lines[4].quantity, p.lines[4].unit_price_paise, p.lines[4].line_total_paise) == (Decimal(400), 24_550, 9_820_000)


def test_sample_2_reads_other_labels_and_inr_amounts():
    p = read_pdf(sample("sample_2_mismatch")).parsed
    assert (p.po_number, p.po_date, p.vendor_name) == ("PO-2026-003", date(2026, 11, 20), "XYZ Cosmetics LLP")
    assert p.total_paise == 14_250_000
    assert sum(l.line_total_paise for l in p.lines) == 12_450_000


def test_sample_3_word_date():
    p = read_pdf(sample("sample_3_resent")).parsed
    assert (p.po_number, p.po_date) == ("PO-2026-001", date(2026, 11, 15))


def test_sample_4_garbled_text_is_not_used_without_ocr():
    r = read_pdf(sample("sample_4_garbled"), ocr=False)
    assert r.method == "none"
    assert "can't be read automatically" in r.summary and "garbled" in r.summary
    p = r.parsed
    assert p.po_number is None and p.total_paise is None and p.lines == []  # never filled with garbage
    assert r.checks["text_layer"]["ordinary_share"] < 0.5


@pytest.mark.skipif(not ocr_available(), reason="Tesseract is not installed")
def test_sample_4_is_read_by_ocr_with_its_own_template():
    r = read_pdf(sample("sample_4_garbled"), ocr=True)
    p = r.parsed
    assert r.method == "ocr"
    assert (p.po_number, p.po_date, p.vendor_name) == ("PO-2026-005", date(2026, 11, 22), "Green Leaf Naturals")
    assert p.total_paise == 19_140_000
    assert [l.sku for l in p.lines] == ["HY-305", "HY-311", "MC-042", "HY-320"]
    assert [l.quantity for l in p.lines] == [600, 450, 1200, 1000]
    assert any("OCR" in w for w in r.warnings)


def _po(lines, total):
    return POValues("PO-1", date(2026, 1, 1), "Vendor", total, lines)


def _states(report):
    return {c.key: c.state for c in report.checks}


def test_checks_pass_on_a_clean_po():
    report = run_checks(_po([LineValues("A-1", "x", Decimal(500), 12_000, 6_000_000)], 6_000_000), duplicate=False)
    assert not report.blocking
    assert set(_states(report).values()) == {PASS}


def test_po_maths_mismatch_is_flagged_on_the_total():
    lines = [LineValues("A-1", "x", Decimal(500), 12_000, 6_000_000), LineValues("A-2", "y", Decimal(300), 9_500, 2_850_000)]
    report = run_checks(_po(lines, 9_850_000), duplicate=False)
    assert _states(report)["po_math"] == FAIL and "total" in report.bad_fields


def test_line_maths_tolerates_one_rupee_but_not_more():
    ok = run_checks(_po([LineValues("A", "x", Decimal(3), 3_333, 10_000)], 10_000), duplicate=False)  # 99.99 vs 100.00
    bad = run_checks(_po([LineValues("A", "x", Decimal(3), 3_333, 10_200)], 10_200), duplicate=False)
    assert _states(ok)["line_math"] == PASS
    assert _states(bad)["line_math"] == FAIL and "line-1-line_total" in bad.bad_fields


def test_missing_and_non_positive_values_fail():
    report = run_checks(POValues(None, None, "", None, [LineValues("A", "x", Decimal(0), -5, 0)]), duplicate=False)
    states = _states(report)
    assert states["required"] == FAIL and {"po_number", "po_date", "vendor_name", "total"} <= report.bad_fields
    assert states["numbers"] == FAIL and {"line-1-quantity", "line-1-unit_price"} <= report.bad_fields


def test_no_line_items_is_a_warning_not_a_silent_pass():
    report = run_checks(_po([], 10_000), duplicate=False)
    assert _states(report)["po_math"] == WARN
    assert any("Line items not checked" in m for c in report.checks for m in c.messages)
    assert not report.blocking


def test_duplicate_blocks():
    report = run_checks(_po([], 10_000), duplicate=True)
    assert report.blocking and "po_number" in report.bad_fields
