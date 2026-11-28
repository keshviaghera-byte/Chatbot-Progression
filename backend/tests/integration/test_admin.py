"""V2 step 1: roles, ADMIN_EMAILS, admin access, user management, runtime settings, audit, CLI.

docs/v2-architecture.md §4, §11.4, §11.5, §11.8 and security rows S2, S21, S22.
"""

from __future__ import annotations

import asyncio
import io
import uuid
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import cli
from app.db.models import AuditEvent, AuthSession, Membership, Message, User
from tests.integration.conftest import make_admin, signup
from tests.integration.conftest import test_settings as settings_for_test

ADMIN_ROUTES = [
    ("POST", "/api/admin/settings/preview", {"version": 1, "settings": {}}),
    ("GET", "/api/admin/settings", None),
    ("GET", "/api/admin/settings/embedding-model", None),
    ("POST", "/api/admin/settings/embedding-model", {"model": "fake-b"}),
    ("POST", "/api/admin/settings/embedding-model/cancel", None),
    ("POST", "/api/admin/settings/embedding-model/retry", None),
    ("PUT", "/api/admin/settings", {"version": 1, "settings": {}}),
    ("GET", "/api/admin/users", None),
    ("PATCH", f"/api/admin/users/{uuid.uuid4()}", {"role": "admin"}),
    ("GET", "/api/admin/audit", None),
    ("GET", "/api/admin/usage", None),
]


async def user_id(app: FastAPI, email: str) -> uuid.UUID:
    async with app.state.db.sessionmaker() as db:
        return await db.scalar(select(User.id).where(User.email == email))


async def audit_actions(app: FastAPI) -> list[str]:
    async with app.state.db.sessionmaker() as db:
        return list(await db.scalars(select(AuditEvent.action).order_by(AuditEvent.created_at)))


async def get_settings(client: httpx.AsyncClient) -> dict:
    resp = await client.get("/api/admin/settings")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def put_settings(client: httpx.AsyncClient, current: dict, **changes: object) -> httpx.Response:
    return await client.put(
        "/api/admin/settings",
        json={"version": current["version"], "settings": {**current["settings"], **changes}},
    )


# ------------------------------------------------------------------ roles and access


async def test_signup_creates_a_customer_and_me_reports_the_role(alice: httpx.AsyncClient) -> None:
    assert (await alice.get("/api/auth/me")).json()["role"] == "customer"


async def test_admin_routes_require_the_admin_role(
    client: httpx.AsyncClient, alice: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    for method, path, body in ADMIN_ROUTES:
        anon = await client.request(method, path, json=body)
        assert anon.status_code == 401, (method, path)
        customer = await alice.request(method, path, json=body)
        assert customer.status_code == 403 and customer.json()["error"]["code"] == "forbidden", (method, path)
    assert (await admin.get("/api/admin/users")).status_code == 200
    assert (await admin.get("/api/auth/me")).json()["role"] == "admin"


async def test_role_cannot_be_set_through_signup(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/auth/register",
        json={"email": "sneaky@example.com", "password": "correct horse 1", "role": "admin"},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "customer"


async def test_customers_see_only_allowed_models_and_admins_see_all(
    client: httpx.AsyncClient, alice: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    current = await get_settings(admin)
    default = current["settings"]["default_model"]
    assert (await put_settings(admin, current, allowed_models=[default])).status_code == 200
    for c in (client, alice):
        assert [m["id"] for m in (await c.get("/api/models")).json()["models"]] == [default]
    assert len((await admin.get("/api/models")).json()["models"]) > 1

    cid = (await alice.post("/api/conversations", json={})).json()["id"]
    other = next(m["id"] for m in (await admin.get("/api/models")).json()["models"] if m["id"] != default)
    resp = await alice.patch(f"/api/conversations/{cid}", json={"settings": {"model": other}})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_model"
    admin_cid = (await admin.post("/api/conversations", json={})).json()["id"]
    assert (
        await admin.patch(f"/api/conversations/{admin_cid}", json={"settings": {"model": other}})
    ).status_code == 200


async def test_customer_instructions_are_capped(alice: httpx.AsyncClient, admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    assert (await put_settings(admin, current, customer_instructions_max_chars=50)).status_code == 200
    cid = (await alice.post("/api/conversations", json={})).json()["id"]
    too_long = await alice.patch(f"/api/conversations/{cid}", json={"system_prompt": "x" * 51})
    assert too_long.status_code == 422 and too_long.json()["error"]["code"] == "invalid_settings"
    assert (
        await alice.patch(f"/api/conversations/{cid}", json={"system_prompt": "Be brief."})
    ).status_code == 200
    created = await alice.post("/api/conversations", json={"system_prompt": "y" * 51})
    assert created.status_code == 422


async def test_assistant_info_is_the_public_subset(
    alice: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    current = await get_settings(admin)
    await put_settings(admin, current, business_name="Acme Lamps", welcome_message="Hi from Acme")
    info = (await alice.get("/api/assistant")).json()
    assert info["business_name"] == "Acme Lamps" and info["welcome_message"] == "Hi from Acme"
    assert set(info) == {
        "business_name",
        "welcome_message",
        "allowed_models",
        "customer_instructions_max_chars",
        "attachment_max_bytes",
        "attachment_wait_max_s",
        "source_url",
    }


# ------------------------------------------------------------------ ADMIN_EMAILS


async def test_admin_emails_are_reserved_at_signup(make_app: Callable[..., Awaitable[FastAPI]]) -> None:
    app = await make_app(admin_emails="Boss@Example.com")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post(
            "/api/auth/register", json={"email": "boss@example.com", "password": "correct horse 1"}
        )
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "email_reserved"


async def test_env_admins_are_synced_at_startup_and_login_and_cannot_be_changed_in_the_ui(
    make_app: Callable[..., Awaitable[FastAPI]],
) -> None:
    app = await make_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await signup(c, "owner@example.com")
        await signup(c, "other-admin@example.com")
    await make_admin(app, "other-admin@example.com")

    # Restart with owner listed: promoted at startup, as an env admin.
    listed = await make_app(admin_emails="owner@example.com")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=listed), base_url="http://test") as owner:
        login = await owner.post(
            "/api/auth/login", json={"email": "owner@example.com", "password": "correct horse 1"}
        )
        assert login.json()["role"] == "admin"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=listed), base_url="http://test"
        ) as other:
            await other.post(
                "/api/auth/login", json={"email": "other-admin@example.com", "password": "correct horse 1"}
            )
            owner_id = await user_id(listed, "owner@example.com")
            for body in ({"role": "customer"}, {"disabled": True}):
                resp = await other.patch(f"/api/admin/users/{owner_id}", json=body)
                assert resp.status_code == 409 and resp.json()["error"]["code"] == "env_managed"

    # Removed from the list: back to customer at the next startup.
    unlisted = await make_app(admin_emails="")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=unlisted), base_url="http://test"
    ) as owner:
        login = await owner.post(
            "/api/auth/login", json={"email": "owner@example.com", "password": "correct horse 1"}
        )
        assert login.json()["role"] == "customer"
    assert "admin.env_sync" in await audit_actions(unlisted)


# ------------------------------------------------------------------ user management


async def test_last_admin_cannot_be_demoted_or_disabled(app: FastAPI, admin: httpx.AsyncClient) -> None:
    me = await user_id(app, "admin@example.com")
    for body in ({"role": "customer"}, {"disabled": True}):
        resp = await admin.patch(f"/api/admin/users/{me}", json=body)
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "last_admin"


async def test_promote_and_demote_are_audited(
    app: FastAPI, admin: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    bob_id = await user_id(app, "bob@example.com")
    resp = await admin.patch(f"/api/admin/users/{bob_id}", json={"role": "admin"})
    assert (
        resp.status_code == 200 and resp.json()["role"] == "admin" and resp.json()["role_source"] == "admin"
    )
    assert (await bob.get("/api/admin/users")).status_code == 200  # takes effect on the next request
    await admin.patch(f"/api/admin/users/{bob_id}", json={"role": "customer"})
    assert (await bob.get("/api/admin/users")).status_code == 403
    assert (await audit_actions(app)).count("user.role_change") == 2


async def test_disabling_a_user_ends_their_sessions_and_blocks_login(
    app: FastAPI, admin: httpx.AsyncClient, bob: httpx.AsyncClient, client: httpx.AsyncClient
) -> None:
    bob_id = await user_id(app, "bob@example.com")
    resp = await admin.patch(f"/api/admin/users/{bob_id}", json={"disabled": True})
    assert resp.status_code == 200 and resp.json()["disabled"] is True
    assert (await bob.get("/api/auth/me")).status_code == 401
    async with app.state.db.sessionmaker() as db:
        assert not list(await db.scalars(select(AuthSession).where(AuthSession.user_id == bob_id)))
    login = await client.post(
        "/api/auth/login", json={"email": "bob@example.com", "password": "correct horse 1"}
    )
    assert login.status_code == 403 and login.json()["error"]["code"] == "account_disabled"
    wrong = await client.post(
        "/api/auth/login", json={"email": "bob@example.com", "password": "wrong password 1"}
    )
    assert wrong.status_code == 401  # a disabled account isn't revealed without the right password

    await admin.patch(f"/api/admin/users/{bob_id}", json={"disabled": False})
    login = await client.post(
        "/api/auth/login", json={"email": "bob@example.com", "password": "correct horse 1"}
    )
    assert login.status_code == 200
    actions = await audit_actions(app)
    assert "user.disable" in actions and "user.enable" in actions


async def test_disabling_a_user_cancels_their_generating_reply(
    app: FastAPI, admin: httpx.AsyncClient, bob: httpx.AsyncClient
) -> None:
    cid = (await bob.post("/api/conversations", json={})).json()["id"]
    long_slow = "[fake:slow] " + " ".join(f"word{i}" for i in range(40))
    send = asyncio.create_task(
        bob.post(
            f"/api/conversations/{cid}/messages",
            json={"client_message_id": str(uuid.uuid4()), "content": long_slow},
        )
    )
    for _ in range(100):  # wait until the reply is registered as generating
        if app.state.generations.active(await user_id(app, "bob@example.com")):
            break
        await asyncio.sleep(0.05)
    bob_id = await user_id(app, "bob@example.com")
    assert app.state.generations.active(bob_id) == 1
    resp = await admin.patch(f"/api/admin/users/{bob_id}", json={"disabled": True})
    assert resp.status_code == 200
    # The cancelled stream ends without its final chunk. A real server just closes the connection;
    # httpx's in-memory ASGI transport raises instead, so only the outcome on the server is checked.
    await asyncio.wait_for(asyncio.gather(send, return_exceptions=True), timeout=10)
    async with app.state.db.sessionmaker() as db:
        reply = await db.scalar(
            select(Message).where(Message.conversation_id == uuid.UUID(cid), Message.role == "assistant")
        )
    assert reply.status == "cancelled"
    assert app.state.generations.active(bob_id) == 0


async def test_user_list_search_and_pagination(admin: httpx.AsyncClient, client: httpx.AsyncClient) -> None:
    for i in range(3):
        await signup(client, f"page-{i}@example.com")
    found = (await admin.get("/api/admin/users", params={"query": "page-"})).json()
    assert {u["email"] for u in found["items"]} == {
        "page-0@example.com",
        "page-1@example.com",
        "page-2@example.com",
    }
    first = (await admin.get("/api/admin/users", params={"limit": 2})).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    second = (await admin.get("/api/admin/users", params={"limit": 2, "cursor": first["next_cursor"]})).json()
    assert not {u["id"] for u in first["items"]} & {u["id"] for u in second["items"]}
    assert set(first["items"][0]) >= {
        "email",
        "role",
        "role_source",
        "disabled",
        "created_at",
        "last_active_at",
    }


# ------------------------------------------------------------------ runtime settings


async def test_settings_save_applies_immediately_and_is_audited(
    app: FastAPI, admin: httpx.AsyncClient, alice: httpx.AsyncClient
) -> None:
    current = await get_settings(admin)
    assert current["problems"] == []
    resp = await put_settings(admin, current, default_temperature=1.1, instructions="Secret persona text")
    assert resp.status_code == 200 and resp.json()["version"] == current["version"] + 1

    conv = (await alice.post("/api/conversations", json={})).json()
    assert conv["settings"]["temperature"] == 1.1
    assert conv["system_prompt"] is None  # the chat's own preferences start empty
    await alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={"client_message_id": str(uuid.uuid4()), "content": "hello"},
    )
    assert "Secret persona text" in app.state.provider.requests[-1].messages[0].content  # applied at once

    async with app.state.db.sessionmaker() as db:
        event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "settings.update"))
    assert set(event.details["changed"]) == {"default_temperature", "instructions"}
    assert event.details["after"] == {"default_temperature": 1.1}  # long text: listed, not copied


async def test_invalid_budget_is_rejected_with_field_reasons(admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    resp = await put_settings(admin, current, context_budget_tokens=600)
    assert resp.status_code == 422
    body = resp.json()["error"]
    assert body["code"] == "invalid_settings"
    assert "context_budget_tokens" in {p["field"] for p in body["details"]["problems"]}
    assert (await get_settings(admin))["version"] == current["version"]  # nothing saved


async def test_stale_settings_version_is_a_conflict(admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    assert (await put_settings(admin, current, business_name="First")).status_code == 200
    stale = await put_settings(admin, current, business_name="Second")
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "settings_conflict"
    assert (await get_settings(admin))["settings"]["business_name"] == "First"


async def test_closed_registration_blocks_signup(admin: httpx.AsyncClient, client: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    assert (await put_settings(admin, current, registration_open=False)).status_code == 200
    resp = await client.post(
        "/api/auth/register", json={"email": "late@example.com", "password": "correct horse 1"}
    )
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "registration_closed"


async def test_settings_budget_is_used_by_chat(app: FastAPI, admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    assert (await put_settings(admin, current, context_budget_tokens=2500)).status_code == 200
    assert app.state.runtime.current.context_budget_tokens == 2500


async def test_unknown_setting_is_rejected(admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    resp = await put_settings(admin, current, not_a_setting=True)
    assert resp.status_code == 422


async def test_audit_log_lists_events_with_actor(app: FastAPI, admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    await put_settings(admin, current, business_name="Audited")
    body = (await admin.get("/api/admin/audit", params={"action": "settings.update"})).json()
    assert body["items"][0]["actor_email"] == "admin@example.com"
    assert body["items"][0]["action"] == "settings.update"


# ------------------------------------------------------------------ CLI


async def test_cli_creates_and_promotes_admins(
    app: FastAPI, migrated_db: str, monkeypatch: pytest.MonkeyPatch, bob: httpx.AsyncClient
) -> None:
    settings = settings_for_test(admin_emails="owner@example.com")
    monkeypatch.setattr("sys.stdin", io.StringIO("a long password\n"))
    assert "Created admin" in await cli.create_admin(settings, "Owner@Example.com", password_stdin=True)
    assert "now an admin" in await cli.create_admin(settings, "bob@example.com", password_stdin=True)
    async with app.state.db.sessionmaker() as db:
        rows = dict((await db.execute(select(User.email, Membership.role_source).join(Membership))).all())
        roles = set(await db.scalars(select(Membership.role).join(User).where(User.email.in_(list(rows)))))
    assert rows["owner@example.com"] == "env" and rows["bob@example.com"] == "cli"
    assert roles == {"admin"}
    assert "customer" in await cli.set_role(settings, "bob@example.com", "customer")
    with pytest.raises(SystemExit):
        await cli.set_role(settings, "owner@example.com", "customer")


async def test_cli_rejects_short_password(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch, app: FastAPI
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(SystemExit):
        await cli.create_admin(settings_for_test(), "x@example.com", password_stdin=True)


async def test_settings_preview_validates_without_saving(admin: httpx.AsyncClient) -> None:
    current = await get_settings(admin)
    draft = {**current["settings"], "context_budget_tokens": 600}
    payload = {"version": current["version"], "settings": draft}
    resp = await admin.post("/api/admin/settings/preview", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert "context_budget_tokens" in {p["field"] for p in body["problems"]}
    assert body["budget"]["request_tokens"] == 600 + draft["default_max_tokens"]
    unchanged = (await get_settings(admin))["settings"]["context_budget_tokens"]
    assert unchanged == current["settings"]["context_budget_tokens"]
