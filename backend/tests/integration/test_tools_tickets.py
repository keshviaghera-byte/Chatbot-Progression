"""V4 step 5: create_support_ticket needs the customer's confirmation (docs/v4-plan.md §D)."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.db.models import AuditEvent, Message, SupportTicket, ToolCallRecord
from app.tools.base import AWAITING_NOTE
from app.tools.tickets import CreateSupportTicket
from tests.integration.test_rag import ask
from tests.integration.test_tools import chat, records, tool_results
from tests.integration.test_tools_orders import give_orders

TICKET = {"topic": "delivery", "description": "My parcel says delivered but it never arrived."}


def ask_ticket(**args: object) -> str:
    return f"I need a person to help. [fake:tool:create_support_ticket {json.dumps({**TICKET, **args})}]"


async def drafted(client: httpx.AsyncClient, **args: object) -> tuple[str, str, list[tuple[str, dict]]]:
    """Chat until the assistant prepared a ticket; returns (conversation id, action id, events)."""
    cid, events = await chat(client, ask_ticket(**args))
    pending = [d for e, d in events if e == "confirmation_required"]
    assert len(pending) == 1, events
    return cid, pending[0]["action"]["id"], events


def confirm(client: httpx.AsyncClient, cid: str, aid: str):  # noqa: ANN201
    return client.post(f"/api/conversations/{cid}/actions/{aid}/confirm")


async def tickets(app: FastAPI) -> list[SupportTicket]:
    async with app.state.db.sessionmaker() as db:
        return list(await db.scalars(select(SupportTicket).order_by(SupportTicket.number)))


async def steps(client: httpx.AsyncClient, cid: str) -> list[dict]:
    msgs = (await client.get(f"/api/conversations/{cid}/messages")).json()
    return [s for m in msgs for s in m["tools"]]


# ------------------------------------------------------------------ the draft


async def test_the_model_only_prepares_the_ticket_nothing_is_created(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, events = await drafted(alice)
    names = [e for e, _ in events]
    assert names.index("tool_finished") < names.index("confirmation_required") < names.index("done")
    finished = next(d for e, d in events if e == "tool_finished")
    assert finished["status"] == "awaiting_confirmation"
    card = next(d for e, d in events if e == "confirmation_required")
    assert card["action"]["summary"] == [
        {"label": "Topic", "value": "Delivery"},
        {"label": "Description", "value": TICKET["description"]},
    ]
    expires = datetime.fromisoformat(card["action"]["expires_at"])
    assert timedelta(minutes=29) < expires - datetime.now(UTC) <= timedelta(minutes=30)

    assert await tickets(app) == []
    # The model is told nothing happened yet, and its next step has no tools (no chained actions).
    [result] = tool_results(app)
    assert result["status"] == "awaiting_confirmation" and result["result"]["note"] == AWAITING_NOTE
    assert app.state.provider.requests[-1].tools == ()

    [rec] = await records(app, cid)
    assert str(rec.id) == aid and rec.status == "awaiting_confirmation" and rec.expires_at is not None
    [step] = await steps(alice, cid)
    assert step["status"] == "awaiting_confirmation" and step["label"] == "Prepare a support ticket"
    assert step["action"]["id"] == aid and step["action"]["outcome"] is None


async def test_confirm_creates_one_ticket_and_adds_a_reply(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    resp = await confirm(alice, cid, aid)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    [ticket] = await tickets(app)
    assert ticket.reference == "TKT-000001" and ticket.topic == "delivery" and ticket.status == "open"
    assert ticket.action_id == uuid.UUID(aid) and str(ticket.conversation_id) == cid
    assert body["step"]["status"] == "confirmed" and body["step"]["action"]["outcome"] == "Ticket TKT-000001"
    assert "TKT-000001" in body["message"]["content"] and body["message"]["role"] == "assistant"

    msgs = (await alice.get(f"/api/conversations/{cid}/messages")).json()
    assert [m["role"] for m in msgs] == ["user", "assistant", "assistant"]
    assert msgs[-1]["id"] == body["message"]["id"] and msgs[1]["tools"][0]["status"] == "confirmed"

    # The next turn sees the confirmation in its history (as a reply, like every earlier reply).
    resp = await ask(alice, cid, "What was my ticket number?")
    assert resp.status_code == 200
    history = app.state.provider.requests[-1].messages
    assert any("TKT-000001" in m.content for m in history if m.role == "assistant")


async def test_double_confirm_creates_one_ticket(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    first, second = await asyncio.gather(confirm(alice, cid, aid), confirm(alice, cid, aid))
    assert first.status_code == second.status_code == 200
    assert sorted([first.json()["message"] is None, second.json()["message"] is None]) == [False, True]
    again = await confirm(alice, cid, aid)  # a replay later: same answer, nothing runs
    assert again.status_code == 200 and again.json()["message"] is None
    assert again.json()["step"]["action"]["outcome"] == "Ticket TKT-000001"
    assert len(await tickets(app)) == 1
    async with app.state.db.sessionmaker() as db:
        n = await db.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == uuid.UUID(cid))
        )
    assert n == 3  # question, reply with the card, one confirmation reply


async def test_reject_then_nothing_can_run(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    resp = await alice.post(f"/api/conversations/{cid}/actions/{aid}/reject")
    assert resp.status_code == 200 and resp.json()["step"]["status"] == "rejected"
    assert (await alice.post(f"/api/conversations/{cid}/actions/{aid}/reject")).status_code == 200
    late = await confirm(alice, cid, aid)
    assert late.status_code == 409 and late.json()["error"]["code"] == "action_rejected"
    assert await tickets(app) == []


async def test_a_confirmed_action_cannot_be_cancelled(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    assert (await confirm(alice, cid, aid)).status_code == 200
    resp = await alice.post(f"/api/conversations/{cid}/actions/{aid}/reject")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "action_confirmed"


async def test_an_expired_action_cannot_be_confirmed(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    async with app.state.db.sessionmaker() as db:
        await db.execute(
            update(ToolCallRecord)
            .where(ToolCallRecord.id == uuid.UUID(aid))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    resp = await confirm(alice, cid, aid)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "action_expired"
    assert await tickets(app) == []
    [step] = await steps(alice, cid)
    assert step["status"] == "expired"


async def test_the_expiry_comes_from_the_admin_setting(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    from tests.integration.conftest import update_settings

    await update_settings(shop, tool_confirmation_minutes=5)
    _, _, events = await drafted(alice)
    card = next(d for e, d in events if e == "confirmation_required")
    left = datetime.fromisoformat(card["action"]["expires_at"]) - datetime.now(UTC)
    assert timedelta(minutes=4) < left <= timedelta(minutes=5)


async def test_another_users_action_is_not_found(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    bobs_chat, _ = await chat(bob, "hello")
    for path in (f"/api/conversations/{cid}/actions/{aid}", f"/api/conversations/{bobs_chat}/actions/{aid}"):
        for verb in ("confirm", "reject"):
            resp = await bob.post(f"{path}/{verb}")
            assert resp.status_code == 404, (path, verb, resp.text)
    assert (await alice.post(f"/api/conversations/{cid}/actions/{uuid.uuid4()}/confirm")).status_code == 404
    assert await tickets(app) == []
    [rec] = await records(app, cid)
    assert rec.status == "awaiting_confirmation"


async def test_read_tool_calls_are_not_actions(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, _ = await chat(alice, 'Price? [fake:tool:lookup_product {"sku": "EL-PH-2210"}]')
    [rec] = await records(app, cid)
    assert (await confirm(alice, cid, str(rec.id))).status_code == 404


async def test_confirm_waits_for_a_reply_in_progress(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    async with app.state.db.sessionmaker() as db:
        last = await db.scalar(
            select(Message).where(Message.conversation_id == uuid.UUID(cid)).order_by(Message.seq.desc())
        )
        last.status = "streaming"
        await db.commit()
    resp = await confirm(alice, cid, aid)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "conflict_in_progress"
    assert await tickets(app) == []


async def test_a_failure_while_confirming_keeps_the_action_pending(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid, aid, _ = await drafted(alice)
    original = CreateSupportTicket.run

    async def broken(self, ctx, args):  # noqa: ANN001
        await original(self, ctx, args)  # the ticket row is added, then something fails
        raise RuntimeError("boom")

    monkeypatch.setattr(CreateSupportTicket, "run", broken)
    resp = await confirm(alice, cid, aid)
    assert resp.status_code == 502 and resp.json()["error"]["code"] == "action_failed"
    assert await tickets(app) == []  # rolled back together
    monkeypatch.setattr(CreateSupportTicket, "run", original)
    assert (await confirm(alice, cid, aid)).status_code == 200
    assert len(await tickets(app)) == 1


async def test_ticket_for_an_order_must_be_the_customers_own(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    alices = await give_orders(app, "alice@example.com")
    cid, _ = await chat(bob, ask_ticket(order_number=alices[0]))
    [result] = tool_results(app)
    assert result["status"] == "invalid_args"
    assert result["error"] == "No order with this number on the customer's account."
    [rec] = await records(app, cid)
    assert rec.status == "invalid_args" and rec.expires_at is None

    mine, aid, events = await drafted(alice, order_number=alices[1].lower())
    card = next(d for e, d in events if e == "confirmation_required")
    assert {"label": "Order", "value": alices[1]} in card["action"]["summary"]
    assert (await confirm(alice, mine, aid)).status_code == 200
    [ticket] = await tickets(app)
    assert ticket.order_number == alices[1]


async def test_only_one_action_per_reply(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    call = f"[fake:tool:create_support_ticket {json.dumps(TICKET)}]"
    cid, events = await chat(alice, f"Two tickets please {call} {call}")
    assert len([e for e, _ in events if e == "confirmation_required"]) == 1
    recs = await records(app, cid)
    assert [r.status for r in recs] == ["awaiting_confirmation", "skipped"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"topic": "refund please", "description": "x" * 20},
        {"topic": "other", "description": "short"},
        {"topic": "other", "description": "x" * 1001},
        {**TICKET, "user_id": "00000000-0000-0000-0000-000000000001"},
        {**TICKET, "status": "closed"},
    ],
)
async def test_invalid_ticket_arguments_never_become_an_action(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, arguments: dict
) -> None:
    cid, events = await chat(alice, f"Help [fake:tool:create_support_ticket {json.dumps(arguments)}]")
    assert not [e for e, _ in events if e == "confirmation_required"]
    [rec] = await records(app, cid)
    assert rec.status == "invalid_args"


# ------------------------------------------------------------------ admin


async def test_admins_see_and_close_tickets_with_an_audit_entry(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    await confirm(alice, cid, aid)
    assert (await alice.get("/api/admin/tickets")).status_code == 403
    [t] = (await shop.get("/api/admin/tickets", params={"status": "open"})).json()
    assert t["reference"] == "TKT-000001" and t["user_email"] == "alice@example.com"
    assert t["topic_label"] == "Delivery" and t["description"] == TICKET["description"]
    closed = await shop.patch(f"/api/admin/tickets/{t['id']}", json={"status": "closed"})
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert (await shop.get("/api/admin/tickets", params={"status": "open"})).json() == []
    async with app.state.db.sessionmaker() as db:
        actions = list(
            await db.scalars(select(AuditEvent.action).where(AuditEvent.target_type == "support_ticket"))
        )
    assert actions == ["ticket.close"]
    assert (
        await shop.patch(f"/api/admin/tickets/{uuid.uuid4()}", json={"status": "closed"})
    ).status_code == 404


async def test_a_ticket_outlives_its_deleted_chat(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid, aid, _ = await drafted(alice)
    await confirm(alice, cid, aid)
    assert (await alice.delete(f"/api/conversations/{cid}")).status_code == 204
    [ticket] = await tickets(app)
    assert ticket.action_id is None and ticket.status == "open"
    assert await records(app, cid) == []
