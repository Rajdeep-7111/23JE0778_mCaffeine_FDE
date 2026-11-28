"""JSON API (for curl/Postman and integrations). Same workflow functions, same rules as the pages.

    curl -X POST $URL/api/auth/token -H 'content-type: application/json' \
         -d '{"login":"approver1","password":"..."}'
    curl $URL/api/pos?view=to_decide -H "Authorization: Bearer $TOKEN"
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import workflow
from .auth import authenticate, current_user, issue_api_token
from .database import User, get_db
from .settings import settings
from .values import rupees

router = APIRouter(prefix="/api", tags=["api"])


class TokenRequest(BaseModel):
    login: str = Field(description="username or email")
    password: str


class LineIn(BaseModel):
    sku: str = ""
    description: str = ""
    quantity: str | int | float = ""
    unit_price: str | int = ""
    line_total: str | int = ""


class POUpdate(BaseModel):
    revision: int = Field(description="the revision you loaded; a stale one gets 409")
    po_number: str = ""
    po_date: str = Field("", description="DD-MM-YYYY or YYYY-MM-DD")
    vendor_name: str = ""
    total: str | int = ""
    line_items: list[LineIn] = []


class Decision(BaseModel):
    remark: str | None = None


class Rejection(BaseModel):
    reason: str = ""


def _user_json(user: User) -> dict:
    return {"username": user.username, "email": user.email, "name": user.full_name,
            "is_creator": user.is_creator, "is_approver": user.is_approver}


@router.post("/auth/token")
def get_token(body: TokenRequest, request: Request, db: Session = Depends(get_db)):
    user, supabase_token = authenticate(db, body.login, body.password, request.client.host if request.client else "?")
    token, expires = issue_api_token(user, supabase_token)
    return {"access_token": token, "token_type": "bearer", "expires_in": expires, "user": _user_json(user)}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return _user_json(user)


@router.get("/pos")
def list_pos(view: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    view = view or workflow.default_view(user)
    return {"view": view, "items": [
        {"id": str(po.id), "po_number": po.po_number, "vendor_name": po.vendor_name,
         "po_date": po.po_date.isoformat() if po.po_date else None, "status": po.status,
         "created_by": po.creator.username,
         "document_total": rupees(po.total_paise)}
        for po in workflow.list_pos(db, user, view)]}


@router.post("/pos", status_code=201)
def upload(request: Request, file: UploadFile = File(...), user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    data = file.file.read(settings.max_upload_bytes + 1)
    po = workflow.create_from_upload(db, user, file.filename or "", data)
    return workflow.as_api(po, user, workflow.check_po(db, po))


@router.get("/pos/{po_id}")
def get_po(po_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    po = workflow.get_po(db, user, po_id)
    return workflow.as_api(po, user, workflow.check_po(db, po))


@router.put("/pos/{po_id}")
def update_po(po_id: str, body: POUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    data = workflow.POInput(
        po_number=body.po_number, po_date=body.po_date, vendor_name=body.vendor_name, total=str(body.total),
        lines=[workflow.LineInput(l.sku, l.description, str(l.quantity), str(l.unit_price), str(l.line_total))
               for l in body.line_items],
    )
    po = workflow.update_po(db, user, po_id, data, body.revision)
    return workflow.as_api(po, user, workflow.check_po(db, po))


@router.post("/pos/{po_id}/submit")
def submit(po_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return workflow.as_api(workflow.submit_po(db, user, po_id), user)


@router.post("/pos/{po_id}/approve")
def approve(po_id: str, body: Decision | None = None, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return workflow.as_api(workflow.approve_po(db, user, po_id, body.remark if body else None), user)


@router.post("/pos/{po_id}/reject")
def reject(po_id: str, body: Rejection | None = None, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    return workflow.as_api(workflow.reject_po(db, user, po_id, body.reason if body else None), user)


@router.get("/pos/{po_id}/pdf")
def pdf_link(po_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    url = workflow.document_link(db, user, po_id)
    if url.startswith("/"):  # local storage in development: the link is served by this app
        url = str(request.base_url).rstrip("/") + url
    return {"url": url, "expires_in": settings.signed_link_seconds}


@router.get("/pos/{po_id}/history")
def history(po_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return workflow.as_api(workflow.get_po(db, user, po_id), user)["history"]


# History is append-only: there is deliberately no PUT/PATCH/DELETE route for it, or DELETE for POs.
