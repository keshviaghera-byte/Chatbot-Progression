"""V4 step 1: tool calling in the provider layer (Groq over mocked HTTP, and the fake provider).

Stream shapes are the ones observed by scripts/probe_tools.py (docs/providers.md → Tool calling).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from app.providers.base import (
    ChatMessage,
    ChatRequest,
    Finish,
    ProviderMalformedResponse,
    ProviderToolUseFailed,
    ProviderUnavailable,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    ToolSpec,
    UsageEvent,
)
from app.providers.fake import FakeProvider
from app.providers.groq import GroqProvider, build_payload
from app.providers.retry import RetryPolicy

BASE = "https://groq.test/openai/v1"
URL = f"{BASE}/chat/completions"

ORDER_TOOL = ToolSpec(
    name="get_order_status",
    description="Status of one of the signed-in customer's orders.",
    parameters={
        "type": "object",
        "properties": {"order_number": {"type": "string"}},
        "required": ["order_number"],
    },
)
PRODUCT_TOOL = ToolSpec(
    name="lookup_product",
    description="Find a product by SKU.",
    parameters={"type": "object", "properties": {"sku": {"type": "string"}}},
)
TOOLS = (ORDER_TOOL, PRODUCT_TOOL)


def req(*messages: ChatMessage, tools: tuple[ToolSpec, ...] = TOOLS) -> ChatRequest:
    return ChatRequest(model="qwen/qwen3.8-27b", messages=list(messages), max_tokens=300, tools=tools)


USER = ChatMessage("user", "Where is my order KRT-1042?")
USAGE = {"prompt_tokens": 737, "completion_tokens": 51, "total_tokens": 788}


def sse(*chunks: dict, done: bool = True) -> bytes:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    if done:
        body += "data: [DONE]\n\n"
    return body.encode()


def delta(finish: str | None = None, **d) -> dict:
    return {"choices": [{"index": 0, "delta": d, "finish_reason": finish}]}


def tool_part(index: int, *, id: str | None = None, name: str | None = None, args: str | None = None) -> dict:
    part: dict = {"index": index, "type": "function", "function": {}}
    if id:
        part["id"] = id
    if name:
        part["function"]["name"] = name
    if args is not None:
        part["function"]["arguments"] = args
    return part


def stream_response(body: bytes, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=body, headers={"content-type": "text/event-stream"})


class NoSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
async def groq() -> AsyncIterator[GroqProvider]:
    p = GroqProvider(api_key="test-key", base_url=BASE, policy=RetryPolicy(max_attempts=3), sleep=NoSleep())
    yield p
    await p.aclose()


async def events_of(provider, request: ChatRequest) -> list:
    return [e async for e in provider.stream(request)]


# ------------------------------------------------------------------ request payload


def test_payload_offers_tools_with_auto_choice_and_omits_them_otherwise() -> None:
    sent = build_payload(req(USER), stream=True)
    assert sent["tool_choice"] == "auto"
    assert sent["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_order_status",
                "description": ORDER_TOOL.description,
                "parameters": ORDER_TOOL.parameters,
            },
        },
        {
            "type": "function",
            "function": {
                "name": "lookup_product",
                "description": PRODUCT_TOOL.description,
                "parameters": PRODUCT_TOOL.parameters,
            },
        },
    ]
    # No tools = a plain text request: the way to force a text answer (decision #73).
    plain = build_payload(req(USER, tools=()), stream=True)
    assert "tools" not in plain and "tool_choice" not in plain


def test_payload_carries_the_tool_round_trip() -> None:
    call = ToolCall("call_1", "get_order_status", '{"order_number":"KRT-1042"}')
    sent = build_payload(
        req(
            USER,
            ChatMessage("assistant", "", tool_calls=(call,)),
            ChatMessage("tool", '{"status":"Shipped"}', tool_call_id="call_1"),
        ),
        stream=False,
    )
    assert sent["messages"][1] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_order_status", "arguments": '{"order_number":"KRT-1042"}'},
            }
        ],
    }
    assert sent["messages"][2] == {
        "role": "tool",
        "content": '{"status":"Shipped"}',
        "tool_call_id": "call_1",
    }
    # A progress note written before the call is kept as the assistant's content.
    noted = build_payload(
        req(USER, ChatMessage("assistant", "Let me check.", tool_calls=(call,))), stream=False
    )
    assert noted["messages"][1]["content"] == "Let me check."


# ------------------------------------------------------------------ streamed calls


@respx.mock
async def test_stream_emits_note_then_whole_call_as_groq_sends_it(groq: GroqProvider) -> None:
    # The shape observed on qwen: a progress note, then the call in one delta, finish_reason tool_calls.
    body = sse(
        delta(role="assistant", content=""),
        delta(content="Let me check the status of your order KRT-1042.\n\n"),
        delta(
            tool_calls=[
                tool_part(0, id="gd9g2c8db", name="get_order_status", args='{"order_number":"KRT-1042"}')
            ]
        ),
        {**delta(finish="tool_calls"), "x_groq": {"usage": USAGE}},
    )
    respx.post(URL).mock(return_value=stream_response(body))
    events = await events_of(groq, req(USER))

    assert [type(e) for e in events] == [TextDelta, ToolCallEvent, UsageEvent, Finish]
    assert events[1].call == ToolCall("gd9g2c8db", "get_order_status", '{"order_number":"KRT-1042"}')
    assert events[-1].reason == "tool_calls"


@respx.mock
async def test_stream_joins_fragmented_arguments_by_index(groq: GroqProvider) -> None:
    body = sse(
        delta(tool_calls=[tool_part(0, id="a", name="get_order_status", args='{"order_')]),
        delta(tool_calls=[tool_part(1, id="b", name="lookup_product", args="")]),
        delta(
            tool_calls=[tool_part(0, args='number":"KRT-1042"}'), tool_part(1, args='{"sku":"EL-PH-2210"}')]
        ),
        delta(finish="tool_calls"),
    )
    respx.post(URL).mock(return_value=stream_response(body))
    calls = [e.call for e in await events_of(groq, req(USER)) if isinstance(e, ToolCallEvent)]
    assert calls == [
        ToolCall("a", "get_order_status", '{"order_number":"KRT-1042"}'),
        ToolCall("b", "lookup_product", '{"sku":"EL-PH-2210"}'),
    ]


@respx.mock
async def test_call_without_arguments_or_id_gets_defaults(groq: GroqProvider) -> None:
    body = sse(delta(tool_calls=[tool_part(0, name="get_business_info")]), delta(finish="tool_calls"))
    respx.post(URL).mock(return_value=stream_response(body))
    calls = [e.call for e in await events_of(groq, req(USER)) if isinstance(e, ToolCallEvent)]
    assert calls == [ToolCall("call_0", "get_business_info", "{}")]


@respx.mock
async def test_invalid_json_arguments_are_passed_on_raw_for_the_tool_layer(groq: GroqProvider) -> None:
    body = sse(delta(tool_calls=[tool_part(0, id="x", name="get_order_status", args="{oops")]))
    respx.post(URL).mock(return_value=stream_response(body))
    calls = [e.call for e in await events_of(groq, req(USER)) if isinstance(e, ToolCallEvent)]
    assert calls[0].arguments == "{oops"


@respx.mock
async def test_call_without_a_name_is_a_malformed_response(groq: GroqProvider) -> None:
    body = sse(delta(tool_calls=[tool_part(0, id="x", args="{}")]), delta(finish="tool_calls"))
    route = respx.post(URL).mock(return_value=stream_response(body))
    with pytest.raises(ProviderMalformedResponse):
        await events_of(groq, req(USER))
    assert route.call_count == 1


@respx.mock
async def test_streamed_tool_use_failed_is_its_own_error_and_not_retried(groq: GroqProvider) -> None:
    # Observed on gpt-oss: HTTP 200, then `event: error` with code tool_use_failed.
    error = {
        "error": {
            "message": "Tool choice is none, but model called a tool",
            "type": "invalid_request_error",
            "code": "tool_use_failed",
            "failed_generation": '{"name": "get_order_status"}',
            "status_code": 400,
        }
    }
    body = b"event: error\n" + sse(error, done=False)
    route = respx.post(URL).mock(return_value=stream_response(body))
    with pytest.raises(ProviderToolUseFailed) as exc:
        await events_of(groq, req(USER))
    assert route.call_count == 1
    assert exc.value.code == "tool_use_failed" and exc.value.status_code == 400
    assert exc.value.detail["failed_generation"] == '{"name": "get_order_status"}'


@respx.mock
async def test_tool_use_failed_after_a_progress_note_stays_tool_use_failed(groq: GroqProvider) -> None:
    error = {"error": {"code": "tool_use_failed", "message": "bad call", "status_code": 400}}
    body = sse(delta(content="Let me check."), error, done=False)
    respx.post(URL).mock(return_value=stream_response(body))
    with pytest.raises(ProviderToolUseFailed):
        await events_of(groq, req(USER))


@respx.mock
async def test_other_mid_stream_errors_are_still_unavailable(groq: GroqProvider) -> None:
    body = sse({"error": {"message": "overloaded"}}, done=False)
    respx.post(URL).mock(return_value=stream_response(body))
    with pytest.raises(ProviderUnavailable):
        await events_of(groq, req(USER))


# ------------------------------------------------------------------ non-streamed


@respx.mock
async def test_complete_returns_tool_calls(groq: GroqProvider) -> None:
    body = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "reasoning": "Need order status.",
                    "tool_calls": [
                        {
                            "id": "fc_1",
                            "type": "function",
                            "function": {"name": "get_order_status", "arguments": '{"order_number":"KRT-1"}'},
                        }
                    ],
                },
            }
        ],
        "usage": USAGE,
    }
    respx.post(URL).mock(return_value=httpx.Response(200, json=body))
    result = await groq.complete(req(USER))
    assert result.text == "" and result.finish_reason == "tool_calls"
    assert result.tool_calls == (ToolCall("fc_1", "get_order_status", '{"order_number":"KRT-1"}'),)


@respx.mock
async def test_400_tool_use_failed_is_its_own_error_and_not_retried(groq: GroqProvider) -> None:
    body = {
        "error": {
            "message": "Tool choice is required, but model did not call a tool",
            "type": "invalid_request_error",
            "code": "tool_use_failed",
            "failed_generation": "Hello!",
        }
    }
    route = respx.post(URL).mock(return_value=httpx.Response(400, json=body))
    with pytest.raises(ProviderToolUseFailed) as exc:
        await groq.complete(req(USER))
    assert route.call_count == 1 and exc.value.detail["failed_generation"] == "Hello!"


# ------------------------------------------------------------------ fake provider


async def fake_events(request: ChatRequest) -> list:
    return await events_of(FakeProvider(chunk_delay_s=0), request)


async def test_fake_ignores_tool_markers_without_tools() -> None:
    events = await fake_events(req(ChatMessage("user", 'hi [fake:tool:get_order_status {"a": 1}]'), tools=()))
    assert not [e for e in events if isinstance(e, ToolCallEvent)]
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "(fake reply) You said: hi"


async def test_fake_asks_for_tools_with_a_note() -> None:
    msg = (
        'Order and phone [fake:tool:get_order_status {"order_number": "KRT-1"}] '
        '[fake:tool:lookup_product {"sku": "EL-PH-2210"}] [fake:tool_note]'
    )
    events = await fake_events(req(ChatMessage("user", msg)))
    assert [type(e) for e in events] == [TextDelta, ToolCallEvent, ToolCallEvent, UsageEvent, Finish]
    assert events[0].text == "Let me check."
    assert [(e.call.name, json.loads(e.call.arguments)) for e in events[1:3]] == [
        ("get_order_status", {"order_number": "KRT-1"}),
        ("lookup_product", {"sku": "EL-PH-2210"}),
    ]
    assert events[1].call.id != events[2].call.id and events[-1].reason == "tool_calls"


async def test_fake_passes_array_and_invalid_arguments_through() -> None:
    msg = '[fake:tool:lookup_product {"items": [{"sku": "A"}]}] then [fake:tool:get_order_status {oops}]'
    calls = [e.call for e in await fake_events(req(ChatMessage("user", msg))) if isinstance(e, ToolCallEvent)]
    assert json.loads(calls[0].arguments) == {"items": [{"sku": "A"}]}
    assert calls[1].arguments == "{oops}"


async def test_fake_answers_from_tool_results() -> None:
    call = ToolCall("fake_1", "get_order_status", "{}")
    events = await fake_events(
        req(
            ChatMessage("user", "[fake:tool:get_order_status]"),
            ChatMessage("assistant", "", tool_calls=(call,)),
            ChatMessage("tool", '{"status": "Shipped"}', tool_call_id="fake_1"),
        )
    )
    assert not [e for e in events if isinstance(e, ToolCallEvent)]
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == '(fake reply) Tool results: {"status": "Shipped"}'
    assert events[-1].reason == "stop"


async def test_fake_rejects_unoffered_tools_and_simulates_tool_use_failed() -> None:
    with pytest.raises(ProviderToolUseFailed):
        await fake_events(req(ChatMessage("user", "[fake:tool:delete_everything]")))
    with pytest.raises(ProviderToolUseFailed):
        await fake_events(req(ChatMessage("user", "hi [fake:tool_use_failed]")))


async def test_fake_tool_loop_keeps_asking() -> None:
    call = ToolCall("fake_1", "get_order_status", "{}")
    request = req(
        ChatMessage("user", "[fake:tool_loop]"),
        ChatMessage("assistant", "", tool_calls=(call,)),
        ChatMessage("tool", "{}", tool_call_id="fake_1"),
    )
    calls = [e.call for e in await fake_events(request) if isinstance(e, ToolCallEvent)]
    assert [c.name for c in calls] == ["get_order_status"]


async def test_fake_complete_returns_tool_calls() -> None:
    result = await FakeProvider(chunk_delay_s=0).complete(
        req(ChatMessage("user", "[fake:tool:lookup_product]"))
    )
    assert result.finish_reason == "tool_calls" and result.tool_calls[0].name == "lookup_product"
