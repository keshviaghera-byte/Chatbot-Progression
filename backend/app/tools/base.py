"""The V4 tool framework (docs/v4-plan.md §B): a model's tool call is a request; this module decides.

For every call the backend (never the model) does, in order:
1. find the tool among the ones offered for this turn (else `unknown_tool`);
2. parse and validate the arguments with the tool's Pydantic `Input` (else `invalid_args`);
3. check that this user may run it (else `forbidden`);
4. run it with its timeout (else `timeout` / `error`);
5. normalise the result to a small JSON object, cut to `MAX_RESULT_CHARS`.

A `draft`/`action` tool is never run at step 4: its call is checked (`prepare`) and becomes a pending
action (`awaiting_confirmation`) that only the customer's click runs (app/tools/actions.py, plan §D).

The user, the conversation and the database come from `ToolContext`, built by the backend from the
session: a tool never takes a user id from its arguments.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.runtime import RuntimeSettings
from app.core.logging import get_logger
from app.providers.base import ToolCall, ToolSpec
from app.retrieval.prompt import escape_untrusted

log = get_logger(__name__)

# What the model gets back from one call, at most (~300 tokens): results are data, not documents.
MAX_RESULT_CHARS = 1200
# What is kept of unparseable arguments in the log.
MAX_RAW_ARGS_CHARS = 500
# Longer arguments are refused before parsing (every real input fits in ~1,500 characters).
MAX_ARGS_CHARS = 8000

Effect = Literal["read", "draft", "action"]


@dataclass(frozen=True)
class ToolContext:
    """Who is asking, from the session. Tools must use these, not anything the model wrote."""

    db: AsyncSession
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    runtime: RuntimeSettings
    is_admin: bool = False
    # Set only when a confirmed action runs: the pending call being carried out (idempotency key).
    action_id: uuid.UUID | None = None


class ToolInput(BaseModel):
    """Base for tool inputs: unknown fields are refused, strings are stripped."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Tool:
    """Subclass and set the class attributes; implement `run`."""

    name: ClassVar[str]
    description: ClassVar[str]  # what the model reads on every step: keep it short (decision #73)
    Input: ClassVar[type[ToolInput]]
    effect: ClassVar[Effect] = "read"
    timeout_s: ClassVar[float] = 5.0
    # For Admin -> Tools (V4 step 6): a name and who may use it, in plain words.
    title: ClassVar[str] = ""
    audience: ClassVar[str] = "Everyone who can chat"

    def label(self, arguments: dict[str, Any]) -> str:
        """What the customer sees for this step ("Look up product EL-PH-2210"). `arguments` may be
        unvalidated (shown while the call starts): read them defensively and keep it short."""
        return self.name.replace("_", " ").capitalize()

    def allowed(self, ctx: ToolContext) -> bool:
        """Backend permission check, before running. Signed-in chat users by default."""
        return True

    async def run(self, ctx: ToolContext, args: Any) -> dict[str, Any]:
        raise NotImplementedError

    # --- draft/action tools only (effect != "read")

    async def prepare(self, ctx: ToolContext, args: Any) -> str | None:
        """Checks before asking the customer to confirm; a message means the call is refused."""
        return None

    def summary(self, args: Any) -> list[dict[str, str]]:
        """What will happen, as label/value rows for the confirmation card."""
        return []

    def done_message(self, result: dict[str, Any]) -> str:
        """The reply added to the chat once the confirmed action ran."""
        return "Done."

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=compact_schema(self.Input))


# Limits the backend enforces anyway (Input validation): not worth their tokens on every model step.
_DROPPED_KEYS = {"title", "default", "maxLength", "minLength", "maxItems", "minItems", "maximum", "minimum"}


def compact_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The input's JSON schema, trimmed for the model: `$defs` inlined, optional fields without their
    `null` branch, no titles, defaults or size limits. Validation still uses the full `Input`."""
    full = model.model_json_schema()
    defs = full.pop("$defs", {})

    def strip(node: Any) -> Any:
        if isinstance(node, list):
            return [strip(v) for v in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return strip(defs[node["$ref"].rsplit("/", 1)[-1]])
        any_of = node.get("anyOf")
        if isinstance(any_of, list):
            rest = [v for v in any_of if v != {"type": "null"}]
            if len(rest) == 1:  # Optional[X]: X (it is simply not required)
                node = {**{k: v for k, v in node.items() if k != "anyOf"}, **rest[0]}
        return {k: strip(v) for k, v in node.items() if k not in _DROPPED_KEYS}

    schema = strip(full)
    schema.setdefault("properties", {})
    schema["additionalProperties"] = False
    return schema


def spec_tokens(specs: list[ToolSpec] | tuple[ToolSpec, ...]) -> int:
    """Rough prompt cost of the tool descriptions. Groq formats them more verbosely than this JSON:
    5 tools measured +680 tokens on qwen (docs/providers.md), so the JSON size is doubled."""
    if not specs:
        return 0
    text = json.dumps(
        [{"name": s.name, "description": s.description, "parameters": s.parameters} for s in specs]
    )
    return len(text) // 2 + 20


Status = Literal[
    "ok",
    "invalid_args",
    "unknown_tool",
    "forbidden",
    "timeout",
    "error",
    "skipped",
    "awaiting_confirmation",
    "confirmed",
    "rejected",
]

AWAITING_NOTE = (
    "Nothing has been done yet. The customer sees a card with Confirm and Cancel under your reply and "
    "must press Confirm. Tell them briefly what will happen and ask them to confirm; never say it is done."
)


@dataclass
class ToolOutcome:
    call: ToolCall
    status: Status
    arguments: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str | None = None
    latency_ms: int = 0
    # The tool_calls row id (known before it is stored, so a pending action can be named while streaming).
    record_id: uuid.UUID = field(default_factory=uuid.uuid4)
    expires_at: datetime | None = None

    def model_content(self) -> str:
        """The `tool` message for the model: JSON, with our block tags neutralised (untrusted data)."""
        body: dict[str, Any] = {"status": self.status}
        if self.result is not None:
            body["result"] = self.result
        if self.error:
            body["error"] = self.error
        return escape_untrusted(json.dumps(body, ensure_ascii=False, default=str))


def normalise(result: Any) -> dict[str, Any]:
    """A JSON object of at most MAX_RESULT_CHARS; longer results are cut and marked."""
    if not isinstance(result, dict):
        result = {"value": result}
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) <= MAX_RESULT_CHARS:
        return json.loads(text)
    return {"truncated": True, "partial": text[: MAX_RESULT_CHARS - 40]}


def label_for(tools: dict[str, Tool], name: str, arguments: Any) -> str:
    """A display label for a call, from raw JSON text or a stored arguments dict; never raises."""
    tool = tools.get(name)
    if tool is None:
        return "Unknown action"
    if isinstance(arguments, dict) and isinstance(arguments.get("_raw"), str):
        arguments = arguments["_raw"]  # stored unvalidated arguments: label them as they were sent
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    try:
        text = tool.label(arguments)
    except Exception:
        text = tool.name
    return " ".join(str(text).split())[:100]


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors()[:3]:
        where = ".".join(str(p) for p in e["loc"]) or "arguments"
        parts.append(f"{where}: {e['msg']}")
    return "Invalid arguments: " + "; ".join(parts)


async def execute(
    tools: dict[str, Tool],
    call: ToolCall,
    ctx_factory: Callable[[], Awaitable[Any]],
) -> ToolOutcome:
    """Run one call through steps 1-5. `ctx_factory` opens the context (an async context manager that
    yields a ToolContext), so each call gets its own database session."""
    start = time.perf_counter()

    def done(outcome: ToolOutcome) -> ToolOutcome:
        outcome.latency_ms = round((time.perf_counter() - start) * 1000)
        return outcome

    tool = tools.get(call.name)
    if tool is None:
        return done(ToolOutcome(call, "unknown_tool", error=f"There is no tool named {call.name[:64]!r}."))
    if len(call.arguments) > MAX_ARGS_CHARS:
        return done(
            ToolOutcome(
                call,
                "invalid_args",
                arguments={"_raw": call.arguments[:MAX_RAW_ARGS_CHARS]},
                error="Invalid arguments: too long.",
            )
        )
    try:
        raw = json.loads(call.arguments or "{}")
    except (json.JSONDecodeError, RecursionError):  # RecursionError: absurdly deep nesting
        return done(
            ToolOutcome(
                call,
                "invalid_args",
                arguments={"_raw": call.arguments[:MAX_RAW_ARGS_CHARS]},
                error="Invalid arguments: not valid JSON.",
            )
        )
    if not isinstance(raw, dict):
        return done(
            ToolOutcome(
                call,
                "invalid_args",
                arguments={"_raw": call.arguments[:MAX_RAW_ARGS_CHARS]},
                error="Invalid arguments: expected a JSON object.",
            )
        )
    try:
        args = tool.Input.model_validate(raw)
    except ValidationError as exc:
        return done(
            ToolOutcome(
                call,
                "invalid_args",
                arguments={"_raw": call.arguments[:MAX_RAW_ARGS_CHARS]},
                error=_validation_message(exc),
            )
        )
    arguments = args.model_dump(mode="json", exclude_none=True)
    try:
        async with ctx_factory() as ctx:
            if not tool.allowed(ctx):
                return done(
                    ToolOutcome(call, "forbidden", arguments, error="You are not allowed to use this.")
                )
            if tool.effect != "read":
                problem = await asyncio.wait_for(tool.prepare(ctx, args), tool.timeout_s)
                if problem:
                    return done(ToolOutcome(call, "invalid_args", arguments, error=problem))
                minutes = ctx.runtime.tool_confirmation_minutes
                pending = {
                    "awaiting_confirmation": True,
                    "what": {row["label"]: row["value"] for row in tool.summary(args)},
                    "note": AWAITING_NOTE,
                }
                return done(
                    ToolOutcome(
                        call,
                        "awaiting_confirmation",
                        arguments,
                        result=normalise(pending),
                        expires_at=datetime.now(UTC) + timedelta(minutes=minutes),
                    )
                )
            result = await asyncio.wait_for(tool.run(ctx, args), tool.timeout_s)
    except TimeoutError:
        return done(ToolOutcome(call, "timeout", arguments, error="The lookup took too long."))
    except Exception as exc:
        log.warning("tool.failed", tool=call.name, error_type=type(exc).__name__)
        return done(ToolOutcome(call, "error", arguments, error="The lookup failed."))
    return done(ToolOutcome(call, "ok", arguments, result=normalise(result)))
