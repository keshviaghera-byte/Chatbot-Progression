"""V2 step 3: uploads, validation, storage, quotas, duplicates, scopes and deletion.

docs/v2-architecture.md §4.3, §5.3, §5.4, §6 and security rows S1, S3, S4, S9, S13, S17.
"""

from __future__ import annotations

import asyncio
import codecs
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.db.models import AuditEvent, Document, Message, MessageSource
from tests.integration.conftest import make_admin, signup

PDF = b"%PDF-1.4\n% fake test pdf body\n" + b"x" * 200


def files(name: str, data: bytes, ctype: str = "application/octet-stream") -> dict:
    return {"file": (name, data, ctype)}


async def new_chat(client: httpx.AsyncClient) -> str:
    return (await client.post("/api/conversations", json={})).json()["id"]


async def upload_kb(admin: httpx.AsyncClient, name: str, data: bytes, **form: str) -> httpx.Response:
    return await admin.post("/api/admin/documents", files=files(name, data), data=form or None)


async def attach(client: httpx.AsyncClient, cid: str, name: str, data: bytes) -> httpx.Response:
    return await client.post(f"/api/conversations/{cid}/attachments", files=files(name, data))


async def doc_row(app: FastAPI, doc_id: str) -> Document | None:
    async with app.state.db.sessionmaker() as db:
        return await db.get(Document, uuid.UUID(doc_id))


def stored(app: FastAPI, doc: Document) -> Path:
    return app.state.storage.path(doc.storage_key)


def temp_files(app: FastAPI) -> list[Path]:
    tmp = app.state.storage.tmp_dir
    return list(tmp.iterdir()) if tmp.is_dir() else []


# ------------------------------------------------------------------ admin knowledge base


async def test_admin_uploads_a_company_document(app: FastAPI, admin: httpx.AsyncClient) -> None:
    resp = await upload_kb(admin, "refund_policy-v3.pdf", PDF, category="Billing")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (
        body["status"] == "queued" and body["title"] == "Refund policy v3" and body["category"] == "Billing"
    )
    assert body["media_type"] == "application/pdf" and body["size_bytes"] == len(PDF)
    doc = await doc_row(app, body["id"])
    assert stored(app, doc).read_bytes() == PDF
    assert doc.priority == 1 and doc.kind == "knowledge_base"
    assert temp_files(app) == []
    async with app.state.db.sessionmaker() as db:
        assert await db.scalar(select(AuditEvent.action).where(AuditEvent.action == "document.upload"))


async def test_only_admins_can_use_the_knowledge_base(
    client: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    assert (await upload_kb(client, "a.pdf", PDF)).status_code == 401
    resp = await upload_kb(alice, "a.pdf", PDF)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "forbidden"
    assert (await alice.get("/api/admin/documents")).status_code == 403


async def test_validation_by_content(app: FastAPI, admin: httpx.AsyncClient) -> None:
    cases = [
        ("empty.pdf", b"", 422, "empty_file"),
        ("virus.pdf", b"MZ\x90\x00 this is an executable", 415, "unsupported_file_type"),
        ("page.pdf", b"<html><script>alert(1)</script></html>", 415, "unsupported_file_type"),
        ("renamed.txt", PDF, 415, "unsupported_file_type"),
        ("report.docx", b"PK\x03\x04 zip", 415, "unsupported_file_type"),
        ("binary.txt", b"abc\x00def", 415, "unsupported_file_type"),
        ("latin1.txt", "Café crème".encode("latin-1"), 415, "unsupported_encoding"),
        ("noext", b"plain words", 415, "unsupported_file_type"),
    ]
    for name, data, code, error in cases:
        resp = await upload_kb(admin, name, data)
        assert resp.status_code == code, (name, resp.text)
        assert resp.json()["error"]["code"] == error, name
    assert temp_files(app) == []
    assert app.state.storage.iter_stored() == []


async def test_text_encodings_that_are_accepted(admin: httpx.AsyncClient) -> None:
    assert (await upload_kb(admin, "a.txt", "Grüße aus Köln".encode())).status_code == 202
    assert (await upload_kb(admin, "b.md", codecs.BOM_UTF8 + b"# Heading\nBody")).status_code == 202
    assert (await upload_kb(admin, "c.txt", "Hello, UTF-16".encode("utf-16"))).status_code == 202


async def test_filenames_are_cleaned_and_never_used_as_paths(app: FastAPI, admin: httpx.AsyncClient) -> None:
    resp = await upload_kb(admin, "../../etc/inv‮oice.pdf", PDF)  # control chars: unit test
    assert resp.status_code == 202
    body = resp.json()
    assert body["filename"] == "invoice.pdf"
    doc = await doc_row(app, body["id"])
    assert doc.storage_key == f"knowledge_base/{doc.id}"
    assert stored(app, doc).parent == app.state.storage.root / "knowledge_base"


async def test_file_over_the_limit_is_refused_while_streaming(
    make_app: Callable[..., Awaitable[FastAPI]],
) -> None:
    app = await make_app(kb_max_file_mb=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await signup(c, "admin@example.com")
        await make_admin(app, "admin@example.com")
        resp = await upload_kb(c, "big.pdf", PDF + b"y" * (1024 * 1024))
        assert resp.status_code == 413 and resp.json()["error"]["code"] == "file_too_large"
    assert temp_files(app) == [] and app.state.storage.iter_stored() == []


async def test_unauthenticated_upload_is_rejected_before_the_body_is_read(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    resp = await client.post("/api/admin/documents", files=files("big.pdf", PDF + b"z" * 3_000_000))
    assert resp.status_code == 401
    assert temp_files(app) == []


async def test_upload_requires_one_multipart_file(admin: httpx.AsyncClient) -> None:
    assert (await admin.post("/api/admin/documents", json={"x": 1})).status_code == 422
    resp = await admin.post(
        "/api/admin/documents", data={"category": "Billing"}, files={"other": ("a.pdf", PDF)}
    )
    assert resp.status_code == 422


async def test_low_disk_space_refuses_uploads(make_app: Callable[..., Awaitable[FastAPI]]) -> None:
    app = await make_app(uploads_min_free_mb=10**9)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await signup(c, "admin@example.com")
        await make_admin(app, "admin@example.com")
        resp = await upload_kb(c, "a.pdf", PDF)
        assert resp.status_code == 503 and resp.json()["error"]["code"] == "storage_unavailable"


async def test_knowledge_base_duplicates(admin: httpx.AsyncClient) -> None:
    first = await upload_kb(admin, "a.pdf", PDF)
    again = await upload_kb(admin, "renamed-copy.pdf", PDF)
    assert again.status_code == 409
    details = again.json()["error"]["details"]
    assert details == {"document_id": first.json()["id"], "status": "queued"}


async def test_edit_and_delete_a_company_document(app: FastAPI, admin: httpx.AsyncClient) -> None:
    doc_id = (await upload_kb(admin, "a.pdf", PDF)).json()["id"]
    resp = await admin.patch(
        f"/api/admin/documents/{doc_id}",
        json={"title": "  Refund   Policy ", "category": "Billing", "enabled": False},
    )
    assert resp.status_code == 200
    assert (resp.json()["title"], resp.json()["category"], resp.json()["enabled"]) == (
        "Refund Policy",
        "Billing",
        False,
    )
    listed = (await admin.get("/api/admin/documents", params={"q": "refund"})).json()["items"]
    assert [d["id"] for d in listed] == [doc_id]

    doc = await doc_row(app, doc_id)
    path = stored(app, doc)
    assert (await admin.delete(f"/api/admin/documents/{doc_id}")).status_code == 204
    assert await doc_row(app, doc_id) is None and not path.exists()
    assert (await admin.get(f"/api/admin/documents/{doc_id}")).status_code == 404
    async with app.state.db.sessionmaker() as db:
        actions = set(await db.scalars(select(AuditEvent.action)))
    assert {"document.upload", "document.update", "document.delete"} <= actions


async def test_admin_download_is_always_an_attachment(
    admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    doc_id = (await upload_kb(admin, 'Grüße "quoted".pdf', PDF)).json()["id"]
    resp = await admin.get(f"/api/admin/documents/{doc_id}/file")
    assert resp.status_code == 200 and resp.content == PDF
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment;") and "filename*=UTF-8''Gr%C3%BC%C3%9Fe" in disposition
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-security-policy"] == "sandbox"
    assert (await alice.get(f"/api/admin/documents/{doc_id}/file")).status_code == 403


# ------------------------------------------------------------------ customer files


async def test_customer_attaches_a_file_to_their_chat(app: FastAPI, alice: httpx.AsyncClient) -> None:
    cid = await new_chat(alice)
    resp = await attach(alice, cid, "invoice-4471.pdf", PDF)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (
        body["conversation_id"] == cid and body["title"] == "invoice-4471.pdf" and body["status"] == "queued"
    )
    doc = await doc_row(app, body["id"])
    assert doc.priority == 0 and doc.kind == "attachment" and stored(app, doc).exists()
    listed = (await alice.get(f"/api/conversations/{cid}/attachments")).json()
    assert [a["id"] for a in listed] == [body["id"]]


async def test_files_are_private_to_their_owner_and_chat(
    app: FastAPI, alice: httpx.AsyncClient, bob: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    doc_id = (await attach(alice, cid, "invoice.pdf", PDF)).json()["id"]
    assert (await attach(bob, cid, "x.pdf", PDF)).status_code == 404
    assert (await bob.get(f"/api/conversations/{cid}/attachments")).status_code == 404
    assert (await bob.delete(f"/api/conversations/{cid}/attachments/{doc_id}")).status_code == 404
    # Admins can't reach customer files through the knowledge-base routes either (O3).
    for method, suffix in [
        ("GET", ""),
        ("PATCH", ""),
        ("DELETE", ""),
        ("GET", "/file"),
        ("GET", "/pages"),
        ("GET", "/chunks"),
    ]:
        resp = await admin.request(
            method,
            f"/api/admin/documents/{doc_id}{suffix}",
            json={"title": "x"} if method == "PATCH" else None,
        )
        assert resp.status_code == 404, (method, suffix)
    assert doc_id not in {d["id"] for d in (await admin.get("/api/admin/documents")).json()["items"]}
    assert await doc_row(app, doc_id) is not None


async def test_duplicates_never_cross_owners_or_chats(
    alice: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    a1, a2, b1 = await new_chat(alice), await new_chat(alice), await new_chat(bob)
    assert (await attach(alice, a1, "inv.pdf", PDF)).status_code == 202
    assert (await attach(alice, a1, "inv-copy.pdf", PDF)).status_code == 409  # same chat
    assert (await attach(alice, a2, "inv.pdf", PDF)).status_code == 202  # another chat
    assert (await attach(bob, b1, "inv.pdf", PDF)).status_code == 202  # another customer: no signal


async def test_attachment_quotas(make_app: Callable[..., Awaitable[FastAPI]]) -> None:
    app = await make_app(att_max_per_chat=1, att_max_per_user=2)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await signup(c, "alice@example.com")
        c1, c2, c3 = await new_chat(c), await new_chat(c), await new_chat(c)
        assert (await attach(c, c1, "a.txt", b"one")).status_code == 202
        per_chat = await attach(c, c1, "b.txt", b"two")
        assert per_chat.status_code == 409 and per_chat.json()["error"]["details"] == {
            "limit": "files_per_chat"
        }
        assert (await attach(c, c2, "b.txt", b"two")).status_code == 202
        per_user = await attach(c, c3, "c.txt", b"three")
        assert per_user.status_code == 409 and per_user.json()["error"]["details"] == {
            "limit": "files_per_user"
        }
    assert temp_files(app) == []


async def test_per_customer_quota_holds_under_parallel_uploads(
    make_app: Callable[..., Awaitable[FastAPI]],
) -> None:
    app = await make_app(att_max_per_user=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await signup(c, "alice@example.com")
        chats = [await new_chat(c) for _ in range(4)]
        results = await asyncio.gather(
            *(attach(c, cid, f"f{i}.txt", f"file {i}".encode()) for i, cid in enumerate(chats))
        )
    codes = sorted(r.status_code for r in results)
    assert codes.count(202) == 1 and codes.count(409) == 3
    assert len(app.state.storage.iter_stored()) == 1


async def test_deleting_a_file_wipes_it_everywhere(app: FastAPI, alice: httpx.AsyncClient) -> None:
    cid = await new_chat(alice)
    doc_id = (await attach(alice, cid, "john_doe_invoice.pdf", PDF)).json()["id"]
    doc = await doc_row(app, doc_id)
    path = stored(app, doc)
    async with app.state.db.sessionmaker() as db:  # a past reply that cited the file
        msg = Message(conversation_id=uuid.UUID(cid), seq=1, role="assistant", content="Total [S1]")
        db.add(msg)
        await db.flush()
        db.add(
            MessageSource(
                message_id=msg.id,
                label="S1",
                kind="attachment",
                document_id=doc.id,
                document_title=doc.title,
                excerpt="John Doe, 4 Main St",
                cited=True,
            )
        )
        await db.commit()
    assert (await alice.delete(f"/api/conversations/{cid}/attachments/{doc_id}")).status_code == 204
    assert await doc_row(app, doc_id) is None and not path.exists()
    async with app.state.db.sessionmaker() as db:
        src = await db.scalar(select(MessageSource))
    assert (src.document_id, src.excerpt, src.document_title) == (None, None, "Deleted file")


async def test_deleting_a_chat_permanently_deletes_its_files(app: FastAPI, alice: httpx.AsyncClient) -> None:
    cid = await new_chat(alice)
    doc_id = (await attach(alice, cid, "invoice.pdf", PDF)).json()["id"]
    path = stored(app, await doc_row(app, doc_id))
    assert (await alice.delete(f"/api/conversations/{cid}")).status_code == 204
    assert await doc_row(app, doc_id) is None and not path.exists()
    assert (await alice.get("/api/attachments")).json() == []


async def test_a_chat_cannot_be_deleted_while_a_reply_is_generating(
    app: FastAPI, alice: httpx.AsyncClient
) -> None:
    cid = await new_chat(alice)
    async with app.state.db.sessionmaker() as db:
        db.add(
            Message(conversation_id=uuid.UUID(cid), seq=1, role="assistant", content="", status="streaming")
        )
        await db.commit()
    resp = await alice.delete(f"/api/conversations/{cid}")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "conflict_in_progress"


async def test_my_files_lists_files_across_chats(alice: httpx.AsyncClient, bob: httpx.AsyncClient) -> None:
    c1, c2 = await new_chat(alice), await new_chat(alice)
    await alice.patch(f"/api/conversations/{c1}", json={"title": "Billing question"})
    await attach(alice, c1, "a.txt", b"first file")
    await attach(alice, c2, "b.txt", b"second file")
    await attach(bob, await new_chat(bob), "c.txt", b"bob's file")
    mine = (await alice.get("/api/attachments")).json()
    assert {(f["title"], f["conversation_title"]) for f in mine} == {
        ("a.txt", "Billing question"),
        ("b.txt", "New conversation"),
    }
