"""Seed and verify data for the backup/restore test (scripts/backup-restore-test.sh, V6 step 7).

Runs INSIDE the API container, read from stdin (the runtime image has no scripts folder):

    docker compose ... exec -T api python - seed   < backend/scripts/restore_check.py
    docker compose ... exec -T api python - verify '<snapshot json>' < backend/scripts/restore_check.py

`seed` creates an admin, a customer with a chat, three knowledge-base documents (and waits until they are
indexed) and prints a JSON snapshot: row counts, a search result, a file checksum and the accounts.
`verify` takes that snapshot, compares it with the restored stack and exits 1 on any difference.
Everything goes through the public HTTP API at 127.0.0.1:8000, except the row counts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time

import httpx
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import Database

BASE = "http://127.0.0.1:8000"
ADMIN = {"email": "restore-admin@example.com", "password": "restore-admin-password-1"}
CUSTOMER = {"email": "restore-customer@example.com", "password": "restore-customer-password-1"}
DOCS = {
    "returns.md": "# Returns\n\nLamps can be returned within 45 days of delivery for a full refund.\n",
    "delivery.md": "# Delivery\n\nStandard delivery takes 4 to 6 working days; express takes 1 day.\n",
    "warranty.md": "# Warranty\n\nEvery kettle has a 3-year warranty against manufacturing defects.\n",
}
QUERY = "How long is the return window for lamps?"
TABLES = ("users", "conversations", "messages", "documents", "document_chunks", "audit_events")


async def counts() -> dict[str, int]:
    db = Database(get_settings())
    try:
        async with db.engine.connect() as conn:
            return {t: (await conn.execute(text(f"select count(*) from {t}"))).scalar_one() for t in TABLES}
    finally:
        await db.dispose()


async def login(c: httpx.AsyncClient, who: dict[str, str]) -> None:
    r = await c.post("/api/auth/login", json=who)
    r.raise_for_status()


async def search(c: httpx.AsyncClient) -> list[str]:
    r = await c.post("/api/admin/search", json={"query": QUERY})
    r.raise_for_status()
    return [f"{h['title']}#{h['rank']}" for h in r.json()["hits"]][:3]


async def seed() -> dict:
    async with httpx.AsyncClient(base_url=BASE, timeout=60) as admin:
        await login(admin, ADMIN)
        ids = []
        for name, body in DOCS.items():
            r = await admin.post("/api/admin/documents", files={"file": (name, body.encode())})
            r.raise_for_status()
            ids.append(r.json()["id"])
        deadline = time.time() + 300
        while True:
            items = (await admin.get("/api/admin/documents")).json()["items"]
            if items and all(d["status"] == "indexed" for d in items):
                break
            if time.time() > deadline:
                raise SystemExit(f"documents not indexed: {[d['status'] for d in items]}")
            await asyncio.sleep(2)
        file_sha = hashlib.sha256(
            (await admin.get(f"/api/admin/documents/{ids[0]}/file")).content
        ).hexdigest()
        hits = await search(admin)
    async with httpx.AsyncClient(base_url=BASE, timeout=60) as customer:
        r = await customer.post("/api/auth/register", json=CUSTOMER)
        r.raise_for_status()
        cid = (await customer.post("/api/conversations", json={"title": "Restore test chat"})).json()["id"]
        # The reply itself may fail (no real model in the test): the stored messages are what matter.
        await customer.post(
            f"/api/conversations/{cid}/messages",
            json={"client_message_id": "8f9b1c3e-2d4a-4e6f-9a1b-3c5d7e9f1a2b", "content": QUERY},
        )
    return {"counts": await counts(), "hits": hits, "file_sha": file_sha, "doc_id": ids[0], "chat_id": cid}


async def verify(expected: dict) -> list[str]:
    problems = []
    got = await counts()
    if got != expected["counts"]:
        problems.append(f"row counts differ: {got} != {expected['counts']}")
    async with httpx.AsyncClient(base_url=BASE, timeout=60) as admin:
        await login(admin, ADMIN)
        if (hits := await search(admin)) != expected["hits"]:
            problems.append(f"search differs: {hits} != {expected['hits']}")
        content = (await admin.get(f"/api/admin/documents/{expected['doc_id']}/file")).content
        if hashlib.sha256(content).hexdigest() != expected["file_sha"]:
            problems.append("an uploaded file differs or is missing")
    async with httpx.AsyncClient(base_url=BASE, timeout=60) as customer:
        await login(customer, CUSTOMER)  # sessions and password hashes came back
        chat = await customer.get(f"/api/conversations/{expected['chat_id']}")
        if chat.status_code != 200 or chat.json()["title"] != "Restore test chat":
            problems.append("the customer's chat is missing")
    return problems


def main() -> int:
    if sys.argv[1:2] == ["seed"]:
        print(json.dumps(asyncio.run(seed())))
        return 0
    if sys.argv[1:2] == ["verify"]:
        problems = asyncio.run(verify(json.loads(sys.argv[2])))
        print("\n".join(problems) or "restore verified: counts, search, files and accounts match")
        return 1 if problems else 0
    print(__doc__)
    return 2


sys.exit(main())
