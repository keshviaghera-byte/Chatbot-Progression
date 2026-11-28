"""Safe embedding-model switch (docs/v2-architecture.md §8.4) with two fake "models".

The test settings bundle `fake-hash-384` (active) and `fake-b`; both produce the same vectors, so
retrieval results stay comparable while the chunks are tagged with different model names.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.db.models import AuditEvent, DocumentChunk
from tests.integration.test_rag import ask, index_all, knowledge_base, new_chat, parse_sse, upload_kb

URL = "/api/admin/settings/embedding-model"


async def chunk_models(app: FastAPI) -> dict[str, int]:
    async with app.state.db.sessionmaker() as db:
        rows = await db.execute(
            select(DocumentChunk.embedding_model, func.count()).group_by(DocumentChunk.embedding_model)
        )
        return dict(rows.all())


async def status(admin: httpx.AsyncClient) -> dict:
    resp = await admin.get(URL)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_switch_adds_chunks_then_promotes_the_target_in_one_step(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md")
    before = await status(admin)
    assert before["active"] == "fake-hash-384" and before["target"] is None
    assert before["bundled"] == ["fake-hash-384", "fake-b"]

    resp = await admin.post(URL, json={"model": "fake-b"})
    assert resp.status_code == 202, resp.text
    started = resp.json()
    assert started["target"] == "fake-b" and started["progress"] == {
        "total": 1,
        "done": 0,
        "failed": 0,
        "retrying": 0,
    }

    # Search keeps using the active model while the switch runs: answers still cite the policy.
    cid = await new_chat(alice)
    events = dict(parse_sse((await ask(alice, cid, "[fake:cite] how many days do I have to return?")).text))
    assert events["citations"]["citations"][0]["kind"] == "knowledge_base"

    await index_all(app)  # runs the model_switch job; the switch completes after it
    after = await status(admin)
    assert after["active"] == "fake-b" and after["target"] is None and after["progress"] is None
    assert set(await chunk_models(app)) == {"fake-b"}  # old chunks removed in the same transaction
    assert app.state.embedder.name == "fake-b"

    # Answers now come from the new model's chunks.
    events = dict(parse_sse((await ask(alice, cid, "[fake:cite] how many days do I have to return?")).text))
    assert events["citations"]["citations"][0]["kind"] == "knowledge_base"

    async with app.state.db.sessionmaker() as db:
        actions = set(await db.scalars(select(AuditEvent.action)))
    assert {"embedding.switch_start", "embedding.switch_done"} <= actions

    # Documents are not reported outdated after the switch.
    doc = (await admin.get("/api/admin/documents")).json()["items"][0]
    assert doc["outdated"] is False and doc["status"] == "indexed"


async def test_only_bundled_384_dim_models_and_one_switch_at_a_time(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md")
    unknown = await admin.post(URL, json={"model": "sentence-transformers/unknown"})
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "model_not_available"
    same = await admin.post(URL, json={"model": "fake-hash-384"})
    assert same.status_code == 422

    assert (await admin.post(URL, json={"model": "fake-b"})).status_code == 202
    again = await admin.post(URL, json={"model": "fake-b"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "model_switch_in_progress"


async def test_documents_indexed_during_a_switch_get_both_models(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md")
    assert (await admin.post(URL, json={"model": "fake-b"})).status_code == 202
    await upload_kb(admin, fixture_files["multipage.pdf"])  # uploaded while the switch is pending
    await index_all(app)
    assert (await status(admin))["active"] == "fake-b"
    docs = (await admin.get("/api/admin/documents")).json()["items"]
    assert len(docs) == 2 and all(d["status"] == "indexed" for d in docs)
    async with app.state.db.sessionmaker() as db:
        per_doc = await db.execute(
            select(DocumentChunk.document_id, func.count())
            .where(DocumentChunk.embedding_model == "fake-b")
            .group_by(DocumentChunk.document_id)
        )
        assert len(per_doc.all()) == 2  # nothing indexed meanwhile is missing for the new model


async def test_cancel_removes_the_target_chunks_and_keeps_the_active_index(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md")
    assert (await admin.post(URL, json={"model": "fake-b"})).status_code == 202
    resp = await admin.post(f"{URL}/cancel")
    assert resp.status_code == 200 and resp.json()["target"] is None
    await index_all(app)  # nothing left to do
    assert set(await chunk_models(app)) == {"fake-hash-384"}
    assert app.state.embedder.name == "fake-hash-384"
    doc = (await admin.get("/api/admin/documents")).json()["items"][0]
    assert doc["status"] == "indexed"
    assert (await admin.post(f"{URL}/cancel")).json()["error"]["code"] == "no_model_switch"


async def test_a_failed_switch_job_makes_the_switch_wait_until_retried(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md")
    assert (await admin.post(URL, json={"model": "fake-b"})).status_code == 202
    target = app.state.runner.target_embedder

    def broken(_texts: list[str]) -> list[list[float]]:
        raise RuntimeError("model crashed")

    monkeypatch.setattr(target, "embed_documents", broken)
    await index_all(app)
    waiting = await status(admin)
    assert waiting["target"] == "fake-b" and waiting["active"] == "fake-hash-384"
    assert waiting["progress"]["done"] == 0 and waiting["progress"]["retrying"] == 1
    # The document still answers from the active model meanwhile.
    assert set(await chunk_models(app)) == {"fake-hash-384"}

    monkeypatch.undo()
    resp = await admin.post(f"{URL}/retry")
    assert resp.status_code == 200
    await index_all(app)
    assert (await status(admin))["active"] == "fake-b"


async def test_a_settings_save_cannot_change_the_embedding_model(
    app: FastAPI, admin: httpx.AsyncClient
) -> None:
    current = (await admin.get("/api/admin/settings")).json()
    tampered = {**current["settings"], "embedding_model_active": "fake-b", "embedding_model_target": "x"}
    resp = await admin.put("/api/admin/settings", json={"version": current["version"], "settings": tampered})
    assert resp.status_code == 200
    assert resp.json()["settings"]["embedding_model_active"] is None
    assert resp.json()["settings"]["embedding_model_target"] is None
    assert (await status(admin))["active"] == "fake-hash-384"
