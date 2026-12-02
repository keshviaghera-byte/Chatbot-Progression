"""Provider-independent types and errors.

Application code (chat orchestration, context building) only uses these types. Each provider
adapter translates them to and from its own REST API (roadmap §6.5, §41.1).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


# --- Requests -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may ask for (V4). `parameters` is a JSON schema object."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the model asked for. `arguments` is the raw JSON text the model wrote: it is a request,
    not trusted input; the tool framework parses and validates it (docs/v4-plan.md §B)."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str
    # Assistant messages that asked for tools (V4); content may then be "" (or a progress note).
    tool_calls: tuple[ToolCall, ...] = ()
    # `tool` messages: the id of the call this message is the result of.
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChatRequest:
    model: str
    messages: list[ChatMessage]
    max_tokens: int
    temperature: float | None = None
    # Only sent to models flagged `reasoning = true` in the registry.
    reasoning_effort: str | None = None
    # Tools offered to the model (V4), always with `tool_choice: auto`. Empty = a plain text request; that is
    # also how a text answer is forced: `tool_choice` none/required/named fail on gpt-oss (decision #73).
    tools: tuple[ToolSpec, ...] = ()
    # V5: ask for a JSON object (Groq JSON mode, probed: docs/providers.md -> Memory extraction).
    json_mode: bool = False
    # V6 routing (app/providers/routing.py, docs/v6-plan.md §A): what the call is for, which picks the
    # fallback models; and whether another model may answer if this one is rate limited or down.
    task: str = "chat"
    allow_fallback: bool = True
    # V6: retry a 429 on this same model (False when the router has another model to try instead).
    retry_rate_limits: bool = True


# --- Responses / stream events ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    reasoning_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class UsageEvent:
    usage: Usage


@dataclass(frozen=True, slots=True)
class Finish:
    reason: str | None
    attempts: int
    # Parsed x-ratelimit-* headers of the successful attempt, if the provider sends them.
    rate_limit: dict[str, str] = field(default_factory=dict)
    # V6: the model that actually answered and whether it was the requested one ("primary") or a fallback.
    model: str | None = None
    route: str = "primary"


@dataclass(frozen=True, slots=True)
class ToolCallEvent:
    """A complete tool call, emitted once the stream has ended (calls may arrive in fragments)."""

    call: ToolCall


StreamEvent = TextDelta | ToolCallEvent | UsageEvent | Finish


@dataclass(frozen=True, slots=True)
class ChatResult:
    text: str
    usage: Usage | None
    finish_reason: str | None
    attempts: int
    tool_calls: tuple[ToolCall, ...] = ()
    model: str | None = None  # V6: see Finish
    route: str = "primary"


# --- Errors -----------------------------------------------------------------------


class ProviderError(Exception):
    """Normalized provider failure. `code` is the public error code; `retryable` drives retry policy."""

    code = "provider_error"
    retryable = False
    http_status = 502

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        attempts: int = 1,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after
        self.attempts = attempts
        self.detail = detail
        self.model: str | None = None  # V6: the last model tried (set by the router)
        self.models_tried: tuple[str, ...] = ()


class ProviderNotConfigured(ProviderError):
    code = "provider_not_configured"
    http_status = 503


class ProviderAuthError(ProviderError):
    code = "provider_auth"
    http_status = 502


class ProviderBadRequest(ProviderError):
    code = "provider_bad_request"
    http_status = 502


class ProviderToolUseFailed(ProviderBadRequest):
    """The provider rejected the model's own tool call (Groq `tool_use_failed`, also sent mid-stream after
    HTTP 200). Not retried as-is: the tool loop retries the step once without tools (decision #73)."""

    code = "tool_use_failed"


class ProviderJsonInvalid(ProviderBadRequest):
    """JSON mode was asked for and the provider couldn't produce valid JSON (Groq `json_validate_failed`,
    seen on gpt-oss-20b in the V5 probe). Not retried: the caller skips the step (decision #83)."""

    code = "json_validate_failed"


class ProviderContextTooLarge(ProviderBadRequest):
    code = "context_too_large"
    http_status = 413


class ProviderRequestTooLarge(ProviderError):
    """The single request exceeds the account's per-minute token limit; retrying can never succeed."""

    code = "request_too_large"
    http_status = 413


class ProviderRateLimited(ProviderError):
    code = "provider_rate_limited"
    retryable = True
    http_status = 429


class ProviderNoCapacity(ProviderError):
    """V6: every model that could do this task is rate limited or failing right now (no request was sent).
    `retry_after` is when the first one is expected back."""

    code = "service_busy"
    http_status = 503


class ProviderUnavailable(ProviderError):
    code = "provider_unavailable"
    retryable = True
    http_status = 503


class ProviderTimeout(ProviderError):
    code = "provider_timeout"
    retryable = True
    http_status = 504


class ProviderMalformedResponse(ProviderError):
    code = "provider_bad_response"
    http_status = 502


class ProviderStreamInterrupted(ProviderError):
    """The stream broke after content was already emitted. Never retried automatically."""

    code = "provider_stream_interrupted"
    http_status = 502


# --- Adapter protocol ---------------------------------------------------------------


class ProviderAdapter(Protocol):
    name: str

    def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Yield TextDelta*, then ToolCallEvent* (if the model asked for tools), then optionally UsageEvent,
        then exactly one Finish. Raises ProviderError."""
        ...

    async def complete(self, request: ChatRequest) -> ChatResult: ...

    async def aclose(self) -> None: ...
