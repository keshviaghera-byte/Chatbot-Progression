"""V2 step 4: the ingestion pipeline, failures, fencing, recovery, re-index and replace.

docs/v2-architecture.md §7, §11.2 and roadmap §17 scenarios (clean, multi-page, tables, scanned,
corrupt, re-index after a configuration change).
"""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.db.models import Document, DocumentChunk, DocumentPage
from app.ingestion.runner import Fenced


def files(path: Path, name: str | None = None) -> dict:
    return {"file": (name or path.name, path.read_bytes(), "application/octet-stream")}


async def upload_kb(admin: httpx.AsyncClient, path: Path, **form: str) -> dict:
    resp = await admin.post("/api/admin/documents", files=files(path), data=form or None)
    assert resp.status_code == 202, resp.text
    return resp.json()


async def attach(client: httpx.AsyncClient, cid: str, path: Path) -> dict:
    resp = await client.post(f"/api/conversations/{cid}/attachments", files=files(path))
    assert resp.status_code == 202, resp.text
    return resp.json()


async def run_all(app: FastAPI) -> int:
    done = 0
    while await app.state.runner.process_next():
        done += 1
    return done


async def get_doc(app: FastAPI, doc_id: str | uuid.UUID) -> Document | None:
    async with app.state.db.sessionmaker() as db:
        return await db.get(Document, uuid.UUID(str(doc_id)))


async def chunks_of(app: FastAPI, doc_id: str | uuid.UUID) -> list[DocumentChunk]:
    async with app.state.db.sessionmaker() as db:
        return list(
            await db.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.document_id == uuid.UUID(str(doc_id)))
                .order_by(DocumentChunk.ordinal)
            )
        )


# ------------------------------------------------------------------ happy paths


async def test_a_pdf_is_extracted_chunked_embedded_and_indexed(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["multipage.pdf"])
    assert await run_all(app) == 1
    row = await get_doc(app, doc["id"])
    assert row.status == "indexed" and row.indexed_at is not None and row.error_code is None
    assert row.page_count == 3 and row.chunk_count >= 1
    assert row.index_config["embedding_model"] == "fake-hash-384" and row.index_config["dim"] == 384
    chunks = await chunks_of(app, doc["id"])
    assert {c.page_start for c in chunks} >= {1} and max(c.page_end for c in chunks) == 3
    assert all(len(c.embedding) == 384 and c.kind == "knowledge_base" for c in chunks)
    assert "Acme Lamps - page" not in " ".join(c.text for c in chunks)  # repeated footer removed
    async with app.state.db.sessionmaker() as db:
        pages = await db.scalar(select(func.count()).where(DocumentPage.document_id == row.id))
    assert pages == 3
    preview = (await admin.get(f"/api/admin/documents/{doc['id']}/chunks")).json()
    assert preview["total"] == len(chunks) and preview["items"][0]["text"]


async def test_text_markdown_and_tables(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    md = await upload_kb(admin, fixture_files["refund-policy.md"])
    table = await upload_kb(admin, fixture_files["table.pdf"])
    await run_all(app)
    md_chunks = await chunks_of(app, md["id"])
    assert md_chunks and all(c.page_start is None for c in md_chunks)
    # A short policy fits in one chunk, headed by its first heading, with the section headings inside.
    assert md_chunks[0].heading == "Refund Policy" and "Damaged items" in md_chunks[0].text
    table_text = " ".join(c.text for c in await chunks_of(app, table["id"]))
    assert "Desk lamp" in table_text and "4500" in table_text


async def test_filled_form_fields_are_extracted(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["form.pdf"])
    await run_all(app)
    assert "INV-4471" in " ".join(c.text for c in await chunks_of(app, doc["id"]))


async def test_customer_files_are_processed_first(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    kb = await upload_kb(admin, fixture_files["shipping-faq.md"])
    cid = (await alice.post("/api/conversations", json={})).json()["id"]
    att = await attach(alice, cid, fixture_files["invoice.pdf"])
    await app.state.runner.process_next()
    assert (await get_doc(app, att["id"])).status == "indexed"
    assert (await get_doc(app, kb["id"])).status == "queued"
    chunk = (await chunks_of(app, att["id"]))[0]
    assert (chunk.kind, chunk.conversation_id, chunk.owner_user_id) == (
        "attachment",
        uuid.UUID(cid),
        (await get_doc(app, att["id"])).owner_user_id,
    )


# ------------------------------------------------------------------ failures (roadmap §17)


async def test_failures_get_clear_codes(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    expected = {
        "scanned.pdf": "no_extractable_text",
        "encrypted.pdf": "encrypted_pdf",
        "corrupt.pdf": "corrupt_file",
    }
    ids = {name: (await upload_kb(admin, fixture_files[name]))["id"] for name in expected}
    cid = (await alice.post("/api/conversations", json={})).json()["id"]
    too_many = await attach(alice, cid, fixture_files["many_pages.pdf"])  # attachments: 50 pages max
    await run_all(app)
    for name, code in expected.items():
        row = await get_doc(app, ids[name])
        assert (row.status, row.error_code, row.indexed_at) == ("failed", code, None), name
    assert (await get_doc(app, too_many["id"])).error_code == "too_many_pages"
    assert not await chunks_of(app, ids["scanned.pdf"])


async def test_partly_scanned_pdf_is_indexed_with_a_warning(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["mixed.pdf"])
    await run_all(app)
    row = await get_doc(app, doc["id"])
    assert row.status == "indexed" and row.warnings == {"pages_without_text": [2]}


async def test_a_missing_file_fails_permanently(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["clean.pdf"])
    app.state.storage.path((await get_doc(app, doc["id"])).storage_key).unlink()
    await run_all(app)
    assert (await get_doc(app, doc["id"])).error_code == "file_missing"


# ------------------------------------------------------------------ fencing and recovery


async def test_a_document_deleted_during_processing_is_discarded(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["clean.pdf"])
    runner = app.state.runner
    claim = await runner._claim()
    assert (await admin.delete(f"/api/admin/documents/{doc['id']}")).status_code == 204
    try:
        await runner._process(claim)
    except Fenced:
        pass
    assert await get_doc(app, doc["id"]) is None
    async with app.state.db.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(DocumentChunk)) == 0


async def test_a_stale_claim_cannot_save(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["clean.pdf"])
    runner = app.state.runner
    stale = await runner._claim()
    async with app.state.db.sessionmaker() as db:  # the job is reset and claimed again elsewhere
        await db.execute(update(Document).where(Document.id == stale.id).values(status="queued"))
        await db.commit()
    fresh = await runner._claim()
    assert fresh.token == stale.token + 1
    try:
        await runner._process(stale)
    except Fenced:
        pass
    assert (await get_doc(app, doc["id"])).status == "processing"  # untouched by the stale attempt
    await runner._process(fresh)
    assert (await get_doc(app, doc["id"])).status == "indexed"


async def test_startup_recovery_requeues_or_fails_interrupted_jobs(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    a = await upload_kb(admin, fixture_files["clean.pdf"])
    b = await upload_kb(admin, fixture_files["table.pdf"])
    async with app.state.db.sessionmaker() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(a["id"]))
            .values(status="processing", run_attempts=1)
        )
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(b["id"]))
            .values(status="processing", run_attempts=3)
        )
        await db.commit()
    assert await app.state.runner.recover() == 2
    assert (await get_doc(app, a["id"])).status == "queued"
    row_b = await get_doc(app, b["id"])
    assert (row_b.status, row_b.error_code) == ("failed", "processing_interrupted")


# ------------------------------------------------------------------ re-index and replace


async def test_reindex_keeps_the_old_chunks_answering_and_a_failed_reindex_keeps_them(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["clean.pdf"])
    await run_all(app)
    before = await chunks_of(app, doc["id"])
    resp = await admin.post(f"/api/admin/documents/{doc['id']}/reindex")
    assert resp.status_code == 202 and resp.json()["status"] == "queued"
    assert (await admin.post(f"/api/admin/documents/{doc['id']}/reindex")).status_code == 409
    row = await get_doc(app, doc["id"])
    assert row.indexed_at is not None and len(await chunks_of(app, doc["id"])) == len(before)

    # Make the re-index fail: the old index must stay live.
    app.state.storage.path(row.storage_key).write_bytes(b"%PDF-1.7 broken")
    await run_all(app)
    row = await get_doc(app, doc["id"])
    assert (row.status, row.error_code) == ("failed", "corrupt_file")
    assert row.indexed_at is not None and len(await chunks_of(app, doc["id"])) == len(before)


async def test_reindex_outdated_queues_documents_with_old_settings(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    doc = await upload_kb(admin, fixture_files["clean.pdf"])
    fresh = await upload_kb(admin, fixture_files["table.pdf"])
    await run_all(app)
    async with app.state.db.sessionmaker() as db:
        row = await db.get(Document, uuid.UUID(doc["id"]))
        row.index_config = {**row.index_config, "target_tokens": 200}
        await db.commit()
    listed = {d["id"]: d for d in (await admin.get("/api/admin/documents")).json()["items"]}
    assert listed[doc["id"]]["outdated"] is True and listed[fresh["id"]]["outdated"] is False
    assert (await admin.post("/api/admin/documents/reindex-outdated")).json() == {"queued": 1}
    await run_all(app)
    assert (await get_doc(app, doc["id"])).index_config["target_tokens"] == 350


async def test_replace_swaps_atomically_and_inherits_settings(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    old = await upload_kb(admin, fixture_files["refund-policy.md"], category="Billing")
    await run_all(app)
    await admin.patch(f"/api/admin/documents/{old['id']}", json={"title": "Refund Policy", "enabled": False})
    old_file = app.state.storage.path((await get_doc(app, old["id"])).storage_key)

    resp = await admin.post(
        f"/api/admin/documents/{old['id']}/replace", files=files(fixture_files["shipping-faq.md"])
    )
    assert resp.status_code == 202, resp.text
    new = resp.json()
    assert (new["title"], new["category"], new["enabled"]) == ("Refund Policy", "Billing", False)
    again = await admin.post(
        f"/api/admin/documents/{old['id']}/replace", files=files(fixture_files["privacy-policy.md"])
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "replace_in_progress"
    assert await get_doc(app, old["id"]) is not None  # the old version keeps answering until the swap

    await run_all(app)
    assert await get_doc(app, old["id"]) is None and not old_file.exists()
    assert (await get_doc(app, new["id"])).status == "indexed"


async def test_a_failed_replacement_leaves_the_old_version(
    app: FastAPI, admin: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    old = await upload_kb(admin, fixture_files["refund-policy.md"])
    await run_all(app)
    resp = await admin.post(
        f"/api/admin/documents/{old['id']}/replace", files=files(fixture_files["scanned.pdf"])
    )
    await run_all(app)
    assert (await get_doc(app, resp.json()["id"])).error_code == "no_extractable_text"
    assert (await get_doc(app, old["id"])).status == "indexed"


async def test_customer_can_retry_a_failed_file(
    app: FastAPI, alice: httpx.AsyncClient, fixture_files: dict[str, Path]
) -> None:
    cid = (await alice.post("/api/conversations", json={})).json()["id"]
    att = await attach(alice, cid, fixture_files["invoice.pdf"])
    retry_url = f"/api/conversations/{cid}/attachments/{att['id']}/retry"
    assert (await alice.post(retry_url)).status_code == 409  # still queued
    async with app.state.db.sessionmaker() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(att["id"]))
            .values(status="failed", error_code="embedding_failed")
        )
        await db.commit()
    resp = await alice.post(retry_url)
    assert resp.status_code == 202 and resp.json()["status"] == "queued"
    await run_all(app)
    assert (await get_doc(app, att["id"])).status == "indexed"
