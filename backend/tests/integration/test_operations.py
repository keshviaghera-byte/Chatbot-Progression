"""V6 step 2: Admin -> Operations: percentiles, error/retry/fallback rates, cost, route latency, live."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI

from app.providers.base import ProviderRateLimited, ProviderUnavailable
from tests.integration.test_rag import ask, new_chat


@pytest.fixture
async def app(make_app: Callable[..., Awaitable[FastAPI]]) -> FastAPI:
    return await make_app(model_fallback_enabled=True)


async def test_operations_report(app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient) -> None:
    cid = await new_chat(alice)
    for n in range(3):
        await ask(alice, cid, f"secret question number {n}")
    app.state.provider.fail_next.append(ProviderRateLimited("429", status_code=429, retry_after=30))
    await ask(alice, cid, "answered by the fallback")
    app.state.provider.fail_next.append(ProviderUnavailable("down", status_code=503))
    await ask(alice, cid, "this one fails")  # qwen is blocked, the fallback fails -> error

    resp = await admin.get("/api/admin/operations?hours=1")
    assert resp.status_code == 200, resp.text
    report = resp.json()
    chat = next(t for t in report["llm"]["tasks"] if t["task"] == "chat")
    assert chat["calls"] == 5 and chat["ok"] == 4 and chat["errors"] == 1
    assert chat["error_rate"] == 0.2 and chat["fallbacks"] >= 1
    assert set(chat["ttft_ms"]) == {"p50", "p95", "p99"} and chat["latency_ms"]["p50"] is not None
    assert report["llm"]["errors_by_code"] == {"provider_unavailable": 1}

    cost = report["llm"]["cost"]
    assert cost["successful_chat_turns"] == 4 and cost["pricing_checked"] == "2026-12-02"
    assert cost["cost_per_successful_turn_usd"] == pytest.approx(cost["app_cost_usd"] / 4, abs=1e-6)
    models = {m["model"]: m for m in report["llm"]["models"]}
    assert models["qwen/qwen3.8-27b"]["preview"] is True and models["qwen/qwen3.8-27b"]["cost_usd"] > 0

    routes = {(r["method"], r["route"]): r for r in report["http"]["routes"]}
    sent = routes[("POST", "/api/conversations/{conversation_id}/messages")]
    assert sent["requests"] == 5 and sent["duration_ms"]["p99"] is not None
    assert report["http"]["requests"] >= 6

    live = report["live"]
    assert live["fallback_enabled"] is True and live["replies_in_progress"] == 0
    assert live["db_pool"]["size"] >= 1 and live["uptime_s"] >= 0
    assert any(q["model"] == "qwen/qwen3.8-27b" and q["rate_limited"] == 1 for q in live["quota"])

    # Numbers only: no message text, no e-mail, no ids of customers.
    text = json.dumps(report)
    assert "secret question" not in text and "alice@example.com" not in text and cid not in text


async def test_operations_is_admin_only(app: FastAPI, alice: httpx.AsyncClient) -> None:
    assert (await alice.get("/api/admin/operations")).status_code == 403
    assert (await alice.get("/api/admin/operations?hours=0")).status_code in (403, 422)


async def test_request_metrics_store_no_ids_or_query_strings(app: FastAPI, alice: httpx.AsyncClient) -> None:
    from sqlalchemy import select

    from app.db.models import RequestMetric

    cid = await new_chat(alice)
    await alice.get(f"/api/conversations/{cid}/messages?before=99")
    await app.state.metrics.flush()
    async with app.state.db.sessionmaker() as db:
        rows = list(await db.scalars(select(RequestMetric)))
    assert rows and all(cid not in r.route and "?" not in r.route for r in rows)
    assert {"/api/conversations", "/api/conversations/{conversation_id}/messages"} <= {r.route for r in rows}
