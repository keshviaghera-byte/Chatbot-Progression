"""LLM query rewriting (app/retrieval/rewrite.py), with a fake provider."""

from __future__ import annotations

import pytest

from app.providers.base import ChatRequest, ChatResult
from app.providers.registry import ModelRegistry
from app.retrieval.rewrite import _clean, rewrite_query


class FakeProvider:
    name = "fake"

    def __init__(self, reply: str = "", fail: bool = False) -> None:
        self.reply, self.fail = reply, fail
        self.requests: list[ChatRequest] = []

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("provider down")
        return ChatResult(text=self.reply, usage=None, finish_reason="stop", attempts=1)


@pytest.fixture
def model():
    registry = ModelRegistry.load()
    return registry.get(registry.default_model)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"What is the return window for laptops?"', "What is the return window for laptops?"),
        ("Query: laptop return window\nexplanation follows", "laptop return window"),
        ("  \n  ok go  ", "ok go"),
        ("no", None),  # too short to be a query
        ("x" * 400, None),  # too long: probably an answer, not a query
    ],
)
def test_clean_keeps_one_plain_line(raw: str, expected: str | None) -> None:
    assert _clean(raw) == expected


async def test_rewrite_sends_history_and_message_and_returns_the_query(model) -> None:
    provider = FakeProvider("What is the return window for laptops?")
    history = [("user", "What is the return window for fashion?"), ("assistant", "30 days.")]
    result = await rewrite_query(provider, model, history, "And for laptops?")
    assert result is not None and result.query == "What is the return window for laptops?"
    request = provider.requests[0]
    assert request.temperature == 0 and request.max_tokens == 80
    user = request.messages[1].content
    assert "Customer: What is the return window for fashion?" in user and "Assistant: 30 days." in user
    assert user.endswith("Latest message: And for laptops?")


async def test_rewrite_returns_none_when_the_provider_fails_or_output_is_unusable(model) -> None:
    assert await rewrite_query(FakeProvider(fail=True), model, [("user", "hi")], "and?") is None
    assert await rewrite_query(FakeProvider("no"), model, [("user", "hi")], "and?") is None
