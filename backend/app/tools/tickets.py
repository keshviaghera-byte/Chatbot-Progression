"""V4 step 5: `create_support_ticket`, the first tool with a side effect (docs/v4-plan.md §D, §E).

Its effect is `draft`: when the model calls it, nothing is created. The backend checks the request,
stores it as a pending action and shows the customer a confirmation card; only the customer's Confirm
runs `run` (app/tools/actions.py), once.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator
from sqlalchemy import select

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import Order, SupportTicket
from app.tools.base import Tool, ToolContext, ToolInput
from app.tools.orders import ORDER_NUMBER

Topic = Literal["order", "delivery", "return_refund", "payment", "product", "account", "other"]
TOPIC_TEXT: dict[str, str] = {
    "order": "Order",
    "delivery": "Delivery",
    "return_refund": "Return or refund",
    "payment": "Payment",
    "product": "Product",
    "account": "Account",
    "other": "Other",
}


class TicketInput(ToolInput):
    topic: Topic
    description: str = Field(
        min_length=10, max_length=1000, description="The problem, in the customer's words"
    )
    order_number: str | None = Field(default=None, max_length=20, description="Like KRT-104213, if any")

    @field_validator("order_number")
    @classmethod
    def _shape(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.upper()
        if not ORDER_NUMBER.match(v):
            raise ValueError("must look like KRT-104213")
        return v


class CreateSupportTicket(Tool):
    name = "create_support_ticket"
    title = "Support ticket"
    audience = "Signed-in customers; created only after they confirm"
    description = "Prepare a support ticket for the customer to confirm. Only when they ask for human help."
    Input = TicketInput
    effect = "draft"

    def label(self, arguments: dict[str, Any]) -> str:
        return "Prepare a support ticket"

    async def prepare(self, ctx: ToolContext, args: TicketInput) -> str | None:
        if args.order_number and not await _own_order(ctx, args.order_number):
            # Same answer as get_order_status: never reveal whether someone else's order exists.
            return "No order with this number on the customer's account."
        return None

    def summary(self, args: TicketInput) -> list[dict[str, str]]:
        rows = [{"label": "Topic", "value": TOPIC_TEXT[args.topic]}]
        if args.order_number:
            rows.append({"label": "Order", "value": args.order_number})
        rows.append({"label": "Description", "value": args.description})
        return rows

    async def run(self, ctx: ToolContext, args: TicketInput) -> dict[str, Any]:
        """Runs inside the confirmation's transaction (no commit here)."""
        if args.order_number and not await _own_order(ctx, args.order_number):
            raise ValueError("order no longer on the account")
        ticket = SupportTicket(
            organization_id=DEFAULT_ORG_ID,
            user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,
            action_id=ctx.action_id,
            topic=args.topic,
            description=args.description,
            order_number=args.order_number,
            status="open",
        )
        ctx.db.add(ticket)
        await ctx.db.flush()
        return {"ticket": ticket.reference, "topic": TOPIC_TEXT[args.topic], "status": "open"}

    def done_message(self, result: dict[str, Any]) -> str:
        return (
            f"Your support ticket **{result['ticket']}** ({result['topic']}) has been created. "
            "Our support team will follow up on it; keep the ticket number for reference."
        )


async def _own_order(ctx: ToolContext, number: str) -> bool:
    found = await ctx.db.scalar(
        select(Order.id).where(
            Order.organization_id == DEFAULT_ORG_ID,
            Order.order_number == number,
            Order.user_id == ctx.user_id,
        )
    )
    return found is not None
