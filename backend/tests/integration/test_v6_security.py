"""V6 step 5 (roadmap §38, §40.10; docs/v6-security.md): authorization boundaries over EVERY route.

Earlier versions test each feature's isolation one by one. These tests walk the app's route table instead,
so a route added later without the right checks fails here even if nobody wrote a test for it:

- every `/api/admin/*` route refuses a customer (403) and an anonymous caller (401);
- every other `/api/*` route refuses an anonymous caller (401), except the few public ones listed here;
- every customer route that takes an id answers 404 when the id belongs to another customer, and the other
  customer's data is unchanged afterwards;
- list routes never contain another customer's data.

Plus: logs never contain message text, passwords, cookies or card numbers (with INFO logging on).
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.admin.runtime import RuntimeSettings
from app.db.models import Conversation, Memory, Message, User
from app.memory import service as memory_service
from tests.integration.conftest import signup, update_settings
from tests.integration.test_documents import attach
from tests.integration.test_rag import ask, new_chat

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
# Routes that work without a session, on purpose.
PUBLIC = {
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),  # ends a session if there is one; harmless without
    ("GET", "/api/assistant"),  # business name and welcome text for the login page
    ("GET", "/api/models"),  # V2 decision: the admin-allowed models and their capabilities, no secrets
}


def _walk(routes: list[Any], prefix: str = "") -> Iterator[tuple[str, set[str]]]:
    # FastAPI 0.165 keeps included routers as nested objects; walk them (OpenAPI generation can't be used:
    # it fails on one of the SSE routes in this version).
    for route in routes:
        if hasattr(route, "original_router"):
            inner_prefix = getattr(getattr(route, "include_context", None), "prefix", "") or ""
            yield from _walk(route.original_router.routes, prefix + inner_prefix)
        elif isinstance(getattr(route, "path", None), str):
            yield prefix + route.path, set(getattr(route, "methods", None) or ())


def api_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every (method, path) under /api."""
    out = {
        (method, path)
        for path, methods in _walk(app.routes)
        if path.startswith("/api/")
        for method in methods
        if method.lower() in HTTP_METHODS
    }
    assert len(out) > 60, f"the route walk found only {len(out)} routes"
    return sorted(out)


def fill(path: str, ids: dict[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in ids:
            raise AssertionError(f"No test id for path parameter {name!r} in {path}: add one to this test")
        return ids[name]

    return re.sub(r"\{(\w+)\}", sub, path)


async def call(client: httpx.AsyncClient, method: str, url: str, path: str) -> httpx.Response:
    """A request with a VALID body, so the answer shows the authorization decision, not a 422."""
    bodies: dict[tuple[str, str], dict[str, Any]] = {
        ("POST", "/api/conversations/{conversation_id}/messages"): {
            "json": {"client_message_id": str(uuid.uuid4()), "content": "hello"}
        },
        ("PATCH", "/api/conversations/{conversation_id}"): {"json": {"title": "taken over"}},
        ("PATCH", "/api/memory/{memory_id}"): {"json": {"text": "Prefers replies in French."}},
        ("POST", "/api/conversations/{conversation_id}/attachments"): {
            "files": {"file": ("note.txt", b"Bob tries to write into Alice's chat.", "text/plain")}
        },
    }
    return await client.request(method, url, **bodies.get((method, path), {}))


@pytest.fixture
async def alices_things(app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient) -> dict[str, str]:
    """Alice's conversation, messages, attachment and memory: the targets of every cross-user call."""
    await update_settings(admin, memory_enabled=True)
    cid = await new_chat(alice)
    await alice.patch(f"/api/conversations/{cid}", json={"title": "Alice private chat"})
    resp = await ask(alice, cid, "my private question")
    assert resp.status_code == 200
    doc = await attach(alice, cid, "alice.txt", b"Alice's own file with her own details.")
    assert doc.status_code == 202, doc.text
    async with app.state.db.sessionmaker() as db:
        alice_id = await db.scalar(select(User.id).where(User.email == "alice@example.com"))
        message = await db.scalar(
            select(Message).where(Message.conversation_id == uuid.UUID(cid), Message.role == "assistant")
        )
        memory = await memory_service.add(
            db,
            alice_id,
            RuntimeSettings.model_construct(),
            source="explicit",
            kind="preference",
            key=None,
            text="Prefers short replies.",
        )
        await db.commit()
        return {
            "conversation_id": cid,
            "message_id": str(message.id),
            "document_id": doc.json()["id"],
            "memory_id": str(memory.id),
            "action_id": str(uuid.uuid4()),  # no such action: the conversation check must answer first
        }


async def test_every_admin_route_refuses_customers_and_anonymous_callers(
    app: FastAPI, alice: httpx.AsyncClient, make_client: Callable[[], httpx.AsyncClient]
) -> None:
    anonymous = make_client()
    ids = {name: str(uuid.uuid4()) for name in ("document_id", "run_id", "dataset_id", "case_id", "user_id")}
    checked = 0
    for method, path in api_routes(app):
        if not path.startswith("/api/admin"):
            continue
        url = re.sub(r"\{(\w+)\}", lambda m: ids.get(m.group(1), str(uuid.uuid4())), path)
        assert (await alice.request(method, url)).status_code == 403, f"customer reached {method} {path}"
        assert (await anonymous.request(method, url)).status_code == 401, f"anonymous reached {method} {path}"
        checked += 1
    assert checked >= 40  # the admin API is large; a sudden drop means routes went missing from the walk


async def test_every_customer_route_needs_a_session(
    app: FastAPI, make_client: Callable[[], httpx.AsyncClient]
) -> None:
    anonymous = make_client()
    ids = {
        n: str(uuid.uuid4())
        for n in ("conversation_id", "message_id", "document_id", "memory_id", "action_id")
    }
    for method, path in api_routes(app):
        if path.startswith("/api/admin") or (method, path) in PUBLIC:
            continue
        resp = await call(anonymous, method, fill(path, ids), path)
        assert resp.status_code == 401, f"{method} {path} answered {resp.status_code} without a session"


async def test_another_customers_ids_are_404_everywhere_and_change_nothing(
    app: FastAPI,
    alice: httpx.AsyncClient,
    make_client: Callable[[], httpx.AsyncClient],
    alices_things: dict[str, str],
) -> None:
    bob = make_client()
    await signup(bob, "bob@example.com")
    await bob.put("/api/memory/settings", json={"enabled": True})
    checked = []
    for method, path in api_routes(app):
        if path.startswith("/api/admin") or "{" not in path:
            continue
        resp = await call(bob, method, fill(path, alices_things), path)
        assert resp.status_code == 404, f"bob got {resp.status_code} from {method} {path}: {resp.text[:200]}"
        assert "Alice" not in resp.text and "private" not in resp.text
        checked.append(f"{method} {path}")
    assert len(checked) >= 14, checked

    # Nothing of Alice's was changed or removed by Bob's attempts.
    cid = alices_things["conversation_id"]
    assert (await alice.get(f"/api/conversations/{cid}")).json()["title"] == "Alice private chat"
    assert len(await_list := (await alice.get(f"/api/conversations/{cid}/messages")).json()) == 2, await_list
    assert any(d["id"] == alices_things["document_id"] for d in (await alice.get("/api/attachments")).json())
    async with app.state.db.sessionmaker() as db:
        memory = await db.get(Memory, uuid.UUID(alices_things["memory_id"]))
        assert memory is not None and memory.text == "Prefers short replies." and memory.status == "active"
        assert await db.get(Conversation, uuid.UUID(cid)) is not None


async def test_list_routes_show_only_your_own_data(
    app: FastAPI, make_client: Callable[[], httpx.AsyncClient], alices_things: dict[str, str]
) -> None:
    bob = make_client()
    await signup(bob, "bob@example.com")
    for method, path in api_routes(app):
        if method != "GET" or path.startswith("/api/admin") or "{" in path:
            continue
        resp = await bob.get(path)
        assert resp.status_code == 200, f"GET {path}: {resp.status_code}"
        text = resp.text
        for value in (*alices_things.values(), "Alice private chat", "my private question", "short replies"):
            if value == alices_things["action_id"]:
                continue
            assert value not in text, f"GET {path} shows Alice's {value!r} to Bob"


async def test_logs_never_contain_content_passwords_cookies_or_card_numbers(
    make_app: Callable[..., Awaitable[FastAPI]], capfd: pytest.CaptureFixture[str]
) -> None:
    app = await make_app(log_level="INFO", log_content=False)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    password = "Very-Secret-Pass-9137"
    try:
        resp = await client.post(
            "/api/auth/register", json={"email": "carol@example.com", "password": password}
        )
        assert resp.status_code == 201
        cookie = next(iter(client.cookies.values()))
        cid = await new_chat(client)
        secret = "my card is 4111 1111 1111 1111 and my phone +91 98765 43210, private matter zebra-7731"
        await ask(client, cid, secret)
        await client.post(
            "/api/auth/login", json={"email": "carol@example.com", "password": "wrong-password-1"}
        )
    finally:
        await client.aclose()
    out, err = capfd.readouterr()
    logs = out + err
    assert '"event"' in logs  # structured logs were produced (INFO on)
    for leaked in (password, cookie, "4111 1111 1111 1111", "98765 43210", "zebra-7731", "wrong-password-1"):
        assert leaked not in logs, f"{leaked!r} appeared in the logs"
    for line in logs.splitlines():
        if line.startswith("{"):
            entry = json.loads(line)
            assert "content" not in entry and "password" not in entry
