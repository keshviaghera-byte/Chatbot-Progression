"""V5 step 5: Admin -> Memory shows numbers only and deletes an account's memories on request."""

from __future__ import annotations

import json

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import AuditEvent
from tests.integration.conftest import update_settings
from tests.integration.test_memory_extract import CITY, send
from tests.integration.test_memory_store import opt_in, store
from tests.integration.test_rag import new_chat


async def test_stats_are_numbers_only(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    assert (await alice.get("/api/admin/memory/stats")).status_code == 403
    await update_settings(admin, memory_enabled=True)
    await opt_in(alice)
    await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Pune.")
    await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Mumbai.")
    await store(app, "alice@example.com", kind="context", key=None, text="Refund for KRT-104213 open.")
    await send(alice, await new_chat(alice), f"Please remember I live in Pune. {CITY}")
    await send(
        alice,
        await new_chat(alice),
        "Remember my card 4111 1111 1111 1111 " + CITY.replace("Lives in Pune.", "Card 4111 1111 1111 1111."),
    )

    stats = (await admin.get("/api/admin/memory/stats")).json()
    assert stats["customers"] == {"on": 1, "off": 0, "undecided": 1}  # alice on, the admin not asked yet
    assert stats["customers_with_memories"] == 1
    assert stats["memories"] == {"preference": 0, "profile": 1, "context": 1}
    assert stats["kept_for_undo"] == 2  # Pune twice (manual update, then the explicit re-add)
    ex = stats["extractions"]
    assert ex["runs"] == 2 and ex["explicit"] == 2 and ex["stored"] == 1 and ex["dropped"] == {"payment": 1}
    text = json.dumps(stats)
    assert "Pune" not in text and "Mumbai" not in text and "KRT" not in text and "4111" not in text


async def test_account_count_and_audited_delete(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(admin, memory_enabled=True)
    await opt_in(alice)
    await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Pune.")
    acct = (await admin.get("/api/admin/memory/account", params={"email": "alice@example.com"})).json()
    assert acct == {"email": "alice@example.com", "enabled": True, "memories": 1}
    assert "Pune" not in json.dumps(acct)
    assert (
        await admin.get("/api/admin/memory/account", params={"email": "nobody@example.com"})
    ).status_code == 404
    assert (
        await alice.post("/api/admin/memory/account/delete", json={"email": "alice@example.com"})
    ).status_code == 403

    resp = await admin.post("/api/admin/memory/account/delete", json={"email": "alice@example.com"})
    assert resp.json() == {"email": "alice@example.com", "deleted": 1}
    assert (await alice.get("/api/memory")).json()["items"] == []
    async with app.state.db.sessionmaker() as db:
        events = list(
            await db.scalars(select(AuditEvent).where(AuditEvent.action == "memory.delete_account"))
        )
    assert len(events) == 1 and events[0].details == {"deleted": 1}


async def test_memory_settings_are_validated_and_audited(app: FastAPI, admin: httpx.AsyncClient) -> None:
    current = (await admin.get("/api/admin/settings")).json()
    bad = await admin.put(
        "/api/admin/settings",
        json={"version": current["version"], "settings": {**current["settings"], "memory_top_k": 50}},
    )
    assert bad.status_code == 422
    await update_settings(admin, memory_enabled=True, memory_context_days=30)
    async with app.state.db.sessionmaker() as db:
        events = list(await db.scalars(select(AuditEvent).where(AuditEvent.action == "settings.update")))
    assert any("memory_enabled" in json.dumps(e.details) for e in events)
