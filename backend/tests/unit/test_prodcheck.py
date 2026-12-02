"""V6 step 6: production checks, the database password secret and Docker secret files."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.prodcheck import enforce, problems

# Explicit values everywhere: the test container also sees the developer's environment (e.g. COOKIE_SECURE).
GOOD = dict(
    _env_file=None,
    cookie_secure=None,
    log_content=False,
    env="prod",
    provider="groq",
    groq_api_key="gsk_example_not_a_real_key",
    database_url="postgresql+asyncpg://assistant:A-long-random-password-1234@db:5432/assistant",
    production_checks=True,
)


def test_a_safe_configuration_passes() -> None:
    assert problems(Settings(**GOOD)) == []
    https = Settings(
        **{
            **GOOD,
            "public_url": "https://chat.example.com",
            "allowed_origins": "https://chat.example.com",
            "cookie_secure": True,
        }
    )
    assert problems(https) == []
    enforce(https)  # does not raise


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"env": "dev"}, "ENV must be prod"),
        (
            {"database_url": "postgresql+asyncpg://assistant:assistant_dev_pw@db:5432/assistant"},
            "development default",
        ),
        ({"database_url": "postgresql+asyncpg://assistant:short@db:5432/assistant"}, "shorter than"),
        ({"groq_api_key": "replace-me"}, "GROQ_API_KEY is missing"),
        ({"groq_api_key": None}, "GROQ_API_KEY is missing"),
        ({"provider": "fake"}, "PROVIDER=fake"),
        ({"log_content": True}, "LOG_CONTENT"),
        (
            {
                "public_url": "https://chat.example.com",
                "allowed_origins": "https://chat.example.com",
                "cookie_secure": False,
            },
            "COOKIE_SECURE",
        ),
        ({"public_url": "https://chat.example.com"}, "ALLOWED_ORIGINS must include"),
        ({"public_url": "chat.example.com"}, "not an http(s) address"),
    ],
)
def test_unsafe_settings_are_refused(change: dict, expected: str) -> None:
    settings = Settings(**{**GOOD, **change})
    assert any(expected in p for p in problems(settings)), problems(settings)
    with pytest.raises(SystemExit) as exc:
        enforce(settings)
    assert "Refusing to start" in str(exc.value)
    assert "A-long-random-password" not in str(exc.value)  # never print secrets


def test_checks_are_off_unless_asked_for() -> None:
    enforce(Settings(_env_file=None, env="dev", provider="fake"))  # local development: no exit


def test_database_password_replaces_the_urls_password() -> None:
    s = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://assistant@db:5432/assistant",
        database_password="p@ss/word with:odd chars",
    )
    assert s.database_url.startswith("postgresql+asyncpg://assistant:")
    from sqlalchemy.engine import make_url

    assert make_url(s.database_url).password == "p@ss/word with:odd chars"
    assert make_url(s.database_url).host == "db"


def test_secret_files_are_read_and_env_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "groq_api_key").write_text("gsk_from_secret_file\n", encoding="utf-8")
    (tmp_path / "database_password").write_text("from-a-secret-file-123456", encoding="utf-8")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_PASSWORD", raising=False)
    s = Settings(_env_file=None, _secrets_dir=tmp_path, database_url="postgresql+asyncpg://a@db/x")
    assert s.groq_api_key is not None and s.groq_api_key.get_secret_value().strip() == "gsk_from_secret_file"
    assert "from-a-secret-file-123456" in s.database_url
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_env")
    s = Settings(_env_file=None, _secrets_dir=tmp_path)
    assert s.groq_api_key is not None and s.groq_api_key.get_secret_value() == "gsk_from_env"
