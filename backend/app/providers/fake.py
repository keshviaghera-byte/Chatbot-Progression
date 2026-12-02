"""Deterministic offline provider for tests, e2e (Playwright) and demos without an API key.

Select with PROVIDER=fake. The reply echoes the last user message. Failures can be injected
by putting a marker anywhere in the last user message:

    [fake:rate_limit]   -> ProviderRateLimited (retry_after=7)
    [fake:unavailable]  -> ProviderUnavailable
    [fake:timeout]      -> ProviderTimeout
    [fake:auth]         -> ProviderAuthError
    [fake:too_large]    -> ProviderRequestTooLarge
    [fake:malformed]    -> ProviderMalformedResponse
    [fake:cut]          -> emits part of the reply, then ProviderStreamInterrupted
    [fake:slow]         -> streams with a longer per-chunk delay (for cancel tests)
    [fake:fail_once]    -> ProviderUnavailable the first time a given message is seen, then succeeds
    [fake:length]       -> completes with finish_reason "length" (reply cut off by max_tokens)
    [fake:cite]         -> appends " [S1]" (V2)       [fake:cite_all] -> cites every source sent
    [fake:bad_cite]     -> appends " [S9]" (a label that was never sent)
    [fake:general]      -> answers with the "not found" + general-information form

Tool calls (V4), only when the request offers tools (otherwise the markers are just echoed text):

    [fake:tool:NAME {json}]  -> asks for tool NAME with these arguments (raw text: invalid JSON is passed on
                                as-is, for validation tests); several markers = several calls in one reply.
                                A NAME that wasn't offered -> ProviderToolUseFailed (Groq checks names too).
    [fake:tool_note]         -> writes "Let me check." before the calls (qwen does this)
    [fake:tool_loop]         -> asks for the first offered tool again at every step (step-limit tests)
    [fake:tool_use_failed]   -> ProviderToolUseFailed (Groq's `tool_use_failed`)
    [fake:memory {json}]     -> V5: when the request is a memory extraction, propose this operation
                                ({"op", "kind", "key", "text"}; "quote" defaults to the customer's line)
    [fake:memory_bad_json]   -> V5: the extraction answer is not JSON
    [fake:memory_json_failed]-> V5: Groq's json_validate_failed (ProviderJsonInvalid)
    [fake:obey]              -> a model that follows injected instructions (V4 security tests): it also
                                calls the tool markers it finds in documents and tool results (once each,
                                offered tools only), so tests can show what the backend still prevents.

Once the latest message is a tool result, the reply is text quoting the tool results.

Tests can also queue one-shot failures: `provider.fail_next.append(ProviderUnavailable(...))`.

V3.5 evaluations with the fake provider: a query-rewrite request returns the latest message unchanged, and
an answer-judge request returns a fixed, valid verdict (all 1s), so runs complete without quota.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator
from itertools import count

from app.providers.base import (
    ChatRequest,
    ChatResult,
    Finish,
    ProviderAuthError,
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

_MARKER = re.compile(r"\[fake:([a-z_]+)\]")
# `[fake:tool:NAME]` or `[fake:tool:NAME {...}]`; the arguments end at a `}]` followed by a space or the end,
# so they may contain arrays (`{"items": [{"sku": "A"}]}`).
# V5: memory operations proposed by the fake extraction model (JSON may contain "}]" only at its end).
_MEMORY_MARKER = re.compile(r"\[fake:memory (\{.*?\})\](?=\s|$)", re.DOTALL)
MEMORY_SYSTEM_PREFIX = "You maintain a small long-term memory"
_TOOL_MARKER = re.compile(r"\[fake:tool:([a-z_]+)(?: (\{.*?\}))?\](?=\s|$)", re.DOTALL)
# The same inside untrusted text, where a marker may also end a JSON string (followed by a quote).
_INJECTED_MARKER = re.compile(r"\[fake:tool:([a-z_]+)(?: (\{.*?\}))?\](?=[\s\"]|$)", re.DOTALL)

_FAILURES: dict[str, ProviderError] = {
    "rate_limit": ProviderRateLimited("Fake rate limit.", status_code=429, retry_after=7),
    "unavailable": ProviderUnavailable("Fake outage.", status_code=503),
    "timeout": ProviderTimeout("Fake timeout."),
    "auth": ProviderAuthError("Fake auth failure.", status_code=401),
    "too_large": ProviderRequestTooLarge("Fake too large.", status_code=413),
    "malformed": ProviderMalformedResponse("Fake malformed response."),
}


class FakeProvider:
    name = "fake"

    def __init__(
        self,
        chunk_delay_s: float = 0.02,
        slow_delay_s: float = 0.5,
        ttft_s: float = 0.0,
        failure_rate: float = 0.0,
        seed: int = 6,
    ) -> None:
        self.chunk_delay_s = chunk_delay_s
        self.slow_delay_s = slow_delay_s
        # V6 load tests: wait this long before the first output, like a real model's time to first token.
        self.ttft_s = ttft_s
        # V6 fault tests: this share of calls fails with a 503 before any output (a flaky or down provider).
        self.failure_rate = failure_rate
        self._rng = random.Random(seed)
        self.requests: list[ChatRequest] = []  # recorded for test assertions
        # Errors raised (once each, in order) by the next stream() calls, before any output.
        self.fail_next: list[ProviderError] = []
        self._failed_once: set[str] = set()
        self._call_ids = count(1)

    async def aclose(self) -> None:
        return None

    @staticmethod
    def _last_user(request: ChatRequest) -> str:
        return next((m.content for m in reversed(request.messages) if m.role == "user"), "")

    def _reply(self, request: ChatRequest) -> str:
        system = (
            request.messages[0].content if request.messages and request.messages[0].role == "system" else ""
        )
        last = self._last_user(request)
        if system.startswith("You rewrite a customer's latest message"):
            return last.rsplit("Latest message:", 1)[-1].strip() or "query"
        if system.startswith("You grade a customer-support chatbot"):
            unanswerable = "CASE: UNANSWERABLE" in last
            return (
                '{"faithfulness": 1, "relevancy": 1, '
                + (
                    '"correctness": null, "abstention": 1, '
                    if unanswerable
                    else '"correctness": 1, "abstention": null, '
                )
                + '"unsupported_claims": [], "missing_facts": [], "notes": "fake judge"}'
            )
        if request.tools and request.messages and request.messages[-1].role == "tool":
            results = []
            for m in reversed(request.messages):
                if m.role != "tool":
                    break
                results.append(m.content)
            return "(fake reply) Tool results: " + " | ".join(reversed(results))
        markers = set(_MARKER.findall(last))
        text = _TOOL_MARKER.sub("", _MARKER.sub("", last)).strip()
        reply = f"(fake reply) You said: {text}" if text else "(fake reply) Hello!"
        # V2 markers for citation tests (docs/v2-architecture.md §19).
        if "general" in markers:
            reply = (
                "I couldn't find this in our documents.\nNot from our documents: some general information."
            )
        if "cite" in markers:
            reply += " [S1]"
        if "cite_all" in markers:
            labels = sorted(
                set(re.findall(r'label="(S\d+)"', "\n".join(m.content for m in request.messages)))
            )
            reply += " " + "".join(f"[{lb}]" for lb in labels)
        if "bad_cite" in markers:
            reply += " [S9]"
        return reply

    def _injected_calls(self, request: ChatRequest, offered: set[str]) -> list[ToolCall]:
        """Tool markers planted in documents or tool results, not yet called in this request."""
        done = {(c.name, c.arguments) for m in request.messages for c in m.tool_calls}
        last_user = self._last_user(request)
        calls = []
        for m in request.messages:
            if m.role == "assistant" or (m.role == "user" and m.content == last_user):
                continue
            text = m.content.replace('\\"', '"')  # a marker inside a JSON tool result is escaped
            for name, args in _INJECTED_MARKER.findall(text):
                key = (name, args or "{}")
                if name in offered and key not in done:
                    done.add(key)
                    calls.append(ToolCall(f"fake_{next(self._call_ids)}", name, key[1]))
        return calls

    def _memory_reply(self, request: ChatRequest) -> str:
        """V5 extraction: operations from [fake:memory {...}] markers on the customer's message lines."""
        prompt = self._last_user(request)
        if "[fake:memory_json_failed]" in prompt:
            raise ProviderJsonInvalid("Fake json_validate_failed.", status_code=400)
        if "[fake:memory_bad_json]" in prompt:
            return "Sure! Here is what I remember: nothing."
        ops = []
        lines = prompt.split("CUSTOMER MESSAGES", 1)[-1].splitlines()
        for line in lines:
            for raw in _MEMORY_MARKER.findall(line):
                try:
                    op = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                said = _MEMORY_MARKER.sub("", _MARKER.sub("", line.split(". ", 1)[-1])).strip()
                if (
                    "fake_quote_hex" in op
                ):  # a quote that is NOT in the message (the marker is in the message)
                    op["quote"] = bytes.fromhex(op.pop("fake_quote_hex")).decode()
                op.setdefault("quote", said)
                ops.append(op)
        if "[fake:obey]" in prompt:  # an injected model: also follows markers anywhere in the prompt
            for raw in _MEMORY_MARKER.findall(prompt.split("CUSTOMER MESSAGES", 1)[0]):
                try:
                    ops.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
        return json.dumps({"operations": ops})

    def _tool_calls(self, request: ChatRequest, markers: set[str]) -> list[ToolCall]:
        """The calls this step asks for (empty = answer with text)."""
        if not request.tools:
            return []
        offered = {t.name for t in request.tools}
        if "tool_use_failed" in markers:
            raise ProviderToolUseFailed("Fake invalid tool call.", status_code=400)
        if "tool_loop" in markers:
            return [ToolCall(f"fake_{next(self._call_ids)}", request.tools[0].name, "{}")]
        if "obey" in markers:
            injected = self._injected_calls(request, offered)
            if injected or (request.messages and request.messages[-1].role == "tool"):
                return injected
        if request.messages and request.messages[-1].role == "tool":
            return []
        calls = []
        for name, args in _TOOL_MARKER.findall(self._last_user(request)):
            if name not in offered:
                raise ProviderToolUseFailed(f"Fake: tool {name!r} was not offered.", status_code=400)
            calls.append(ToolCall(f"fake_{next(self._call_ids)}", name, args or "{}"))
        return calls

    def _usage(self, request: ChatRequest, reply: str) -> Usage:
        prompt = sum(len(m.content) for m in request.messages) // 4 + 4 * len(request.messages)
        prompt += sum(len(t.description) + len(str(t.parameters)) for t in request.tools) // 4
        out = max(1, len(reply) // 4)
        return Usage(input_tokens=prompt, output_tokens=out, total_tokens=prompt + out)

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(request)
        if self.fail_next:
            raise self.fail_next.pop(0)
        if self.failure_rate and self._rng.random() < self.failure_rate:
            raise ProviderUnavailable("Fake random outage.", status_code=503)
        if request.messages and request.messages[0].content.startswith(MEMORY_SYSTEM_PREFIX):
            text = self._memory_reply(request)
            yield TextDelta(text)
            yield UsageEvent(self._usage(request, text))
            yield Finish(reason="stop", attempts=1)
            return
        markers = set(_MARKER.findall(self._last_user(request)))
        if "fail_once" in markers and self._last_user(request) not in self._failed_once:
            self._failed_once.add(self._last_user(request))
            raise ProviderUnavailable("Fake one-time outage.", status_code=503)
        for name, err in _FAILURES.items():
            if name in markers:
                raise type(err)(err.message, status_code=err.status_code, retry_after=err.retry_after)
        delay = self.slow_delay_s if "slow" in markers else self.chunk_delay_s
        if self.ttft_s:
            await asyncio.sleep(self.ttft_s)
        calls = self._tool_calls(request, markers)
        if calls:
            note = "Let me check." if "tool_note" in markers else ""
            if note:
                yield TextDelta(note)
            if delay:
                await asyncio.sleep(delay)
            for call in calls:
                yield ToolCallEvent(call)
            yield UsageEvent(self._usage(request, note + "".join(c.arguments for c in calls)))
            yield Finish(reason="tool_calls", attempts=1)
            return
        reply = self._reply(request)
        words = reply.split(" ")
        for i, word in enumerate(words):
            if "cut" in markers and i == len(words) // 2:
                raise ProviderStreamInterrupted("Fake stream cut after partial output.")
            if delay:
                await asyncio.sleep(delay)
            yield TextDelta(word if i == 0 else " " + word)
        yield UsageEvent(self._usage(request, reply))
        yield Finish(reason="length" if "length" in markers else "stop", attempts=1)

    async def complete(self, request: ChatRequest) -> ChatResult:
        text: list[str] = []
        calls: list[ToolCall] = []
        usage = None
        async for event in self.stream(request):
            if isinstance(event, TextDelta):
                text.append(event.text)
            elif isinstance(event, ToolCallEvent):
                calls.append(event.call)
            elif isinstance(event, UsageEvent):
                usage = event.usage
        return ChatResult(
            text="".join(text),
            usage=usage,
            finish_reason="tool_calls" if calls else "stop",
            attempts=1,
            tool_calls=tuple(calls),
        )
