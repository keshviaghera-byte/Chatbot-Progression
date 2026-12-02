"""V6 model routing and provider resilience (roadmap §36, docs/v6-plan.md §A, decision #92).

`RoutedProvider` wraps the configured provider adapter and keeps the same interface, so callers don't
change. For every request it builds a list of candidate models:

1. the requested model (the admin default or the chat's own choice), always first;
2. the fallbacks for the request's `task` from `models.toml [routes]`, each only if it has the
   capabilities the request needs (streaming, tools, JSON mode) and the request fits its per-minute limit.

A fallback is tried only when the previous model failed with a rate limit, outage or timeout **before any
output** (no text, no tool call). Bad requests, auth errors, a request too large and anything after output
are never retried on another model. Tools are never re-run here: a tool runs in the chat service only after
a model step has finished, and the chat service turns fallback off once a tool has run in the turn.

`QuotaTracker` remembers each model's rate-limit state from the response headers and from 429s. A model
that is known to be out of quota (or that just failed several times in a row) is skipped until it is
expected back, so no request is wasted on a certain 429. When every candidate is out, the router raises
`ProviderNoCapacity` without calling the provider.
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import get_logger
from app.providers.base import (
    ChatRequest,
    ChatResult,
    Finish,
    ProviderAdapter,
    ProviderError,
    ProviderNoCapacity,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    StreamEvent,
    TextDelta,
    ToolCallEvent,
)
from app.providers.registry import ModelInfo, ModelRegistry, UnknownModelError

log = get_logger(__name__)

Clock = Callable[[], float]

# Failures for which another model may be tried (before any output).
FALLBACK_ERRORS: tuple[type[ProviderError], ...] = (ProviderRateLimited, ProviderUnavailable, ProviderTimeout)
# A 429 without Retry-After blocks the model this long; repeated outages open a short circuit.
DEFAULT_RATE_LIMIT_BLOCK_S = 10.0
FAILURES_BEFORE_PAUSE = 3
FAILURE_PAUSE_S = 30.0

_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def parse_duration(value: str | None) -> float | None:
    """Groq reset headers: `1m26.4s`, `787ms`, `2h3m`, `12.5s` -> seconds."""
    if not value:
        return None
    parts = _DURATION.findall(value.strip())
    if not parts:
        try:
            return max(0.0, float(value))
        except ValueError:
            return None
    factor = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(n) * factor[unit] for n, unit in parts)


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


@dataclass
class ModelQuota:
    limit_requests: int | None = None
    remaining_requests: int | None = None
    limit_tokens: int | None = None
    remaining_tokens: int | None = None
    requests_reset_s: float | None = None
    tokens_reset_s: float | None = None
    seen_at: float | None = None  # wall clock of the last headers
    blocked_until: float = 0.0  # monotonic
    blocked_reason: str | None = None
    consecutive_failures: int = 0
    rate_limited: int = 0
    failures: int = 0
    fallbacks_from: int = 0
    fallbacks_to: int = 0
    skipped: int = 0


@dataclass
class QuotaTracker:
    """Per-model rate-limit state of this process (single API process, decision #8)."""

    clock: Clock = time.monotonic
    wall: Clock = time.time
    models: dict[str, ModelQuota] = field(default_factory=dict)

    def _q(self, model: str) -> ModelQuota:
        return self.models.setdefault(model, ModelQuota())

    def blocked_for(self, model: str) -> float:
        """Seconds until the model is expected to have capacity again (0 = available)."""
        q = self.models.get(model)
        if q is None:
            return 0.0
        return max(0.0, q.blocked_until - self.clock())

    def record_headers(self, model: str, headers: dict[str, str]) -> None:
        q = self._q(model)
        q.consecutive_failures = 0
        if not headers:
            return
        q.limit_requests = _int(headers.get("x-ratelimit-limit-requests"))
        q.remaining_requests = _int(headers.get("x-ratelimit-remaining-requests"))
        q.limit_tokens = _int(headers.get("x-ratelimit-limit-tokens"))
        q.remaining_tokens = _int(headers.get("x-ratelimit-remaining-tokens"))
        q.requests_reset_s = parse_duration(headers.get("x-ratelimit-reset-requests"))
        q.tokens_reset_s = parse_duration(headers.get("x-ratelimit-reset-tokens"))
        q.seen_at = self.wall()
        if q.remaining_requests == 0 and q.requests_reset_s:
            # The daily request quota is used up: don't send anything until it resets.
            self._block(q, q.requests_reset_s, "requests_exhausted")

    def record_error(self, model: str, err: ProviderError) -> None:
        q = self._q(model)
        if isinstance(err, ProviderRateLimited):
            q.rate_limited += 1
            self._block(q, err.retry_after or DEFAULT_RATE_LIMIT_BLOCK_S, "rate_limited")
        elif isinstance(err, ProviderUnavailable | ProviderTimeout):
            q.failures += 1
            q.consecutive_failures += 1
            if q.consecutive_failures >= FAILURES_BEFORE_PAUSE:
                self._block(q, FAILURE_PAUSE_S, "failing")
                q.consecutive_failures = 0

    def _block(self, q: ModelQuota, seconds: float, reason: str) -> None:
        until = self.clock() + seconds
        if until > q.blocked_until:
            q.blocked_until, q.blocked_reason = until, reason

    def snapshot(self) -> list[dict[str, Any]]:
        """For Admin -> Operations (no request content, only counters)."""
        out = []
        for model, q in sorted(self.models.items()):
            blocked = self.blocked_for(model)
            out.append(
                {
                    "model": model,
                    "remaining_requests": q.remaining_requests,
                    "limit_requests": q.limit_requests,
                    "remaining_tokens": q.remaining_tokens,
                    "limit_tokens": q.limit_tokens,
                    "requests_reset_s": q.requests_reset_s,
                    "tokens_reset_s": q.tokens_reset_s,
                    "seen_at": q.seen_at,
                    "blocked_for_s": round(blocked, 1) if blocked else 0,
                    "blocked_reason": q.blocked_reason if blocked else None,
                    "rate_limited": q.rate_limited,
                    "failures": q.failures,
                    "fallbacks_from": q.fallbacks_from,
                    "fallbacks_to": q.fallbacks_to,
                    "skipped": q.skipped,
                }
            )
        return out


def _estimated_tokens(request: ChatRequest) -> int:
    """Same rough rule as the context budget (~4 characters per token) plus the reply."""
    chars = sum(len(m.content) + sum(len(c.arguments) for c in m.tool_calls) for m in request.messages)
    chars += sum(len(t.description) + len(str(t.parameters)) for t in request.tools)
    return chars // 4 + 4 * len(request.messages) + request.max_tokens


def capable(model: ModelInfo, request: ChatRequest, *, streaming: bool) -> bool:
    """Can this model do what the request needs? (roadmap §36: never route to a model that can't)"""
    if not model.chat or (streaming and not model.streaming):
        return False
    if request.tools and not model.tools:
        return False
    if request.json_mode and not model.json_object:
        return False
    ceiling = model.per_request_token_ceiling
    return not (ceiling and _estimated_tokens(request) > ceiling)


def for_model(request: ChatRequest, model: ModelInfo) -> ChatRequest:
    """The same request for another model: its id, its reasoning setting, and room for reasoning tokens
    (they count against max_tokens on gpt-oss, docs/providers.md)."""
    max_tokens = min(request.max_tokens, model.max_output_tokens)
    if model.reasoning:
        max_tokens = min(max(request.max_tokens, model.default_max_tokens), model.max_output_tokens)
    return dataclasses.replace(
        request,
        model=model.id,
        max_tokens=max_tokens,
        reasoning_effort=model.reasoning_effort if model.reasoning else None,
    )


class RoutedProvider:
    """A provider adapter that adds routing, fallback and quota tracking around another adapter."""

    def __init__(
        self,
        inner: ProviderAdapter,
        registry: ModelRegistry,
        *,
        quota: QuotaTracker | None = None,
        fallback_enabled: bool = True,
    ) -> None:
        self.inner = inner
        self.registry = registry
        self.quota = quota or QuotaTracker()
        self.fallback_enabled = fallback_enabled

    @property
    def name(self) -> str:
        return self.inner.name

    _OWN = frozenset({"inner", "registry", "quota", "fallback_enabled"})

    def __getattr__(self, item: str) -> Any:
        # Tests and tools reach the wrapped adapter's own attributes (e.g. FakeProvider.requests).
        return getattr(self.inner, item)

    def __setattr__(self, item: str, value: Any) -> None:
        if item in self._OWN:
            object.__setattr__(self, item, value)
        else:
            setattr(self.inner, item, value)

    async def aclose(self) -> None:
        await self.inner.aclose()

    # ------------------------------------------------------------------ candidates

    def candidates(self, request: ChatRequest, *, streaming: bool) -> list[ChatRequest]:
        """The requests to try, in order: the requested model, then capable fallbacks."""
        out = [request]
        if not (self.fallback_enabled and request.allow_fallback):
            return out
        for model_id in self.registry.fallbacks(request.task, request.model):
            try:
                model = self.registry.get(model_id)
            except UnknownModelError:
                continue
            if not capable(model, request, streaming=streaming):
                continue
            out.append(for_model(request, model))
        return out

    def _plan(self, request: ChatRequest, *, streaming: bool) -> list[ChatRequest]:
        """Candidates that currently have capacity; raises ProviderNoCapacity if none has."""
        all_candidates = self.candidates(request, streaming=streaming)
        ready = [c for c in all_candidates if not self.quota.blocked_for(c.model)]
        for c in all_candidates:
            if c not in ready:
                self.quota._q(c.model).skipped += 1
        if not ready:
            wait = min(self.quota.blocked_for(c.model) for c in all_candidates)
            err = ProviderNoCapacity(
                "Every model for this task is rate limited or unavailable.", retry_after=round(wait, 1) or 1
            )
            err.model = request.model
            err.models_tried = ()
            log.warning(
                "provider.no_capacity",
                task=request.task,
                models=[c.model for c in all_candidates],
                retry_after=err.retry_after,
            )
            raise err
        # Rate-limit retries on the same model only for the last option (others fall back instead).
        return [dataclasses.replace(c, retry_rate_limits=(i == len(ready) - 1)) for i, c in enumerate(ready)]

    def _failed(
        self, err: ProviderError, attempt: ChatRequest, tried: list[str], is_last: bool, emitted: bool
    ) -> bool:
        """Record a failure; True if the next candidate should be tried."""
        self.quota.record_error(attempt.model, err)
        err.model = attempt.model
        err.models_tried = tuple(tried)
        fall_back = not is_last and not emitted and isinstance(err, FALLBACK_ERRORS)
        if fall_back:
            self.quota._q(attempt.model).fallbacks_from += 1
            log.warning(
                "provider.fallback",
                task=attempt.task,
                from_model=attempt.model,
                code=err.code,
                retry_after=err.retry_after,
            )
        return fall_back

    def _served(self, request: ChatRequest, attempt: ChatRequest) -> str:
        if attempt.model == request.model:
            return "primary"
        self.quota._q(attempt.model).fallbacks_to += 1
        return "fallback"

    # ------------------------------------------------------------------ adapter interface

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        plan = self._plan(request, streaming=True)
        tried: list[str] = []
        for i, attempt in enumerate(plan):
            tried.append(attempt.model)
            emitted = False
            try:
                async for event in self.inner.stream(attempt):
                    if isinstance(event, TextDelta | ToolCallEvent):
                        emitted = True
                    elif isinstance(event, Finish):
                        self.quota.record_headers(attempt.model, event.rate_limit)
                        event = dataclasses.replace(
                            event, model=attempt.model, route=self._served(request, attempt)
                        )
                    yield event
                return
            except ProviderError as err:
                if not self._failed(err, attempt, tried, i == len(plan) - 1, emitted):
                    raise

    async def complete(self, request: ChatRequest) -> ChatResult:
        plan = self._plan(request, streaming=False)
        tried: list[str] = []
        for i, attempt in enumerate(plan):
            tried.append(attempt.model)
            try:
                result = await self.inner.complete(attempt)
            except ProviderError as err:
                if not self._failed(err, attempt, tried, i == len(plan) - 1, False):
                    raise
                continue
            self.quota.record_headers(attempt.model, {})
            return dataclasses.replace(result, model=attempt.model, route=self._served(request, attempt))
        raise AssertionError("unreachable: the last candidate always raises or returns")
