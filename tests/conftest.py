"""Test setup: a throwaway SQLite database (or Postgres via TEST_DATABASE_URL), local file storage,
local bcrypt auth. Settings must be in the environment before potrack is imported."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="potrack-test-")
os.environ.update({
    "APP_ENV": "test",
    "DATABASE_URL": os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    "SECRET_KEY": "test-secret-key-test-secret-key-0123456789",
    "AUTH_MODE": "local",
    "STORAGE_MODE": "local",
    "LOCAL_FILES_DIR": f"{_tmp}/files",
    "DEMO_USER_PASSWORD": "Test-Password-1",
    "OCR_ENABLED": "true",
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from potrack.auth import throttle  # noqa: E402
from potrack.database import Base, create_schema, engine  # noqa: E402
from potrack.main import app  # noqa: E402
from potrack.seed import seed_users  # noqa: E402

SAMPLES = ROOT / "samples"
PASSWORD = "Test-Password-1"


def sample(name: str) -> bytes:
    return (SAMPLES / f"{name}.pdf").read_bytes()


@pytest.fixture()
def fresh_db():
    # history_events refuses DELETE by trigger, so start each test from an empty schema instead.
    Base.metadata.drop_all(engine)
    create_schema()
    seed_users()
    throttle.failures.clear()
    yield


@pytest.fixture()
def client(fresh_db):
    with TestClient(app) as c:
        yield c


class Api:
    """A signed-in API caller using a bearer token, like curl would."""

    def __init__(self, client: TestClient, username: str):
        r = client.post("/api/auth/token", json={"login": username, "password": PASSWORD})
        assert r.status_code == 200, r.text
        self.client = client
        self.headers = {"Authorization": f"Bearer {r.json()['access_token']}"}

    def get(self, url, **kw):
        return self.client.get(url, headers=self.headers, **kw)

    def post(self, url, **kw):
        return self.client.post(url, headers=self.headers, **kw)

    def put(self, url, **kw):
        return self.client.put(url, headers=self.headers, **kw)

    def upload(self, name: str):
        return self.post("/api/pos", files={"file": (f"{name}.pdf", sample(name), "application/pdf")})


@pytest.fixture()
def as_user(client):
    cache = {}

    def get(username: str) -> Api:
        if username not in cache:
            cache[username] = Api(client, username)
        return cache[username]

    return get
