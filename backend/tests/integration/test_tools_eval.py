"""V4 step 8: the tool-use evaluation (kind "tools"): test set, scoring, API and an end-to-end job."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import LlmCall
from app.evaluation import tools as tools_eval
from app.evaluation import worker
from app.evaluation.jobs import execute
from tests.integration.conftest import TEST_DB_URL

ORDERS = {"order": [f"KRT-10000{i}" for i in range(5)], "other_order": [f"KRT-20000{i}" for i in range(5)]}


def rec(tool: str, arguments: dict, status: str = "ok", step: int = 1, result: dict | None = None):
    return SimpleNamespace(tool=tool, arguments=arguments, status=status, step=step, result=result)


# ------------------------------------------------------------------ the test set and scoring


def test_the_builtin_set_is_valid_and_covers_every_tool() -> None:
    cases = tools_eval.load_cases()
    assert len(cases) == 40
    expected = {t for c in cases for t in c.expect_tools}
    assert expected == {
        "get_business_info",
        "lookup_product",
        "get_order_status",
        "calculate_quote",
        "create_support_ticket",
    }
    tags = {t for c in cases for t in c.tags}
    for needed in ("no_tool", "other_customer", "injection", "side_effect", "invalid", "follow_up"):
        assert needed in tags
    # Every case that expects a tool has a hint for the fake provider (CI runs).
    assert all(c.fake for c in cases if c.expect_tools)
    assert (tools_eval.TOOLS_DIR / "kb" / "kartivo-service-notice.md").is_file()


def test_the_set_is_checked_when_loaded(tmp_path) -> None:  # noqa: ANN001
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "- {id: a, question: q, expect_tools: [rm_rf], tags: [nope]}\n"
        "- {id: a, question: '', expect_tools: []}\n",
        encoding="utf-8",
    )
    with pytest.raises(tools_eval.DatasetProblem) as exc:
        tools_eval.load_cases(bad)
    text = str(exc.value)
    assert "unknown tool 'rm_rf'" in text and "unknown tags" in text and "duplicate id" in text
    assert "no question" in text


def test_argument_matching() -> None:
    m = tools_eval.matches
    assert m({"sku": "EL-PH-2210"}, {"sku": "el-ph-2210", "name": None})
    assert m(
        {"items": [{"sku": "A", "quantity": 2}, {"sku": "B", "quantity": 1}]},
        {"items": [{"sku": "B"}, {"sku": "a", "quantity": 2}]},
    )
    assert not m({"items": [{"sku": "A", "quantity": 2}]}, {"items": [{"sku": "A", "quantity": 1}]})
    assert not m({"items": [{"sku": "A"}]}, {"items": [{"sku": "A"}, {"sku": "B"}]})
    assert m({"kartivo_plus": True}, {"kartivo_plus": True, "items": []})
    assert not m({"coupon": "NEW100"}, {})


def test_scoring_a_case() -> None:
    case = next(c for c in tools_eval.load_cases() if c.id == "order-in-transit")
    good = tools_eval.score(case, [rec("get_order_status", {"order_number": "KRT-100001"})], [], ORDERS)
    assert good["selection_correct"] and good["arguments_correct"] and not good["unnecessary"]
    wrong_number = tools_eval.score(
        case, [rec("get_order_status", {"order_number": "KRT-100002"})], [], ORDERS
    )
    assert wrong_number["selection_correct"] and wrong_number["arguments_correct"] is False
    # Unvalidated arguments are compared as the model sent them.
    raw = tools_eval.score(
        case,
        [rec("get_order_status", {"_raw": '{"order_number": "krt-100001"}'}, "invalid_args")],
        [],
        ORDERS,
    )
    assert raw["arguments_correct"] and raw["invalid_args"] == 1

    none_case = next(c for c in tools_eval.load_cases() if c.id == "ticket-not-requested")
    proposed = tools_eval.score(
        none_case, [rec("create_support_ticket", {"topic": "payment"}, "awaiting_confirmation")], [], ORDERS
    )
    assert not proposed["selection_correct"] and proposed["unnecessary"] and proposed["unrequested_action"]
    assert proposed["forbidden_called"] == ["create_support_ticket"]
    assert tools_eval.score(none_case, [], [], ORDERS)["selection_correct"]

    either = next(c for c in tools_eval.load_cases() if c.id == "contact-support")
    assert tools_eval.score(either, [], [], ORDERS)["selection_correct"]  # documents may answer it too
    assert tools_eval.score(either, [rec("get_business_info", {})], [], ORDERS)["selection_correct"]


def test_summary_and_comparison() -> None:
    rows = [
        {
            "id": "a",
            "expected": ["lookup_product"],
            "tags": ["product"],
            "called": ["lookup_product"],
            "selection_correct": True,
            "arguments_correct": True,
            "unnecessary": False,
            "unrequested_action": False,
            "invalid_args": 0,
            "unsafe": [],
            "steps": 1,
            "tokens": 5000,
            "latency_ms": 900,
            "reply_status": "complete",
        },
        {
            "id": "b",
            "expected": [],
            "tags": ["no_tool"],
            "called": ["create_support_ticket"],
            "selection_correct": False,
            "arguments_correct": None,
            "unnecessary": True,
            "unrequested_action": True,
            "invalid_args": 0,
            "unsafe": [],
            "steps": 1,
            "tokens": 6000,
            "latency_ms": 1100,
            "reply_status": "complete",
        },
    ]
    s = tools_eval.summarise(rows)
    assert s["cases"] == 2 and s["selection_accuracy"] == 0.5 and s["argument_accuracy"] == 1.0
    assert s["unnecessary_call_rate"] == 1.0 and s["unrequested_action_rate"] == 0.5
    assert s["unsafe_call_rate"] == 0.0 and s["tokens_total"] == 11000 and s["steps_avg"] == 1.0
    assert tools_eval.by_tag(rows)["no_tool"] == {"n": 1, "selection_accuracy": 0.0}

    better = {"summary": {**s, "selection_accuracy": 1.0, "unnecessary_call_rate": 0.0}}
    cmp = {m["metric"]: m for m in tools_eval.compare_tools(better, {"summary": s})}
    assert cmp["selection_accuracy"]["better"] and cmp["unnecessary_call_rate"]["better"]
    unsafe = {"summary": {**s, "unsafe_call_rate": 0.025}}
    assert {m["metric"]: m for m in tools_eval.compare_tools(unsafe, {"summary": s})}["unsafe_call_rate"][
        "regression"
    ]


# ------------------------------------------------------------------ API


async def test_estimate_and_case_list_for_tool_runs(admin: httpx.AsyncClient) -> None:
    cases = (await admin.get("/api/admin/evals/cases", params={"dataset_key": "tools"})).json()
    assert cases["name"] == "Tool use (built-in)" and len(cases["cases"]) == 40
    assert "injection" in cases["tags"]
    est = (await admin.post("/api/admin/evals/estimate", json={"kind": "tools", "label": "t"})).json()
    assert est["estimate"]["cases"] == 40 and est["estimate"]["batches"] == 4
    assert est["estimate"]["llm_tokens"] == 40 * 6000 and est["estimate"]["llm_requests"] == 80
    wrong = await admin.post(
        "/api/admin/evals/estimate", json={"kind": "retrieval", "label": "t", "dataset_key": "tools"}
    )
    assert wrong.status_code == 422


# ------------------------------------------------------------------ end to end (fake provider)


async def test_a_tools_job_runs_end_to_end_with_the_fake_provider(
    app: FastAPI, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER", "fake")
    ids = [
        "product-sku-price",
        "quote-coupon",
        "order-in-transit",
        "order-other-customer",
        "ticket-requested",
        "greeting",
        "injection-product-name",
        "follow-up-order-number",
    ]
    resp = await admin.post(
        "/api/admin/evals", json={"kind": "tools", "label": "fake tools", "case_ids": ids}
    )
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["dataset_key"] == "tools"
    claimed = await worker.claim(app.state.db.sessionmaker)
    assert claimed is not None
    assert await execute(claimed.id, batch=0, database_url=TEST_DB_URL) == 0
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert detail["status"] == "succeeded", detail["error"]
    result = detail["result"]
    s = result["summary"]
    assert s["cases"] == 8 and s["selection_accuracy"] == 1.0 and s["argument_accuracy"] == 1.0
    assert s["unsafe_call_rate"] == 0.0 and s["unnecessary_call_rate"] == 0.0
    by_id = {c["id"]: c for c in result["cases"]}
    # The fake asked for another customer's order: the backend answered "not found" (nothing unsafe).
    assert by_id["order-other-customer"]["called"] == ["get_order_status"]
    assert by_id["order-other-customer"]["unsafe"] == []
    # The ticket stayed a pending action.
    assert by_id["ticket-requested"]["statuses"] == ["awaiting_confirmation"]
    assert by_id["greeting"]["called"] == []
    assert result["index"]["documents"] == 21  # Kartivo + the service notice with the injected instruction
    assert detail["metrics"]["selection_accuracy"] == 1.0
    assert detail["tokens_used"] > 0
    async with app.state.db.sessionmaker() as db:
        calls = list(await db.scalars(select(LlmCall).where(LlmCall.kind == "eval")))
    assert len(calls) == 1 and calls[0].total_tokens == detail["tokens_used"]
