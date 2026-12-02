"""V3.5: every RAG technique is a runtime setting, switched in Admin and applied from the next message."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.admin.runtime import TECHNIQUE_FIELDS, RuntimeSettings
from app.db.models import LlmCall
from app.providers.base import ProviderUnavailable
from app.retrieval.techniques import CATALOGUE, PRESETS
from tests.integration.conftest import update_settings
from tests.integration.test_rag import ReverseReranker, _turn_trace, ask, knowledge_base, new_chat


async def test_techniques_endpoint_explains_each_technique_with_current_values(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    resp = await admin.get("/api/admin/techniques")
    assert resp.status_code == 200
    body = resp.json()
    keys = {t["key"] for t in body["techniques"]}
    assert {"query_rewrite", "hybrid", "rerank", "keyword_rescue", "mmr", "compression", "budget"} <= keys
    for t in body["techniques"]:
        assert t["what_it_does"] and t["cost"]["summary"] and t["settings"]
    assert set(body["current"]) == set(TECHNIQUE_FIELDS)
    assert body["current"]["retrieval_mode"] == "hybrid"  # seeded from RETRIEVAL_MODE
    assert body["loaded"]["reranker"] is None
    assert (await alice.get("/api/admin/techniques")).status_code == 403


def test_catalogue_and_presets_only_name_real_settings() -> None:
    fields = set(RuntimeSettings.model_fields)
    for t in CATALOGUE:
        assert set(t.settings) <= fields, t.key
    for values in PRESETS.values():
        assert set(values) <= set(TECHNIQUE_FIELDS)


async def test_settings_save_rejects_keyword_rescue_without_hybrid(admin: httpx.AsyncClient) -> None:
    current = (await admin.get("/api/admin/settings")).json()
    resp = await admin.put(
        "/api/admin/settings",
        json={
            "version": current["version"],
            "settings": {**current["settings"], "retrieval_mode": "vector", "keyword_rescue_top_n": 2},
        },
    )
    assert resp.status_code == 422
    assert "keyword_rescue_top_n" in resp.text


async def test_reranker_switch_in_admin_applies_from_the_next_message(
    app: FastAPI,
    admin: httpx.AsyncClient,
    alice: httpx.AsyncClient,
    fixture_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    app.state.reranker = ReverseReranker()
    on = await _turn_trace(app, alice, monkeypatch, "How long does standard delivery take?")
    assert on["search"]["reranker"] == "fake-reverse"
    await update_settings(admin, rerank_enabled=False)
    off = await _turn_trace(app, alice, monkeypatch, "How long does standard delivery take?")
    assert off["search"]["reranker"] is None


async def test_retrieval_mode_switch_in_admin_reaches_chat(
    app: FastAPI,
    admin: httpx.AsyncClient,
    alice: httpx.AsyncClient,
    fixture_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await knowledge_base(app, admin, fixture_files, "billing-faq.md", "shipping-faq.md")
    await update_settings(admin, retrieval_mode="vector")
    vector = await _turn_trace(app, alice, monkeypatch, "Can I download a duplicate invoice?")
    assert all("keyword_rank" not in c for c in vector["search"]["kb_top"])
    await update_settings(admin, retrieval_mode="hybrid")
    hybrid = await _turn_trace(app, alice, monkeypatch, "Can I download a duplicate invoice?")
    assert any(c.get("keyword_rank") is not None for c in hybrid["search"]["kb_top"])


async def test_query_rewriting_in_chat_is_recorded_and_traced(
    app: FastAPI,
    admin: httpx.AsyncClient,
    alice: httpx.AsyncClient,
    fixture_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.chat.service as chat_service

    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    await update_settings(admin, query_rewrite_enabled=True)
    logs: list[dict] = []

    class Recorder:
        def _record(self, event: str, **kw: object) -> None:
            logs.append({"event": event, **kw})

        info = warning = exception = _record

    monkeypatch.setattr(chat_service, "log", Recorder())
    cid = await new_chat(alice)
    assert (await ask(alice, cid, "How long does standard delivery take?")).status_code == 200
    first = [e for e in logs if e["event"] == "chat.turn_finished"][-1]["trace"]
    assert first["query"]["rewritten"] is False  # a first message has no history: no LLM call
    assert (await ask(alice, cid, "And express?")).status_code == 200
    second = [e for e in logs if e["event"] == "chat.turn_finished"][-1]["trace"]
    assert second["query"]["rewritten"] is True and second["query"]["joined_previous_message"] is False
    rewrite_request = app.state.provider.requests[-2]  # the rewrite, then the answer
    assert "Latest message: And express?" in rewrite_request.messages[-1].content
    async with app.state.db.sessionmaker() as db:
        rows = (await db.scalars(select(LlmCall).where(LlmCall.kind == "rewrite"))).all()
    assert len(rows) == 1 and rows[0].total_tokens and rows[0].conversation_id is not None


async def test_failed_rewrite_falls_back_to_the_v2_rule(
    app: FastAPI,
    admin: httpx.AsyncClient,
    alice: httpx.AsyncClient,
    fixture_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.chat.service as chat_service

    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    await update_settings(admin, query_rewrite_enabled=True)
    logs: list[dict] = []

    class Recorder:
        def _record(self, event: str, **kw: object) -> None:
            logs.append({"event": event, **kw})

        info = warning = exception = _record

    monkeypatch.setattr(chat_service, "log", Recorder())
    cid = await new_chat(alice)
    await ask(alice, cid, "How long does standard delivery take?")
    app.state.provider.fail_next.append(ProviderUnavailable("down", status_code=503))  # the rewrite call
    assert (await ask(alice, cid, "And express?")).status_code == 200
    trace = [e for e in logs if e["event"] == "chat.turn_finished"][-1]["trace"]
    assert trace["query"]["rewritten"] is False and trace["query"]["joined_previous_message"] is True
    async with app.state.db.sessionmaker() as db:
        assert (await db.scalars(select(LlmCall).where(LlmCall.kind == "rewrite"))).all() == []


async def test_playground_follows_the_runtime_techniques(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    await knowledge_base(app, admin, fixture_files, "billing-faq.md", "shipping-faq.md")
    app.state.reranker = ReverseReranker()
    body = (await admin.post("/api/admin/search", json={"query": "duplicate invoice"})).json()
    assert body["techniques"]["retrieval_mode"] == "hybrid" and body["reranker"] == "fake-reverse"
    assert any(h["keyword_rank"] is not None for h in body["hits"])


async def test_no_database_connection_is_held_while_reranking(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    """V6 step 3 (docs/eval/performance.md): the CPU-heavy rerank runs with its connection back in the
    pool and outside the conversation lock, so other requests don't queue behind it."""
    await knowledge_base(app, admin, fixture_files, "refund-policy.md", "shipping-faq.md")
    pool = app.state.db.engine.pool
    seen: list[int] = []

    class Watching(ReverseReranker):
        name = "fake-watching"

        def rerank(self, query: str, candidates: list) -> list:
            seen.append(pool.checkedout())
            return super().rerank(query, candidates)

    app.state.reranker = Watching()
    cid = await new_chat(alice)
    resp = await ask(alice, cid, "How long does standard delivery take?")
    assert resp.status_code == 200 and "done" in resp.text
    assert seen == [0]
    async with app.state.db.sessionmaker() as db:
        call = (await db.scalars(select(LlmCall).order_by(LlmCall.created_at.desc()))).first()
    assert call is not None and call.retrieval_ms is not None and call.sources_count
