"""All configuration comes from environment variables (see .env.example). Nothing secret lives in code."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _choice(name: str, allowed: set[str], default: str) -> str:
    value = (os.getenv(name) or default).strip().lower()
    if value not in allowed:
        raise RuntimeError(f"{name} must be one of {sorted(allowed)}, got {value!r}")
    return value


@dataclass
class Settings:
    environment: str = field(default_factory=lambda: _choice("APP_ENV", {"development", "production", "test"}, "development"))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL") or "sqlite:///./.data/potrack.db")
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))

    auth_mode: str = field(default_factory=lambda: _choice("AUTH_MODE", {"supabase", "local"}, "local"))
    storage_mode: str = field(default_factory=lambda: _choice("STORAGE_MODE", {"supabase", "local"}, "local"))
    local_files_dir: str = field(default_factory=lambda: os.getenv("LOCAL_FILES_DIR") or "./.data/files")

    supabase_url: str = field(default_factory=lambda: (os.getenv("SUPABASE_URL") or "").rstrip("/"))
    supabase_anon_key: str = field(default_factory=lambda: os.getenv("SUPABASE_ANON_KEY", ""))
    supabase_service_role_key: str = field(default_factory=lambda: os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""))
    supabase_jwt_secret: str = field(default_factory=lambda: os.getenv("SUPABASE_JWT_SECRET", ""))
    storage_bucket: str = field(default_factory=lambda: os.getenv("STORAGE_BUCKET") or "purchase-orders")

    ocr_enabled: bool = field(default_factory=lambda: _flag("OCR_ENABLED", True))
    demo_password: str = field(default_factory=lambda: os.getenv("DEMO_USER_PASSWORD", ""))
    demo_email_domain: str = field(default_factory=lambda: os.getenv("DEMO_EMAIL_DOMAIN") or "potrack.example.com")

    max_upload_bytes: int = 5 * 1024 * 1024
    max_pages: int = 4
    signed_link_seconds: int = 300
    session_hours: int = 10
    money_tolerance_paise: int = 100  # brief: "within Rs 1"

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    def problems(self) -> list[str]:
        """Config mistakes that should stop the app at boot, with a message that names the variable."""
        issues = []
        if self.is_production:
            if len(self.secret_key) < 32:
                issues.append("SECRET_KEY must be set to 32+ random characters")
            if self.database_url.startswith("sqlite"):
                issues.append("DATABASE_URL must be a hosted Postgres URL in production")
            if self.storage_mode != "supabase":
                issues.append("STORAGE_MODE must be 'supabase' in production (Render's disk is wiped on every restart)")
            if self.auth_mode != "supabase":
                issues.append("AUTH_MODE must be 'supabase' in production")
        if "supabase" in (self.auth_mode, self.storage_mode):
            for name in ("supabase_url", "supabase_service_role_key"):
                if not getattr(self, name):
                    issues.append(f"{name.upper()} is required when Supabase is used")
        if self.auth_mode == "supabase" and not self.supabase_anon_key:
            issues.append("SUPABASE_ANON_KEY is required when AUTH_MODE=supabase")
        return issues


def supabase_key_headers(key: str) -> dict:
    """Headers for a server-side Supabase call.

    Legacy keys (anon / service_role) are JWTs and also go in Authorization: Bearer.
    New keys (sb_publishable_... / sb_secret_...) are not JWTs and must only be sent as `apikey`.
    """
    headers = {"apikey": key}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


settings = Settings()
if not settings.secret_key:
    # Dev convenience only: sessions reset on restart. Production refuses to boot without one (see problems()).
    settings.secret_key = secrets.token_hex(32)
