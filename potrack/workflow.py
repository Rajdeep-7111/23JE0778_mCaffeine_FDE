"""The PO workflow: upload, edit, submit, approve, reject. Used by both the HTML pages and the JSON API.

Status changes are conditional UPDATEs (`... WHERE id = :id AND status = 'SUBMITTED'`), so when two
requests race, exactly one changes the row and the other gets 409. Every change writes one history
row in the same transaction.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from . import policy
from .checks import CheckReport, LineValues, POValues, run_checks
from .database import HistoryEvent, LineItem, PurchaseOrder, User
from .errors import AppError
from .reading.reader import BadPdf, read_pdf
from .settings import settings
from .storage import StorageError, new_key, storage
from .values import parse_date, parse_money, parse_quantity, po_number_key, rupees

log = logging.getLogger("potrack.workflow")

MAX_LINES = 200


# ---------- reading ----------

def load_po(db: Session, po_id: str | uuid.UUID) -> PurchaseOrder:
    try:
        key = po_id if isinstance(po_id, uuid.UUID) else uuid.UUID(str(po_id))
    except ValueError:
        raise AppError(404, "Purchase order not found.") from None
    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == key)
                   .options(selectinload(PurchaseOrder.lines), selectinload(PurchaseOrder.events)))
    if po is None:
        raise AppError(404, "Purchase order not found.")
    return po


def get_po(db: Session, user: User, po_id: str) -> PurchaseOrder:
    po = load_po(db, po_id)
    policy.require_view(user, po)
    return po


VIEWS = {
    "mine": "My purchase orders",
    "to_decide": "Waiting for my decision",
    "decided": "Approved and rejected",
}


def default_view(user: User) -> str:
    return "mine" if user.is_creator else "to_decide"


def list_pos(db: Session, user: User, view: str) -> list[PurchaseOrder]:
    q = select(PurchaseOrder).order_by(PurchaseOrder.updated_at.desc(), PurchaseOrder.created_at.desc())
    if view == "mine":
        q = q.where(PurchaseOrder.created_by_id == user.id)
    elif view == "to_decide":
        policy.require_approver_role(user)
        q = q.where(PurchaseOrder.status == "SUBMITTED", PurchaseOrder.created_by_id != user.id)
    elif view == "decided":
        policy.require_approver_role(user)
        q = q.where(PurchaseOrder.status.in_(("APPROVED", "REJECTED")))
    else:
        raise AppError(404, "Unknown list.")
    return list(db.scalars(q.options(selectinload(PurchaseOrder.lines)).limit(500)))


def values_of(po: PurchaseOrder) -> POValues:
    return POValues(po.po_number, po.po_date, po.vendor_name, po.total_paise, [
        LineValues(l.sku, l.description, l.quantity, l.unit_price_paise, l.line_total_paise) for l in po.lines
    ])


def number_taken(db: Session, key: str | None, exclude: uuid.UUID | None = None) -> bool:
    if not key:
        return False
    q = select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.po_number_key == key)
    if exclude is not None:
        q = q.where(PurchaseOrder.id != exclude)
    return db.scalar(q) > 0


def check_po(db: Session, po: PurchaseOrder) -> CheckReport:
    return run_checks(values_of(po), duplicate=number_taken(db, po.po_number_key, exclude=po.id))


# ---------- upload ----------

def _add_event(db: Session, po: PurchaseOrder, actor: User, action: str, before: str | None, after: str,
               note: str | None = None) -> None:
    db.add(HistoryEvent(po_id=po.id, actor_id=actor.id, action=action, status_before=before,
                        status_after=after, note=note))


def create_from_upload(db: Session, user: User, filename: str, data: bytes) -> PurchaseOrder:
    policy.require_creator_role(user)
    if not data:
        raise AppError(422, "The file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise AppError(413, "The PDF is larger than 5 MB. Please upload a smaller file.")
    if not data.lstrip()[:5] == b"%PDF-":
        raise AppError(415, "That file is not a PDF. Please upload the purchase order as a PDF.")

    try:
        result = read_pdf(data)
    except BadPdf:
        raise AppError(422, "This PDF could not be opened. It may be damaged or password-protected.") from None
    parsed = result.parsed

    key = po_number_key(parsed.po_number)
    if number_taken(db, key):
        # Stop before storing anything. Say only that it exists - not whose it is or what's in it.
        raise AppError(409, f"PO number {parsed.po_number} already exists, so this PDF was not added.")

    file_key = new_key()
    try:
        storage.put(file_key, data)
    except StorageError:
        log.exception("could not store PDF")
        raise AppError(503, "The PDF could not be saved right now. Please try again in a minute.") from None

    po = PurchaseOrder(
        po_number=parsed.po_number, po_number_key=key, po_date=parsed.po_date,
        vendor_name=parsed.vendor_name, total_paise=parsed.total_paise, status="DRAFT",
        created_by_id=user.id, file_key=file_key, file_name=(filename or "purchase-order.pdf")[:200],
        extraction_method=result.method,
        extraction_summary="\n".join([result.summary, *result.warnings]),
        extraction_raw=json.dumps(result.audit_record()),
    )
    po.lines = [LineItem(position=i, sku=l.sku, description=(l.description or "")[:400] or None,
                         quantity=l.quantity, unit_price_paise=l.unit_price_paise,
                         line_total_paise=l.line_total_paise)
                for i, l in enumerate(parsed.lines[:MAX_LINES], start=1)]
    db.add(po)
    try:
        db.flush()
        _add_event(db, po, user, "CREATED", None, "DRAFT", f"Uploaded {po.file_name} ({result.method.replace('_', ' ')})")
        db.commit()
    except IntegrityError:
        # Two uploads of the same PO number raced past the pre-check: the UNIQUE constraint decides.
        db.rollback()
        _safe_delete(file_key)
        raise AppError(409, f"PO number {parsed.po_number} already exists, so this PDF was not added.") from None
    except Exception:
        db.rollback()
        _safe_delete(file_key)
        raise
    log.info("po created id=%s number=%s method=%s by=%s", po.id, po.po_number, result.method, user.username)
    return po


def _safe_delete(file_key: str) -> None:
    try:
        storage.delete(file_key)
    except StorageError:
        log.warning("could not delete orphaned file %s", file_key)


# ---------- editing ----------

@dataclass
class LineInput:
    sku: str = ""
    description: str = ""
    quantity: str = ""
    unit_price: str = ""
    line_total: str = ""

    def is_blank(self) -> bool:
        return not any(str(v).strip() for v in (self.sku, self.description, self.quantity, self.unit_price, self.line_total))


@dataclass
class POInput:
    po_number: str = ""
    po_date: str = ""
    vendor_name: str = ""
    total: str = ""
    lines: list[LineInput] = field(default_factory=list)


@dataclass
class CleanPO:
    po_number: str | None
    po_date: date | None
    vendor_name: str | None
    total_paise: int | None
    lines: list[LineValues]


def clean_input(data: POInput) -> CleanPO:
    """Parse what the user typed. Unparseable values -> 422 with the field names to highlight.
    Empty values are allowed (a draft can be incomplete); the checks then block submit."""
    errors: dict[str, str] = {}

    def text(value: str, limit: int) -> str | None:
        value = " ".join(str(value or "").split())
        return value[:limit] or None

    def number(value: str, parser, name: str, label: str):
        value = str(value or "").strip()
        if not value:
            return None
        parsed = parser(value)
        if parsed is None:
            errors[name] = f"{label}: \"{value}\" is not a valid number."
        return parsed

    po_number = text(data.po_number, 60)
    if po_number:
        po_number = po_number.upper()
    raw_date = str(data.po_date or "").strip()
    po_date = parse_date(raw_date) if raw_date else None
    if raw_date and po_date is None:
        errors["po_date"] = f"PO date: \"{raw_date}\" is not a valid date. Use DD-MM-YYYY."
    total = number(data.total, parse_money, "total", "PO total")

    lines = [l for l in data.lines if not l.is_blank()]
    if len(lines) > MAX_LINES:
        errors["lines"] = f"A PO can have at most {MAX_LINES} line items."
    clean_lines = []
    for n, line in enumerate(lines[:MAX_LINES], start=1):
        clean_lines.append(LineValues(
            sku=text(line.sku, 60),
            description=text(line.description, 400),
            quantity=number(line.quantity, parse_quantity, f"line-{n}-quantity", f"Line {n} quantity"),
            unit_price_paise=number(line.unit_price, parse_money, f"line-{n}-unit_price", f"Line {n} unit price"),
            line_total_paise=number(line.line_total, parse_money, f"line-{n}-line_total", f"Line {n} line total"),
        ))
    if errors:
        raise AppError(422, "Some values couldn't be understood. Please correct the highlighted fields.",
                       details={"fields": errors})
    return CleanPO(po_number, po_date, text(data.vendor_name, 200), total, clean_lines)


def _describe_changes(po: PurchaseOrder, new: CleanPO) -> str | None:
    changed = []
    for label, old, value in (("PO number", po.po_number, new.po_number), ("PO date", po.po_date, new.po_date),
                              ("vendor", po.vendor_name, new.vendor_name), ("PO total", po.total_paise, new.total_paise)):
        if old != value:
            changed.append(label)
    old_lines = [(l.sku, l.description, l.quantity, l.unit_price_paise, l.line_total_paise) for l in po.lines]
    new_lines = [(l.sku, l.description, l.quantity, l.unit_price_paise, l.line_total_paise) for l in new.lines]
    if old_lines != new_lines:
        if len(old_lines) != len(new_lines):
            changed.append(f"line items ({len(old_lines)} → {len(new_lines)})")
        else:
            n = sum(1 for a, b in zip(old_lines, new_lines) if a != b)
            changed.append(f"{n} line item{'s' if n != 1 else ''}")
    return ("Changed " + ", ".join(changed)) if changed else None


def update_po(db: Session, user: User, po_id: str, data: POInput, revision: int) -> PurchaseOrder:
    po = load_po(db, po_id)
    policy.require_edit(user, po)
    clean = clean_input(data)
    if po.revision != revision:
        raise AppError(409, "This PO was changed in another tab or by another request. Reload the page and try again.")
    note = _describe_changes(po, clean)
    if note is None:
        return po

    key = po_number_key(clean.po_number)
    if number_taken(db, key, exclude=po.id):
        raise AppError(409, f"PO number {clean.po_number} already exists.", details={"fields": {"po_number": "Already exists"}})

    changed = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.revision == revision,
               PurchaseOrder.created_by_id == user.id, PurchaseOrder.status.in_(policy.EDITABLE))
        .values(po_number=clean.po_number, po_number_key=key, po_date=clean.po_date,
                vendor_name=clean.vendor_name, total_paise=clean.total_paise,
                revision=PurchaseOrder.revision + 1, updated_at=func.now())
        .execution_options(synchronize_session=False)
    ).rowcount
    if changed != 1:
        db.rollback()
        raise AppError(409, "This PO changed while you were editing it. Reload the page and try again.")
    # Replacing the collection deletes the old rows (delete-orphan) and inserts the new ones.
    po.lines = [LineItem(position=i, sku=l.sku, description=l.description, quantity=l.quantity,
                         unit_price_paise=l.unit_price_paise, line_total_paise=l.line_total_paise)
                for i, l in enumerate(clean.lines, start=1)]
    _add_event(db, po, user, "EDITED", po.status, po.status, note)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise AppError(409, f"PO number {clean.po_number} already exists.",
                       details={"fields": {"po_number": "Already exists"}}) from None
    db.expire_all()
    return load_po(db, po.id)


# ---------- status changes ----------

def _transition(db: Session, po: PurchaseOrder, user: User, *, allowed_from: tuple[str, ...], to: str,
                action: str, note: str | None, not_creator: bool = False, must_be_creator: bool = False) -> PurchaseOrder:
    conditions = [PurchaseOrder.id == po.id, PurchaseOrder.status.in_(allowed_from)]
    if not_creator:
        conditions.append(PurchaseOrder.created_by_id != user.id)
    if must_be_creator:
        conditions.append(PurchaseOrder.created_by_id == user.id)
    before = po.status
    changed = db.execute(
        update(PurchaseOrder).where(*conditions)
        .values(status=to, revision=PurchaseOrder.revision + 1, updated_at=func.now())
        .execution_options(synchronize_session=False)
    ).rowcount
    if changed != 1:
        db.rollback()
        current = db.scalar(select(PurchaseOrder.status).where(PurchaseOrder.id == po.id))
        raise AppError(409, f"This PO was already {current} by someone else a moment ago.")
    _add_event(db, po, user, action, before, to, note)
    db.commit()
    log.info("po %s %s -> %s by=%s", po.id, before, to, user.username)
    db.expire_all()
    return load_po(db, po.id)


def submit_po(db: Session, user: User, po_id: str) -> PurchaseOrder:
    po = load_po(db, po_id)
    policy.require_submit(user, po)
    report = check_po(db, po)  # re-run on what is stored, whatever the browser showed
    if report.blocking:
        raise AppError(422, "This PO can't be submitted until the failed checks are fixed.",
                       details={"checks": report.failures()})
    action = "RESUBMITTED" if po.status == "REJECTED" else "SUBMITTED"
    return _transition(db, po, user, allowed_from=policy.EDITABLE, to="SUBMITTED", action=action,
                       note=None, must_be_creator=True)


def approve_po(db: Session, user: User, po_id: str, remark: str | None = None) -> PurchaseOrder:
    policy.require_approver_role(user)
    po = load_po(db, po_id)
    policy.require_decide(user, po)
    remark = " ".join((remark or "").split())[:1000] or None
    return _transition(db, po, user, allowed_from=("SUBMITTED",), to="APPROVED", action="APPROVED",
                       note=remark, not_creator=True)


def reject_po(db: Session, user: User, po_id: str, reason: str | None) -> PurchaseOrder:
    policy.require_approver_role(user)
    po = load_po(db, po_id)
    policy.require_decide(user, po)
    reason = " ".join((reason or "").split())
    if not reason:
        raise AppError(422, "Please give a reason for rejecting, so the creator knows what to fix.",
                       details={"fields": {"reason": "Required"}})
    return _transition(db, po, user, allowed_from=("SUBMITTED",), to="REJECTED", action="REJECTED",
                       note=reason[:1000], not_creator=True)


def document_link(db: Session, user: User, po_id: str) -> str:
    po = get_po(db, user, po_id)
    if not po.file_key:
        raise AppError(404, "No PDF is attached to this PO.")
    try:
        return storage.signed_url(po.file_key, settings.signed_link_seconds)
    except StorageError:
        log.exception("could not sign link for %s", po.file_key)
        raise AppError(503, "The PDF can't be opened right now. Please try again in a minute.") from None


def calculated_total(po: PurchaseOrder) -> int | None:
    if not po.lines or any(l.line_total_paise is None for l in po.lines):
        return None
    return sum(l.line_total_paise for l in po.lines)


def as_api(po: PurchaseOrder, user: User, report: CheckReport | None = None) -> dict:
    """The PO in the shape the brief's example uses (rupees as decimal strings, never floats)."""
    calc = calculated_total(po)
    out = {
        "id": str(po.id),
        "po_number": po.po_number,
        "po_date": po.po_date.isoformat() if po.po_date else None,
        "vendor_name": po.vendor_name,
        "status": po.status,
        "created_by": po.creator.username,
        "revision": po.revision,
        "line_items": [{"sku": l.sku, "description": l.description,
                        "quantity": None if l.quantity is None else format(l.quantity.normalize(), "f"),
                        "unit_price": rupees(l.unit_price_paise), "line_total": rupees(l.line_total_paise)}
                       for l in po.lines],
        "document_total": rupees(po.total_paise),
        "calculated_total": rupees(calc),
        "totals_match": None if calc is None or po.total_paise is None
        else abs(calc - po.total_paise) <= settings.money_tolerance_paise,
        "extraction_method": po.extraction_method,
        "extraction_summary": po.extraction_summary,
        "has_pdf": bool(po.file_key),
        "allowed_actions": policy.allowed_actions(user, po),
        "history": [{"action": e.action, "by": e.actor.username, "from": e.status_before, "to": e.status_after,
                     "note": e.note, "at": e.at.isoformat() if e.at else None} for e in po.events],
    }
    if report is not None:
        out["checks"] = [{"check": c.key, "result": c.state, "messages": c.messages, "fields": sorted(c.fields)}
                         for c in report.checks]
        out["can_submit"] = not report.blocking
    return out
