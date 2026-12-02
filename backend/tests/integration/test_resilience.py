"""V6 step 4: fixes for failures found by the fault tests (scripts/fault-tests.sh, docs/eval/performance.md).

1. The database blinked just as a reply finished: saving it failed and the reply stayed "streaming", which
   blocks the chat ("a reply is already in progress") until the stale-stream release minutes later. Now
   the save is retried in the background.
2. With the database container stopped its host name doesn't resolve (`socket.gaierror`), which surfaced
   as HTTP 500. It is now the same 503 `db_unavailable` as any other database outage.
"""

from __future__ import annotations

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.chat import service as chat_service
from app.db.models import LlmCall, Message
from app.providers.base import ChatRequest, Finish, StreamEvent
from app.providers.fake import FakeProvider
from tests.integration.test_rag import ask, new_chat, parse_sse


class Flaky:
    """Wraps the app's sessionmaker: the next `fail` session openings raise `error`."""

    def __init__(self, real: Any) -> None:
        self.real, self.fail, self.error = real, 0, ConnectionError("database blinked")

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.fail:
            self.fail -= 1
            raise self.error
        return self.real(*args, **kwargs)


async def test_a_finished_reply_is_saved_after_the_database_comes_back(
    app: FastAPI, alice: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_service, "FINALISE_RETRY_DELAYS_S", (0.05, 0.05, 0.05))
    flaky = Flaky(app.state.db.sessionmaker)
    monkeypatch.setattr(app.state.db, "sessionmaker", flaky)

    class BlinkAtTheEnd(FakeProvider):
        async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
            async for event in super().stream(request):
                if isinstance(event, Finish):
                    flaky.fail = 2  # the first save and its first retry fail
                yield event

    app.state.provider.inner = BlinkAtTheEnd(chunk_delay_s=0)
    cid = await new_chat(alice)
    resp = await ask(alice, cid, "hello")
    assert "done" in [e for e, _ in parse_sse(resp.text)]

    async def saved() -> Message | None:
        async with flaky.real() as db:
            return await db.scalar(
                select(Message).where(Message.conversation_id == uuid.UUID(cid), Message.role == "assistant")
            )

    for _ in range(40):
        msg = await saved()
        if msg is not None and msg.status != "streaming":
            break
        await asyncio.sleep(0.05)
    assert msg is not None and msg.status == "complete" and msg.content.startswith("(fake reply)")
    async with flaky.real() as db:
        assert await db.scalar(select(LlmCall).where(LlmCall.message_id == msg.id)) is not None
    # The chat is not blocked: the next message works at once.
    again = await ask(alice, cid, "and again")
    assert again.status_code == 200 and "done" in again.text


async def test_an_unresolvable_database_host_is_503_not_500(
    app: FastAPI, alice: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    flaky = Flaky(app.state.db.sessionmaker)
    flaky.error = socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(app.state.db, "sessionmaker", flaky)
    flaky.fail = 1
    resp = await alice.get("/api/conversations")
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "db_unavailable"
    assert (await alice.get("/api/conversations")).status_code == 200
