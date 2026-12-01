"""V4 step 6: Admin -> Tools (switches, cost, stats), the tool-call log and demo data from the GUI."""

from __future__ import annotations

import json

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import AuditEvent, Order
from tests.integration.conftest import update_settings
from tests.integration.test_tools import chat
from tests.integration.test_tools_orders import give_orders


async def test_the_tools_page_lists_every_tool_with_its_cost(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    assert (await alice.get("/api/admin/tools")).status_code == 403
    body = (await shop.get("/api/admin/tools")).json()
    tools = {t["name"]: t for t in body["tools"]}
    assert list(tools) == [
        "get_business_info",
        "lookup_product",
        "get_order_status",
        "calculate_quote",
        "create_support_ticket",
    ]
    assert body["tools_enabled"] is True and body["stats_days"] == 7
    ticket = tools["create_support_ticket"]
    assert ticket["effect"] == "draft" and ticket["needs_confirmation"] is True
    assert ticket["title"] == "Support ticket" and "confirm" in ticket["audience"]
    assert tools["get_order_status"]["audience"] == "Signed-in customers, for their own orders only"
    assert all(t["enabled"] and t["schema_tokens"] > 20 for t in tools.values())
    full = body["request_tokens"]

    await update_settings(shop, disabled_tools=["calculate_quote"])
    body = (await shop.get("/api/admin/tools")).json()
    quote = next(t for t in body["tools"] if t["name"] == "calculate_quote")
    assert quote["enabled"] is False and body["request_tokens"] < full
    await update_settings(shop, tools_enabled=False)
    assert (await shop.get("/api/admin/tools")).json()["request_tokens"] == 0


async def test_a_switched_off_tool_is_never_offered_to_the_model(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    await update_settings(shop, disabled_tools=["get_business_info"])
    cid, events = await chat(alice, "How do I reach you? [fake:tool:get_business_info]")
    first = app.state.provider.requests[-2]  # the fake model asked for a tool it wasn't given ...
    assert "get_business_info" not in {t.name for t in first.tools}
    assert not [e for e, _ in events if e.startswith("tool_")]  # ... so nothing ran
    assert app.state.provider.requests[-1].tools == ()  # and the step was repeated without tools


async def test_unknown_tool_names_are_refused_in_settings(shop: httpx.AsyncClient) -> None:
    current = (await shop.get("/api/admin/settings")).json()
    resp = await shop.put(
        "/api/admin/settings",
        json={
            "version": current["version"],
            "settings": {**current["settings"], "disabled_tools": ["rm_rf"]},
        },
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["details"]["problems"][0]["field"] == "disabled_tools"


async def test_the_switch_is_audited_like_every_setting(app: FastAPI, shop: httpx.AsyncClient) -> None:
    await update_settings(shop, disabled_tools=["lookup_product"])
    async with app.state.db.sessionmaker() as db:
        events = list(await db.scalars(select(AuditEvent).where(AuditEvent.action == "settings.update")))
    assert any("disabled_tools" in json.dumps(e.details) for e in events)


async def test_stats_and_the_masked_call_log(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    numbers = await give_orders(app, "alice@example.com")
    await chat(alice, f'Order? [fake:tool:get_order_status {{"order_number": "{numbers[0]}"}}]')
    await chat(alice, 'Price? [fake:tool:lookup_product {"sku": "EL-PH-2210"}]')
    await chat(alice, 'Price? [fake:tool:lookup_product {"sku": "nope"}]')

    tools = {t["name"]: t for t in (await shop.get("/api/admin/tools")).json()["tools"]}
    assert tools["lookup_product"]["stats"] | {"avg_latency_ms": None} == {
        "calls": 2,
        "ok": 1,
        "problems": 1,
        "awaiting": 0,
        "confirmed": 0,
        "rejected": 0,
        "avg_latency_ms": None,
    }
    assert tools["get_order_status"]["stats"]["ok"] == 1

    log = (await shop.get("/api/admin/tool-calls")).json()
    assert [i["tool"] for i in log["items"]] == ["lookup_product", "lookup_product", "get_order_status"]
    order_call = log["items"][-1]
    # The order number is masked in the arguments and the label; the account is shown to the admin.
    assert numbers[0] not in json.dumps(order_call)
    assert order_call["arguments"] == {"order_number": "[redacted]"}
    assert order_call["user_email"] == "alice@example.com" and order_call["status"] == "ok"
    assert "result" not in order_call  # results may hold customer data: never listed

    only_bad = (await shop.get("/api/admin/tool-calls", params={"status": "invalid_args"})).json()["items"]
    assert len(only_bad) == 1 and only_bad[0]["error"].startswith("Invalid arguments")
    by_tool = (await shop.get("/api/admin/tool-calls", params={"tool": "get_order_status"})).json()["items"]
    assert len(by_tool) == 1
    by_user = await shop.get("/api/admin/tool-calls", params={"user": "nobody@example.com"})
    assert by_user.json()["items"] == []
    assert (await shop.get("/api/admin/tool-calls", params={"status": "bogus"})).status_code == 422
    assert (await alice.get("/api/admin/tool-calls")).status_code == 403

    page1 = (await shop.get("/api/admin/tool-calls", params={"limit": 2})).json()
    page2 = (
        await shop.get("/api/admin/tool-calls", params={"limit": 2, "cursor": page1["next_cursor"]})
    ).json()
    assert len(page1["items"]) == 2 and len(page2["items"]) == 1 and page2["next_cursor"] is None
    assert {i["id"] for i in page1["items"]}.isdisjoint({i["id"] for i in page2["items"]})


async def test_admins_load_demo_data_for_any_account(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    assert (await alice.post("/api/admin/demo-data/products")).status_code == 403
    resp = await admin.post("/api/admin/demo-data/orders", json={"email": "alice@example.com"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["products"] == 36 and len(body["orders"]) == 5 and body["email"] == "alice@example.com"
    again = (await admin.post("/api/admin/demo-data/orders", json={"email": "alice@example.com"})).json()
    assert again["orders"] == body["orders"]  # stable: a second load updates, never duplicates
    async with app.state.db.sessionmaker() as db:
        assert len(list(await db.scalars(select(Order)))) == 5
        actions = list(
            await db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("demo_data.%")))
        )
    assert actions == ["demo_data.orders", "demo_data.orders"]
    missing = await admin.post("/api/admin/demo-data/orders", json={"email": "nobody@example.com"})
    assert missing.status_code == 404
    assert (await admin.post("/api/admin/demo-data/products")).json()["products"] == 36
