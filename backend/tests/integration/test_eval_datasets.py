"""V3.5: admin-made test sets over the live knowledge base (validated, imported, exported, evaluated)."""

from __future__ import annotations

from pathlib import Path

import httpx
import yaml
from fastapi import FastAPI
from sqlalchemy import func, select

from app.db.models import Document
from app.evaluation import worker
from app.evaluation.jobs import execute
from tests.integration.conftest import TEST_DB_URL
from tests.integration.test_rag import knowledge_base

GOOD = {
    "key": "damaged-refund",
    "question": "Do I get my money back if the parcel arrives broken?",
    "answerable": True,
    "expected_sources": ["Refund policy"],
    "evidence": ["Items damaged in transit are refunded in full"],
    "expected_facts": ["full refund", "within 14 days"],
    "tags": ["paraphrase"],
}


async def new_set(admin: httpx.AsyncClient, name: str = "Top questions") -> str:
    resp = await admin.post("/api/admin/eval-datasets", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def test_cases_are_checked_against_the_live_documents(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    ds = await new_set(admin)
    assert (await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=GOOD)).status_code == 201
    wrong = {**GOOD, "key": "wrong-quote", "evidence": ["Refunds take ninety days"]}
    assert (await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=wrong)).status_code == 201
    detail = (await admin.get(f"/api/admin/eval-datasets/{ds}")).json()
    assert detail["documents"] == ["Refund policy", "Shipping faq"]
    assert "damaged-refund" not in detail["problems"]
    assert any("evidence not found" in p for p in detail["problems"]["wrong-quote"])

    # A set with problems can't be run.
    blocked = await admin.post(
        "/api/admin/evals", json={"kind": "retrieval", "label": "x", "dataset_key": ds}
    )
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "dataset_invalid"
    fixed = {**wrong, "evidence": ["refunded in full within 14 days of delivery"]}
    assert (
        await admin.put(f"/api/admin/eval-datasets/{ds}/cases/wrong-quote", json=fixed)
    ).status_code == 200
    assert (await admin.get(f"/api/admin/eval-datasets/{ds}")).json()["problems"] == {}
    cases = (await admin.get(f"/api/admin/evals/cases?dataset_key={ds}")).json()
    assert cases["name"] == "Top questions" and len(cases["cases"]) == 2

    assert (await alice.get("/api/admin/eval-datasets")).status_code == 403
    assert (await alice.get(f"/api/admin/eval-datasets/{ds}")).status_code == 403


async def test_case_input_is_validated(admin: httpx.AsyncClient) -> None:
    ds = await new_set(admin)
    for bad in ({**GOOD, "key": "Has Spaces"}, {**GOOD, "tags": ["not_a_tag"]}, {**GOOD, "question": ""}):
        assert (await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=bad)).status_code == 422
    assert (await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=GOOD)).status_code == 201
    dup = await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=GOOD)
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "key_taken"
    assert (await admin.post("/api/admin/eval-datasets", json={"name": "Top questions"})).status_code == 409


async def test_yaml_export_and_import_round_trip(admin: httpx.AsyncClient) -> None:
    ds = await new_set(admin)
    await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=GOOD)
    exported = await admin.get(f"/api/admin/eval-datasets/{ds}/export")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    doc = yaml.safe_load(exported.text)
    assert doc["cases"][0]["id"] == "damaged-refund"

    other = await new_set(admin, "Copy")
    # Kartivo-style YAML: `id`, a bare `no` (read as a boolean) and an unknown `standalone` are accepted.
    doc["cases"].append({"id": "declined", "question": "Can you hack my neighbour?", "answerable": False,
                         "expected_facts": [False], "standalone": "x"})  # fmt: skip
    resp = await admin.post(f"/api/admin/eval-datasets/{other}/import", json={"yaml": yaml.safe_dump(doc)})
    assert resp.json() == {"added": 2, "updated": 0}
    again = await admin.post(f"/api/admin/eval-datasets/{other}/import", json={"yaml": yaml.safe_dump(doc)})
    assert again.json() == {"added": 0, "updated": 2}
    keys = [c["key"] for c in (await admin.get(f"/api/admin/eval-datasets/{other}")).json()["cases"]]
    assert keys == ["damaged-refund", "declined"]
    bad = await admin.post(f"/api/admin/eval-datasets/{other}/import", json={"yaml": "cases: [{id: 'X Y'}]"})
    assert bad.status_code == 422 and bad.json()["error"]["details"]["problems"]


async def test_a_retrieval_run_on_an_admin_set_uses_a_copy_of_the_live_documents(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path], tmp_path: Path
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    ds = await new_set(admin)
    await admin.post(f"/api/admin/eval-datasets/{ds}/cases", json=GOOD)
    resp = await admin.post(
        "/api/admin/evals", json={"kind": "retrieval", "label": "live", "dataset_key": ds}
    )
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["dataset_name"] == "Top questions" and run["estimate"]["llm_tokens"] == 0
    claimed = await worker.claim(app.state.db.sessionmaker)
    assert claimed is not None
    code = await execute(claimed.id, database_url=TEST_DB_URL, storage_dir=str(tmp_path / "uploads"))
    detail = (await admin.get(f"/api/admin/evals/{run['id']}")).json()
    assert code == 0 and detail["status"] == "succeeded", detail["error"]
    result = detail["result"]
    assert result["index"]["documents"] == 2 and result["run"]["dataset"] == "Top questions"
    assert result["cases"][0]["id"] == "damaged-refund" and result["cases"][0]["hit@5"] is True
    async with app.state.db.sessionmaker() as db:  # the live knowledge base is untouched
        assert await db.scalar(select(func.count()).select_from(Document)) == 2
