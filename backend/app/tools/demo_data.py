"""Load the V4 demo data (products built from the Kartivo catalogues) into the database.

    python -m app.tools.demo_data          # or: ./scripts/dev.sh demo-data

Idempotent: products are inserted or updated by SKU; nothing else is touched. The data is fictional
(Kartivo is the made-up shop of docs/eval/kartivo/).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import Product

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


async def _main() -> int:
    from app.core.config import get_settings
    from app.db.session import Database

    database = Database(get_settings())
    try:
        async with database.sessionmaker() as db:
            n = await load_products(db)
    finally:
        await database.dispose()
    print(f"Loaded {n} demo products (Kartivo).")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
