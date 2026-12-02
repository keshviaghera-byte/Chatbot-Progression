"""V6 step 1: routing in the running app: a chat answered by the fallback model, recorded as such."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import LlmCall
from app.providers.base import ProviderRateLimited, ProviderUnavailable
from tests.integration.test_rag import ask, new_chat, parse_sse

PRIMARY, FALLBACK = "qwen/qwen3.8-27b", "openai/gpt-oss-20b"


@pytest.fixture
async def app(make_app: Callable[..., Awaitable[FastAPI]]) -> FastAPI:
    return await make_app(model_fallback_enabled=True)


async def calls(app: FastAPI, cid: str) -> list[LlmCall]:
    async with app.state.db.sessionmaker() as db:
        return list(
            await db.scalars(
                select(LlmCall).where(LlmCall.conversation_id == uuid.UUID(cid)).order_by(LlmCall.created_at)
            )
        )


async def test_a_rate_limited_model_hands_the_turn_to_the_fallback(
    app: FastAPI, alice: httpx.AsyncClient
) -> None:
    app.state.provider.fail_next.append(ProviderRateLimited("429", status_code=429, retry_after=30))
    cid = await new_chat(alice)
    resp = await ask(alice, cid, "hello there")
    events = parse_sse(resp.text)
    assert ("done" in [e for e, _ in events]) and not [e for e, _ in events if e == "error"]
    sent = app.state.provider.requests
    assert [r.model for r in sent] == [PRIMARY, FALLBACK]
    (row,) = await calls(app, cid)
    assert (row.model, row.requested_model, row.route, row.task) == (FALLBACK, PRIMARY, "fallback", "chat")
    assert row.status == "complete" and row.prompt_version and len(row.prompt_version) == 12

    # The next turn skips the rate-limited model (blocked for 30 s) instead of wasting a request on it.
    await ask(alice, cid, "and again")
    assert sent[-1].model == FALLBACK and len(sent) == 3
    quota = {q["model"]: q for q in app.state.quota.snapshot()}
    assert quota[PRIMARY]["blocked_reason"] == "rate_limited" and quota[PRIMARY]["skipped"] == 1


async def test_every_model_down_gives_a_clear_busy_error(app: FastAPI, alice: httpx.AsyncClient) -> None:
    app.state.provider.fail_next.extend(
        [
            ProviderRateLimited("429", status_code=429, retry_after=30),
            ProviderRateLimited("429", status_code=429, retry_after=20),
        ]
    )
    cid = await new_chat(alice)
    await ask(alice, cid, "first")  # both models fail -> the last one's rate limit
    resp = await ask(alice, cid, "second")  # both known to be out -> nothing sent at all
    (error,) = [d for e, d in parse_sse(resp.text) if e == "error"]
    assert (
        error["code"] == "service_busy"
        and error["retryable"]
        and error["retry_after"] == pytest.approx(20, abs=2)
    )
    assert len(app.state.provider.requests) == 2
    rows = await calls(app, cid)
    assert [r.error_code for r in rows] == ["provider_rate_limited", "service_busy"]


async def test_the_prompt_version_follows_the_business_instructions(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    from tests.integration.conftest import update_settings

    cid = await new_chat(alice)
    await ask(alice, cid, "one")
    await ask(alice, cid, "two")
    await update_settings(admin, instructions="Always answer in a cheerful tone.")
    await ask(alice, cid, "three")
    versions = [r.prompt_version for r in await calls(app, cid)]
    assert versions[0] == versions[1] != versions[2]


async def test_no_model_switch_after_a_tool_has_run(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    await ask(alice, cid, 'Price? [fake:tool:lookup_product {"sku": "EL-PH-2210"}]')
    first, after_tool = app.state.provider.requests[-2:]
    assert first.allow_fallback is True and first.tools
    assert after_tool.allow_fallback is False  # the step after the tool may not change model


async def test_an_outage_with_fallback_off_still_fails_as_before(
    make_app: Callable[..., Awaitable[FastAPI]],
) -> None:
    app = await make_app(model_fallback_enabled=False)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        await client.post(
            "/api/auth/register", json={"email": "c@example.com", "password": "correct horse 1"}
        )
        app.state.provider.fail_next.append(ProviderUnavailable("down", status_code=503))
        cid = await new_chat(client)
        resp = await ask(client, cid, "hello")
        (error,) = [d for e, d in parse_sse(resp.text) if e == "error"]
        assert error["code"] == "provider_unavailable" and len(app.state.provider.requests) == 1
    finally:
        await client.aclose()
