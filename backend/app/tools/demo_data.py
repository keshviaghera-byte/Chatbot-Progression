"""Load the V4 demo data into the database: products built from the Kartivo catalogues, and demo orders.

    python -m app.tools.demo_data                          # products   (./scripts/dev.sh demo-data)
    python -m app.tools.demo_data --orders-for EMAIL ...   # products + demo orders for these accounts

Idempotent: products are inserted or updated by SKU, and each account's demo orders by order number;
nothing else is touched. The data is fictional (Kartivo is the made-up shop of docs/eval/kartivo/).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import Order, Product, User

PRODUCTS_FILE = Path(__file__).with_name("data") / "kartivo_products.json"
FIELDS = (
    "sku",
    "name",
    "category",
    "section",
    "price_inr",
    "fulfilment",
    "seller",
    "warranty",
    "no_cost_emi",
)


def demo_products() -> list[dict[str, Any]]:
    return json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))


async def load_products(db: AsyncSession) -> int:
    rows = [
        {
            **{k: p[k] for k in FIELDS},
            "organization_id": DEFAULT_ORG_ID,
            "summary": p["summary"],
            "source": f"demo:kartivo/{p['source']}",
        }
        for p in demo_products()
    ]
    stmt = pg_insert(Product).values(rows)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_products_org_sku",
        set_={k: stmt.excluded[k] for k in (*FIELDS[1:], "summary", "source")},
    )
    await db.execute(stmt)
    await db.commit()
    return len(rows)


# The demo orders every account gets: (sku, quantity) items, status, days since placed, days to delivery,
# payment. Statuses cover the tracking guide's main cases: delivered, on the way, not shipped yet,
# cancelled, and a Seller Fulfilled order.
DEMO_ORDERS: tuple[tuple[tuple[tuple[str, int], ...], str, int, int, str], ...] = (
    ((("EL-PH-2201", 1), ("EL-AC-0101", 1)), "delivered", 20, 4, "UPI"),
    ((("HK-AP-7101", 1),), "in_transit", 2, 3, "Credit card"),
    ((("FA-FW-3001", 1), ("FA-MN-1001", 2)), "packed", 1, 4, "Cash on delivery"),
    ((("EL-AU-1120", 1),), "cancelled", 9, 4, "Debit card"),
    ((("HK-MT-9010", 1),), "shipped", 3, 8, "UPI"),
)


def order_numbers(user_id: uuid.UUID) -> list[str]:
    """Stable per account (re-running the loader updates the same orders), spread out across accounts."""
    base = int(hashlib.sha256(user_id.bytes).hexdigest()[:8], 16) % 800_000 + 100_000
    return [f"KRT-{base + i * 7_919:06d}" for i in range(len(DEMO_ORDERS))]


async def load_orders(db: AsyncSession, user_id: uuid.UUID, *, today: date | None = None) -> list[str]:
    """Create or refresh the demo orders of one account; returns their numbers. Needs the products."""
    today = today or datetime.now(UTC).date()
    products = {
        p.sku: p for p in await db.scalars(select(Product).where(Product.organization_id == DEFAULT_ORG_ID))
    }
    numbers = order_numbers(user_id)
    rows = []
    for number, (items, status, days_ago, days_to_deliver, payment) in zip(numbers, DEMO_ORDERS, strict=True):
        snapshot = [
            {
                "sku": sku,
                "name": products[sku].name,
                "quantity": qty,
                "price_inr": products[sku].price_inr,
                "fulfilment": products[sku].fulfilment,
            }
            for sku, qty in items
        ]
        placed = today - timedelta(days=days_ago)
        due = placed + timedelta(days=days_to_deliver)
        rows.append(
            {
                "organization_id": DEFAULT_ORG_ID,
                "user_id": user_id,
                "order_number": number,
                "status": status,
                "placed_at": datetime.combine(placed, datetime.min.time(), UTC).replace(hour=10),
                "expected_delivery": due,
                "delivered_on": due if status == "delivered" else None,
                "items": snapshot,
                "total_inr": sum(i["price_inr"] * i["quantity"] for i in snapshot),
                "payment_method": payment,
                "awb": f"AWB{number[4:]}{len(snapshot)}"
                if status in ("delivered", "in_transit", "shipped")
                else None,
                "source": "demo",
            }
        )
    stmt = pg_insert(Order).values(rows)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_orders_org_number",
        set_={
            k: stmt.excluded[k]
            for k in (
                "status",
                "placed_at",
                "expected_delivery",
                "delivered_on",
                "items",
                "total_inr",
                "payment_method",
                "awb",
            )
        },
        # Never take over another account's order that happens to have the same number.
        where=Order.user_id == stmt.excluded.user_id,
    )
    await db.execute(stmt)
    await db.commit()
    return numbers


async def _main(argv: list[str]) -> int:
    from app.core.config import get_settings
    from app.db.session import Database

    parser = argparse.ArgumentParser(
        prog="python -m app.tools.demo_data", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--orders-for", nargs="+", default=[], metavar="EMAIL", help="give these accounts demo orders"
    )
    args = parser.parse_args(argv)

    database = Database(get_settings())
    try:
        async with database.sessionmaker() as db:
            n = await load_products(db)
            print(f"Loaded {n} demo products (Kartivo).")
            for email in args.orders_for:
                user = await db.scalar(select(User).where(User.email == email))
                if user is None:
                    print(f"No account with the email {email}: sign up first.", file=sys.stderr)
                    return 1
                numbers = await load_orders(db, user.id)
                print(f"Demo orders for {email}: {', '.join(numbers)}")
    finally:
        await database.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
