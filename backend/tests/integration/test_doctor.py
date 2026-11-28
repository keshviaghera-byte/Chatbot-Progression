"""The self-check (`python -m app.doctor`) reports real problems precisely."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from app import cli
from app.core.config import Settings
from app.doctor import check_config, run
from tests.integration.conftest import TEST_DB_URL


def _by_name(checks):
    return {c.name: c for c in checks}


def test_missing_groq_key_fails_and_fake_provider_warns() -> None:
    missing = _by_name(check_config(Settings(_env_file=None, provider="groq", groq_api_key=None)))
    assert missing["config.groq_api_key"].status == "fail"
    fake = _by_name(check_config(Settings(_env_file=None, provider="fake")))
    assert fake["config.provider"].status == "warn"


def test_unknown_default_model_fails() -> None:
    checks = _by_name(check_config(Settings(_env_file=None, provider="fake", default_model="nope")))
    assert checks["config.default_model"].status == "fail"


async def test_wrong_password_is_explained(migrated_db: str) -> None:
    bad = make_url(TEST_DB_URL).set(password="definitely-wrong").render_as_string(hide_password=False)
    checks = _by_name(await run(settings=Settings(_env_file=None, provider="fake", database_url=bad)))
    assert checks["db.connection"].status == "fail"
    assert (
        "password" in checks["db.connection"].detail
        and "definitely-wrong" not in checks["db.connection"].detail
    )


async def test_unreachable_database_fails_fast(migrated_db: str) -> None:
    dead = "postgresql+asyncpg://assistant:x@127.0.0.1:1/assistant"
    checks = _by_name(
        await run(
            settings=Settings(_env_file=None, provider="fake", database_url=dead, db_connect_timeout_s=1)
        )
    )
    assert checks["db.connection"].status == "fail" and "running" in checks["db.connection"].detail


# ------------------------------------------------------------------ V2 checks (§17)


def _v2_settings(db_url: str, storage: Path, **extra: object) -> Settings:
    return Settings(
        _env_file=None,
        provider="fake",
        embedder="fake",
        database_url=db_url,
        storage_dir=str(storage),
        uploads_min_free_mb=0,
        **extra,
    )


async def test_healthy_setup_passes(
    migrated_db: str, make_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # make_app (unused) empties the tables first; then an admin is created the operator's way.
    settings = _v2_settings(migrated_db, tmp_path)
    monkeypatch.setattr(cli, "_read_password", lambda _stdin: "doctor-pass-1")
    await cli.create_admin(settings, "owner@example.com", password_stdin=True)
    checks = _by_name(await run(settings=settings))
    assert checks["db.connection"].status == "ok"
    assert checks["db.migrations"].status == "ok"
    for name in ("v2.pgvector", "v2.hnsw_index", "v2.admins", "v2.storage", "v2.embedder", "v2.documents"):
        assert checks[name].status == "ok", (name, checks[name].detail)
    assert "384 dimensions" in checks["v2.embedder"].detail
    assert not any(c.status == "fail" for c in checks.values())


async def test_v2_problems_are_reported(
    migrated_db: str, make_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    settings = _v2_settings(migrated_db, tmp_path, admin_emails="boss@example.com")
    checks = _by_name(await run(settings=settings))
    assert checks["v2.admins"].status == "fail" and "create-admin" in checks["v2.admins"].detail
    assert (
        checks["v2.admin_emails"].status == "warn" and "boss@example.com" in checks["v2.admin_emails"].detail
    )
    assert checks["v2.single_process"].status == "fail"


def test_source_url_is_reported_and_must_be_http() -> None:
    empty = _by_name(check_config(Settings(_env_file=None, provider="fake")))
    assert empty["config.source_url"].status == "warn" and "AGPL" in empty["config.source_url"].detail
    s = Settings(_env_file=None, provider="fake", source_url="https://example.com/src")
    assert _by_name(check_config(s))["config.source_url"].status == "ok"
    with pytest.raises(ValueError):
        Settings(_env_file=None, provider="fake", source_url="javascript:alert(1)")
