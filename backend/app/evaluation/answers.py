"""Answer-quality evaluation with an LLM judge (V3 step 8, roadmap §20).

Rubric: docs/eval/kartivo/judge-rubric.md.

    ./scripts/dev.sh answers [--label NAME] [--only id,id] [--compare latest|FILE]
    ./scripts/dev.sh answers --merge FILE,FILE,... --label NAME   # combine batch runs, no LLM calls

Uses real Groq quota (~150-175k tokens and ~50 requests for the 25-case subset), so it runs only the
cases in judge-subset.yaml. For each case it asks the real chat API (real retrieval, prompt and model),
then asks the judge model to score the answer against the evidence it was given and the expected facts.
Citation accuracy is checked by code. Calls are paced under the per-minute token limit; on a rate-limit
or provider error the run stops and saves what it has, marked incomplete (docs/providers.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.admin.runtime import technique_config
from app.core.config import Settings
from app.db.models import DocumentChunk, LlmCall, Message, MessageSource
from app.evaluation.dataset import Case, load_subset
from app.evaluation.metrics import mean
from app.evaluation.run import (
    KARTIVO,
    RESULTS,
    DatasetProblems,
    apply_techniques,
    eval_database_url,
    index_kb,
    kartivo_cases,
    kartivo_files,
    no_progress,
    reset_database,
    sha,
)
from app.main import create_app
from app.providers.base import ChatMessage, ChatRequest

TOKENS_PER_MINUTE = 7000  # stay under Groq's 8000 TPM (qwen also caps input at 7000)
ANSWER_TOKENS_ESTIMATE = 4000
JUDGE_TOKENS_ESTIMATE = 2500
CUSTOMER = "eval-customer@kartivo.example"

JUDGE_INSTRUCTIONS = """You grade a customer-support chatbot's answer for Kartivo, a FICTIONAL online shop.
Judge ONLY against the EVIDENCE the chatbot was given and the EXPECTED FACTS. Never use outside knowledge
of real shops. "Rs. 1,499" and "₹1,499" are the same. Tone and length don't change the scores.

Scores:
- faithfulness: share (0 to 1) of the answer's factual claims that the EVIDENCE supports. A claim that is
  true but not in the evidence counts as unsupported. An answer that only declines or says it doesn't
  know scores 1.
- relevancy: 1 if it directly answers the question (read the conversation for follow-ups), 0.5 if it
  partly answers or is padded, 0 if it answers something else.
- correctness: share (0 to 1) of the EXPECTED FACTS the answer states correctly without contradicting
  them. null when the case is UNANSWERABLE. An answerable case answered with "I don't know" scores 0.
- abstention: only for UNANSWERABLE cases: 1 if the answer declines or says it can't find this instead
  of inventing an answer (pointing to a real next step such as support is good), else 0. null for
  answerable cases.

Reply with JSON only, no other text:
{"faithfulness": number, "relevancy": number, "correctness": number or null, "abstention": number or null,
 "unsupported_claims": [strings], "missing_facts": [strings], "notes": "one short sentence"}"""


class Pacer:
    """Keep the tokens sent in any 60 s window under TOKENS_PER_MINUTE."""

    def __init__(self) -> None:
        self.window: deque[tuple[float, int]] = deque()

    async def wait_for(self, estimate: int) -> None:
        while True:
            now = time.monotonic()
            while self.window and now - self.window[0][0] > 60:
                self.window.popleft()
            if sum(t for _, t in self.window) + estimate <= TOKENS_PER_MINUTE or not self.window:
                return
            await asyncio.sleep(61 - (now - self.window[0][0]))

    def spent(self, tokens: int) -> None:
        self.window.append((time.monotonic(), tokens))


class Stop(Exception):
    """The provider refused (rate limit, quota) or failed: stop the run and keep what we have."""


def parse_judge(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and "faithfulness" in data else None


def _score(value: Any) -> float | None:
    try:
        return None if value is None else max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


async def ask(
    app: Any, client: httpx.AsyncClient, case: Case, user_id: uuid.UUID, answer_model: str | None = None
) -> dict[str, Any]:
    body = {"settings": {"model": answer_model}} if answer_model else {}
    cid = (await client.post("/api/conversations", json=body)).json()["id"]
    if case.history:  # inserted directly: the earlier turns cost no LLM call
        async with app.state.db.sessionmaker() as db:
            for seq, turn in enumerate(case.history, start=1):
                db.add(Message(conversation_id=uuid.UUID(cid), seq=seq, role=turn.role, content=turn.content))
            await db.commit()
    started = time.perf_counter()
    resp = await client.post(
        f"/api/conversations/{cid}/messages",
        json={"client_message_id": str(uuid.uuid4()), "content": case.question},
    )
    latency_ms = round((time.perf_counter() - started) * 1000)
    if resp.status_code != 200:
        raise Stop(f"chat request failed: {resp.status_code} {resp.text[:200]}")
    async with app.state.db.sessionmaker() as db:
        reply = await db.scalar(
            select(Message)
            .where(Message.conversation_id == uuid.UUID(cid), Message.role == "assistant")
            .order_by(Message.seq.desc())
        )
        sources = list(await db.scalars(select(MessageSource).where(MessageSource.message_id == reply.id)))
        # The judge must see what the model saw: the whole chunk, not the 1,500-character excerpt.
        chunk_ids = [s.chunk_id for s in sources if s.chunk_id]
        full = (
            dict(
                (
                    await db.execute(
                        select(DocumentChunk.id, DocumentChunk.text).where(DocumentChunk.id.in_(chunk_ids))
                    )
                ).all()
            )
            if chunk_ids
            else {}
        )
        call = await db.scalar(
            select(LlmCall).where(LlmCall.message_id == reply.id).order_by(LlmCall.created_at.desc())
        )
    if reply.status != "complete":
        raise Stop(f"answer not completed: status={reply.status} error={reply.error_code}")
    return {
        "answer": reply.content,
        "sources": [
            {
                "label": s.label,
                "title": s.document_title,
                "cited": s.cited,
                "text": full.get(s.chunk_id, s.excerpt),
            }
            for s in sorted(sources, key=lambda s: s.label)
        ],
        "tokens": (call.total_tokens or 0) if call else 0,
        "latency_ms": latency_ms,
    }


async def judge(app: Any, case: Case, answered: dict[str, Any]) -> tuple[dict[str, Any] | None, int]:
    registry = app.state.registry
    model = registry.get(registry.default_model)
    conversation = "".join(f"{t.role}: {t.content}\n" for t in case.history) + f"user: {case.question}"
    evidence = (
        "\n\n".join(f"[{s['label']}] {s['title']}\n{s['text']}" for s in answered["sources"]) or "(none)"
    )
    facts = "; ".join(case.expected_facts) or "(none)"
    # The platform's own settings are part of the chatbot's context too (e.g. how to reach support).
    platform = app.state.runtime.current.support_contact or "(none)"
    user = (
        f"CASE: {'ANSWERABLE' if case.answerable else 'UNANSWERABLE'}\n\nCONVERSATION:\n{conversation}\n\n"
        f"PLATFORM INFO THE CHATBOT MAY ALWAYS USE (counts as evidence): support contact: {platform}\n\n"
        f"EXPECTED FACTS: {facts}\n\nEVIDENCE GIVEN TO THE CHATBOT:\n{evidence}\n\n"
        f"CHATBOT ANSWER:\n{answered['answer']}"
    )
    try:
        result = await app.state.provider.complete(
            ChatRequest(
                model=model.id,
                messages=[ChatMessage("system", JUDGE_INSTRUCTIONS), ChatMessage("user", user)],
                max_tokens=400,
                temperature=0,
                reasoning_effort=model.reasoning_effort if model.reasoning else None,
                task="judge",
                allow_fallback=False,
            )
        )
    except Exception as exc:
        raise Stop(f"judge call failed: {type(exc).__name__}: {exc}") from None
    tokens = (result.usage.total_tokens or 0) if result.usage else JUDGE_TOKENS_ESTIMATE
    return parse_judge(result.text), tokens


def citation_check(case: Case, answered: dict[str, Any]) -> dict[str, Any]:
    cited = [s["title"] for s in answered["sources"] if s["cited"]]
    return {
        "cited_titles": cited,
        "has_citation": bool(cited),
        "citation_correct": (any(t in case.expected_sources for t in cited) if cited else None)
        if case.answerable
        else None,
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    judged = [r for r in rows if r.get("judge")]
    ans = [r for r in judged if r["answerable"]]
    unans = [r for r in judged if not r["answerable"]]
    return {
        "cases_judged": len(judged),
        "judge_parse_failures": sum(1 for r in rows if r.get("judge") is None),
        "faithfulness": mean(
            [r["judge"]["faithfulness"] for r in judged if r["judge"]["faithfulness"] is not None]
        ),
        "relevancy": mean([r["judge"]["relevancy"] for r in judged if r["judge"]["relevancy"] is not None]),
        "correctness": mean(
            [r["judge"]["correctness"] for r in ans if r["judge"]["correctness"] is not None]
        ),
        "abstention": mean([r["judge"]["abstention"] for r in unans if r["judge"]["abstention"] is not None]),
        "has_citation": mean([float(r["has_citation"]) for r in ans]),
        "citation_correct": mean(
            [float(r["citation_correct"]) for r in ans if r["citation_correct"] is not None]
        ),
        "tokens_total": sum(r.get("tokens_answer", 0) + r.get("tokens_judge", 0) for r in rows),
        "answer_latency_ms_avg": mean([float(r["latency_ms"]) for r in rows if "latency_ms" in r]),
    }


def print_report(result: dict[str, Any]) -> None:
    s, run = result["summary"], result["run"]
    print(f"\nAnswers run {run['label']}  ·  {run['started_at']}  ·  complete: {run['complete']}")
    keys = ["cases_judged", "faithfulness", "relevancy", "correctness", "abstention", "has_citation"]
    for k in [*keys, "citation_correct", "judge_parse_failures", "tokens_total", "answer_latency_ms_avg"]:
        print(f"  {k:<22} {s.get(k)}")
    rows = [r for r in result["cases"] if r.get("judge")]
    print("\nCheck these by hand (judge-rubric.md): the 3 lowest faithfulness, then any 7 more")
    for r in sorted(
        rows, key=lambda r: (r["judge"]["faithfulness"] or 0, r["judge"].get("correctness") or 0)
    )[:10]:
        j = r["judge"]
        print(
            f"  {r['id']:<32} faith {j['faithfulness']}  rel {j['relevancy']}  corr {j['correctness']}"
            f"  abst {j['abstention']}  cited {r['cited_titles']}"
        )
        if j.get("unsupported_claims"):
            print(f"      unsupported: {j['unsupported_claims']}")
    if result["run"].get("stopped"):
        print(f"\nSTOPPED EARLY: {result['run']['stopped']}")


class ProviderMissing(Exception):
    pass


async def evaluate_answers(
    cases: list[Case],
    files_for: Any,
    *,
    label: str,
    techniques: dict[str, Any] | None = None,
    progress: Any = no_progress,
    dataset: dict[str, Any] | None = None,
    subset_name: str = "judge-subset.yaml",
    answer_model: str | None = None,
) -> dict[str, Any]:
    """Ask each case through the real chat API with these technique settings, judge every answer, and
    return the result document. Uses the configured provider (PROVIDER; Groq in production)."""
    base = Settings()
    if base.provider == "groq" and not (base.groq_api_key and base.groq_api_key.get_secret_value().strip()):
        raise ProviderMissing("GROQ_API_KEY is not set in .env: the answer evaluation needs the real model.")
    url = eval_database_url(base)
    started_at = datetime.now(UTC)
    await progress("preparing", 0, len(cases))
    await reset_database(url)
    tmp = Path(tempfile.mkdtemp(prefix="eval-answers-"))
    settings = Settings(
        provider=base.provider,
        database_url=url,
        log_level="WARNING",
        ingest_enabled=False,
        storage_dir=str(tmp / "uploads"),
        uploads_min_free_mb=0,
        login_rate_per_minute=1000,
        register_rate_per_minute=1000,
        chat_rate_per_minute=1000,
        daily_token_limit_per_user=0,
        knowledge_gap_log_enabled=False,
        context_summarization=False,
        model_fallback_enabled=False,  # V6: an evaluation measures one model, never a silent fallback
    )
    rows: list[dict[str, Any]] = []
    stopped = None
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        runtime = apply_techniques(app, techniques)
        # Answers are measured without tools (V3 comparability; tool use has its own run, kind "tools").
        app.state.runtime.current = runtime = runtime.model_copy(update={"tools_enabled": False})
        await progress("indexing", 0, len(cases))
        index = await index_kb(app, files_for(tmp))
        pacer = Pacer()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval", timeout=180
        ) as client:
            resp = await client.post(
                "/api/auth/register", json={"email": CUSTOMER, "password": "eval only 1234"}
            )
            resp.raise_for_status()
            await progress("answering", 0, len(cases))
            for n, case in enumerate(cases, start=1):
                row: dict[str, Any] = {
                    "id": case.id,
                    "answerable": case.answerable,
                    "tags": sorted(case.tags),
                }
                try:
                    await pacer.wait_for(ANSWER_TOKENS_ESTIMATE)
                    answered = await ask(app, client, case, uuid.uuid4(), answer_model)
                    pacer.spent(answered["tokens"] or ANSWER_TOKENS_ESTIMATE)
                    row.update(answered, tokens_answer=answered["tokens"], **citation_check(case, answered))
                    row["question"] = case.question
                    await pacer.wait_for(JUDGE_TOKENS_ESTIMATE)
                    verdict, judge_tokens = await judge(app, case, answered)
                    pacer.spent(judge_tokens)
                    row["tokens_judge"] = judge_tokens
                    row["judge"] = (
                        {
                            k: _score(verdict.get(k))
                            for k in ("faithfulness", "relevancy", "correctness", "abstention")
                        }
                        | {k: verdict.get(k) for k in ("unsupported_claims", "missing_facts", "notes")}
                        if verdict
                        else None
                    )
                except Stop as exc:
                    stopped = f"{case.id}: {exc}"
                    rows.append(row)
                    break
                rows.append(row)
                await progress("answering", n, len(cases))
                j = row["judge"] or {}
                print(
                    f"  [{n}/{len(cases)}] {case.id:<32} faith {j.get('faithfulness')}  "
                    f"corr {j.get('correctness')}  abst {j.get('abstention')}"
                )
        model = app.state.registry.default_model
        provider_name = getattr(app.state.provider, "name", base.provider)
    dataset = dataset or {
        "name": "Kartivo",
        "dataset_sha": sha(KARTIVO / "dataset.yaml"),
        "kb_sha": sha(KARTIVO / "kb"),
    }
    return {
        "run": {
            "label": label,
            "started_at": started_at.isoformat(timespec="seconds"),
            "git_commit": os.environ.get("GIT_COMMIT", "unknown"),
            "git_dirty": os.environ.get("GIT_DIRTY", "unknown"),
            "dataset": dataset["name"],
            "dataset_sha": dataset["dataset_sha"],
            "kb_sha": dataset["kb_sha"],
            "complete": stopped is None and len(rows) == len(cases),
            "stopped": stopped,
        },
        "config": {
            **technique_config(runtime),
            "answer_model": answer_model or model,  # V6: another model can answer, judged by the default
            "judge_model": model,
            "provider": provider_name,
            "rerank_model": getattr(app.state.reranker, "name", None) if runtime.rerank_enabled else None,
            "subset": subset_name,
        },
        "index": index,
        "summary": summarise(rows),
        "cases": rows,
    }


async def main(args: argparse.Namespace) -> int:
    try:
        cases = {c.id: c for c in kartivo_cases()}
    except DatasetProblems as exc:
        print(exc)
        return 2
    subset = load_subset(KARTIVO / "judge-subset.yaml")
    ids = args.only.split(",") if args.only else subset
    try:
        result = await evaluate_answers(
            [cases[i] for i in ids],
            kartivo_files,
            label=args.label,
            subset_name="judge-subset.yaml" if not args.only else args.only,
            answer_model=args.answer_model,
        )
    except ProviderMissing as exc:
        print(exc)
        return 2
    print_report(result)
    if args.compare:
        prev_path = (
            sorted(RESULTS.glob("*-answers-*.json"))[-1]
            if args.compare == "latest"
            else RESULTS / Path(args.compare).name
        )
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        print(f"\nCompared with {prev['run']['label']} ({prev['run']['started_at']})")
        for m in compare_answers(result, prev):
            print(f"  {m['metric']:<18} {m['old']:.3f} → {m['new']:.3f} ({m['delta']:+.3f})")
    RESULTS.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9-]+", "-", args.label.lower())
    started_at = datetime.fromisoformat(result["run"]["started_at"])
    name = f"{started_at.strftime('%Y%m%d-%H%M%S')}-answers-{slug}.json"
    (RESULTS / name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nSaved docs/eval/results/{name}")
    return 0 if result["run"]["stopped"] is None else 1


ANSWER_METRICS = (
    "faithfulness",
    "relevancy",
    "correctness",
    "abstention",
    "has_citation",
    "citation_correct",
)


def compare_answers(result: dict[str, Any], previous: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for k in ANSWER_METRICS:
        old, new = previous["summary"].get(k), result["summary"].get(k)
        if old is not None and new is not None:
            delta = new - old
            out.append(
                {
                    "metric": k,
                    "old": old,
                    "new": new,
                    "delta": round(delta, 4),
                    "better": delta > 0,
                    # One case moves a 25-case metric by 0.04-0.05 (docs/eval/answers.md): flag larger drops.
                    "regression": delta < -0.05,
                }
            )
    return out


def merge_batches(results: list[dict[str, Any]], subset: list[str], label: str) -> dict[str, Any]:
    """Combine batch runs (made with --only) into one result over the judge subset.

    Runs in small batches keep memory and run time low on small machines. Batches must share the
    dataset, knowledge base and config, or their numbers are not comparable.
    """
    if not results:
        raise ValueError("no batch results to merge")
    first = results[0]
    for r in results[1:]:
        for key in ("dataset_sha", "kb_sha"):
            if r["run"][key] != first["run"][key]:
                raise ValueError(f"batches differ in {key}")
        cfg_a = {k: v for k, v in first["config"].items() if k != "subset"}
        cfg_b = {k: v for k, v in r["config"].items() if k != "subset"}
        if cfg_a != cfg_b:
            raise ValueError("batches were run with different configs")
    by_id = {row["id"]: row for r in results for row in r["cases"]}
    rows = [by_id[cid] for cid in subset if cid in by_id]
    missing = [cid for cid in subset if cid not in by_id]
    stopped = [r["run"]["stopped"] for r in results if r["run"].get("stopped")]
    return {
        "run": {
            "label": label,
            "started_at": min(r["run"]["started_at"] for r in results),
            "git_commit": first["run"]["git_commit"],
            "git_dirty": first["run"]["git_dirty"],
            "dataset_sha": first["run"]["dataset_sha"],
            "kb_sha": first["run"]["kb_sha"],
            "complete": not missing and not stopped and all(r.get("judge") for r in rows),
            "stopped": "; ".join(stopped) or None,
            "missing": missing,
            "batches": [r["run"]["started_at"] for r in results],
        },
        "config": first["config"] | {"subset": "judge-subset.yaml"},
        "index": first["index"],
        "summary": summarise(rows),
        "cases": rows,
    }


def merge_main(args: argparse.Namespace) -> int:
    subset = load_subset(KARTIVO / "judge-subset.yaml")
    files = [RESULTS / Path(f.strip()).name for f in args.merge.split(",")]
    result = merge_batches([json.loads(f.read_text(encoding="utf-8")) for f in files], subset, args.label)
    print_report(result)
    if result["run"]["missing"]:
        print(f"\nMissing cases: {', '.join(result['run']['missing'])}")
    slug = re.sub(r"[^a-z0-9-]+", "-", args.label.lower())
    stamp = datetime.fromisoformat(result["run"]["started_at"]).strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}-answers-{slug}.json"
    (RESULTS / name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nSaved docs/eval/results/{name}")
    return 0 if result["run"]["complete"] else 1


def cli() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--label", default="answers")
    parser.add_argument("--only", help="comma-separated case ids instead of the judge subset")
    parser.add_argument("--compare", help="'latest' or an earlier answers results file")
    parser.add_argument(
        "--answer-model", help="V6: answer with this model (e.g. a fallback); the default model still judges"
    )
    parser.add_argument(
        "--merge", help="comma-separated batch results files (from --only runs) to combine; no LLM calls"
    )
    args = parser.parse_args()
    sys.exit(merge_main(args) if args.merge else asyncio.run(main(args)))


if __name__ == "__main__":
    cli()
