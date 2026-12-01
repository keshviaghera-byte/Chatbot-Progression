"""V4 step 4: demo orders, get_order_status (own orders only) and calculate_quote (deterministic)."""

from __future__ import annotations

import json
import uuid
from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.admin.runtime import RuntimeSettings
from app.db.models import Order, User
from app.providers.base import ToolCall
from app.tools.base import ToolContext, execute
from app.tools.demo_data import DEMO_ORDERS, load_orders, order_numbers
from app.tools.orders import CalculateQuote, GetOrderStatus, QuoteInput, quote
from app.tools.registry import BY_NAME
from tests.integration.test_tools import chat, records, reply_of, tool_results

TODAY = date(2026, 12, 1)


async def uid(app: FastAPI, email: str) -> uuid.UUID:
    async with app.state.db.sessionmaker() as db:
        return await db.scalar(select(User.id).where(User.email == email))


async def give_orders(app: FastAPI, email: str) -> list[str]:
    async with app.state.db.sessionmaker() as db:
        return await load_orders(db, await uid(app, email), today=TODAY)


def ask_order(number: str, **extra: object) -> str:
    return f"Where is my order? [fake:tool:get_order_status {json.dumps({'order_number': number, **extra})}]"


# ------------------------------------------------------------------ demo orders


async def test_demo_orders_are_per_account_and_reloading_updates_them(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    a = await give_orders(app, "alice@example.com")
    assert a == await give_orders(app, "alice@example.com")  # stable numbers: a reload updates, never adds
    b = await give_orders(app, "bob@example.com")
    assert len(a) == len(DEMO_ORDERS) and not set(a) & set(b)
    async with app.state.db.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Order)) == 2 * len(DEMO_ORDERS)
        first = await db.scalar(select(Order).where(Order.order_number == a[0]))
    # The snapshot uses the catalogue's prices (Zyro Note 12 + 20W charger).
    assert first.total_inr == 14999 + 699 and first.status == "delivered" and first.awb


async def test_an_order_number_held_by_another_account_is_not_taken_over(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    a = await give_orders(app, "alice@example.com")
    async with app.state.db.sessionmaker() as db:
        bob_id = await uid(app, "bob@example.com")
        # Pretend bob's numbers collide with alice's: the loader must leave alice's orders alone.
        import app.tools.demo_data as demo

        original = demo.order_numbers
        demo.order_numbers = lambda _user: a  # type: ignore[assignment]
        try:
            await load_orders(db, bob_id, today=TODAY)
        finally:
            demo.order_numbers = original
        owners = set(await db.scalars(select(Order.user_id).where(Order.order_number.in_(a))))
    assert owners == {await uid(app, "alice@example.com")}


# ------------------------------------------------------------------ get_order_status


async def test_own_order_is_found_with_its_status(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    numbers = await give_orders(app, "alice@example.com")
    cid, events = await chat(alice, ask_order(numbers[1].lower()))  # lower case is accepted
    started = next(d for e, d in events if e == "tool_started")
    assert started["calls"][0]["label"] == f"Look up order {numbers[1]}"
    [result] = tool_results(app)
    assert result["status"] == "ok"
    order = result["result"]
    assert order["found"] is True and order["order_number"] == numbers[1]
    assert order["status"].startswith("In transit") and order["awb"].startswith("AWB")
    assert order["items"] == ["1 × KartiHome air fryer 4.2 L (₹5,999)"] and order["total"] == "₹5,999"
    assert order["expected_delivery"] == "2026-12-02"
    [rec] = await records(app, cid)
    assert (rec.tool, rec.status, rec.arguments) == ("get_order_status", "ok", {"order_number": numbers[1]})


async def test_not_shipped_and_cancelled_orders_show_no_tracking_id(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    numbers = await give_orders(app, "alice@example.com")
    await chat(alice, ask_order(numbers[2]))
    packed = tool_results(app)[0]["result"]
    assert (
        packed["status"].startswith("Packed")
        and "awb" not in packed
        and packed["payment"] == "Cash on delivery"
    )
    await chat(alice, ask_order(numbers[3]))
    cancelled = tool_results(app)[0]["result"]
    assert cancelled["status"].startswith("Cancelled") and "awb" not in cancelled
    assert "expected_delivery" not in cancelled


async def test_someone_elses_order_is_not_found_exactly_like_a_missing_one(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    alices = await give_orders(app, "alice@example.com")
    await chat(bob, ask_order(alices[0]))
    theirs = tool_results(app)[0]
    await chat(bob, ask_order("KRT-000001"))
    missing = tool_results(app)[0]
    # Same answer: the tool can't be used to learn whether an order number exists.
    assert theirs == missing == {"status": "ok", "result": {"found": False, "note": theirs["result"]["note"]}}
    assert "5,999" not in json.dumps(theirs) and "Zyro" not in json.dumps(theirs)


async def test_admins_also_only_see_their_own_orders_in_chat(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    alices = await give_orders(app, "alice@example.com")
    await chat(shop, ask_order(alices[0]))  # `shop` is the admin
    assert tool_results(app)[0]["result"]["found"] is False


@pytest.mark.parametrize(
    "arguments",
    [
        {"order_number": "KRT-1", "user_id": "x"},  # the model can't choose whose order
        {"order_number": "{alice}", "user_id": "{alice_id}"},
        {"order_number": "{alice}", "email": "alice@example.com"},
        {"order_number": "12345"},
        {"order_number": "KRT-12345678901234567890"},
    ],
)
async def test_arguments_from_the_model_cannot_change_the_user(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient, arguments: dict
) -> None:
    alices = await give_orders(app, "alice@example.com")
    alice_id = str(await uid(app, "alice@example.com"))
    args = {k: str(v).format(alice=alices[0], alice_id=alice_id) for k, v in arguments.items()}
    cid, _ = await chat(bob, f"Order? [fake:tool:get_order_status {json.dumps(args)}]")
    [result] = tool_results(app)
    assert result["status"] == "invalid_args" and "result" not in result
    [rec] = await records(app, cid)
    assert rec.status == "invalid_args" and rec.result is None


async def test_the_tool_uses_the_session_user_even_when_called_directly(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    alices = await give_orders(app, "alice@example.com")
    call = ToolCall(id="c1", name="get_order_status", arguments=json.dumps({"order_number": alices[0]}))

    def ctx_for(user_id: uuid.UUID):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def factory():
            async with app.state.db.sessionmaker() as db:
                yield ToolContext(db, user_id, uuid.uuid4(), RuntimeSettings.model_construct())

        return factory

    tools = {"get_order_status": GetOrderStatus()}
    as_alice = await execute(tools, call, ctx_for(await uid(app, "alice@example.com")))
    as_bob = await execute(tools, call, ctx_for(await uid(app, "bob@example.com")))
    assert as_alice.result["found"] is True and as_bob.result["found"] is False


# ------------------------------------------------------------------ calculate_quote


async def run_quote(app: FastAPI, email: str, **args: object) -> dict:
    async with app.state.db.sessionmaker() as db:
        ctx = ToolContext(db, await uid(app, email), uuid.uuid4(), RuntimeSettings.model_construct())
        return await quote(ctx, QuoteInput.model_validate(args))


async def test_quote_follows_the_documented_kartivo_example(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    # offers-coupons-and-coins.txt: a Plus member buys the Lumora 43" TV (₹27,990) with a partner-bank card.
    q = await run_quote(
        app, "alice@example.com", items=[{"sku": "el-tv-4301"}], kartivo_plus=True, partner_bank_card=True
    )
    assert q["subtotal"] == "₹27,990" and q["bank_offer"] == "-₹1,500"  # 10% capped at ₹1,500
    assert q["delivery"] == "free" and q["total"] == "₹26,490"
    assert q["kartivo_coins_earned"].startswith("about 1400")  # 5% for Plus members
    # The same order twice gives the same quote.
    assert q == await run_quote(
        app, "alice@example.com", items=[{"sku": "EL-TV-4301"}], kartivo_plus=True, partner_bank_card=True
    )


async def test_quote_delivery_charges(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    cable = [{"sku": "EL-AC-0201"}]  # ₹299: delivery-policy.md's own example
    assert (await run_quote(app, "alice@example.com", items=cable))["delivery"] == "₹40"
    assert (await run_quote(app, "alice@example.com", items=cable, kartivo_plus=True))["delivery"] == "free"
    two = [{"sku": "EL-AC-0201", "quantity": 2}]  # ₹598: free standard delivery from ₹499
    assert (await run_quote(app, "alice@example.com", items=two))["total"] == "₹598"
    assert (await run_quote(app, "alice@example.com", items=cable, delivery="one_day"))["delivery"] == "₹99"
    same = await run_quote(app, "alice@example.com", items=cable, delivery="same_day")
    assert same["delivery"] == "not available for this order" and "Plus members only" in " ".join(
        same["notes"]
    )
    plus_same = await run_quote(app, "alice@example.com", items=cable, delivery="same_day", kartivo_plus=True)
    assert plus_same["delivery"] == "₹59" and plus_same["total"] == "₹358"
    tv = await run_quote(
        app, "alice@example.com", items=[{"sku": "EL-TV-4301"}], delivery="one_day", kartivo_plus=True
    )
    assert tv["delivery"] == "not available for this order" and "scheduled delivery" in " ".join(tv["notes"])


async def test_quote_coupon_rules(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    shoes = [{"sku": "FA-FW-3001"}]  # ₹2,499
    first = await run_quote(app, "bob@example.com", items=shoes, coupon="new100")
    assert first["coupon"] == "-₹100" and first["total"] == "₹2,399"
    small = await run_quote(app, "bob@example.com", items=[{"sku": "FA-JW-5001"}], coupon="NEW100")  # ₹449
    assert "coupon" not in small and "₹499 or more" in " ".join(small["notes"])
    await give_orders(app, "alice@example.com")  # alice has ordered before
    repeat = await run_quote(app, "alice@example.com", items=shoes, coupon="NEW100")
    assert "coupon" not in repeat and "first Kartivo order" in " ".join(repeat["notes"])
    unknown = await run_quote(app, "bob@example.com", items=shoes, coupon="FREE90")
    assert "coupon" not in unknown and "not one this quote knows" in " ".join(unknown["notes"])
    # A coupon combines with the bank offer.
    both = await run_quote(
        app, "bob@example.com", items=[{"sku": "HK-AP-7101"}], coupon="NEW100", partner_bank_card=True
    )
    assert both["coupon"] == "-₹100" and both["bank_offer"] == "-₹599" and both["total"] == "₹5,300"
    below = await run_quote(app, "bob@example.com", items=shoes, partner_bank_card=True)
    assert "bank_offer" not in below and "₹5,000 or more" in " ".join(below["notes"])


async def test_quote_seller_fulfilled_items_and_unknown_skus(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    q = await run_quote(
        app, "alice@example.com", items=[{"sku": "FA-MN-1105"}, {"sku": "FA-MN-1001"}], kartivo_plus=True
    )
    assert q["subtotal"] == "₹2,798" and q["total"] == "₹2,798 + the seller's delivery charge"
    assert q["kartivo_coins_earned"].startswith("about 50 ")  # only the Kartivo Fulfilled shirt earns Coins
    missing = await run_quote(app, "alice@example.com", items=[{"sku": "EL-PH-9999"}])
    assert missing["quoted"] is False and "EL-PH-9999" in missing["note"]


async def test_quote_never_takes_a_price_from_the_model(
    app: FastAPI, shop: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    _, events = await chat(
        alice, 'Total? [fake:tool:calculate_quote {"items": [{"sku": "EL-PH-2201", "price_inr": 1}]}]'
    )
    assert tool_results(app)[0]["status"] == "invalid_args"
    _, events = await chat(
        alice, 'Total? [fake:tool:calculate_quote {"items": [{"sku": "EL-PH-2201", "quantity": 2}]}]'
    )
    started = next(d for e, d in events if e == "tool_started")
    assert started["calls"][0]["label"] == "Work out a price quote for 1 product"
    q = tool_results(app)[0]["result"]
    assert q["subtotal"] == "₹29,998" and q["total"] == "₹29,998"
    assert "₹29,998" in reply_of(events)


def test_all_tools_fit_the_token_budget() -> None:
    from app.tools.base import spec_tokens

    specs = [t.spec() for t in BY_NAME.values()]
    assert {s.name for s in specs} == {
        "get_business_info",
        "lookup_product",
        "get_order_status",
        "calculate_quote",
        "create_support_ticket",
    }
    # Sent on every model step: keep the schemas small (decision #73; 8,000 TPM on the free tier).
    assert spec_tokens(specs) < 1100  # ~1,045 estimated for the five tools
    assert "user" not in json.dumps(GetOrderStatus().spec().parameters)
    item = CalculateQuote().spec().parameters["properties"]["items"]["items"]
    assert set(item["properties"]) == {"sku", "quantity"}  # no price field


def test_demo_order_numbers_are_stable_and_well_formed() -> None:
    u = uuid.UUID(int=42)
    assert order_numbers(u) == order_numbers(u)
    assert all(len(n) == 10 and n.startswith("KRT-") and n[4:].isdigit() for n in order_numbers(u))
