"""Server-rendered HTML pages. Thin: every decision is made in workflow.py / policy.py."""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import policy, workflow
from .auth import authenticate, current_user, optional_user, start_session
from .database import User, get_db
from .errors import AppError
from .settings import settings
from .storage import LocalStorage, StorageError, storage
from .web import flash, render

router = APIRouter(include_in_schema=False)

STATUS_HELP = {
    "DRAFT": "Not sent yet. You can edit it.",
    "SUBMITTED": "Waiting for an approver. Locked.",
    "APPROVED": "Approved. Final.",
    "REJECTED": "Sent back. Fix it and submit again.",
}


def _check_csrf(request: Request, token: str) -> None:
    if not token or token != request.session.get("csrf"):
        raise AppError(400, "Your session expired or the form was out of date. Please reload the page and try again.")


def _safe_next(target: str | None) -> str:
    if not target or not target.startswith("/") or target.startswith("//") or urlparse(target).netloc:
        return "/pos"
    return target


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------- login ----------

@router.get("/")
def home(user: User | None = Depends(optional_user)):
    return _go("/pos" if user else "/login")


@router.get("/login")
def login_page(request: Request, next: str | None = None, user: User | None = Depends(optional_user)):
    if user:
        return _go(_safe_next(next))
    return render(request, "login.html", {"next": _safe_next(next)})


@router.post("/login")
def login(request: Request, login: str = Form(""), password: str = Form(""), next: str = Form("/pos"),
          csrf: str = Form(""), db: Session = Depends(get_db)):
    try:
        _check_csrf(request, csrf)
        user, _token = authenticate(db, login, password, request.client.host if request.client else "?")
    except AppError as exc:
        return render(request, "login.html", {"error": exc.message, "login": login, "next": _safe_next(next)},
                      status_code=exc.status)
    start_session(request, user)
    return _go(_safe_next(next))


@router.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    _check_csrf(request, csrf)
    request.session.clear()
    return _go("/login")


# ---------- lists ----------

@router.get("/pos")
def po_list(request: Request, view: str | None = None, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    view = view or workflow.default_view(user)
    pos = workflow.list_pos(db, user, view)
    tabs = [v for v in workflow.VIEWS if (v == "mine" and user.is_creator) or (v != "mine" and user.is_approver)]
    return render(request, "list.html", {
        "user": user, "pos": pos, "view": view, "views": workflow.VIEWS, "tabs": tabs,
        "calculated_total": workflow.calculated_total, "tolerance": settings.money_tolerance_paise,
    })


# ---------- upload ----------

@router.get("/pos/new")
def upload_page(request: Request, user: User = Depends(current_user)):
    policy.require_creator_role(user)
    return render(request, "upload.html", {"user": user})


@router.post("/pos/new")
def upload(request: Request, file: UploadFile | None = File(None), csrf: str = Form(""),
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        _check_csrf(request, csrf)
        if file is None or not file.filename:
            raise AppError(422, "Choose a PDF file first.")
        data = file.file.read(settings.max_upload_bytes + 1)
        po = workflow.create_from_upload(db, user, file.filename, data)
    except AppError as exc:
        if exc.status in (401, 403):
            raise
        return render(request, "upload.html", {"user": user, "error": exc.message}, status_code=exc.status)
    flash(request, "PDF uploaded and read. Check the values below, fix anything highlighted, then submit.")
    return _go(f"/pos/{po.id}")


# ---------- one PO ----------

def _form_from_po(po) -> dict:
    from .values import money_input, quantity_input, show_date
    return {
        "po_number": po.po_number or "", "po_date": show_date(po.po_date), "vendor_name": po.vendor_name or "",
        "total": money_input(po.total_paise),
        "lines": [{"sku": l.sku or "", "description": l.description or "", "quantity": quantity_input(l.quantity),
                   "unit_price": money_input(l.unit_price_paise), "line_total": money_input(l.line_total_paise)}
                  for l in po.lines],
    }


def _detail(request: Request, db: Session, user: User, po, *, form: dict | None = None,
            input_errors: dict | None = None, error: str | None = None, status_code: int = 200):
    report = workflow.check_po(db, po)
    calc = workflow.calculated_total(po)
    return render(request, "po.html", {
        "user": user, "po": po, "report": report, "form": form or _form_from_po(po),
        "input_errors": input_errors or {}, "error": error, "actions": policy.allowed_actions(user, po),
        "status_help": STATUS_HELP, "calculated": calc,
        "bad": report.bad_fields | set((input_errors or {}).keys()),
    }, status_code=status_code)


@router.get("/pos/{po_id}")
def po_page(po_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _detail(request, db, user, workflow.get_po(db, user, po_id))


_LINE_FIELD = re.compile(r"^line-(\d+)-(sku|description|quantity|unit_price|line_total)$")


def _read_form(form) -> workflow.POInput:
    rows: dict[int, dict[str, str]] = defaultdict(dict)
    for key, value in form.multi_items():
        if m := _LINE_FIELD.match(key):
            rows[int(m[1])][m[2]] = str(value)
    return workflow.POInput(
        po_number=str(form.get("po_number", "")), po_date=str(form.get("po_date", "")),
        vendor_name=str(form.get("vendor_name", "")), total=str(form.get("total", "")),
        lines=[workflow.LineInput(**rows[i]) for i in sorted(rows)],
    )


@router.post("/pos/{po_id}/edit")
async def edit(po_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form = await request.form()
    # The database work is blocking, so run it in the thread pool like the sync routes.
    return await run_in_threadpool(_edit, po_id, request, form, user, db)


def _edit(po_id: str, request: Request, form, user: User, db: Session):
    _check_csrf(request, str(form.get("csrf", "")))
    data = _read_form(form)
    intent = form.get("intent", "save")
    try:
        revision = int(str(form.get("revision", "0")))
    except ValueError:
        revision = -1
    try:
        po = workflow.update_po(db, user, po_id, data, revision)
        if intent == "submit":
            po = workflow.submit_po(db, user, po_id)
            flash(request, "Submitted. An approver will now review this PO.")
        else:
            flash(request, "Saved.")
    except AppError as exc:
        if exc.status in (401, 403, 404):
            raise
        po = workflow.load_po(db, po_id)
        db.refresh(po)
        typed = {"po_number": data.po_number, "po_date": data.po_date, "vendor_name": data.vendor_name,
                 "total": data.total, "lines": [vars(l) for l in data.lines if not l.is_blank()]}
        # Keep what the user typed if the save itself failed; show the stored values if only submit failed.
        saved = exc.details.get("checks") is not None
        return _detail(request, db, user, po, form=None if saved else typed,
                       input_errors=exc.details.get("fields"), error=exc.message, status_code=exc.status)
    return _go(f"/pos/{po.id}")


@router.post("/pos/{po_id}/submit")
def submit(po_id: str, request: Request, csrf: str = Form(""), user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    _check_csrf(request, csrf)
    try:
        workflow.submit_po(db, user, po_id)
    except AppError as exc:
        if exc.status in (401, 403, 404):
            raise
        return _detail(request, db, user, workflow.load_po(db, po_id), error=exc.message, status_code=exc.status)
    flash(request, "Submitted. An approver will now review this PO.")
    return _go(f"/pos/{po_id}")


@router.post("/pos/{po_id}/approve")
def approve(po_id: str, request: Request, remark: str = Form(""), csrf: str = Form(""),
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    _check_csrf(request, csrf)
    try:
        workflow.approve_po(db, user, po_id, remark)
    except AppError as exc:
        if exc.status in (401, 403, 404):
            raise
        return _detail(request, db, user, workflow.load_po(db, po_id), error=exc.message, status_code=exc.status)
    flash(request, "Approved.")
    return _go(f"/pos/{po_id}")


@router.post("/pos/{po_id}/reject")
def reject(po_id: str, request: Request, reason: str = Form(""), csrf: str = Form(""),
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    _check_csrf(request, csrf)
    try:
        workflow.reject_po(db, user, po_id, reason)
    except AppError as exc:
        if exc.status in (401, 403, 404):
            raise
        return _detail(request, db, user, workflow.load_po(db, po_id), error=exc.message,
                       input_errors=exc.details.get("fields"), status_code=exc.status)
    flash(request, "Rejected. The creator can see your reason and fix the PO.")
    return _go(f"/pos/{po_id}")


@router.get("/pos/{po_id}/pdf")
def open_pdf(po_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _go(workflow.document_link(db, user, po_id))


@router.get("/files/{token}")
def local_file(token: str):
    """Only used with STORAGE_MODE=local (development). Production links go straight to Supabase."""
    if not isinstance(storage, LocalStorage):
        raise AppError(404, "Not found.")
    try:
        path = storage.open_signed(token, settings.signed_link_seconds)
    except StorageError:
        raise AppError(403, "This link has expired. Open the PDF again from the PO page.") from None
    if not path.exists():
        raise AppError(404, "File not found.")
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": "inline"})
