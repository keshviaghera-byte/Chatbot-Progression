"""Load test for the chat API (V6 step 0/4, docs/eval/performance.md). Direct HTTPX, no extra tools.

Each virtual user registers (or logs in), creates a chat and sends `--turns` messages, reading the SSE
reply to the end. Users start together (a burst) or spread over `--ramp-s`. Measured per turn:
time to first token (first `delta` event), total latency (until `done`/`error`), and the outcome.

Usage (normally through `scripts/dev.ps1 load ...` / `scripts/dev.sh load ...`, inside the load stack):
    python scripts/load_test.py --base-url http://api:8000 --users 20 --turns 3
    python scripts/load_test.py --users 50 --turns 2 --ramp-s 10 --out /results/run.json

Against a real provider this uses quota: keep --users and --turns small. Never point it at a server you
don't own. Passwords are generated per run and never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import secrets
import statistics
import sys
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx


@dataclass
class Turn:
    user: int
    ok: bool
    outcome: str  # done | error code | http_<status> | exception name
    ttft_ms: float | None
    latency_ms: float
    started_s: float


@dataclass
class Result:
    turns: list[Turn] = field(default_factory=list)
    setup_errors: Counter = field(default_factory=Counter)
    list_ms: list[float] = field(default_factory=list)


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank on sorted values with linear interpolation (same as numpy's default)."""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 1)


def summary(values: list[float]) -> dict[str, float | None]:
    return {
        "n": len(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "max": round(max(values), 1) if values else None,
        "mean": round(statistics.fmean(values), 1) if values else None,
    }


async def read_reply(resp: httpx.Response, start: float) -> tuple[str, float | None]:
    """Read an SSE reply to the end. Returns (outcome, ttft_ms)."""
    ttft: float | None = None
    event = ""
    outcome = "no_done_event"
    async for line in resp.aiter_lines():
        if line.startswith("event: "):
            event = line[7:].strip()
            if event == "delta" and ttft is None:
                ttft = (time.perf_counter() - start) * 1000
        elif line.startswith("data: ") and event in ("done", "error"):
            data = json.loads(line[6:])
            outcome = "done" if event == "done" else str(data.get("code") or "error")
    return outcome, ttft


async def abort_reply(resp: httpx.Response, start: float) -> tuple[str, float | None]:
    """Close the connection after the first streamed text, like a user closing the tab mid-reply."""
    event = ""
    async for line in resp.aiter_lines():
        if line.startswith("event: "):
            event = line[7:].strip()
        elif line.startswith("data: ") and event == "delta":
            return "aborted", (time.perf_counter() - start) * 1000
        elif line.startswith("data: ") and event in ("done", "error"):
            return "finished_before_abort", None
    return "no_done_event", None


async def virtual_user(
    i: int, args: argparse.Namespace, run_id: str, result: Result, t0: float, password: str
) -> None:
    await asyncio.sleep(args.ramp_s * i / max(1, args.users))
    email = f"load-{run_id}-{i}@example.com"
    timeout = httpx.Timeout(args.timeout_s, connect=10)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout) as client:
        try:
            r = await client.post("/api/auth/register", json={"email": email, "password": password})
            if r.status_code == 409:
                r = await client.post("/api/auth/login", json={"email": email, "password": password})
            if r.status_code not in (200, 201):
                result.setup_errors[f"auth_http_{r.status_code}"] += 1
                return
            r = await client.post("/api/conversations", json={"title": f"load {i}"})
            if r.status_code != 201:
                result.setup_errors[f"create_http_{r.status_code}"] += 1
                return
            conversation_id = r.json()["id"]
        except httpx.HTTPError as exc:
            result.setup_errors[type(exc).__name__] += 1
            return

        rng = random.Random(i)
        for n in range(args.turns):
            start = time.perf_counter()
            body = {"client_message_id": str(uuid.uuid4()), "content": f"{args.message} (turn {n + 1})"}
            abort = args.abort_rate and rng.random() < args.abort_rate
            try:
                async with client.stream(
                    "POST", f"/api/conversations/{conversation_id}/messages", json=body
                ) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        outcome, ttft = f"http_{resp.status_code}", None
                    elif abort:
                        outcome, ttft = await abort_reply(resp, start)
                    else:
                        outcome, ttft = await read_reply(resp, start)
            except httpx.HTTPError as exc:
                outcome, ttft = type(exc).__name__, None
            result.turns.append(
                Turn(
                    user=i,
                    ok=outcome == "done",
                    outcome=outcome,
                    ttft_ms=round(ttft, 1) if ttft is not None else None,
                    latency_ms=round((time.perf_counter() - start) * 1000, 1),
                    started_s=round(start - t0, 2),
                )
            )
            if args.list_every and (n + 1) % args.list_every == 0:
                ls = time.perf_counter()
                try:
                    r = await client.get("/api/conversations")
                    if r.status_code == 200:
                        result.list_ms.append((time.perf_counter() - ls) * 1000)
                except httpx.HTTPError:
                    pass
            if args.think_s:
                await asyncio.sleep(args.think_s)


async def seed_knowledge_base(args: argparse.Namespace) -> dict:
    """Upload every file in --kb-dir as an admin (once; skipped if documents already exist) and wait until
    they are indexed, so chat turns include real retrieval and reranking. Admin password from the env."""
    import os

    password = os.environ.get(args.admin_password_env, "")
    async with httpx.AsyncClient(base_url=args.base_url, timeout=60) as client:
        r = await client.post("/api/auth/login", json={"email": args.admin_email, "password": password})
        r.raise_for_status()
        existing = (await client.get("/api/admin/documents")).json()
        if not existing.get("items"):
            files = sorted(p for p in Path(args.kb_dir).iterdir() if p.is_file())  # noqa: ASYNC240 (setup)
            for path in files:
                content = path.read_bytes()  # noqa: ASYNC240 (setup, small files)
                r = await client.post("/api/admin/documents", files={"file": (path.name, content)})
                r.raise_for_status()
        start = time.perf_counter()
        while True:
            items = (await client.get("/api/admin/documents")).json().get("items") or []
            states = Counter(d["status"] for d in items)
            if items and states["queued"] + states["processing"] == 0:
                waited = round(time.perf_counter() - start, 1)
                return {"documents": len(items), "states": dict(states), "wait_s": waited}
            if time.perf_counter() - start > 600:
                raise SystemExit(f"knowledge base not indexed after 600 s: {dict(states)}")
            await asyncio.sleep(2)


def big_document(mb: float) -> bytes:
    """A generated policy-like text of about `mb` megabytes (distinct sections, so chunks differ)."""
    words = "delivery return refund warranty invoice member order seller coupon exchange account".split()
    rng = random.Random(42)
    parts, size, n = [], 0, 0
    while size < mb * 1_000_000:
        n += 1
        body = " ".join(rng.choice(words) for _ in range(180))
        section = f"## Section {n}: rule {n}\n\nRule {n} applies to item group {n % 97}. {body}.\n\n"
        parts.append(section)
        size += len(section)
    return ("# Large handbook (generated for a load test)\n\n" + "".join(parts)).encode()


async def ingest_large(args: argparse.Namespace) -> dict:
    """Upload a large generated document as the admin and time it until indexed (runs alongside the users)."""
    import os

    password = os.environ.get(args.admin_password_env, "")
    async with httpx.AsyncClient(base_url=args.base_url, timeout=120) as client:
        r = await client.post("/api/auth/login", json={"email": args.admin_email, "password": password})
        r.raise_for_status()
        data = big_document(args.ingest_mb)
        start = time.perf_counter()
        name = f"large-{secrets.token_hex(3)}.md"
        r = await client.post("/api/admin/documents", files={"file": (name, data)})
        if r.status_code != 202:
            return {"status": f"http_{r.status_code}", "detail": r.text[:200]}
        doc_id = r.json()["id"]
        while time.perf_counter() - start < 1800:
            await asyncio.sleep(2)
            d = (await client.get(f"/api/admin/documents/{doc_id}")).json()
            if d["status"] in ("indexed", "failed"):
                return {
                    "status": d["status"],
                    "mb": round(len(data) / 1e6, 2),
                    "chunks": d.get("chunk_count"),
                    "seconds": round(time.perf_counter() - start, 1),
                }
        return {"status": "timeout", "mb": round(len(data) / 1e6, 2)}


async def run(args: argparse.Namespace) -> dict:
    run_id = args.run_id or datetime.now(UTC).strftime("%H%M%S") + secrets.token_hex(2)
    password = secrets.token_urlsafe(16)
    result = Result()
    seeded = await seed_knowledge_base(args) if args.kb_dir else None
    t0 = time.perf_counter()
    ingest_task = asyncio.create_task(ingest_large(args)) if args.ingest_mb else None
    await asyncio.gather(*(virtual_user(i, args, run_id, result, t0, password) for i in range(args.users)))
    wall = time.perf_counter() - t0
    ingestion = await ingest_task if ingest_task else None
    ok = [t for t in result.turns if t.ok]
    return {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "label": args.label,
        "config": {
            k: getattr(args, k)
            for k in (
                "users",
                "turns",
                "ramp_s",
                "think_s",
                "message",
                "base_url",
                "list_every",
                "abort_rate",
            )
        },
        "knowledge_base": seeded,
        "ingestion": ingestion,
        "wall_s": round(wall, 2),
        "turns": len(result.turns),
        "ok": len(ok),
        "error_rate": round(1 - len(ok) / len(result.turns), 4) if result.turns else None,
        "outcomes": dict(Counter(t.outcome for t in result.turns)),
        "setup_errors": dict(result.setup_errors),
        "throughput_turns_per_s": round(len(ok) / wall, 2) if wall else None,
        "ttft_ms": summary([t.ttft_ms for t in ok if t.ttft_ms is not None]),
        "latency_ms": summary([t.latency_ms for t in ok]),
        "list_conversations_ms": summary(result.list_ms),
        "per_turn": [asdict(t) for t in result.turns] if args.per_turn else None,
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://api:8000")
    p.add_argument("--users", type=int, default=10, help="concurrent virtual users")
    p.add_argument("--turns", type=int, default=3, help="messages per user")
    p.add_argument("--ramp-s", type=float, default=0.0, help="spread user starts over this time (0 = burst)")
    p.add_argument("--think-s", type=float, default=0.0, help="pause between a user's messages")
    p.add_argument("--message", default="What is your return policy for electronics?")
    p.add_argument("--list-every", type=int, default=1, help="list conversations after every N turns")
    p.add_argument("--timeout-s", type=float, default=180.0)
    p.add_argument("--run-id", default="", help="reuse accounts from an earlier run with the same id")
    p.add_argument("--label", default="")
    p.add_argument("--per-turn", action="store_true", help="include every turn in the output")
    p.add_argument("--out", default="", help="also write the JSON report here")
    p.add_argument("--kb-dir", default="", help="upload these files as the knowledge base first")
    p.add_argument(
        "--abort-rate", type=float, default=0.0, help="share of turns where the client disconnects mid-reply"
    )
    p.add_argument(
        "--ingest-mb", type=float, default=0.0, help="upload a generated document this large meanwhile"
    )
    p.add_argument("--summary", action="store_true", help="print one line instead of the JSON report")
    p.add_argument("--admin-email", default="admin@example.com")
    p.add_argument("--admin-password-env", default="LOAD_ADMIN_PASSWORD")
    args = p.parse_args()
    report = asyncio.run(run(args))
    text = json.dumps(report, indent=2)
    if args.summary:
        t, lat, ls = report["ttft_ms"], report["latency_ms"], report["list_conversations_ms"]
        print(
            f"{report['label']}: ok {report['ok']}/{report['turns']} {report['outcomes']} "
            f"setup_errors {report['setup_errors']} thr {report['throughput_turns_per_s']}/s "
            f"ttft p50/p95 {t['p50']}/{t['p95']} total p50/p95/p99 {lat['p50']}/{lat['p95']}/{lat['p99']} "
            f"list p95 {ls['p95']} ingestion {report['ingestion']}"
        )
    else:
        print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if report["turns"] else 1


if __name__ == "__main__":
    sys.exit(main())
