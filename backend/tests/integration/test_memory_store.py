"""V5 step 1: memory storage and the customer's own controls (docs/v5-plan.md §A, §E, §F)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select, update

from app.admin.runtime import RuntimeSettings
from app.db.models import Memory, User
from app.memory import service
from tests.integration.conftest import update_settings


async def uid(app: FastAPI, email: str) -> uuid.UUID:
    async with app.state.db.sessionmaker() as db:
        return await db.scalar(select(User.id).where(User.email == email))


@pytest.fixture
async def memory_on(admin: httpx.AsyncClient) -> httpx.AsyncClient:
    """Memory switched on by the admin. Returns the admin client."""
    await update_settings(admin, memory_enabled=True)
    return admin


async def opt_in(client: httpx.AsyncClient) -> None:
    resp = await client.put("/api/memory/settings", json={"enabled": True})
    assert resp.status_code == 200, resp.text


async def add(client: httpx.AsyncClient, text: str, kind: str = "preference") -> httpx.Response:
    return await client.post("/api/memory", json={"kind": kind, "text": text})


async def store(app: FastAPI, email: str, **kw: object) -> Memory:
    """Store through the service directly (keyed memories, sources other than manual)."""
    async with app.state.db.sessionmaker() as db:
        m = await service.add(
            db, await uid(app, email), RuntimeSettings.model_construct(), source="explicit", **kw
        )
        await db.commit()
        await db.refresh(m)
        return m


# ------------------------------------------------------------------ consent and adding


async def test_off_until_the_admin_and_the_customer_turn_it_on(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    body = (await alice.get("/api/memory")).json()
    assert body == {"available": False, "enabled": None, "items": []}
    assert (await add(alice, "Prefers Hindi.")).status_code == 409
    await update_settings(admin, memory_enabled=True)
    assert (await alice.get("/api/memory")).json()["available"] is True
    assert (await add(alice, "Prefers Hindi.")).status_code == 409  # not opted in yet
    await opt_in(alice)
    resp = await add(alice, "  Prefers   replies in Hindi. ")
    assert resp.status_code == 201, resp.text
    m = resp.json()
    assert m["text"] == "Prefers replies in Hindi." and m["source"] == "manual" and m["status"] == "active"
    assert m["provenance"] == {
        "conversation_id": None,
        "conversation_title": None,
        "conversation_deleted": False,
        "quote": None,
    }
    off = await alice.put("/api/memory/settings", json={"enabled": False})
    assert off.json()["enabled"] is False and len(off.json()["items"]) == 1  # kept, unused


async def test_manual_memories_get_the_same_checks(
    memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await opt_in(alice)
    refused = await add(alice, "My card is 4111 1111 1111 1111")
    assert refused.status_code == 422 and refused.json()["error"]["details"]["reason"] == "payment"
    assert "never stored" in refused.json()["error"]["message"]
    assert (await add(alice, "Lives at 12 MG Road", "profile")).json()["error"]["details"][
        "reason"
    ] == "address"
    assert (await add(alice, "Likes bullet points.")).status_code == 201
    dup = await add(alice, "likes bullet points")
    assert dup.status_code == 422 and dup.json()["error"]["details"]["reason"] == "duplicate"
    bad_kind = await alice.post("/api/memory", json={"kind": "secret", "text": "x"})
    assert bad_kind.status_code == 422
    extra = await alice.post("/api/memory", json={"kind": "profile", "text": "x", "user_id": "y"})
    assert extra.status_code == 422


async def test_the_limit_per_customer(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(memory_on, memory_max_per_user=10)
    await opt_in(alice)
    for i in range(10):
        assert (await add(alice, f"Likes product line {i}.")).status_code == 201
    over = await add(alice, "Likes one more thing.")
    assert over.json()["error"]["details"]["reason"] == "limit"


# ------------------------------------------------------------------ isolation


async def test_another_customers_memory_does_not_exist_for_you(
    memory_on: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    await opt_in(alice)
    mid = (await add(alice, "Prefers replies in Hindi.")).json()["id"]
    assert (await bob.get("/api/memory")).json()["items"] == []
    assert (await bob.patch(f"/api/memory/{mid}", json={"text": "hacked"})).status_code == 404
    assert (await bob.delete(f"/api/memory/{mid}")).status_code == 404
    assert (await bob.post(f"/api/memory/{mid}/undo")).status_code == 404
    assert (await bob.delete("/api/memory")).json() == {"deleted": 0}
    assert len((await alice.get("/api/memory")).json()["items"]) == 1


# ------------------------------------------------------------------ correcting


async def test_editing_rechecks_and_re_embeds(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await opt_in(alice)
    mid = (await add(alice, "Lives in Pune.", "profile")).json()["id"]
    async with app.state.db.sessionmaker() as db:
        await service.ensure_embeddings(db, app.state.embedder, list(await db.scalars(select(Memory))))
        await db.commit()
    edited = await alice.patch(f"/api/memory/{mid}", json={"text": "Lives in Mumbai."})
    assert edited.status_code == 200 and edited.json()["source"] == "edited"
    async with app.state.db.sessionmaker() as db:
        m = await db.get(Memory, uuid.UUID(mid))
    assert m.text == "Lives in Mumbai." and m.embedding is None
    bad = await alice.patch(f"/api/memory/{mid}", json={"text": "Lives at 4 Park Street."})
    assert bad.status_code == 422


async def test_a_new_value_for_a_key_supersedes_and_undo_restores(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    pune = await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Pune.")
    mumbai = await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Mumbai.")
    items = {i["id"]: i for i in (await alice.get("/api/memory")).json()["items"]}
    assert items[str(pune.id)]["status"] == "superseded" and items[str(pune.id)]["superseded_at"]
    assert items[str(mumbai.id)]["status"] == "active" and items[str(mumbai.id)]["previous_id"] == str(
        pune.id
    )

    restored = (await alice.post(f"/api/memory/{mumbai.id}/undo")).json()["restored"]
    assert restored["id"] == str(pune.id) and restored["status"] == "active"
    items = (await alice.get("/api/memory")).json()["items"]
    assert [i["text"] for i in items] == ["Lives in Pune."]


async def test_undo_of_a_forgotten_memory_and_of_a_new_one(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    lang = await store(
        app, "alice@example.com", kind="preference", key="reply_language", text="Prefers Hindi."
    )
    async with app.state.db.sessionmaker() as db:
        await service.forget(db, await db.get(Memory, lang.id))
        await db.commit()
    assert (await alice.post(f"/api/memory/{lang.id}/undo")).json()["restored"]["status"] == "active"
    new = await store(app, "alice@example.com", kind="profile", key=None, text="Owns a Zyro Note 12.")
    assert (await alice.post(f"/api/memory/{new.id}/undo")).json() == {"restored": None}
    assert {i["text"] for i in (await alice.get("/api/memory")).json()["items"]} == {"Prefers Hindi."}


# ------------------------------------------------------------------ deleting


async def test_delete_removes_older_versions_too_and_delete_all(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Pune.")
    mumbai = await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Mumbai.")
    await store(app, "alice@example.com", kind="profile", key="shoe_size", text="Shoe size 9 UK.")
    assert (await alice.delete(f"/api/memory/{mumbai.id}")).status_code == 204
    assert [i["text"] for i in (await alice.get("/api/memory")).json()["items"]] == ["Shoe size 9 UK."]
    assert (await alice.delete("/api/memory")).json() == {"deleted": 1}
    async with app.state.db.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Memory)) == 0


async def test_expired_context_and_old_versions_are_deleted(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    ctx = await store(app, "alice@example.com", kind="context", key=None, text="Refund for KRT-104213 open.")
    assert ctx.expires_at is not None
    old = await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Pune.")
    await store(app, "alice@example.com", kind="profile", key="city", text="Lives in Mumbai.")
    async with app.state.db.sessionmaker() as db:
        await db.execute(update(Memory).where(Memory.id == ctx.id).values(expires_at=datetime.now(UTC)))
        await db.execute(
            update(Memory)
            .where(Memory.id == old.id)
            .values(superseded_at=datetime.now(UTC) - timedelta(days=31))
        )
        await db.commit()
    assert [i["text"] for i in (await alice.get("/api/memory")).json()["items"]] == ["Lives in Mumbai."]


async def test_deleting_the_account_deletes_its_memories(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await store(app, "alice@example.com", kind="profile", key=None, text="Owns a Zyro Note 12.")
    async with app.state.db.sessionmaker() as db:
        await db.execute(delete(User).where(User.email == "alice@example.com"))
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(Memory)) == 0


# ------------------------------------------------------------------ provenance, export, temporary chats


async def test_provenance_survives_a_deleted_chat_and_export(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid = (await alice.post("/api/conversations", json={"title": "Delivery to Pune"})).json()["id"]
    await store(
        app,
        "alice@example.com",
        kind="profile",
        key="city",
        text="Lives in Pune.",
        conversation_id=uuid.UUID(cid),
        quote="I live in Pune, call me on +91 98765 43210",
    )
    [item] = (await alice.get("/api/memory")).json()["items"]
    assert item["provenance"]["conversation_title"] == "Delivery to Pune"
    assert "98765" not in item["provenance"]["quote"] and "Pune" in item["provenance"]["quote"]
    assert (await alice.delete(f"/api/conversations/{cid}")).status_code == 204
    [item] = (await alice.get("/api/memory")).json()["items"]
    assert item["status"] == "active"  # owner decision 4: kept
    assert (
        item["provenance"]["conversation_deleted"] is True and item["provenance"]["conversation_id"] is None
    )

    resp = await alice.get("/api/memory/export")
    assert "attachment" in resp.headers["content-disposition"]
    [row] = resp.json()["memories"]
    assert row["text"] == "Lives in Pune." and "embedding" not in row


async def test_temporary_chats_are_marked_when_created_only(alice: httpx.AsyncClient) -> None:
    chat = (await alice.post("/api/conversations", json={"temporary": True})).json()
    assert chat["temporary"] is True
    patched = await alice.patch(f"/api/conversations/{chat['id']}", json={"temporary": False, "title": "x"})
    assert patched.json()["temporary"] is True
    assert (await alice.post("/api/conversations", json={})).json()["temporary"] is False


async def test_embeddings_follow_the_active_embedding_model(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    m = await store(app, "alice@example.com", kind="profile", key=None, text="Owns a Zyro Note 12.")
    async with app.state.db.sessionmaker() as db:
        await db.execute(update(Memory).where(Memory.id == m.id).values(embedding_model="old/model"))
        await db.commit()
        rows = list(await db.scalars(select(Memory)))
        await service.ensure_embeddings(db, app.state.embedder, rows)
        await db.commit()
        again = await db.get(Memory, m.id)
    assert again.embedding_model == app.state.embedder.name and again.embedding is not None
