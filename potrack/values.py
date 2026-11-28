"""Turning messy strings into exact values: money (integer paise), quantities, dates, PO numbers.

Never floats for money: "1,24,500.00" -> 12450000 paise, computed with Decimal.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_CURRENCY = re.compile(r"^(?:₹|rs\.?|inr|r\$)\s*|\s*(?:₹|rs\.?|inr|/-)$", re.IGNORECASE)
_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")


def _clean_number(raw: str) -> str | None:
    s = str(raw).strip().replace(" ", " ")
    for _ in range(2):  # "Rs. 1,000 /-" has a prefix and a suffix
        s = _CURRENCY.sub("", s).strip()
    s = s.replace(",", "").replace(" ", "")
    return s if _NUMBER.match(s) else None


def parse_money(raw: object) -> int | None:
    """'₹1,24,500.00', 'Rs. 124500', 'INR 1,24,500', '124,500' -> 12450000 (paise). None if not money."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw * 100
    s = _clean_number(str(raw))
    if s is None:
        return None
    whole, _, frac = s.partition(".")
    if len(frac) > 2:
        # More than 2 decimals is not a rupee amount we can store exactly; round half-up to paise.
        return int((Decimal(s) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return int(whole) * 100 + int((frac + "00")[:2])


def parse_quantity(raw: object) -> Decimal | None:
    if raw is None:
        return None
    s = _clean_number(str(raw))
    if s is None:
        return None
    try:
        q = Decimal(s)
    except InvalidOperation:
        return None
    return q if q == q.quantize(Decimal("0.001")) else None  # at most 3 decimals (kg, litres)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_NUMERIC_DATE = re.compile(r"^(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{2}|\d{4})$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_WORD_DATE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]*([A-Za-z]{3,9})\.?[\s\-/.,]*(\d{2}|\d{4})$")


def parse_date(raw: object) -> date | None:
    """Day-month-year, as the brief says: 15-11-2026, 15/11/2026, 15.11.2026, 15 Nov 2026. Also ISO."""
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()
    try:
        if m := _ISO_DATE.match(s):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _NUMERIC_DATE.match(s):
            day, month, year = int(m[1]), int(m[2]), int(m[3])
        elif m := _WORD_DATE.match(s):
            month = _MONTHS.get(m[2][:3].lower())
            if month is None:
                return None
            day, year = int(m[1]), int(m[3])
        else:
            return None
        if year < 100:
            year += 2000
        return date(year, month, day)
    except ValueError:  # 31-02-2026 and friends
        return None


def po_number_key(raw: str | None) -> str | None:
    """Canonical PO number for the uniqueness check: upper-case, no spaces, any dash -> '-'."""
    if not raw:
        return None
    key = re.sub(r"[‐-―−]", "-", raw.upper())
    key = re.sub(r"\s+", "", key)
    return key or None


def show_date(d: date | None) -> str:
    return d.strftime("%d-%m-%Y") if d else ""


def show_money(paise: int | None, symbol: bool = True) -> str:
    """Indian digit grouping: 12450000 -> '₹1,24,500.00'."""
    if paise is None:
        return ""
    sign = "-" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    return f"{sign}{'₹' if symbol else ''}{digits}.{p:02d}"


def money_input(paise: int | None) -> str:
    """Value for an editable input box: plain digits, no symbol, no grouping."""
    if paise is None:
        return ""
    return f"{paise // 100}.{paise % 100:02d}"


def quantity_input(q: Decimal | None) -> str:
    if q is None:
        return ""
    return format(q.normalize(), "f")  # Decimal("500.000") -> "500", Decimal("2.500") -> "2.5"


def rupees(paise: int | None) -> str | None:
    """12450000 -> "124500.00" for JSON: an exact decimal string, never a float."""
    if paise is None:
        return None
    sign = "-" if paise < 0 else ""
    return f"{sign}{abs(paise) // 100}.{abs(paise) % 100:02d}"
