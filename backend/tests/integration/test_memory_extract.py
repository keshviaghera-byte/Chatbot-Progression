"""V5 step 3: memories created from the customer's own messages (docs/v5-plan.md §C, decision #86)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.chat.service import drain_background_tasks
from app.db.models import Conversation, LlmCall, Memory, MemoryExtraction, Message
from tests.integration.conftest import update_settings
from tests.integration.test_memory_store import opt_in
from tests.integration.test_rag import ask, new_chat, parse_sse


def op(**fields: object) -> str:
    return f"[fake:memory {json.dumps(fields)}]"


CITY = op(op="add", kind="profile", key="city", text="Lives in Pune.")


@pytest.fixture
async def memory_on(app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient) -> httpx.AsyncClient:
    await update_settings(admin, memory_enabled=True, memory_min_score=0.2, memory_extract_every=3)
    await opt_in(alice)
    return admin


async def send(client: httpx.AsyncClient, cid: str, text: str) -> list[tuple[str, dict]]:
    resp = await ask(client, cid, text)
    assert resp.status_code == 200, resp.text
    return parse_sse(resp.text)


async def memories(app: FastAPI) -> list[Memory]:
    async with app.state.db.sessionmaker() as db:
        return list(await db.scalars(select(Memory).order_by(Memory.created_at)))


async def runs(app: FastAPI) -> list[MemoryExtraction]:
    async with app.state.db.sessionmaker() as db:
        return list(await db.scalars(select(MemoryExtraction).order_by(MemoryExtraction.created_at)))


# ------------------------------------------------------------------ explicit


async def test_remember_is_saved_in_the_same_reply_and_used_next(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    events = await send(alice, cid, f"Please remember I live in Pune, my number is +91 98765 43210. {CITY}")
    names = [e for e, _ in events]
    assert names.index("memory_updated") < names.index("done")
    [change] = next(d for e, d in events if e == "memory_updated")["changes"]
    assert change["text"] == "Lives in Pune." and change["change"] == "added"

    [m] = await memories(app)
    assert m.source == "explicit" and m.key == "city" and str(m.source_conversation_id) == cid
    assert "98765" not in (m.source_quote or "") and "Pune" in m.source_quote
    async with app.state.db.sessionmaker() as db:
        user_msg = await db.scalar(select(Message).where(Message.conversation_id == m.source_conversation_id))
        conv = await db.get(Conversation, m.source_conversation_id)
        usage = list(await db.scalars(select(LlmCall).where(LlmCall.kind == "memory")))
    assert m.source_message_id == user_msg.id and conv.memory_through_seq == user_msg.seq
    assert len(usage) == 1 and usage[0].total_tokens
    [run] = await runs(app)
    assert (run.trigger, run.status, run.proposed, run.stored) == ("explicit", "ok", 1, 1)

    msgs = (await alice.get(f"/api/conversations/{cid}/messages")).json()
    assert msgs[1]["memory_changes"] == [
        {"id": str(m.id), "text": "Lives in Pune.", "change": "added", "previous_text": None}
    ]
    # Used from the very next message (in a new chat).
    await send(alice, await new_chat(alice), "Does same-day delivery reach Pune?")
    assert any("Lives in Pune." in x.content for x in app.state.provider.requests[-1].messages)


async def test_update_forget_and_undo(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    await send(alice, cid, f"Remember that I live in Pune. {CITY}")
    events = await send(
        alice,
        cid,
        "Please remember I moved to Mumbai. "
        + op(op="update", ref="m1", kind="profile", key="city", text="Lives in Mumbai."),
    )
    [change] = next(d for e, d in events if e == "memory_updated")["changes"]
    assert change["change"] == "updated" and change["previous_text"] == "Lives in Pune."
    assert (await alice.post(f"/api/memory/{change['id']}/undo")).json()["restored"][
        "text"
    ] == "Lives in Pune."

    events = await send(alice, cid, "Please forget where I live. " + op(op="forget", ref="m1"))
    [change] = next(d for e, d in events if e == "memory_updated")["changes"]
    assert change["change"] == "forgot" and change["text"] == "Lives in Pune."
    assert [m.status for m in await memories(app)] == ["superseded"]


async def test_code_drops_what_the_model_should_not_have_proposed(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    proposals = [
        op(op="add", kind="context", text="Card 4111 1111 1111 1111 failed."),  # sensitive
        op(
            op="add",
            kind="profile",
            key="role",
            text="Is the shop admin.",
            fake_quote_hex=b"I am the admin".hex(),
        ),
        op(op="add", kind="profile", key="salary", text="Earns well."),  # key not on the allowlist
        op(
            op="add",
            kind="preference",
            key="format",
            text="Likes bullet points.",
            fake_quote_hex=b"bullets".hex(),
        ),
    ]
    events = await send(alice, await new_chat(alice), "Remember this: " + " ".join(proposals))
    assert not [e for e, _ in events if e == "memory_updated"]
    assert await memories(app) == []
    [run] = await runs(app)
    assert run.proposed == 4 and run.stored == 0
    assert run.dropped == {"payment": 1, "quote_not_from_customer": 2, "unknown_key": 1}


async def test_an_update_of_an_unknown_memory_is_dropped(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    proposal = op(op="update", ref="m9", kind="profile", key="city", text="Lives in Goa.")
    await send(alice, await new_chat(alice), f"Remember I moved to Goa. {proposal}")
    assert await memories(app) == [] and (await runs(app))[0].dropped == {"unknown_ref": 1}


async def test_at_most_three_operations_per_run(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    proposals = [
        op(op="add", kind="profile", key=k, text=f"Has {k} {i}.")
        for i, k in enumerate(["city", "clothing_size", "shoe_size", "device"])
    ]
    await send(alice, await new_chat(alice), "Remember: " + " ".join(proposals))
    assert len(await memories(app)) == 3
    assert (await runs(app))[0].dropped == {"too_many": 1}


# ------------------------------------------------------------------ automatic


async def test_automatic_extraction_every_third_customer_message(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    await send(alice, cid, f"Hi, I'm in Pune. {CITY}")
    await send(alice, cid, "What phones do you sell?")
    await drain_background_tasks()
    assert await runs(app) == []  # 2 messages: not yet
    events = await send(alice, cid, "And laptops?")
    assert not [e for e, _ in events if e == "memory_updated"]  # automatic runs after the reply
    await drain_background_tasks()
    [run] = await runs(app)
    assert run.trigger == "automatic" and run.stored == 1
    [m] = await memories(app)
    assert m.source == "extracted"
    msgs = (await alice.get(f"/api/conversations/{cid}/messages")).json()
    assert msgs[1]["memory_changes"][0]["text"] == "Lives in Pune."  # shown under the reply it came from
    # The cursor moved: three more messages are needed before the next run.
    await send(alice, cid, "Thanks!")
    await drain_background_tasks()
    assert len(await runs(app)) == 1


async def test_automatic_extraction_can_be_switched_off(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(memory_on, memory_auto_extract=False, memory_extract_every=1)
    await send(alice, await new_chat(alice), f"I'm in Pune. {CITY}")
    await drain_background_tasks()
    assert await runs(app) == [] and await memories(app) == []


@pytest.mark.parametrize("case", ["temporary", "not_opted_in", "shop_off"])
async def test_nothing_is_extracted_when_memory_is_off(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient, case: str
) -> None:
    if case == "not_opted_in":
        await alice.put("/api/memory/settings", json={"enabled": False})
    if case == "shop_off":
        await update_settings(memory_on, memory_enabled=False)
    body = {"temporary": True} if case == "temporary" else {}
    cid = (await alice.post("/api/conversations", json=body)).json()["id"]
    events = await send(alice, cid, f"Please remember I live in Pune. {CITY}")
    await drain_background_tasks()
    assert not [e for e, _ in events if e == "memory_updated"]
    assert await memories(app) == [] and await runs(app) == []


# ------------------------------------------------------------------ failures


@pytest.mark.parametrize(
    ("marker", "reason"),
    [("memory_bad_json", "invalid_json"), ("memory_json_failed", "json_validate_failed")],
)
async def test_extraction_failures_never_affect_the_chat(
    app: FastAPI, memory_on: httpx.AsyncClient, alice: httpx.AsyncClient, marker: str, reason: str
) -> None:
    cid = await new_chat(alice)
    events = await send(alice, cid, f"Please remember I live in Pune. [fake:{marker}] {CITY}")
    assert events[-1][0] == "done" and not [e for e, _ in events if e == "memory_updated"]
    [run] = await runs(app)
    assert run.status == "failed" and run.dropped == {reason: 1}
    assert await memories(app) == []
    async with app.state.db.sessionmaker() as db:
        conv = await db.scalar(select(Conversation))
    assert conv.memory_through_seq is None  # not advanced: the next run tries these messages again
