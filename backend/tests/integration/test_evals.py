"""V3.5: evaluations from the admin panel: estimate, queue, cancel, worker, jobs, history, compare."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import AuditEvent, EvalRun, LlmCall
from app.evaluation import worker
from app.evaluation.history import import_results
from app.evaluation.jobs import execute
from tests.integration.conftest import TEST_DB_URL

RESULTS_DIR = Path("/docs/eval/results")
TWO = ["cod-fee", "cod-limit"]


def result_files() -> list[Path]:
    """Saved results files, without the answer batches a merged run already contains."""
    batch = re.compile(r"-(answers|tools|memory)-.*-b\d+\.json$")
    return [f for f in RESULTS_DIR.glob("*.json") if not batch.search(f.name)]


async def start(admin: httpx.AsyncClient, **body: object) -> dict:
    resp = await admin.post("/api/admin/evals", json={"kind": "retrieval", "label": "t", **body})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_estimate_shows_cost_before_anything_runs(admin: httpx.AsyncClient) -> None:
    retrieval = await admin.post(
        "/api/admin/evals/estimate", json={"kind": "retrieval", "label": "x", "case_ids": TWO}
    )
    assert retrieval.status_code == 200, retrieval.text
    est = retrieval.json()["estimate"]
    assert est["cases"] == 2 and est["llm_tokens"] == 0 and est["uses_llm"] is False
    answers = (await admin.post("/api/admin/evals/estimate", json={"kind": "answers", "label": "x"})).json()
    est = answers["estimate"]
    assert est["cases"] == 25 and est["llm_requests"] == 50 and est["batches"] == 5  # the judge subset
    assert est["llm_tokens"] == 25 * 3400 and est["share_of_daily_requests"] == 0.05
    assert answers["techniques"]["retrieval_mode"] == "hybrid"


async def test_start_queues_a_run_that_can_be_cancelled_and_deleted(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    run = await start(admin, case_ids=TWO, label="queued run")
    assert run["status"] == "queued" and run["case_count"] == 2 and run["created_by"] == "admin@example.com"
    listed = (await admin.get("/api/admin/evals")).json()["items"]
    assert [r["id"] for r in listed] == [run["id"]]
    assert (await admin.get("/api/admin/evals/worker")).json() == {"alive": False, "queued": 1, "running": 0}

    assert (await admin.delete(f"/api/admin/evals/{run['id']}")).status_code == 409  # still active
    cancelled = (await admin.post(f"/api/admin/evals/{run['id']}/cancel")).json()
    assert cancelled["status"] == "cancelled"
    assert (await admin.delete(f"/api/admin/evals/{run['id']}")).status_code == 204
    async with app.state.db.sessionmaker() as db:
        actions = set(await db.scalars(select(AuditEvent.action)))
    assert {"eval.start", "eval.cancel", "eval.delete"} <= actions
    assert (await alice.get("/api/admin/evals")).status_code == 403
    assert (await alice.post("/api/admin/evals", json={"kind": "retrieval", "label": "x"})).status_code == 403


async def test_draft_settings_are_validated_and_recorded(admin: httpx.AsyncClient) -> None:
    bad = await admin.post(
        "/api/admin/evals",
        json={
            "kind": "retrieval",
            "label": "x",
            "settings_source": "draft",
            "techniques": {"rerank_candidates": 999},
        },
    )
    assert bad.status_code == 422
    run = await start(
        admin,
        case_ids=TWO,
        settings_source="draft",
        techniques={"retrieval_mode": "vector", "evidence_budget_tokens": 1600, "not_a_setting": 1},
    )
    assert run["techniques"]["retrieval_mode"] == "vector"
    assert run["techniques"]["evidence_budget_tokens"] == 1600
    assert "not_a_setting" not in run["techniques"]
    preset = await start(admin, case_ids=TWO, settings_source="preset", preset="v2_baseline")
    assert preset["techniques"]["rerank_enabled"] is False
    unknown = await admin.post(
        "/api/admin/evals", json={"kind": "retrieval", "label": "x", "case_ids": ["nope"]}
    )
    assert unknown.status_code == 422


async def test_case_list_for_the_builtin_set(admin: httpx.AsyncClient) -> None:
    body = (await admin.get("/api/admin/evals/cases")).json()
    assert body["name"] == "Kartivo" and len(body["cases"]) == 122
    assert sum(c["judge_subset"] for c in body["cases"]) == 25
    assert "follow_up" in body["tags"]


async def test_worker_recovers_runs_left_running(app: FastAPI, admin: httpx.AsyncClient) -> None:
    run = await start(admin, case_ids=TWO)
    sm = app.state.db.sessionmaker
    claimed = await worker.claim(sm)
    assert claimed is not None and str(claimed.id) == run["id"] and claimed.status == "running"
    assert await worker.claim(sm) is None  # one job at a time; nothing else queued
    await worker.recover(sm)
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert detail["status"] == "failed" and "restarted" in detail["error"]


async def test_history_import_is_idempotent_and_skips_batches(app: FastAPI, admin: httpx.AsyncClient) -> None:
    sm = app.state.db.sessionmaker
    files = result_files()
    added = await import_results(sm, RESULTS_DIR)
    assert added == len(files) >= 8
    assert await import_results(sm, RESULTS_DIR) == 0
    async with sm() as db:
        names = set(await db.scalars(select(EvalRun.imported_from)))
    assert "20261129-164800-baseline-v2-vector.json" in names
    assert not any("-v3-b" in n for n in names)  # batch files are inside the merged run
    items = (await admin.get("/api/admin/evals")).json()["items"]
    baseline = next(r for r in items if r["label"] == "baseline-v2-vector")
    assert baseline["metrics"]["hit@5"] == pytest.approx(0.830, abs=0.001)
    assert (
        baseline["techniques"]["retrieval_mode"] == "vector"
        and baseline["techniques"]["rerank_enabled"] is False
    )
    final = next(r for r in items if r["label"] == "v3-final")
    cmp = (await admin.get(f"/api/admin/evals/compare?a={baseline['id']}&b={final['id']}")).json()
    rows = {m["metric"]: m for m in cmp["metrics"]}
    assert rows["mrr"]["delta"] > 0 and rows["hit@5"]["better"] is True
    assert {"setting": "retrieval_mode", "a": "vector", "b": "hybrid"} in cmp["config_diff"]
    exported = await admin.get(f"/api/admin/evals/{final['id']}/export")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]


async def test_a_retrieval_job_runs_end_to_end(app: FastAPI, admin: httpx.AsyncClient) -> None:
    """The worker's job process, in-process: real ingestion and search on Kartivo (no LLM)."""
    run = await start(admin, case_ids=TWO, label="two cases")
    claimed = await worker.claim(app.state.db.sessionmaker)
    assert claimed is not None
    assert await execute(claimed.id, database_url=TEST_DB_URL) == 0
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert detail["status"] == "succeeded", detail["error"]
    result = detail["result"]
    assert sorted(c["id"] for c in result["cases"]) == ["cod-fee", "cod-limit"]  # dataset order
    assert result["summary"]["answerable"] == 2 and result["config"]["retrieval_mode"] == "hybrid"
    assert detail["metrics"]["hit@5"] is not None and detail["progress"] == {"phase": "done"}
    assert result["index"]["documents"] == 20

    # Compared with the full imported V3 run: only the 2 shared questions count, on both sides.
    await import_results(app.state.db.sessionmaker, RESULTS_DIR)
    items = (await admin.get("/api/admin/evals")).json()["items"]
    final = next(r for r in items if r["label"] == "v3-final")
    cmp = (await admin.get(f"/api/admin/evals/compare?a={final['id']}&b={run['id']}")).json()
    assert cmp["same_cases"] is False and cmp["compared_cases"] == 2
    hit5 = next(m for m in cmp["metrics"] if m["metric"] == "hit@5")
    assert hit5["old"] in (0.0, 0.5, 1.0)  # recomputed on 2 questions, not the 122-question 0.902


async def test_an_answers_job_runs_with_the_fake_provider_and_records_eval_usage(
    app: FastAPI, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER", "fake")
    resp = await admin.post(
        "/api/admin/evals", json={"kind": "answers", "label": "fake answers", "case_ids": TWO}
    )
    run = resp.json()
    claimed = await worker.claim(app.state.db.sessionmaker)
    assert claimed is not None
    assert await execute(claimed.id, batch=0, database_url=TEST_DB_URL) == 0
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert detail["status"] == "succeeded", detail["error"]
    assert detail["metrics"]["faithfulness"] == 1.0 and detail["result"]["summary"]["cases_judged"] == 2
    assert detail["tokens_used"] > 0
    async with app.state.db.sessionmaker() as db:
        calls = list(await db.scalars(select(LlmCall).where(LlmCall.kind == "eval")))
    assert len(calls) == 1 and calls[0].total_tokens == detail["tokens_used"]
