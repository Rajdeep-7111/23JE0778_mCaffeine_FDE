"""Who is calling? Login, sessions and bearer tokens.

AUTH_MODE=supabase (production): Supabase Auth checks the password and keeps the (hashed) passwords.
    Our `users` table only says which roles a person has. A Supabase account with no row in our
    table can't get in.
AUTH_MODE=local (offline dev and tests): bcrypt hashes in our `users` table.

Browsers get a signed session cookie (HttpOnly, SameSite=Lax, Secure in production).
API clients (curl/Postman) get a bearer token from POST /api/auth/token.
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import bcrypt
import httpx
import jwt
from fastapi import Depends, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .database import User, get_db
from .errors import AppError
from .settings import settings, supabase_key_headers

log = logging.getLogger("potrack.auth")

_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser", bcrypt.gensalt()).decode()
_LOCAL_ISSUER, _LOCAL_AUDIENCE = "potrack", "potrack-api"
WRONG_LOGIN = "Wrong username/email or password."


# ---------- passwords (local mode) ----------

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def password_matches(password: str, hashed: str | None) -> bool:
    ok = bcrypt.checkpw(password.encode(), (hashed or _DUMMY_HASH).encode())
    return ok and hashed is not None


# ---------- brute-force guard ----------

class LoginThrottle:
    """At most 5 failed logins per (IP, login name) in 15 minutes. In memory: fine for one instance."""

    def __init__(self, limit: int = 5, window_s: int = 900):
        self.limit, self.window = limit, window_s
        self.failures: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def _recent(self, key: str) -> deque[float]:
        q = self.failures[key]
        while q and q[0] < time.monotonic() - self.window:
            q.popleft()
        return q

    def check(self, key: str) -> None:
        with self.lock:
            if len(self._recent(key)) >= self.limit:
                raise AppError(429, "Too many failed sign-in attempts. Wait 15 minutes and try again.")

    def failed(self, key: str) -> None:
        with self.lock:
            self._recent(key).append(time.monotonic())

    def succeeded(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


throttle = LoginThrottle()


# ---------- Supabase Auth (GoTrue REST API) ----------

class SupabaseAuth:
    def __init__(self):
        self.base = f"{settings.supabase_url}/auth/v1"
        self._jwks: jwt.PyJWKClient | None = None

    def _admin_headers(self) -> dict:
        return supabase_key_headers(settings.supabase_service_role_key)

    def sign_in(self, email: str, password: str) -> dict:
        try:
            resp = httpx.post(f"{self.base}/token", params={"grant_type": "password"},
                              json={"email": email, "password": password},
                              headers={"apikey": settings.supabase_anon_key}, timeout=10)
        except httpx.HTTPError as exc:
            log.error("supabase auth unreachable: %s", exc)
            raise AppError(503, "Sign-in is temporarily unavailable. Please try again in a minute.") from exc
        if resp.status_code == 429:
            raise AppError(429, "Too many sign-in attempts. Please wait a few minutes.")
        if resp.status_code in (400, 401, 422):
            raise AppError(401, WRONG_LOGIN)
        if resp.status_code >= 300:
            log.error("supabase auth error %s: %s", resp.status_code, resp.text[:200])
            raise AppError(503, "Sign-in is temporarily unavailable. Please try again in a minute.")
        return resp.json()

    def ensure_user(self, email: str, password: str) -> str:
        """Create a confirmed Supabase user (or find the existing one) and return its id."""
        resp = httpx.post(f"{self.base}/admin/users", headers=self._admin_headers(), timeout=15,
                          json={"email": email, "password": password, "email_confirm": True})
        if resp.status_code < 300:
            return resp.json()["id"]
        if resp.status_code in (400, 409, 422):  # already registered: look it up, never reset the password
            page = 1
            while page < 50:
                found = httpx.get(f"{self.base}/admin/users", headers=self._admin_headers(),
                                  params={"page": page, "per_page": 200}, timeout=15)
                found.raise_for_status()
                users = found.json().get("users", [])
                for u in users:
                    if (u.get("email") or "").lower() == email.lower():
                        return u["id"]
                if len(users) < 200:
                    break
                page += 1
        raise RuntimeError(f"could not create or find Supabase user {email}: {resp.status_code} {resp.text[:200]}")

    def verify(self, token: str) -> str:
        """Check signature, expiry, audience and issuer of a Supabase access token. Returns the user id."""
        options = {"require": ["exp", "sub", "aud"]}
        issuer = f"{settings.supabase_url}/auth/v1"
        if settings.supabase_jwt_secret:  # older projects sign with a shared HS256 secret
            claims = jwt.decode(token, settings.supabase_jwt_secret, algorithms=["HS256"],
                                audience="authenticated", issuer=issuer, options=options)
        else:  # newer projects: asymmetric keys published at the JWKS endpoint
            if self._jwks is None:
                self._jwks = jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json", cache_keys=True)
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["RS256", "ES256"],
                                audience="authenticated", issuer=issuer, options=options)
        return claims["sub"]


supabase_auth = SupabaseAuth()


# ---------- login ----------

def find_user(db: Session, login: str) -> User | None:
    login = login.strip().lower()
    if not login:
        return None
    return db.scalar(select(User).where(or_(func.lower(User.username) == login, func.lower(User.email) == login)))


def authenticate(db: Session, login: str, password: str, client_ip: str) -> tuple[User, str | None]:
    """Returns (user, supabase access token or None). Raises AppError 401/403/429/503."""
    key = f"{client_ip}|{login.strip().lower()}"
    throttle.check(key)
    user = find_user(db, login)
    supabase_token = None

    if settings.auth_mode == "supabase":
        if user is None or not user.active:
            throttle.failed(key)
            raise AppError(401, WRONG_LOGIN)
        try:
            result = supabase_auth.sign_in(user.email, password)
        except AppError as exc:
            if exc.status == 401:
                throttle.failed(key)
            raise
        uid = result["user"]["id"]
        if user.supabase_uid is None:
            user.supabase_uid = uid  # first login links the accounts (same confirmed email)
            db.commit()
        elif user.supabase_uid != uid:
            raise AppError(403, "This account is not set up for PO Tracker. Contact the admin.")
        supabase_token = result.get("access_token")
    else:
        if user is None or not user.active or not password_matches(password, user.password_hash):
            if user is None:
                password_matches(password, None)  # same work either way, so timing doesn't reveal usernames
            throttle.failed(key)
            raise AppError(401, WRONG_LOGIN)

    if not (user.is_creator or user.is_approver):
        raise AppError(403, "Your account has no role in PO Tracker yet. Ask the admin to add one.")
    throttle.succeeded(key)
    log.info("login ok user=%s", user.username)
    return user, supabase_token


def issue_api_token(user: User, supabase_token: str | None) -> tuple[str, int]:
    if supabase_token:
        return supabase_token, 3600
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user.id), "iss": _LOCAL_ISSUER, "aud": _LOCAL_AUDIENCE,
              "iat": now, "exp": now + timedelta(hours=1)}
    return jwt.encode(claims, settings.secret_key, algorithm="HS256"), 3600


def _user_from_bearer(db: Session, token: str) -> User | None:
    try:
        if settings.auth_mode == "supabase":
            uid = supabase_auth.verify(token)
            return db.scalar(select(User).where(User.supabase_uid == uid))
        claims = jwt.decode(token, settings.secret_key, algorithms=["HS256"], audience=_LOCAL_AUDIENCE,
                            issuer=_LOCAL_ISSUER, options={"require": ["exp", "sub"]})
        return db.get(User, int(claims["sub"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        log.info("bearer token rejected: %s", exc)
        return None


# ---------- per-request identity ----------

def start_session(request: Request, user: User) -> None:
    request.session.clear()
    request.session.update({"uid": user.id, "at": int(time.time()), "csrf": secrets.token_urlsafe(24)})


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        user = _user_from_bearer(db, header[7:].strip())
        if user is None:
            raise AppError(401, "Your token is invalid or has expired. Get a new one from /api/auth/token.")
    else:
        uid = request.session.get("uid")
        started = request.session.get("at", 0)
        if not uid or time.time() - started > settings.session_hours * 3600:
            return None
        user = db.get(User, uid)
    if user is None or not user.active:
        return None
    request.state.user = user.username
    return user


def current_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise AppError(401, "Please sign in.")
    return user
