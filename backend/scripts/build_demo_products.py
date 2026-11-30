"""Build the V4 demo product table (app/tools/data/kartivo_products.json) from the Kartivo catalogues.

The catalogues in docs/eval/kartivo/kb/ are the single source of truth: every product is a heading
`### <name>, SKU <XX-YY-0000>` followed by a paragraph that states its price, fulfilment, warranty and
No-Cost EMI. Re-run this after changing a catalogue; tests/integration/test_tools.py checks the JSON
still matches them.

Usage (Docker): docker compose --profile test run --rm tests python scripts/build_demo_products.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

CATALOGUES = {
    "electronics-catalogue.md": "Electronics",
    "fashion-catalogue-and-size-charts.md": "Fashion",
    "home-and-kitchen-catalogue.md": "Home and kitchen",
}
KB_DIRS = [Path("/docs/eval/kartivo/kb"), Path(__file__).resolve().parents[2] / "docs/eval/kartivo/kb"]
OUT = Path(__file__).resolve().parents[1] / "app/tools/data/kartivo_products.json"

HEADING = re.compile(r"^### (?P<name>.+?), SKU (?P<sku>[A-Z]{2}-[A-Z]{2}-\d{4})\s*$")
SECTION = re.compile(r"^## (?P<section>.+?)\s*$")
PRICE = re.compile(r"\bcosts? ₹(?P<price>[\d,]+)")  # "costs" or, for plurals ("The Buds Lite"), "cost"
# "carries a 1 year brand warranty from Zyro", "carry a 1 year Kartivo warranty", "with a 1 year ...".
WARRANTY = re.compile(r"(?:carr(?:y|ies)|with) an? (?P<warranty>\d[^.]*?warranty[^.]*?)(?:\.|,? and )")
SOLD_BY = re.compile(r"[Ss]old and shipped by (?P<seller>[A-Z][\w&' ]+?)[,.]")


def kb_dir() -> Path:
    for d in KB_DIRS:
        if d.is_dir():
            return d
    raise SystemExit("Kartivo catalogues not found (mount ./docs at /docs).")


def parse(text: str, category: str, source: str) -> list[dict]:
    products: list[dict] = []
    section = None
    current: dict | None = None
    paragraphs: list[str] = []

    def flush() -> None:
        if current is None:
            return
        body = [p for p in paragraphs if p]
        first = body[0] if body else ""
        price = PRICE.search(first)
        if not price:
            raise SystemExit(f"{source}: no price for {current['sku']}")
        warranty = WARRANTY.search(first)
        seller = SOLD_BY.search(" ".join(body))
        current.update(
            price_inr=int(price["price"].replace(",", "")),
            fulfilment="Seller Fulfilled" if "Seller Fulfilled" in first else "Kartivo Fulfilled",
            seller=seller["seller"].strip() if seller and "Seller Fulfilled" in first else None,
            warranty=(
                warranty["warranty"].strip()
                if warranty and "not carry a warranty" not in first
                else "No warranty"
            ),
            no_cost_emi="eligible for No-Cost EMI" in first and "not eligible for No-Cost EMI" not in first,
            summary=" ".join(body[:2])[:900],
        )
        products.append(current)

    for line in text.splitlines():
        if m := SECTION.match(line):
            flush()
            current, paragraphs, section = None, [], m["section"]
        elif m := HEADING.match(line):
            flush()
            current = {
                "sku": m["sku"],
                "name": m["name"].strip(),
                "category": category,
                "section": section,
                "source": source,
            }
            paragraphs = []
        elif line.startswith("#"):
            flush()
            current, paragraphs = None, []
        elif current is not None:
            if line.strip():
                if paragraphs and paragraphs[-1]:
                    paragraphs[-1] += " " + line.strip()
                else:
                    paragraphs.append(line.strip())
            else:
                paragraphs.append("")
    flush()
    return products


def main() -> int:
    d = kb_dir()
    products = []
    for name, category in CATALOGUES.items():
        products += parse((d / name).read_text(encoding="utf-8"), category, name)
    skus = [p["sku"] for p in products]
    if len(skus) != len(set(skus)):
        raise SystemExit("Duplicate SKUs in the catalogues.")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(products, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(products)} products written to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
