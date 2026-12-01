# 03 · The provider layer for tools

Since V1, everything provider-specific lives in `backend/app/providers/`. The rest of the app speaks a
small neutral vocabulary (`ChatRequest`, `ChatMessage`, stream events). V4 extended that vocabulary
instead of leaking Groq's JSON into the chat code.

---

## 1. The neutral types (`app/providers/base.py`)

| Type | Fields | Meaning |
|---|---|---|
| `ToolSpec` | `name`, `description`, `parameters` | One tool offered to the model |
| `ToolCall` | `id`, `name`, `arguments: str` | One call the model asked for. Arguments stay a **string**: parsing is the tool layer's job |
| `ChatMessage` | gains `tool_calls` and `tool_call_id`; role `"tool"` | So the round trip can be replayed |
| `ChatRequest` | gains `tools: tuple[ToolSpec, ...] = ()` | Empty = a request without tools (how we force text) |
| `ToolCallEvent` | `call` | Stream event: one complete call |
| `ChatResult` | gains `tool_calls` | Non-streamed result |
| `ProviderToolUseFailed` | subclass of `ProviderBadRequest`, code `tool_use_failed` | Its own error so the loop can react (chapter 05) |

**Why keep `arguments` as a string?** If the provider layer parsed JSON, a broken string would have to
become an exception there, and the chat would see a crash instead of an "invalid arguments" step the
model can recover from. Each layer does one job: the provider transports, the tool layer validates.

## 2. Assembling streamed calls (`groq.py`)

`_ToolCallParts` collects fragments per `index`:

```mermaid
flowchart LR
    D1["delta index 0: id, name"] --> P0[parts 0]
    D2["delta index 0: args part 1"] --> P0
    D3["delta index 1: id, name, args"] --> P1[parts 1]
    D4["delta index 0: args part 2"] --> P0
    F[finish_reason tool_calls] --> E["emit ToolCallEvent 0, then 1"]
```

The defensive defaults, each from a "what if":

| What if… | We… |
|---|---|
| a call has no name | raise *malformed response* (we can't do anything with it) |
| a call has no id | invent `call_{index}` (the round trip needs one) |
| a call has empty arguments | use `"{}"` (a no-argument tool) |
| the arguments are invalid JSON | pass them on **raw**; the tool layer records `invalid_args` |

`_message()` turns our `ChatMessage` back into Groq's format for the next request: an assistant message
with its `tool_calls`, then one `tool` message per result.

## 3. Mapping `tool_use_failed`

- **Not streaming:** HTTP 400 with `error.code == "tool_use_failed"` becomes `ProviderToolUseFailed`.
- **Streaming:** the response is 200 and then an `event: error` chunk (`error_from_stream_chunk`).

Before V4, *any* mid-stream error became `ProviderUnavailable`, which is retryable. That would retry
the same failing request. Now a `tool_use_failed` chunk becomes `ProviderToolUseFailed`, even if text
was already streamed. It is **never retried as-is**: the loop retries the step *without tools*.

**General rule for retries (from V1):** retry only what can succeed on retry, never after side effects,
and never the identical request that failed deterministically.

## 4. The fake provider (`fake.py`)

All automated tests use a fake model that reacts to **markers** in the user's message. V4 added:

| Marker | Simulates |
|---|---|
| `[fake:tool:NAME {json}]` | A call to `NAME` with these arguments (raw text, so invalid JSON can be tested) |
| `[fake:tool_note]` | qwen's "Let me check." before the call |
| `[fake:tool_loop]` | A model that keeps calling tools (step-limit tests) |
| `[fake:tool_use_failed]` | Groq's `tool_use_failed` |
| `[fake:obey]` | **A model that follows instructions planted in documents and tool results** (security tests, chapter 08) |

Two rules make the fake realistic:
- It answers with tool calls **only if tools are offered**, like a real model. Calling a tool that wasn't
  offered raises `ProviderToolUseFailed`, like Groq.
- Once the last message is a tool result, it answers in text, quoting the results. Tests can then check
  exactly what the model "saw".

It also counts the tool schemas in its fake usage numbers, so token accounting can be tested.

**Lesson:** a good fake simulates the *contract* (when calls happen, which errors exist), not just the
happy path. Every behaviour the probe found has a marker.

## 5. Tests for this layer

`backend/tests/unit/test_provider_tools.py` (19 tests) uses `respx` to fake Groq's HTTP:
- the payload has `tools` and `tool_choice: auto` only when tools are given;
- the round trip is serialised correctly;
- fragments are joined by index;
- calls without id or arguments get defaults;
- invalid JSON passes through;
- a call without a name is a malformed response;
- `tool_use_failed` is mapped both as a 400 and as a mid-stream chunk (also after a progress note);
- other mid-stream errors are still `ProviderUnavailable`.

The real API is checked by `tests/integration/test_tools_live.py` (`pytest -m live`, uses quota).

---

**Check yourself**
1. Why does the provider layer not parse the arguments?
2. What would go wrong if a streamed `tool_use_failed` were treated as `ProviderUnavailable`?
3. Why must the fake raise an error when asked for a tool that wasn't offered?
