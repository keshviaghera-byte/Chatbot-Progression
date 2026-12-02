"""GroqCloud adapter — direct REST over HTTPX (OpenAI-compatible chat completions endpoint).

Behaviour verified by scripts/probe_groq.py (see docs/providers.md):
- Streaming: `data: {json}` lines terminated by `data: [DONE]`; usage arrives in the final chunk
  as `usage` and/or `x_groq.usage`.
- Reasoning models (gpt-oss) stream extra `reasoning` deltas; they are ignored here.
- 413 = a single request exceeds the per-minute token limit (not retryable even though the
  response carries Retry-After). 429 = limit temporarily exhausted (retryable).
- Tool calls (V4, scripts/probe_tools.py): `delta.tool_calls[i]` with `index`, `id`, `function.name` and
  `function.arguments` (a JSON string); Groq sent each call whole, but OpenAI-style streams may split the
  arguments, so they are joined by `index` and emitted once the stream ends. A model's invalid tool call is
  `tool_use_failed`: HTTP 400 when not streaming, an `error` chunk after HTTP 200 when streaming.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx

from app.core.logging import get_logger
from app.providers.base import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    Finish,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderContextTooLarge,
    ProviderError,
    ProviderJsonInvalid,
    ProviderMalformedResponse,
    ProviderRateLimited,
    ProviderRequestTooLarge,
    ProviderStreamInterrupted,
    ProviderTimeout,
    ProviderToolUseFailed,
    ProviderUnavailable,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    Usage,
    UsageEvent,
)
from app.providers.retry import RetryPolicy
from app.providers.sse import StreamEndedEarly, iter_sse_json

log = get_logger(__name__)

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]


class GroqProvider:
    name = "groq"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        policy: RetryPolicy | None = None,
        connect_timeout_s: float = 5.0,
        read_timeout_s: float = 30.0,
        total_timeout_s: float = 120.0,
        client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
        clock: Clock = time.monotonic,
    ) -> None:
        self.policy = policy or RetryPolicy()
        self.total_timeout_s = total_timeout_s
        self._sleep = sleep
        self._clock = clock
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(connect=connect_timeout_s, read=read_timeout_s, write=10.0, pool=5.0),
        )
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ public API

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        deadline = self._clock() + self.total_timeout_s
        attempt = 0
        while True:
            attempt += 1
            state = _AttemptState()
            try:
                async for event in self._stream_once(request, attempt, deadline, state):
                    yield event
                return
            except ProviderError as err:
                err.attempts = attempt
                delay = self.policy.next_delay(
                    err, attempt, emitted_content=state.emitted, remaining_s=deadline - self._clock()
                )
                if isinstance(err, ProviderRateLimited) and not request.retry_rate_limits:
                    delay = None  # V6: the router tries another model instead of waiting
                self._log_failure(err, attempt, delay, streaming=True)
                if delay is None:
                    raise
                await self._sleep(delay)

    async def complete(self, request: ChatRequest) -> ChatResult:
        deadline = self._clock() + self.total_timeout_s
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._complete_once(request, attempt, deadline)
            except ProviderError as err:
                err.attempts = attempt
                delay = self.policy.next_delay(
                    err, attempt, emitted_content=False, remaining_s=deadline - self._clock()
                )
                if isinstance(err, ProviderRateLimited) and not request.retry_rate_limits:
                    delay = None
                self._log_failure(err, attempt, delay, streaming=False)
                if delay is None:
                    raise
                await self._sleep(delay)

    # ------------------------------------------------------------------ one attempt

    async def _stream_once(
        self, request: ChatRequest, attempt: int, deadline: float, state: _AttemptState
    ) -> AsyncIterator[StreamEvent]:
        payload = build_payload(request, stream=True)
        finish_reason: str | None = None
        usage: Usage | None = None
        calls = _ToolCallParts()
        try:
            async with self._client.stream(
                "POST", "/chat/completions", json=payload, headers=self._headers
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise error_from_response(resp)
                rate_limit = rate_limit_headers(resp)
                async for chunk in iter_sse_json(resp.aiter_lines()):
                    if chunk.get("error"):
                        raise error_from_stream_chunk(chunk["error"])
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        content = delta.get("content")  # `reasoning` deltas are deliberately ignored
                        if content:
                            state.emitted = True
                            yield TextDelta(content)
                        for part in delta.get("tool_calls") or []:
                            calls.add(part)
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                    raw_usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
                    if raw_usage:
                        usage = parse_usage(raw_usage)
                    if self._clock() > deadline:
                        raise ProviderTimeout("Generation exceeded the overall time limit.")
        except StreamEndedEarly as exc:
            raise self._interrupted_or(
                state, ProviderUnavailable("Provider stream ended unexpectedly.")
            ) from exc
        except httpx.TimeoutException as exc:
            raise self._interrupted_or(state, ProviderTimeout("Provider timed out.")) from exc
        except httpx.TransportError as exc:
            raise self._interrupted_or(
                state, ProviderUnavailable(f"Network error talking to provider ({type(exc).__name__}).")
            ) from exc
        except ProviderError as exc:
            # A rejected tool call stays itself even after a progress note: the tool loop handles it.
            if state.emitted and not isinstance(exc, ProviderStreamInterrupted | ProviderToolUseFailed):
                raise self._interrupted_or(state, exc) from exc
            raise

        for call in calls.complete():
            yield ToolCallEvent(call)
        if usage is not None:
            yield UsageEvent(usage)
        yield Finish(reason=finish_reason, attempts=attempt, rate_limit=rate_limit)

    async def _complete_once(self, request: ChatRequest, attempt: int, deadline: float) -> ChatResult:
        payload = build_payload(request, stream=False)
        timeout = max(0.1, deadline - self._clock())
        try:
            resp = await asyncio.wait_for(
                self._client.post("/chat/completions", json=payload, headers=self._headers), timeout
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderTimeout("Provider timed out.") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"Network error talking to provider ({type(exc).__name__}).") from exc
        if resp.status_code != 200:
            raise error_from_response(resp)
        try:
            body = resp.json()
            choice = body["choices"][0]
            text = choice["message"].get("content") or ""
            parts = _ToolCallParts()
            for i, raw in enumerate(choice["message"].get("tool_calls") or []):
                parts.add({"index": i, **raw})
            tool_calls = tuple(parts.complete())
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderMalformedResponse("Provider returned an unexpected response shape.") from exc
        raw_usage = body.get("usage") or (body.get("x_groq") or {}).get("usage")
        return ChatResult(
            text=text,
            usage=parse_usage(raw_usage) if raw_usage else None,
            finish_reason=choice.get("finish_reason"),
            attempts=attempt,
            tool_calls=tool_calls,
        )

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _interrupted_or(state: _AttemptState, err: ProviderError) -> ProviderError:
        if state.emitted:
            return ProviderStreamInterrupted(
                f"Stream interrupted after partial output: {err.message}", detail=err.code
            )
        return err

    @staticmethod
    def _log_failure(err: ProviderError, attempt: int, delay: float | None, *, streaming: bool) -> None:
        log.warning(
            "provider.attempt_failed",
            provider="groq",
            code=err.code,
            status=err.status_code,
            attempt=attempt,
            streaming=streaming,
            retry_after=err.retry_after,
            will_retry=delay is not None,
            retry_in_s=round(delay, 2) if delay is not None else None,
        )


class _AttemptState:
    __slots__ = ("emitted",)

    def __init__(self) -> None:
        self.emitted = False


class _ToolCallParts:
    """Joins tool-call fragments by `index` (id and name come once, arguments may come in pieces)."""

    def __init__(self) -> None:
        self._parts: dict[int, dict[str, Any]] = {}

    def add(self, part: dict[str, Any]) -> None:
        index = part.get("index", 0)
        if not isinstance(index, int):
            raise ProviderMalformedResponse("Provider sent a tool call without a valid index.")
        slot = self._parts.setdefault(index, {"id": None, "name": None, "arguments": []})
        slot["id"] = part.get("id") or slot["id"]
        function = part.get("function") or {}
        slot["name"] = function.get("name") or slot["name"]
        if function.get("arguments"):
            slot["arguments"].append(str(function["arguments"]))

    def complete(self) -> list[ToolCall]:
        out = []
        for index in sorted(self._parts):
            slot = self._parts[index]
            if not slot["name"]:
                raise ProviderMalformedResponse("Provider sent a tool call without a name.")
            out.append(
                ToolCall(
                    id=slot["id"] or f"call_{index}",
                    name=slot["name"],
                    arguments="".join(slot["arguments"]) or "{}",
                )
            )
        return out


# ---------------------------------------------------------------------- mapping functions


def build_payload(request: ChatRequest, *, stream: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": request.model,
        "messages": [_message(m) for m in request.messages],
        "max_tokens": request.max_tokens,
        "stream": stream,
    }
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.reasoning_effort:
        payload["reasoning_effort"] = request.reasoning_effort
    if request.json_mode:
        payload["response_format"] = {"type": "json_object"}
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
            }
            for t in request.tools
        ]
        payload["tool_choice"] = "auto"  # the only choice that works on every model (decision #73)
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _message(m: ChatMessage) -> dict[str, Any]:
    out: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        out["content"] = m.content or None
        out["tool_calls"] = [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
            for c in m.tool_calls
        ]
    if m.role == "tool":
        out["tool_call_id"] = m.tool_call_id
    return out


def parse_usage(raw: dict[str, Any]) -> Usage:
    details = raw.get("completion_tokens_details") or {}
    return Usage(
        input_tokens=raw.get("prompt_tokens"),
        output_tokens=raw.get("completion_tokens"),
        total_tokens=raw.get("total_tokens"),
        reasoning_tokens=details.get("reasoning_tokens"),
    )


def rate_limit_headers(resp: httpx.Response) -> dict[str, str]:
    return {k.lower(): v for k, v in resp.headers.items() if k.lower().startswith("x-ratelimit-")}


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _provider_error(resp: httpx.Response) -> dict[str, Any]:
    try:
        err = resp.json().get("error")
    except (ValueError, AttributeError):
        return {}
    return err if isinstance(err, dict) else {}


def _tool_use_failed(err: dict[str, Any], *, status_code: int | None) -> ProviderToolUseFailed:
    return ProviderToolUseFailed(
        "The model made an invalid tool call.",
        status_code=status_code,
        detail={
            "message": str(err.get("message") or "")[:500],
            "failed_generation": str(err.get("failed_generation") or "")[:500],
        },
    )


def error_from_stream_chunk(err: Any) -> ProviderError:
    """An `error` chunk inside a 200 stream."""
    if isinstance(err, dict) and err.get("code") == "tool_use_failed":
        return _tool_use_failed(err, status_code=err.get("status_code"))
    return ProviderUnavailable("Provider reported an error mid-stream.", detail=err)


def _provider_message(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return str(err.get("message") or "")[:500]
    except (ValueError, AttributeError):
        return resp.text[:500]


def error_from_response(resp: httpx.Response) -> ProviderError:
    status = resp.status_code
    detail = _provider_message(resp)
    kwargs: dict[str, Any] = {"status_code": status, "detail": detail}
    if status in (401, 403):
        return ProviderAuthError("The AI provider rejected our credentials.", **kwargs)
    if status == 413:
        return ProviderRequestTooLarge(
            "This request is larger than the AI provider allows per minute. Shorten the message.", **kwargs
        )
    if status == 429:
        return ProviderRateLimited(
            "The AI provider's rate limit was reached.", retry_after=_retry_after(resp), **kwargs
        )
    if status in (400, 404, 422):
        err = _provider_error(resp)
        if err.get("code") == "tool_use_failed":
            return _tool_use_failed(err, status_code=status)
        if err.get("code") == "json_validate_failed":
            return ProviderJsonInvalid("The model did not return valid JSON.", **kwargs)
        if "reduce the length" in detail.lower() or "context length" in detail.lower():
            return ProviderContextTooLarge("The conversation is too long for this model.", **kwargs)
        return ProviderBadRequest("The AI provider rejected the request.", **kwargs)
    if status == 408 or status == 498 or status >= 500:
        return ProviderUnavailable(
            "The AI provider is temporarily unavailable.", retry_after=_retry_after(resp), **kwargs
        )
    return ProviderBadRequest(f"Unexpected provider response (HTTP {status}).", **kwargs)
