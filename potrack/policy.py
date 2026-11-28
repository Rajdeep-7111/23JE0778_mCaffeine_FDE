"""Every access rule in one place. HTML pages and the JSON API both go through workflow.py, which
calls these functions, so a rule can't be skipped by calling the API directly.

Status codes:
  401  not signed in / bad token                       (auth.current_user)
  403  you may not see this PO, or may not do this     (here)
  404  no PO with that id                               (workflow.load_po)
  409  allowed for you, but not in the PO's current status, or it changed meanwhile
  422  the input or the PO's numbers are not valid

Why 403 and not 404 for someone else's PO: PO ids are random UUIDs, so they can't be guessed or
counted; a 403 doesn't leak anything a 404 would hide, and "you don't have access" is a clearer
message for a user who was sent a link by a colleague.
"""
from __future__ import annotations

from .database import PurchaseOrder, User
from .errors import AppError

EDITABLE = ("DRAFT", "REJECTED")


def can_view(user: User, po: PurchaseOrder) -> bool:
    if po.created_by_id == user.id:
        return True
    # Approvers see everything that has been sent for approval, never other people's drafts.
    return user.is_approver and po.status != "DRAFT"


def require_view(user: User, po: PurchaseOrder) -> None:
    if not can_view(user, po):
        raise AppError(403, "You don't have access to this purchase order.")


def require_creator_role(user: User) -> None:
    if not user.is_creator:
        raise AppError(403, "Only users with the Creator role can upload purchase orders.")


def require_edit(user: User, po: PurchaseOrder) -> None:
    require_view(user, po)
    if po.created_by_id != user.id:
        raise AppError(403, "Only the person who raised this PO can change it.")
    if po.status not in EDITABLE:
        raise AppError(409, f"This PO is {po.status} and is locked. Only DRAFT or REJECTED POs can be changed.")


def require_submit(user: User, po: PurchaseOrder) -> None:
    require_view(user, po)
    if po.created_by_id != user.id:
        raise AppError(403, "Only the person who raised this PO can submit it.")
    if po.status not in EDITABLE:
        raise AppError(409, f"This PO is already {po.status}.")


def require_approver_role(user: User) -> None:
    """Checked before the PO is even loaded."""
    if not user.is_approver:
        raise AppError(403, "Only approvers can approve or reject purchase orders.")


def require_decide(user: User, po: PurchaseOrder) -> None:
    require_approver_role(user)
    require_view(user, po)
    if po.created_by_id == user.id:
        raise AppError(403, "You can't approve or reject a PO you raised. Another approver has to decide it.")
    if po.status != "SUBMITTED":
        raise AppError(409, f"This PO is {po.status}. Only SUBMITTED POs can be approved or rejected.")


def allowed_actions(user: User, po: PurchaseOrder) -> dict[str, bool]:
    """What the page should offer. Cosmetic only: the require_* checks above are what count."""
    mine = po.created_by_id == user.id
    return {
        "edit": mine and po.status in EDITABLE,
        "submit": mine and po.status in EDITABLE,
        "decide": user.is_approver and not mine and po.status == "SUBMITTED",
        "own_submitted": user.is_approver and mine and po.status == "SUBMITTED",
    }
