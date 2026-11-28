"""The four test users from the brief. Safe to run on every boot: existing users and passwords are kept."""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import hash_password, supabase_auth
from .database import SessionLocal, User
from .settings import settings

log = logging.getLogger("potrack.seed")

DEMO_USERS = [
    # username,   full name,          creator, approver
    ("creator1", "Riya Sharma", True, False),
    ("creator2", "Karan Mehta", True, False),
    ("approver1", "Neha Iyer", False, True),
    ("lead1", "Vikram Rao", True, True),
]


def seed_users(db: Session | None = None) -> list[str]:
    if not settings.demo_password:
        log.warning("DEMO_USER_PASSWORD is not set: test users were not created")
        return []
    own = db is None
    db = db or SessionLocal()
    created = []
    try:
        for username, full_name, creator, approver in DEMO_USERS:
            email = f"{username}@{settings.demo_email_domain}"
            user = db.scalar(select(User).where(User.username == username))
            if user is None:
                user = User(username=username, email=email, full_name=full_name,
                            is_creator=creator, is_approver=approver)
                db.add(user)
                created.append(username)
            if settings.auth_mode == "supabase":
                if not user.supabase_uid:
                    user.supabase_uid = supabase_auth.ensure_user(user.email, settings.demo_password)
            elif not user.password_hash:
                user.password_hash = hash_password(settings.demo_password)
        db.commit()
    finally:
        if own:
            db.close()
    if created:
        log.info("created test users: %s", ", ".join(created))
    return created
