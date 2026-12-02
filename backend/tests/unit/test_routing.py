"""V6 step 1: model routing, fallback rules and quota tracking (app/providers/routing.py)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.providers.base import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    Finish,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderNoCapacity,
    ProviderRateLimited,
    ProviderRequestTooLarge,
    ProviderStreamInterrupted,
    ProviderTimeout,
    ProviderUnavailable,
    StreamEvent,
    TextDelta,
    ToolSpec,
    Usage,
    UsageEvent,
)
from app.providers.registry import ModelInfo, ModelRegistry
from app.providers.routing import QuotaTracker, RoutedProvider, capable, parse_duration

QWEN, OSS, NOTOOLS = "qwen", "oss", "notools"


def registry(routes: dict[str, list[str]] | None = None) -> ModelRegistry:
    def m(mid: str, **kw: object) -> ModelInfo:
        base = dict(
            id=mid,
            provider="fake",
            display_name=mid,
            context_window=131072,
            max_output_tokens=4096,
            default_max_tokens=800,
            streaming=True,
            tools=True,
            json_object=True,
            tokens_per_minute=8000,
        )
        base.update(kw)
        return ModelInfo(**base)  # type: ignore[arg-type]

    models = {
        QWEN: m(QWEN),
        OSS: m(OSS, reasoning=True, reasoning_effort="low", default_max_tokens=1000),
        NOTOOLS: m(NOTOOLS, tools=False, json_object=False),
    }
    return ModelRegistry(models, QWEN, routes if routes is not None else {"chat": [QWEN, OSS], "judge": []})


class Scripted:
    """A provider whose behaviour per model is scripted: an error to raise (before or after output)."""

    name = "scripted"

    def __init__(self, errors: dict[str, ProviderError] | None = None, after_output: bool = False) -> None:
        self.errors = errors or {}
        self.after_output = after_output
        self.requests: list[ChatRequest] = []
        self.headers: dict[str, dict[str, str]] = {}

    async def aclose(self) -> None:
        return None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(request)
        err = self.errors.get(request.model)
        if err is not None and not self.after_output:
            raise err
        yield TextDelta(f"from {request.model}")
        if err is not None:
            raise err
        yield UsageEvent(Usage(10, 2, 12))
        yield Finish(reason="stop", attempts=1, rate_limit=self.headers.get(request.model, {}))

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        err = self.errors.get(request.model)
        if err is not None:
            raise err
        return ChatResult(text=f"from {request.model}", usage=None, finish_reason="stop", attempts=1)


def req(model: str = QWEN, **kw: object) -> ChatRequest:
    return ChatRequest(model=model, messages=[ChatMessage("user", "hi")], max_tokens=300, **kw)  # type: ignore[arg-type]


async def collect(provider: RoutedProvider, request: ChatRequest) -> list[StreamEvent]:
    return [e async for e in provider.stream(request)]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_parse_duration() -> None:
    assert parse_duration("1m26.4s") == pytest.approx(86.4)
    assert parse_duration("787ms") == pytest.approx(0.787)
    assert parse_duration("2h3m") == pytest.approx(7380)
    assert parse_duration("7") == 7 and parse_duration(None) is None and parse_duration("soon") is None


@pytest.mark.parametrize(
    "error",
    [
        ProviderRateLimited("429", retry_after=20),
        ProviderUnavailable("503"),
        ProviderTimeout("slow"),
    ],
)
async def test_transient_failure_before_output_falls_back(error: ProviderError) -> None:
    inner = Scripted({QWEN: error})
    routed = RoutedProvider(inner, registry())
    events = await collect(routed, req())
    finish = events[-1]
    assert isinstance(finish, Finish) and finish.model == OSS and finish.route == "fallback"
    assert [r.model for r in inner.requests] == [QWEN, OSS]
    # The fallback is a reasoning model: its own effort and room for reasoning tokens.
    assert inner.requests[1].reasoning_effort == "low" and inner.requests[1].max_tokens == 1000
    # Only the last option may wait for a rate limit on the same model; the first falls back at once.
    assert inner.requests[0].retry_rate_limits is False and inner.requests[1].retry_rate_limits is True


@pytest.mark.parametrize(
    "error",
    [
        ProviderBadRequest("400"),
        ProviderAuthError("401"),
        ProviderRequestTooLarge("413"),
    ],
)
async def test_permanent_errors_never_fall_back(error: ProviderError) -> None:
    inner = Scripted({QWEN: error})
    with pytest.raises(type(error)) as exc:
        await collect(RoutedProvider(inner, registry()), req())
    assert [r.model for r in inner.requests] == [QWEN] and exc.value.model == QWEN


async def test_no_fallback_after_output() -> None:
    inner = Scripted({QWEN: ProviderStreamInterrupted("cut")}, after_output=True)
    with pytest.raises(ProviderStreamInterrupted):
        await collect(RoutedProvider(inner, registry()), req())
    assert [r.model for r in inner.requests] == [QWEN]
    # Even a retryable error after text was sent is never replayed on another model.
    inner = Scripted({QWEN: ProviderUnavailable("down")}, after_output=True)
    with pytest.raises(ProviderUnavailable):
        await collect(RoutedProvider(inner, registry()), req())
    assert [r.model for r in inner.requests] == [QWEN]


async def test_fallback_off_by_request_task_or_setting() -> None:
    down = {QWEN: ProviderUnavailable("down")}
    for routed, request in (
        (RoutedProvider(Scripted(down), registry()), req(allow_fallback=False)),  # e.g. after a tool ran
        (RoutedProvider(Scripted(down), registry()), req(task="judge")),  # evaluations
        (RoutedProvider(Scripted(down), registry()), req(task="unknown")),
        (RoutedProvider(Scripted(down), registry(), fallback_enabled=False), req()),
    ):
        with pytest.raises(ProviderUnavailable):
            await collect(routed, request)
        assert [r.model for r in routed.inner.requests] == [QWEN]


def test_capability_checks_before_routing() -> None:
    reg = registry({"chat": [QWEN, NOTOOLS, OSS]})
    routed = RoutedProvider(Scripted(), reg)
    tool = ToolSpec("lookup", "Find a product", {"type": "object", "properties": {}})
    # A model without tools is never chosen for a request that offers tools (or JSON mode).
    assert [c.model for c in routed.candidates(req(tools=(tool,)), streaming=True)] == [QWEN, OSS]
    assert [c.model for c in routed.candidates(req(json_mode=True), streaming=False)] == [QWEN, OSS]
    assert [c.model for c in routed.candidates(req(), streaming=True)] == [QWEN, NOTOOLS, OSS]
    # A request bigger than a model's per-minute limit can't go there.
    huge = ChatRequest(model=QWEN, messages=[ChatMessage("user", "x" * 40_000)], max_tokens=300)
    assert not capable(reg.get(OSS), huge, streaming=True)
    assert [c.model for c in routed.candidates(huge, streaming=True)] == [QWEN]


async def test_a_rate_limited_model_is_skipped_until_it_is_back() -> None:
    clock = Clock()
    inner = Scripted({QWEN: ProviderRateLimited("429", retry_after=30)})
    routed = RoutedProvider(inner, registry(), quota=QuotaTracker(clock=clock))
    await collect(routed, req())
    inner.errors = {}
    await collect(routed, req())
    # The second turn went straight to the fallback: no request wasted on a certain 429.
    assert [r.model for r in inner.requests] == [QWEN, OSS, OSS]
    snap = {s["model"]: s for s in routed.quota.snapshot()}
    assert snap[QWEN]["blocked_reason"] == "rate_limited" and snap[QWEN]["skipped"] == 1
    assert snap[QWEN]["fallbacks_from"] == 1 and snap[OSS]["fallbacks_to"] == 2
    clock.now += 31
    events = await collect(routed, req())
    assert isinstance(events[-1], Finish) and events[-1].model == QWEN and events[-1].route == "primary"


async def test_exhausted_daily_quota_from_headers() -> None:
    clock = Clock()
    inner = Scripted()
    inner.headers[QWEN] = {
        "x-ratelimit-limit-requests": "1000",
        "x-ratelimit-remaining-requests": "0",
        "x-ratelimit-reset-requests": "1m26.4s",
        "x-ratelimit-remaining-tokens": "7000",
    }
    routed = RoutedProvider(inner, registry(), quota=QuotaTracker(clock=clock))
    await collect(routed, req())
    await collect(routed, req())
    assert [r.model for r in inner.requests] == [QWEN, OSS]
    assert routed.quota.blocked_for(QWEN) == pytest.approx(86.4)


async def test_no_model_available_is_a_clear_error_without_a_request() -> None:
    clock = Clock()
    quota = QuotaTracker(clock=clock)
    inner = Scripted(
        {QWEN: ProviderRateLimited("429", retry_after=40), OSS: ProviderRateLimited("429", retry_after=12)}
    )
    routed = RoutedProvider(inner, registry(), quota=quota)
    with pytest.raises(ProviderRateLimited):
        await collect(routed, req())
    sent = len(inner.requests)
    with pytest.raises(ProviderNoCapacity) as exc:
        await collect(routed, req())
    assert len(inner.requests) == sent  # nothing was sent
    assert exc.value.code == "service_busy" and exc.value.retry_after == pytest.approx(12)


async def test_repeated_outages_pause_a_model() -> None:
    clock = Clock()
    inner = Scripted({QWEN: ProviderUnavailable("503")})
    routed = RoutedProvider(inner, registry(), quota=QuotaTracker(clock=clock))
    for _ in range(3):
        await collect(routed, req())
    assert routed.quota.blocked_for(QWEN) == pytest.approx(30)
    await collect(routed, req())
    assert [r.model for r in inner.requests][-1:] == [OSS] and len(inner.requests) == 7


async def test_complete_falls_back_too() -> None:
    inner = Scripted({QWEN: ProviderUnavailable("down")})
    result = await RoutedProvider(inner, registry({"summary": [QWEN, OSS]})).complete(req(task="summary"))
    assert result.text == "from oss" and result.model == OSS and result.route == "fallback"
    ok = await RoutedProvider(Scripted(), registry()).complete(req())
    assert ok.model == QWEN and ok.route == "primary"


def test_routes_must_name_known_models() -> None:
    with pytest.raises(ValueError):
        registry({"chat": [QWEN, "nope"]})


def test_shipped_routes() -> None:
    reg = ModelRegistry.load()
    assert reg.fallbacks("chat", "qwen/qwen3.8-27b") == ["openai/gpt-oss-20b"]
    assert reg.fallbacks("chat", "openai/gpt-oss-20b") == ["qwen/qwen3.8-27b"]
    assert reg.fallbacks("memory_extract", "qwen/qwen3.8-27b") == []
    assert reg.fallbacks("judge", "qwen/qwen3.8-27b") == []


def test_wrapper_passes_attributes_through() -> None:
    inner = Scripted()
    routed = RoutedProvider(inner, registry())
    routed.after_output = True  # set on the wrapped adapter (tests tune the fake provider this way)
    assert inner.after_output is True and routed.requests is inner.requests and routed.name == "scripted"
