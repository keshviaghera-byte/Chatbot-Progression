"""Opt-in: the V4 tool loop end to end with the real Groq model (uses ~4 requests). Run: pytest -m live"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI

from tests.integration.conftest import make_admin, signup, update_settings
from tests.integration.test_tools import chat, load_products, records, reply_of

pytestmark = pytest.mark.live


@pytest.fixture
async def groq_app(make_app: Callable[..., Awaitable[FastAPI]]) -> FastAPI:
    if not os.environ.get("GROQ_API_KEY", "").strip():
        pytest.skip("GROQ_API_KEY not configured")
    return await make_app(provider_obj=None, provider="groq")


async def test_live_model_uses_the_product_tool_and_not_for_small_talk(groq_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=groq_app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as admin,
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
    ):
        await signup(admin, "admin@example.com")
        await make_admin(groq_app, "admin@example.com")
        await signup(alice, "alice@example.com")
        async with groq_app.state.db.sessionmaker() as db:
            await load_products(db)
        await update_settings(admin, tools_enabled=True, business_name="Kartivo")

        cid, events = await chat(alice, "How much is the Zyro Note 12 Pro (SKU EL-PH-2210)?")
        print("reply:", reply_of(events)[-300:])
        recs = await records(groq_app, cid)
        print("calls:", [(r.tool, r.status, r.arguments) for r in recs])
        assert events[-1][0] == "done"
        assert [(r.tool, r.status) for r in recs][:1] == [("lookup_product", "ok")]
        assert "19,999" in reply_of(events)

        cid, events = await chat(alice, "Thanks, that's all!")
        assert events[-1][0] == "done" and await records(groq_app, cid) == []
