"""Check a Supabase setup from your machine before deploying. Uses the values in .env.

    python scripts/check_deploy.py

1. connects to the database, creates the tables and the 4 test users (in Supabase Auth too)
2. signs every test user in through Supabase Auth
3. uploads a PDF to the private bucket, opens it through a signed link, deletes it
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from potrack.auth import supabase_auth  # noqa: E402
from potrack.database import create_schema, database_is_up  # noqa: E402
from potrack.seed import DEMO_USERS, seed_users  # noqa: E402
from potrack.settings import settings  # noqa: E402
from potrack.storage import new_key, storage  # noqa: E402


def step(name: str, fn) -> bool:
    try:
        detail = fn()
        print(f"PASS  {name}{(' - ' + detail) if detail else ''}")
        return True
    except Exception as exc:  # report and carry on, so one run shows every problem
        print(f"FAIL  {name} - {exc}")
        return False


def database() -> str:
    if not database_is_up():
        raise RuntimeError("cannot reach DATABASE_URL")
    create_schema()
    created = seed_users()
    return f"tables ready; new users: {', '.join(created) or 'none'}"


def auth() -> str:
    if settings.auth_mode != "supabase":
        return "skipped (AUTH_MODE is not supabase)"
    for username, *_ in DEMO_USERS:
        result = supabase_auth.sign_in(f"{username}@{settings.demo_email_domain}", settings.demo_password)
        supabase_auth.verify(result["access_token"])
    return f"{len(DEMO_USERS)} users signed in and their tokens verified"


def files() -> str:
    pdf = (ROOT / "samples" / "sample_1_digital.pdf").read_bytes()
    key = new_key()
    storage.put(key, pdf)
    try:
        url = storage.signed_url(key, 60)
        if url.startswith("http"):
            got = httpx.get(url, timeout=20)
            if got.status_code != 200 or not got.content.startswith(b"%PDF"):
                raise RuntimeError(f"signed link returned {got.status_code}")
            anonymous = httpx.get(f"{settings.supabase_url}/storage/v1/object/public/{settings.storage_bucket}/{key}", timeout=20)
            if anonymous.status_code == 200:
                raise RuntimeError("the bucket is PUBLIC - make it private in Supabase > Storage")
    finally:
        storage.delete(key)
    private = "; bucket is private" if settings.storage_mode == "supabase" else ""
    return f"{settings.storage_mode} storage: upload, signed link and delete all work{private}"


if __name__ == "__main__":
    problems = settings.problems()
    for p in problems:
        print(f"WARN  config: {p}")
    results = [step("database", database), step("supabase auth", auth), step("file storage", files)]
    sys.exit(0 if all(results) else 1)
