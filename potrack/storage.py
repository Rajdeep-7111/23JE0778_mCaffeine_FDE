"""Where the original PDFs live.

Production: a PRIVATE Supabase Storage bucket. The browser never gets a permanent link; after the
permission check the app asks Supabase for a signed URL that expires in 5 minutes.
Development: a folder on disk, with links signed by the app the same way.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .settings import settings, supabase_key_headers

log = logging.getLogger("potrack.storage")


class StorageError(Exception):
    pass


def new_key() -> str:
    now = datetime.now(timezone.utc)
    return f"po/{now:%Y/%m}/{uuid.uuid4().hex}.pdf"


class LocalStorage:
    def __init__(self, root: str, secret: str):
        self.root = Path(root)
        self.signer = URLSafeTimedSerializer(secret, salt="potrack-file-link")

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise StorageError("bad key")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def signed_url(self, key: str, seconds: int) -> str:
        return f"/files/{self.signer.dumps(key)}"

    def open_signed(self, token: str, seconds: int) -> Path:
        try:
            key = self.signer.loads(token, max_age=seconds)
        except (BadSignature, SignatureExpired) as exc:
            raise StorageError("link expired or invalid") from exc
        return self._path(key)


class SupabaseStorage:
    def __init__(self, base_url: str, service_key: str, bucket: str):
        self.api = f"{base_url}/storage/v1"
        self.bucket = bucket
        self.headers = supabase_key_headers(service_key)

    def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            resp = httpx.request(method, f"{self.api}{path}", headers={**self.headers, **kwargs.pop("headers", {})},
                                 timeout=20, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"storage unreachable: {exc}") from exc
        if resp.status_code >= 400:
            raise StorageError(f"storage {method} {path} -> {resp.status_code}: {resp.text[:200]}")
        return resp

    def put(self, key: str, data: bytes) -> None:
        self._call("POST", f"/object/{self.bucket}/{quote(key)}", content=data,
                   headers={"Content-Type": "application/pdf", "x-upsert": "false"})

    def delete(self, key: str) -> None:
        self._call("DELETE", f"/object/{self.bucket}", json={"prefixes": [key]})

    def signed_url(self, key: str, seconds: int) -> str:
        resp = self._call("POST", f"/object/sign/{self.bucket}/{quote(key)}", json={"expiresIn": seconds})
        signed = resp.json().get("signedURL") or resp.json().get("signedUrl")
        if not signed:
            raise StorageError("storage returned no signed URL")
        return f"{self.api}{signed}" if signed.startswith("/") else signed


def build_storage():
    if settings.storage_mode == "supabase":
        return SupabaseStorage(settings.supabase_url, settings.supabase_service_role_key, settings.storage_bucket)
    return LocalStorage(settings.local_files_dir, settings.secret_key)


storage = build_storage()
