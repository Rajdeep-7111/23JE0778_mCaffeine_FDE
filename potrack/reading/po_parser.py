"""Find PO fields in rows of words. Rules only, no AI: every value can be traced to a spot on the page.

Header fields: find a label chunk ("PO Number", "Order Date", "Supplier"...) and take its value from
  1) the rest of the same chunk ("PO Number : PO-2026-001"),
  2) the next chunk on the same row ("Vendor" | ": ABC Industries"), or
  3) the chunk directly underneath (boxed templates print the label above the value).
Line items: find the table header row, use its column positions, and put every chunk below it into
the column it overlaps most. A row with only description text continues the previous item.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..values import parse_date, parse_money, parse_quantity
from .words import Chunk, Row

_SEP = r"\s*[:\-–]?\s*"
LABELS: dict[str, list[str]] = {
    "po_number": [r"purchase\s+order\s+(?:no\.?|number|#)", r"p\.?\s*o\.?\s*(?:no\.?|number|#)",
                  r"order\s+(?:no\.?|number|#)"],
    "po_date": [r"p\.?\s*o\.?\s+date", r"order\s+date", r"date"],
    "vendor_name": [r"vendor(?:\s+name)?", r"supplier(?:\s+name)?"],
    # Most specific first: a "Sub Total" must not win over a "Grand Total".
    "total": [r"grand\s+total", r"p\.?\s*o\.?\s+total", r"total\s+amount", r"net\s+total", r"total"],
}
_LABEL_RES = {f: [re.compile(rf"^(?:{p}){_SEP}(.*)$", re.IGNORECASE) for p in pats] for f, pats in LABELS.items()}

COLUMN_HEADS = {
    "serial": r"(?:sr|s\.?\s*no|sl|no)\.?|#",
    "sku": r"sku|item\s+code|product\s+code|code",
    "description": r"(?:item\s+|product\s+)?description|particulars|item|product",
    "quantity": r"qty\.?|quantity",
    "unit_price": r"(?:unit\s+)?(?:price|rate)(?:\s*\(.*\))?",
    "amount": r"(?:line\s+)?(?:amount|total|value)(?:\s*\(.*\))?",
}
_HEAD_RES = {role: re.compile(rf"^(?:{p})$", re.IGNORECASE) for role, p in COLUMN_HEADS.items()}
_TABLE_END = re.compile(r"^(?:grand\s+total|p\.?\s*o\.?\s+total|sub\s*-?\s*total|total|amount\s+in\s+words|"
                        r"terms|notes?|authori[sz]ed)\b", re.IGNORECASE)
_PO_NUMBER_SHAPE = re.compile(r"^[A-Z0-9][A-Z0-9/\-_.]*\d[A-Z0-9/\-_.]*$", re.IGNORECASE)


@dataclass
class ParsedLine:
    sku: str | None = None
    description: str | None = None
    quantity: Decimal | None = None
    unit_price_paise: int | None = None
    line_total_paise: int | None = None
    raw: dict[str, str] = field(default_factory=dict)
    min_conf: float | None = None


@dataclass
class ParsedPO:
    po_number: str | None = None
    po_date: date | None = None
    vendor_name: str | None = None
    total_paise: int | None = None
    lines: list[ParsedLine] = field(default_factory=list)
    labels_found: set[str] = field(default_factory=set)
    table_found: bool = False
    notes: list[str] = field(default_factory=list)
    confidence: dict[str, float] = field(default_factory=dict)  # OCR only: field -> lowest word confidence

    @property
    def structure_score(self) -> int:
        """How many PO landmarks were found (labels + table header). Used by the quality test."""
        return len(self.labels_found) + (1 if self.table_found else 0)


def _strip_sep(text: str) -> str:
    return re.sub(r"^[\s:\-–]+", "", text).strip()


def _accept(field_name: str, text: str):
    text = _strip_sep(text)
    if not text:
        return None
    if field_name == "po_number":
        token = text.split()[0].rstrip(",;")
        return token.upper() if _PO_NUMBER_SHAPE.match(token) else None
    if field_name == "po_date":
        return parse_date(text)
    if field_name == "vendor_name":
        return text if re.search(r"[A-Za-z]{2}", text) else None
    if field_name == "total":
        # The amount is the last money-looking piece: "Grand Total Rs. 1,91,400.00"
        for candidate in [text, *reversed(re.findall(r"(?:₹|Rs\.?|INR)?\s*[\d,]+(?:\.\d{1,2})?", text))]:
            if (paise := parse_money(candidate)) is not None:
                return paise
        return None
    return None


def _below(rows: list[Row], row_index: int, chunk: Chunk) -> list[Chunk]:
    """Chunks in the next two rows that horizontally overlap `chunk` (value printed under its label)."""
    found = []
    origin = rows[row_index]
    for row in rows[row_index + 1: row_index + 3]:
        if row.page != origin.page or row.top - origin.bottom > 3 * (origin.bottom - origin.top) + 12:
            break
        found += [c for c in row.chunks if c.x0 < chunk.x1 and c.x1 > chunk.x0]
    return found


def _find_header_fields(rows: list[Row], po: ParsedPO, stop_at: int) -> None:
    for name, patterns in _LABEL_RES.items():
        best = None  # (pattern priority, value, chunk) - lower priority index wins, then first on page
        for ri, row in enumerate(rows):
            if name != "total" and ri >= stop_at:
                break  # header fields live above the line-item table
            for ci, chunk in enumerate(row.chunks):
                for priority, pattern in enumerate(patterns):
                    m = pattern.match(chunk.text)
                    if not m:
                        continue
                    po.labels_found.add(name)
                    candidates = [(m.group(1), chunk)]
                    # The next chunk on the row is the value only if it is close or starts with ":"
                    # ("Vendor" | ": ABC Industries"), not a neighbouring box ("SUPPLIER" ... "DELIVER TO").
                    candidates += [(c.text, c) for c in row.chunks[ci + 1:ci + 2]
                                   if c.text.startswith(":") or c.x0 - chunk.x1 < 40]
                    if name == "total":  # amounts sit at the far right of the total row
                        candidates += [(c.text, c) for c in reversed(row.chunks[ci + 1:])]
                    candidates += [(c.text, c) for c in _below(rows, ri, chunk)]
                    for text, source in candidates:
                        value = _accept(name, text)
                        if value is not None:
                            if best is None or priority < best[0]:
                                best = (priority, value, source)
                            break
                    break
        if best:
            setattr(po, "total_paise" if name == "total" else name, best[1])
            if best[2].min_conf is not None:
                po.confidence[name] = best[2].min_conf


def _header_columns(row: Row) -> dict[str, Chunk] | None:
    columns: dict[str, Chunk] = {}
    for chunk in row.chunks:
        for role, pattern in _HEAD_RES.items():
            if role not in columns and pattern.match(chunk.text.strip()):
                columns[role] = chunk
                break
    needed = {"quantity", "unit_price", "amount"}
    if needed <= columns.keys() and ({"sku", "description"} & columns.keys()):
        return columns
    return None


def _assign(row: Row, columns: dict[str, Chunk]) -> dict[str, list[Chunk]]:
    """Put each chunk in the column whose header it overlaps most (or is nearest to)."""
    cells: dict[str, list[Chunk]] = {}
    for chunk in row.chunks:
        def score(item):
            head = item[1]
            overlap = min(chunk.x1, head.x1) - max(chunk.x0, head.x0)
            return overlap if overlap > 0 else -min(abs(chunk.x0 - head.x1), abs(head.x0 - chunk.x1))
        role = max(columns.items(), key=score)[0]
        cells.setdefault(role, []).append(chunk)
    return cells


def _parse_table(rows: list[Row], start: int, columns: dict[str, Chunk], po: ParsedPO) -> int:
    """Read item rows after the header at rows[start]. Returns the index where the table ended."""
    i = start + 1
    while i < len(rows):
        row = rows[i]
        if _TABLE_END.match(row.chunks[0].text):
            break
        if _header_columns(row):  # header repeated on the next page
            columns = _header_columns(row) or columns
            i += 1
            continue
        cells = _assign(row, columns)
        text = {role: " ".join(c.text for c in chunks) for role, chunks in cells.items()}
        has_numbers = any(parse_money(text.get(r)) is not None for r in ("quantity", "unit_price", "amount"))
        if has_numbers:
            confs = [c.min_conf for cs in cells.values() for c in cs if c.min_conf is not None]
            po.lines.append(ParsedLine(
                sku=(text.get("sku") or "").strip() or None,
                description=(text.get("description") or "").strip() or None,
                quantity=parse_quantity(text.get("quantity")),
                unit_price_paise=parse_money(text.get("unit_price")),
                line_total_paise=parse_money(text.get("amount")),
                raw=text,
                min_conf=min(confs) if confs else None,
            ))
        elif po.lines and set(text) <= {"description", "sku"} and text.get("description"):
            # Wrapped description: "Coffee Body Scrub with Arabica Extract" / "and Walnut Shell 250g"
            last = po.lines[-1]
            last.description = f"{last.description or ''} {text['description']}".strip()
            last.raw["description"] = last.description
        elif po.lines:
            break  # something else entirely: the table is over
        i += 1
    return i


def parse_rows(rows: list[Row]) -> ParsedPO:
    po = ParsedPO()
    table_start = len(rows)
    for i, row in enumerate(rows):
        columns = _header_columns(row)
        if columns:
            po.table_found = True
            table_start = min(table_start, i)
            _parse_table(rows, i, columns, po)
            break
    _find_header_fields(rows, po, stop_at=table_start)
    for idx, line in enumerate(po.lines, start=1):
        for key, label in (("quantity", "quantity"), ("unit_price", "unit price"), ("amount", "amount")):
            raw = line.raw.get(key)
            value = {"quantity": line.quantity, "unit_price": line.unit_price_paise, "amount": line.line_total_paise}[key]
            if raw and value is None:
                po.notes.append(f"Line {idx}: could not read the {label} \"{raw}\".")
    return po
