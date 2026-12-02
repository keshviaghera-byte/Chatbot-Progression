"""V6 production checks (docs/deployment.md, decision #95): refuse to start with settings that are fine on a
laptop but unsafe on a server. Only when PRODUCTION_CHECKS=true (set by docker-compose.prod.yml), so local
development and the everyday Docker stack keep working with their defaults.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

from app.core.config import Settings

DEV_PASSWORDS = {"assistant_dev_pw", "e2e_only_pw", "load_only_pw", "postgres", "password", "assistant"}
MIN_DB_PASSWORD = 16


def problems(settings: Settings) -> list[str]:
    """Everything that must be fixed before this configuration may run in production."""
    out: list[str] = []
    if settings.env != "prod":
        out.append("ENV must be prod.")
    try:
        password = make_url(settings.database_url).password or ""
    except Exception:
        password = ""
        out.append("DATABASE_URL is not a valid database URL.")
    if password in DEV_PASSWORDS or len(password) < MIN_DB_PASSWORD:
        out.append(
            f"The database password is a development default or shorter than {MIN_DB_PASSWORD} characters "
            "(set POSTGRES_PASSWORD, or the database_password secret)."
        )
    if settings.provider == "fake":
        out.append("PROVIDER=fake is for tests only.")
    key = settings.groq_api_key.get_secret_value().strip() if settings.groq_api_key else ""
    if settings.provider == "groq" and (not key or key == "replace-me"):
        out.append("GROQ_API_KEY is missing (set it, or the groq_api_key secret).")
    if settings.log_content:
        out.append("LOG_CONTENT=true writes customer messages to the logs.")
    public = settings.public_url.strip().rstrip("/")
    if public:
        parts = urlsplit(public)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            out.append(f"PUBLIC_URL {public!r} is not an http(s) address.")
        elif parts.scheme == "https" and not settings.secure_cookies:
            out.append(
                "PUBLIC_URL is https but COOKIE_SECURE is false: session cookies would leak over http."
            )
        if public not in settings.allowed_origin_set:
            out.append(f"ALLOWED_ORIGINS must include PUBLIC_URL ({public}) or browsers can't log in.")
    return out


def enforce(settings: Settings) -> None:
    """Called at startup: raise SystemExit listing every problem (no secret values are printed)."""
    if not settings.production_checks:
        return
    found = problems(settings)
    if found:
        lines = "\n  - ".join(found)
        raise SystemExit(f"Refusing to start: unsafe production settings (docs/deployment.md):\n  - {lines}")
