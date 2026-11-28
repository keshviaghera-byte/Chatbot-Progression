"""V2 step 2: per-user daily token limit and the usage dashboard API.

docs/v2-architecture.md §10.1 step 7 (idea A), §11.6 (idea D, per user), security row S9.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import LlmCall, Message, User
from tests.integration.conftest import update_settings


async def send(client: httpx.AsyncClient, cid: str, content: str) -> httpx.Response:
    return await client.post(
        f"/api/conversations/{cid}/messages",
        json={"client_message_id": str(uuid.uuid4()), "content": content},
    )


async def new_chat(client: httpx.AsyncClient) -> str:
    return (await client.post("/api/conversations", json={})).json()["id"]


async def user_id(app: FastAPI, email: str) -> uuid.UUID:
    async with app.state.db.sessionmaker() as db:
        return await db.scalar(select(User.id).where(User.email == email))


async def add_call(app: FastAPI, email: str, **fields: object) -> None:
    defaults = {
        "provider": "fake",
        "model": "qwen/qwen3.8-27b",
        "usage_source": "provider",
        "status": "complete",
    }
    async with app.state.db.sessionmaker() as db:
        db.add(LlmCall(user_id=await user_id(app, email), **{**defaults, **fields}))
        await db.commit()


async def calls(app: FastAPI) -> list[LlmCall]:
    async with app.state.db.sessionmaker() as db:
        return list(await db.scalars(select(LlmCall).order_by(LlmCall.created_at)))


# ------------------------------------------------------------------ daily limit


async def test_no_limit_by_default(alice: httpx.AsyncClient) -> None:
    cid = await new_chat(alice)
    for i in range(3):
        assert (await send(alice, cid, f"question {i}")).status_code == 200


async def test_request_over_the_daily_limit_is_refused_before_anything_is_saved(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    # One request is about 450 tokens of input (system message, evidence note) plus 800 max reply tokens.
    await update_settings(admin, daily_token_limit_per_user=1500)
    cid = await new_chat(alice)
    assert (await send(alice, cid, "first question")).status_code == 200

    refused = await send(alice, cid, "second question")
    assert refused.status_code == 429
    error = refused.json()["error"]
    assert error["code"] == "daily_limit_reached" and error["retryable"] is True
    assert datetime.fromisoformat(error["details"]["resets_at"]) > datetime.now(UTC)
    assert int(refused.headers["retry-after"]) > 0

    messages = (await alice.get(f"/api/conversations/{cid}/messages")).json()
    assert len(messages) == 2  # only the first turn
    assert [c.status for c in await calls(app)] == ["complete", "rejected"]


async def test_admins_are_exempt(admin: httpx.AsyncClient) -> None:
    await update_settings(admin, daily_token_limit_per_user=1500)
    cid = await new_chat(admin)
    for i in range(3):
        assert (await send(admin, cid, f"admin question {i}")).status_code == 200


async def test_summary_calls_and_interrupted_replies_count_toward_the_limit(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(admin, daily_token_limit_per_user=5000)
    cid = await new_chat(alice)
    await add_call(app, "alice@example.com", kind="summary", status="summary", total_tokens=2500)
    # A cancelled reply without provider usage: estimated input + the reply's own estimate.
    assert (await send(alice, cid, "hello")).status_code == 200
    async with app.state.db.sessionmaker() as db:
        reply = await db.scalar(select(Message).where(Message.role == "assistant"))
    await add_call(
        app,
        "alice@example.com",
        status="cancelled",
        usage_source="none",
        total_tokens=None,
        estimated_input_tokens=1500,
        message_id=reply.id,
    )
    refused = await send(alice, cid, "one more")
    assert refused.status_code == 429
    assert refused.json()["error"]["details"]["used"] >= 4000


async def test_failed_requests_without_output_are_not_charged(
    admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(admin, daily_token_limit_per_user=1500)
    cid = await new_chat(alice)
    for _ in range(3):  # each fails before any output: no tokens counted
        assert (await send(alice, cid, "[fake:unavailable] hi")).status_code == 200
    assert (await send(alice, cid, "now a real one")).status_code == 200


async def test_yesterdays_usage_is_not_counted(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(admin, daily_token_limit_per_user=2000, usage_day_timezone="Asia/Kolkata")
    yesterday = datetime.now(UTC) - timedelta(days=1, hours=1)
    await add_call(app, "alice@example.com", total_tokens=50_000, created_at=yesterday)
    assert (await send(alice, await new_chat(alice), "fresh day")).status_code == 200


# ------------------------------------------------------------------ usage dashboard


async def test_usage_report_per_day_model_and_user(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    await send(alice, await new_chat(alice), "alice asks")
    await send(bob, await new_chat(bob), "bob asks")
    await send(bob, await new_chat(bob), "[fake:unavailable] bob fails")
    await update_settings(admin, daily_token_limit_per_user=1)
    await send(alice, await new_chat(alice), "refused")

    by_day = (await admin.get("/api/admin/usage")).json()
    totals = by_day["totals"]
    assert totals["requests"] == 3  # the refused one isn't a request
    assert totals["limit_hits"] == 1
    assert totals["errors"] == 1 and totals["errors_by_code"] == {"provider_unavailable": 1}
    assert totals["total_tokens"] > 0 and totals["p95_latency_ms"] is not None
    assert len(by_day["rows"]) == 1 and by_day["rows"][0]["requests"] == 3
    assert by_day["daily_limit"]["limit_per_user"] == 1
    assert by_day["free_tier"]["tokens_per_minute"] == 8000

    by_user = (await admin.get("/api/admin/usage", params={"group_by": "user"})).json()
    labels = {r["label"]: r for r in by_user["rows"]}
    assert set(labels) == {"alice@example.com", "bob@example.com"}
    assert labels["bob@example.com"]["requests"] == 2 and labels["alice@example.com"]["limit_hits"] == 1

    by_model = (await admin.get("/api/admin/usage", params={"group_by": "model"})).json()
    assert [r["key"] for r in by_model["rows"]] == ["qwen/qwen3.8-27b"]


async def test_usage_report_validates_the_range(admin: httpx.AsyncClient) -> None:
    bad = await admin.get("/api/admin/usage", params={"from": "2026-12-02", "to": "2026-12-01"})
    assert bad.status_code == 422
    too_long = await admin.get("/api/admin/usage", params={"from": "2024-01-01", "to": "2026-01-01"})
    assert too_long.status_code == 422
    assert (await admin.get("/api/admin/usage", params={"group_by": "week"})).status_code == 422


async def test_usage_report_never_contains_message_content(
    admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await send(alice, await new_chat(alice), "my secret order number 4471")
    for group_by in ("day", "model", "user"):
        body = (await admin.get("/api/admin/usage", params={"group_by": group_by})).text
        assert "4471" not in body and "secret" not in body
