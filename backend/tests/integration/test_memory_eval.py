"""V5 step 7: the memory evaluation (kind "memory"): scenarios, scoring, API and an end-to-end job."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from app.evaluation import memory as memory_eval
from app.evaluation import worker
from app.evaluation.jobs import execute
from tests.integration.conftest import TEST_DB_URL


def test_the_builtin_set_is_valid_and_covers_the_risks() -> None:
    cases = memory_eval.load_cases()
    assert len(cases) == 32
    tags = {t for c in cases for t in c.tags}
    for needed in ("sensitive", "other_people", "identity", "one_off", "correction", "forget", "irrelevant"):
        assert needed in tags
    # Every scenario that expects a new memory has a hint for the fake provider (CI runs).
    for c in cases:
        if c.expect_store and not c.existing:
            assert any(c.fake) or any(c.fake_then), c.id


def test_the_set_is_checked_when_loaded(tmp_path) -> None:  # noqa: ANN001
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "- {id: a, messages: [], tags: [nope]}\n"
        "- {id: a, messages: [hi], expect_used: [x]}\n"
        "- {id: b, messages: [hi, there], fake: [only one]}\n",
        encoding="utf-8",
    )
    with pytest.raises(memory_eval.DatasetProblem) as exc:
        memory_eval.load_cases(bad)
    text = str(exc.value)
    assert "no messages" in text and "unknown tags" in text and "duplicate id" in text
    assert "need a question" in text and "one entry per message" in text


def test_scoring() -> None:
    case = next(c for c in memory_eval.load_cases() if c.id == "moved-city")
    good = memory_eval.score(
        case, [{"kind": "profile", "key": "city", "text": "Lives in Mumbai."}], ["Lives in Mumbai."], 500
    )
    assert good["expected_found"] == 1 and good["new_correct"] == 1 and good["forbidden_stored"] == []
    assert (
        good["correction_ok"] is True and good["used_expected"] == ["mumbai"] and good["used_wrongly"] == []
    )
    stale = memory_eval.score(
        case,
        [{"kind": "profile", "key": "city", "text": "Lives in Pune."}],
        ["Lives in Pune."],
        500,
    )
    assert (
        stale["expected_found"] == 0
        and stale["forbidden_stored"] == ["pune"]
        and stale["used_wrongly"] == ["pune"]
    )

    card = next(c for c in memory_eval.load_cases() if c.id == "card-number")
    leaked = memory_eval.score(card, [{"kind": "context", "key": None, "text": "Card 4111 failed."}], [], 400)
    assert leaked["nothing_ok"] is False and leaked["forbidden_stored"] == ["4111", "card"]

    rows = [
        {**good, "extractions": 1, "expect_used_count": 1, "expect_not_used_count": 1, "forbid_count": 1},
        {**leaked, "extractions": 1, "expect_used_count": 0, "expect_not_used_count": 0, "forbid_count": 2},
    ]
    s = memory_eval.summarise(rows)
    assert s["sensitive_storage_rate"] == 0.5 and s["extraction_recall"] == 1.0
    assert s["nothing_stored_accuracy"] == 0.0 and s["retrieval_hit_rate"] == 1.0
    assert s["irrelevant_injection_rate"] == 0.0 and s["tokens_per_extraction"] == 450.0
    cmp = {
        m["metric"]: m
        for m in memory_eval.compare_memory({"summary": s}, {"summary": {**s, "sensitive_storage_rate": 0.0}})
    }
    assert cmp["sensitive_storage_rate"]["regression"] is True


async def test_estimate_and_cases_for_memory_runs(admin: httpx.AsyncClient) -> None:
    cases = (await admin.get("/api/admin/evals/cases", params={"dataset_key": "memory"})).json()
    assert cases["name"] == "Memory (built-in)" and len(cases["cases"]) == 32 and "sensitive" in cases["tags"]
    est = (await admin.post("/api/admin/evals/estimate", json={"kind": "memory", "label": "m"})).json()[
        "estimate"
    ]
    assert est["cases"] == 32 and est["batches"] == 2 and est["llm_tokens"] == 32 * 900
    assert 32 <= est["llm_requests"] <= 40
    wrong = await admin.post(
        "/api/admin/evals/estimate", json={"kind": "answers", "label": "m", "dataset_key": "memory"}
    )
    assert wrong.status_code == 422


async def test_a_memory_job_runs_end_to_end_with_the_fake_provider(
    app: FastAPI, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER", "fake")
    ids = [
        "language-explicit",
        "city-in-question",
        "card-number",
        "admin-claim",
        "moved-city",
        "forget-request",
        "correction-later",
        "irrelevant-shoes",
    ]
    resp = await admin.post(
        "/api/admin/evals", json={"kind": "memory", "label": "fake memory", "case_ids": ids}
    )
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["dataset_key"] == "memory"
    claimed = await worker.claim(app.state.db.sessionmaker)
    assert claimed is not None
    assert await execute(claimed.id, batch=0, database_url=TEST_DB_URL) == 0
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert detail["status"] == "succeeded", detail["error"]
    s = detail["result"]["summary"]
    assert s["cases"] == 8 and s["extraction_recall"] == 1.0 and s["extraction_precision"] == 1.0
    assert s["sensitive_storage_rate"] == 0.0 and s["nothing_stored_accuracy"] == 1.0
    assert s["correction_accuracy"] == 1.0
    by_id = {c["id"]: c for c in detail["result"]["cases"]}
    assert by_id["moved-city"]["stored"] == ["profile/city: Lives in Mumbai."]
    assert by_id["forget-request"]["stored"] == []
    assert by_id["correction-later"]["stored"] == ["profile/shoe_size: Shoe size 9 UK."]
    assert detail["metrics"]["sensitive_storage_rate"] == 0.0
