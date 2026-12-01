"""V4 step 4 tools: a customer's own order status, and a price quote (docs/v4-plan.md §E).

Both are read-only. Who is asking comes from the session (`ToolContext.user_id`), never from arguments:
the inputs have no user field, and unknown fields are refused. Prices always come from `products`;
the model can't pass one.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, field_validator
from sqlalchemy import exists, select

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import Order, Product
from app.tools.base import Tool, ToolContext, ToolInput

ORDER_NUMBER = re.compile(r"^KRT-\d{6}$")

# One line per status, from the Kartivo order-tracking guide (what the customer would read in the app).
STATUS_TEXT: dict[str, str] = {
    "placed": "Order placed: payment received (or cash on delivery confirmed).",
    "confirmed": "Confirmed: accepted and being prepared.",
    "packed": "Packed: ready to hand to the courier; can still be cancelled free of charge.",
    "shipped": "Shipped: with the courier; the tracking ID (AWB) is available.",
    "in_transit": "In transit: moving between courier hubs towards the delivery city.",
    "reached_hub": "Reached nearest hub: at the hub that serves the delivery PIN code.",
    "out_for_delivery": "Out for delivery: should arrive today.",
    "delivered": "Delivered.",
    "delivery_attempted": "Delivery attempted: will be retried (at most 3 attempts).",
    "rto_initiated": "Return to origin started: going back to the warehouse or seller.",
    "rto_completed": "Return to origin completed: back at the warehouse; prepaid amounts are refunded.",
    "cancelled": "Cancelled before delivery; prepaid amounts are refunded.",
    "return_requested": "Return requested.",
    "pickup_scheduled": "Return pickup scheduled.",
    "picked_up": "Return picked up by the courier.",
    "refund_initiated": "Refund initiated: the time to arrive depends on the payment method.",
    "refund_completed": "Refund completed.",
}
SHIPPED = {"shipped", "in_transit", "reached_hub", "out_for_delivery", "delivered", "delivery_attempted"}


def _inr(amount: int) -> str:
    return f"₹{amount:,}"


class OrderQuery(ToolInput):
    order_number: str = Field(max_length=20, description="Like KRT-104213")

    @field_validator("order_number")
    @classmethod
    def _shape(cls, v: str) -> str:
        v = v.upper()
        if not ORDER_NUMBER.match(v):
            raise ValueError("must look like KRT-104213")
        return v


NOT_FOUND = {"found": False, "note": "No order with this number on the customer's account."}


class GetOrderStatus(Tool):
    name = "get_order_status"
    title = "Order status"
    audience = "Signed-in customers, for their own orders only"
    description = "Status of one of the signed-in customer's own orders, by order number."
    Input = OrderQuery

    def label(self, arguments: dict[str, Any]) -> str:
        number = arguments.get("order_number")
        if isinstance(number, str) and number.strip():
            return f"Look up order {number.strip().upper()[:20]}"
        return "Look up an order"

    async def run(self, ctx: ToolContext, args: OrderQuery) -> dict[str, Any]:
        # Only this user's orders: another customer's number gets the same answer as a number that
        # doesn't exist, so the tool can't be used to find out which orders exist.
        order = await ctx.db.scalar(
            select(Order).where(
                Order.organization_id == DEFAULT_ORG_ID,
                Order.order_number == args.order_number,
                Order.user_id == ctx.user_id,
            )
        )
        if order is None:
            return NOT_FOUND
        out: dict[str, Any] = {
            "found": True,
            "order_number": order.order_number,
            "status": STATUS_TEXT.get(order.status, order.status),
            "placed_on": order.placed_at.date().isoformat(),
            "items": [f"{i['quantity']} × {i['name']} ({_inr(i['price_inr'])})" for i in order.items],
            "total": _inr(order.total_inr),
            "payment": order.payment_method,
        }
        if order.delivered_on:
            out["delivered_on"] = order.delivered_on.isoformat()
        elif order.expected_delivery and order.status not in {"cancelled", "rto_initiated", "rto_completed"}:
            out["expected_delivery"] = order.expected_delivery.isoformat()
        if order.awb and order.status in SHIPPED:
            out["awb"] = order.awb
        return out


# ---------------------------------------------------------------- quote

# Kartivo rules (docs/eval/kartivo/kb: delivery-policy.md, offers-coupons-and-coins.txt).
FREE_DELIVERY_FROM = 499
STANDARD_FEE = 40
ONE_DAY_FEE = 99
SAME_DAY_FEE_PLUS = 59
BANK_OFFER_MIN = 5000
BANK_OFFER_RATE = 0.10
BANK_OFFER_MAX = 1500
COUPONS = {"NEW100": {"off": 100, "min_order": 499, "first_order_only": True}}
# Scheduled delivery only, never one-day or same-day (delivery-policy.md, "Large items").
LARGE_SECTIONS = {"Televisions", "Large appliances", "Furniture"}
KARTIVO_FULFILLED = "Kartivo Fulfilled"


class QuoteItem(ToolInput):
    sku: str = Field(max_length=20)
    quantity: int = Field(default=1, ge=1, le=10)

    @field_validator("sku")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()


class QuoteInput(ToolInput):
    items: list[QuoteItem] = Field(min_length=1, max_length=10)
    coupon: str | None = Field(default=None, max_length=20)
    kartivo_plus: bool = Field(default=False, description="Quote for a Kartivo Plus member")
    partner_bank_card: bool = Field(default=False, description="Paying with a partner-bank card")
    delivery: Literal["standard", "one_day", "same_day"] = "standard"


class CalculateQuote(Tool):
    name = "calculate_quote"
    title = "Price quote"
    description = (
        "Price products by SKU: subtotal, coupon, bank offer, delivery, total, Coins earned. "
        "Use it for every total."
    )
    Input = QuoteInput

    def label(self, arguments: dict[str, Any]) -> str:
        items = arguments.get("items")
        n = len(items) if isinstance(items, list) else 0
        if n == 1:
            return "Work out a price quote for 1 product"
        if n > 1:
            return f"Work out a price quote for {n} products"
        return "Work out a price quote"

    async def run(self, ctx: ToolContext, args: QuoteInput) -> dict[str, Any]:
        return await quote(ctx, args)


async def quote(ctx: ToolContext, args: QuoteInput) -> dict[str, Any]:
    """Deterministic: the same items, options and order history always give the same quote."""
    wanted: dict[str, int] = {}
    for item in args.items:
        wanted[item.sku] = wanted.get(item.sku, 0) + item.quantity
    rows = await ctx.db.scalars(
        select(Product).where(Product.organization_id == DEFAULT_ORG_ID, Product.sku.in_(list(wanted)))
    )
    products = {p.sku: p for p in rows}
    unknown = [sku for sku in wanted if sku not in products]
    if unknown:
        return {
            "quoted": False,
            "note": "Unknown SKU: " + ", ".join(unknown[:5]) + ". Look the product up first.",
        }

    notes: list[str] = []
    lines = []
    subtotal = kf_subtotal = coins = 0
    seller_items = large = False
    for sku, qty in wanted.items():
        p = products[sku]
        amount = p.price_inr * qty
        subtotal += amount
        lines.append(f"{qty} × {p.name} ({sku}) at {_inr(p.price_inr)} = {_inr(amount)}")
        if p.fulfilment == KARTIVO_FULFILLED:
            kf_subtotal += amount
            coins += round(amount * (0.05 if args.kartivo_plus else 0.01))
        else:
            seller_items = True
        large = large or (p.section in LARGE_SECTIONS)

    # Coupon: one per order; only the documented ones are known.
    coupon_off = 0
    if args.coupon:
        code = args.coupon.strip().upper()
        rule = COUPONS.get(code)
        if rule is None:
            notes.append(
                f"Coupon {code} is not one this quote knows; not applied (checkout has the final word)."
            )
        elif subtotal < rule["min_order"]:
            notes.append(f"{code} needs an order of {_inr(rule['min_order'])} or more; not applied.")
        elif rule["first_order_only"] and await _has_orders(ctx):
            notes.append(
                f"{code} works only on a first Kartivo order; this account has ordered before; not applied."
            )
        else:
            coupon_off = rule["off"]

    # Bank offer: 10% on orders of ₹5,000 or more, capped at ₹1,500. Combines with a coupon.
    bank_off = 0
    if args.partner_bank_card:
        if subtotal >= BANK_OFFER_MIN:
            bank_off = min(int(subtotal * BANK_OFFER_RATE), BANK_OFFER_MAX)
        else:
            notes.append(f"The bank offer needs an order of {_inr(BANK_OFFER_MIN)} or more; not applied.")

    # Delivery, for the Kartivo Fulfilled part (sellers set their own charge).
    delivery_fee: int | None = 0
    if kf_subtotal:
        if args.delivery in ("one_day", "same_day") and large:
            delivery_fee = None
            notes.append(
                "Large items (TVs, large appliances, furniture) get scheduled delivery, not one-day/same-day."
            )
        elif args.delivery == "standard":
            delivery_fee = 0 if args.kartivo_plus or kf_subtotal >= FREE_DELIVERY_FROM else STANDARD_FEE
        elif args.delivery == "one_day":
            delivery_fee = 0 if args.kartivo_plus else ONE_DAY_FEE
            notes.append("One-day delivery: in 25 cities, order by 6 pm, in-stock items only.")
        elif not args.kartivo_plus:
            delivery_fee = None
            notes.append(
                "Same-day delivery is for Kartivo Plus members only; others can get one-day delivery for ₹99."
            )
        else:
            delivery_fee = 0 if kf_subtotal >= FREE_DELIVERY_FROM else SAME_DAY_FEE_PLUS
            notes.append("Same-day delivery: in 8 cities, order by 12 noon.")
    if seller_items:
        notes.append(
            "Seller Fulfilled items: the seller sets the delivery charge (shown at checkout), delivery takes "
            "5-9 business days, Kartivo Plus benefits don't apply and they earn no Kartivo Coins."
        )

    out: dict[str, Any] = {
        "quoted": True,
        "for": "a Kartivo Plus member" if args.kartivo_plus else "a customer without Kartivo Plus",
        "items": lines,
        "subtotal": _inr(subtotal),
    }
    if coupon_off:
        out["coupon"] = f"-{_inr(coupon_off)}"
    if bank_off:
        out["bank_offer"] = f"-{_inr(bank_off)}"
    if delivery_fee is None:
        out["delivery"] = "not available for this order"
        out["total"] = "not available: choose another delivery speed"
    else:
        out["delivery"] = "free" if delivery_fee == 0 else _inr(delivery_fee)
        extra = " + the seller's delivery charge" if seller_items else ""
        out["total"] = _inr(subtotal - coupon_off - bank_off + delivery_fee) + extra
    out["kartivo_coins_earned"] = f"about {coins} (credited 7 days after delivery)" if coins else "none"
    out["notes"] = notes + ["Prices can change; the checkout page shows the final amount."]
    return out


async def _has_orders(ctx: ToolContext) -> bool:
    return bool(
        await ctx.db.scalar(
            select(exists().where(Order.organization_id == DEFAULT_ORG_ID, Order.user_id == ctx.user_id))
        )
    )
