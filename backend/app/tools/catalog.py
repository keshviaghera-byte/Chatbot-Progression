"""The first V4 tools (read-only): business info and product lookup (docs/v4-plan.md §E)."""

from __future__ import annotations

import re
from typing import Any

from pydantic import Field, field_validator, model_validator
from sqlalchemy import func, or_, select

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import Product
from app.tools.base import Tool, ToolContext, ToolInput

MAX_PRODUCTS = 3
SKU_PATTERN = r"^[A-Z]{2}-[A-Z]{2}-\d{4}$"


class NoInput(ToolInput):
    pass


class BusinessInfo(Tool):
    name = "get_business_info"
    title = "Shop contact details"
    description = "The shop's name and support contact."
    Input = NoInput

    def label(self, arguments: dict[str, Any]) -> str:
        return "Get the shop's contact details"

    async def run(self, ctx: ToolContext, args: NoInput) -> dict[str, Any]:
        return {
            "business_name": ctx.runtime.business_name,
            "support_contact": ctx.runtime.support_contact or "not set",
        }


class ProductQuery(ToolInput):
    sku: str | None = Field(default=None, max_length=20, description="Product code, like EL-PH-2210")
    name: str | None = Field(default=None, min_length=2, max_length=100)

    @field_validator("sku")
    @classmethod
    def _upper(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.upper()
        if not re.match(SKU_PATTERN, v):
            raise ValueError("must look like EL-PH-2210")
        return v

    @model_validator(mode="after")
    def _one_given(self) -> ProductQuery:
        if not self.sku and not self.name:
            raise ValueError("give a sku or a name")
        return self


def _product(p: Product) -> dict[str, Any]:
    return {
        "sku": p.sku,
        "name": p.name,
        "category": p.section or p.category,
        "price": f"₹{p.price_inr:,}",
        "fulfilment": p.fulfilment + (f", sold by {p.seller}" if p.seller else ""),
        "warranty": p.warranty,
        "no_cost_emi": p.no_cost_emi,
    }


class LookupProduct(Tool):
    name = "lookup_product"
    title = "Product lookup"
    description = "Find a product by SKU or name: price, fulfilment, warranty, No-Cost EMI."
    Input = ProductQuery

    def label(self, arguments: dict[str, Any]) -> str:
        sku, name = arguments.get("sku"), arguments.get("name")
        if isinstance(sku, str) and sku.strip():
            return f"Look up product {sku.strip().upper()[:20]}"
        if isinstance(name, str) and name.strip():
            return f"Look up “{name.strip()[:60]}”"
        return "Look up a product"

    async def run(self, ctx: ToolContext, args: ProductQuery) -> dict[str, Any]:
        stmt = select(Product).where(Product.organization_id == DEFAULT_ORG_ID)
        if args.sku:
            stmt = stmt.where(Product.sku == args.sku)
        else:
            words = [w for w in re.findall(r"[\w+.-]+", args.name or "") if len(w) >= 2][:6]
            if not words:
                return {"products": [], "note": "No product matches."}
            # Every word must appear in the name (so "Note 12 Pro" doesn't return the Note 12).
            stmt = stmt.where(*[Product.name.ilike(f"%{_like(w)}%", escape="\\") for w in words])
        stmt = stmt.order_by(func.length(Product.name), Product.name).limit(MAX_PRODUCTS + 1)
        rows = list(await ctx.db.scalars(stmt))
        if not rows and args.name and not args.sku:
            # Fall back to any word, still capped: better a short list than nothing.
            words = [w for w in re.findall(r"[\w+.-]+", args.name) if len(w) >= 3][:6]
            if words:
                fallback = (
                    select(Product)
                    .where(Product.organization_id == DEFAULT_ORG_ID)
                    .where(or_(*[Product.name.ilike(f"%{_like(w)}%", escape="\\") for w in words]))
                    .order_by(Product.name)
                    .limit(MAX_PRODUCTS + 1)
                )
                rows = list(await ctx.db.scalars(fallback))
        if not rows:
            return {"products": [], "note": "No product matches."}
        out: dict[str, Any] = {"products": [_product(p) for p in rows[:MAX_PRODUCTS]]}
        if len(rows) > MAX_PRODUCTS:
            out["note"] = "More products match; ask for a more specific name or the SKU."
        return out


def _like(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
