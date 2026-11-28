"""AUTH_MODE=supabase against a fake Supabase Auth server (no network needed)."""
import time

import httpx
import jwt
import pytest
from sqlalchemy import select

from potrack import auth
from potrack.database import SessionLocal, User
from potrack.settings import settings

URL = "https://fake-project.supabase.co"
JWT_SECRET = "fake-supabase-jwt-secret-for-tests-0123456789"
UIDS = {"creator1": "uid-creator1", "approver1": "uid-approver1"}


def supabase_token(uid: str, *, expires_in: int = 3600, aud: str = "authenticated", secret: str = JWT_SECRET) -> str:
    now = int(time.time())
    return jwt.encode({"sub": uid, "aud": aud, "iss": f"{URL}/auth/v1", "iat": now, "exp": now + expires_in},
                      secret, algorithm="HS256")


@pytest.fixture()
def supabase(monkeypatch, fresh_db):
    monkeypatch.setattr(settings, "auth_mode", "supabase")
    monkeypatch.setattr(settings, "supabase_url", URL)
    monkeypatch.setattr(settings, "supabase_anon_key", "anon")
    monkeypatch.setattr(settings, "supabase_jwt_secret", JWT_SECRET)
    monkeypatch.setattr(auth.supabase_auth, "base", f"{URL}/auth/v1")
    state = {"down": False}

    def fake_post(url, params=None, json=None, headers=None, timeout=None):
        request = httpx.Request("POST", url)
        if state["down"]:
            raise httpx.ConnectError("connection refused", request=request)
        username = json["email"].split("@")[0]
        if json["password"] != "Test-Password-1" or username not in UIDS:
            return httpx.Response(400, json={"error": "invalid_grant"}, request=request)
        uid = UIDS[username]
        return httpx.Response(200, json={"access_token": supabase_token(uid), "user": {"id": uid}}, request=request)

    monkeypatch.setattr(auth.httpx, "post", fake_post)
    return state


def test_password_is_checked_by_supabase_and_accounts_are_linked(client, supabase):
    r = client.post("/api/auth/token", json={"login": "creator1", "password": "Test-Password-1"})
    assert r.status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(User.supabase_uid).where(User.username == "creator1")) == "uid-creator1"
    me = client.get("/api/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["username"] == "creator1"


def test_wrong_password_from_supabase_is_401(client, supabase):
    r = client.post("/api/auth/token", json={"login": "creator1", "password": "nope"})
    assert r.status_code == 401


def test_supabase_account_without_a_row_here_gets_nothing(client, supabase):
    UIDS["stranger"] = "uid-stranger"
    try:
        r = client.post("/api/auth/token", json={"login": "stranger@potrack.example.com", "password": "Test-Password-1"})
        assert r.status_code == 401
        token = supabase_token("uid-stranger")
        assert client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    finally:
        UIDS.pop("stranger")


@pytest.mark.parametrize("token", [
    supabase_token("uid-creator1", expires_in=-10),               # expired
    supabase_token("uid-creator1", aud="anon"),                   # wrong audience
    supabase_token("uid-creator1", secret="someone-elses-secret-0123456789-abcdef"),  # forged
])
def test_bad_supabase_tokens_are_rejected(client, supabase, token):
    client.post("/api/auth/token", json={"login": "creator1", "password": "Test-Password-1"})  # link the account
    assert client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_supabase_down_is_a_friendly_503(client, supabase):
    supabase["down"] = True
    r = client.post("/api/auth/token", json={"login": "creator1", "password": "Test-Password-1"})
    assert r.status_code == 503 and "temporarily unavailable" in r.json()["error"]["message"]
