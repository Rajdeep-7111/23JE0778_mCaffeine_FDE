"""The five checks from the brief. Pure functions on plain values, so they are easy to test.

Run on the server when a PO page is shown, after every save, and again on submit from what is in
the database (never from what the browser sent). Any "fail" blocks submit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .settings import settings
from .values import show_money

PASS, FAIL, WARN = "pass", "fail", "warn"


@dataclass
class LineValues:
    sku: str | None
    description: str | None
    quantity: Decimal | None
    unit_price_paise: int | None
    line_total_paise: int | None


@dataclass
class POValues:
    po_number: str | None
    po_date: date | None
    vendor_name: str | None
    total_paise: int | None
    lines: list[LineValues]


@dataclass
class Check:
    key: str
    title: str
    state: str
    messages: list[str] = field(default_factory=list)
    fields: set[str] = field(default_factory=set)  # form field names to highlight, e.g. "total", "line-2-qty"


@dataclass
class CheckReport:
    checks: list[Check]

    @property
    def blocking(self) -> bool:
        return any(c.state == FAIL for c in self.checks)

    @property
    def bad_fields(self) -> set[str]:
        return {f for c in self.checks if c.state == FAIL for f in c.fields}

    def failures(self) -> list[str]:
        return [m for c in self.checks if c.state == FAIL for m in c.messages]


def line_amount(line: LineValues) -> int | None:
    """qty x unit price in paise, rounded to the nearest paisa."""
    if line.quantity is None or line.unit_price_paise is None:
        return None
    return int((line.quantity * line.unit_price_paise).to_integral_value())


def run_checks(po: POValues, *, duplicate: bool) -> CheckReport:
    tol = settings.money_tolerance_paise

    # 1. Required header fields
    missing = Check("required", "Required fields", PASS)
    for name, label, value in (("po_number", "PO number", po.po_number), ("po_date", "PO date", po.po_date),
                               ("vendor_name", "Vendor", po.vendor_name), ("total", "PO total", po.total_paise)):
        if value in (None, ""):
            missing.state = FAIL
            missing.messages.append(f"{label} is missing.")
            missing.fields.add(name)
    if missing.state == PASS:
        missing.messages.append("PO number, date, vendor and total are all present.")

    # 2. Valid numbers
    numbers = Check("numbers", "Valid quantities and prices", PASS)
    for n, line in enumerate(po.lines, start=1):
        if line.quantity is None or line.quantity <= 0:
            numbers.state = FAIL
            numbers.messages.append(f"Line {n}: quantity must be a number above zero.")
            numbers.fields.add(f"line-{n}-quantity")
        if line.unit_price_paise is None or line.unit_price_paise <= 0:
            numbers.state = FAIL
            numbers.messages.append(f"Line {n}: unit price must be an amount above zero.")
            numbers.fields.add(f"line-{n}-unit_price")
        if line.line_total_paise is None:
            numbers.state = FAIL
            numbers.messages.append(f"Line {n}: line total is missing.")
            numbers.fields.add(f"line-{n}-line_total")
    if po.total_paise is not None and po.total_paise <= 0:
        numbers.state = FAIL
        numbers.messages.append("PO total must be above zero.")
        numbers.fields.add("total")
    if numbers.state == PASS:
        numbers.messages.append("All quantities and prices are positive numbers." if po.lines
                                else "No line items to check.")

    # 3. Line maths: qty x price = line total (within Rs 1)
    line_math = Check("line_math", "Line maths (qty × price = line total)", PASS)
    for n, line in enumerate(po.lines, start=1):
        expected = line_amount(line)
        if expected is None or line.line_total_paise is None:
            continue
        if abs(expected - line.line_total_paise) > tol:
            line_math.state = FAIL
            line_math.messages.append(
                f"Line {n}: {line.quantity.normalize():f} × {show_money(line.unit_price_paise)} = "
                f"{show_money(expected)}, but the line total says {show_money(line.line_total_paise)}.")
            line_math.fields.add(f"line-{n}-line_total")
    if not po.lines:
        line_math.state = WARN
        line_math.messages.append("Line items not checked: this PO has no line items.")
    elif line_math.state == PASS:
        line_math.messages.append(f"All {len(po.lines)} lines add up.")

    # 4. PO maths: sum of line totals = PO total (within Rs 1)
    po_math = Check("po_math", "PO maths (lines add up to the total)", PASS)
    if not po.lines:
        po_math.state = WARN
        po_math.messages.append("Line items not checked: there are no lines to add up.")
    elif any(l.line_total_paise is None for l in po.lines) or po.total_paise is None:
        po_math.state = FAIL
        po_math.messages.append("Can't compare: a line total or the PO total is missing.")
        po_math.fields.add("total")
    else:
        calculated = sum(l.line_total_paise for l in po.lines)
        if abs(calculated - po.total_paise) > tol:
            po_math.state = FAIL
            po_math.messages.append(
                f"The lines add up to {show_money(calculated)}, but the PO total says {show_money(po.total_paise)} "
                f"(difference {show_money(abs(calculated - po.total_paise))}).")
            po_math.fields.add("total")
        else:
            po_math.messages.append(f"Lines add up to the PO total of {show_money(po.total_paise)}.")

    # 5. Duplicate PO number (the database's UNIQUE constraint is the real guard; this explains it)
    dup = Check("duplicate", "No duplicate PO number", PASS)
    if duplicate:
        dup.state = FAIL
        dup.messages.append(f"PO number {po.po_number} already exists.")
        dup.fields.add("po_number")
    elif po.po_number:
        dup.messages.append("This PO number is not used by any other PO.")
    else:
        dup.state = WARN
        dup.messages.append("Enter a PO number to check for duplicates.")

    return CheckReport([missing, numbers, line_math, po_math, dup])
