# 02 · How LLM tool calling works

An LLM only produces text. "Tool calling" (also called *function calling*) is a convention: the model
is trained to produce, instead of prose, a **structured request** to run a function. You run it and send
the result back, and the model continues. Nothing magic runs inside the model.

---

## 1. The conversation shape

```mermaid
sequenceDiagram
    participant App as Our backend
    participant M as Model
    App->>M: messages + tools (name, description, JSON schema)
    M-->>App: assistant message with tool_calls [{id, name, arguments}]
    Note over App: validate, check permission, run
    App->>M: same messages + that assistant message + tool message {tool_call_id, content}
    M-->>App: final text answer (or more tool calls)
```

Four things to notice:
1. **The model is stateless.** Every request carries the full conversation, including the model's own
   earlier tool calls and their results.
2. **The `id` ties a result to its call.** With several calls in one step, each result says which call
   it answers (`tool_call_id`).
3. **`arguments` is a string of JSON**, not an object. The model *writes* it token by token, so it can be
   invalid, truncated, or valid JSON with nonsense inside.
4. **The model may answer with text and calls together.** Our default model (qwen) often writes "Let me
   check…" first.

## 2. Describing a tool

Each tool is a name, a description and a JSON Schema of its parameters:

```json
{"type": "function",
 "function": {
   "name": "lookup_product",
   "description": "Find a product by SKU or name: price, fulfilment, warranty, No-Cost EMI.",
   "parameters": {"type": "object",
                  "properties": {"sku": {"type": "string", "description": "Product code, like EL-PH-2210"},
                                 "name": {"type": "string"}},
                  "additionalProperties": false}}}
```

The model reads these words to decide *whether* and *how* to call. In practice:
- the **description is a prompt**;
- the **parameter names are a prompt**;
- the **examples inside descriptions** ("like EL-PH-2210") are the strongest hint of all.

All of it costs tokens on every request (section 6).

## 3. `tool_choice`: who decides whether to call

The OpenAI-compatible APIs (Groq included) accept:

| Value | Meaning |
|---|---|
| `"auto"` | The model decides (text, calls, or both) |
| `"none"` | Must answer in text |
| `"required"` | Must call some tool |
| `{"type": "function", "function": {"name": "x"}}` | Must call tool `x` |

**What we found when probing** (`docs/providers.md`): on `openai/gpt-oss-20b`, `"none"`, `"required"` and
a named tool all failed with **HTTP 400 `tool_use_failed`**. The model did what it wanted anyway, and
Groq rejected the mismatch. On qwen they worked, but `"required"` forced a pointless call on "Hello".

**Our rule (decision #73):** always `auto`. When we need a text answer, we send the request **without
tools at all**. That works on every model, and the schemas aren't billed.

## 4. Streaming tool calls

With streaming on, text arrives as `delta.content` pieces. Tool calls arrive as `delta.tool_calls` pieces
with an `index`:

```
data: {"choices":[{"delta":{"content":"Let me check."}}]}
data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_a","function":{"name":"get_order_status","arguments":""}}]}}]}
data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\"order_number\":"}}]}}]}
data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\"KRT-104213\"}"}}]}}]}
data: {"choices":[{"finish_reason":"tool_calls"}]}
```

- The standard allows a call's arguments to be **split over many deltas**, joined by `index`.
- Groq actually sent each call **whole, in one delta**. We still join by index, because the format
  allows splitting and another provider (or a future Groq) may do it.
- `finish_reason` is `"tool_calls"` instead of `"stop"`.

**Lesson:** implement what the *spec* allows, then test what the *provider* does. Both matter.

## 5. Parallel calls

A model may ask for several tools in one reply ("compare these two phones" → two `lookup_product`
calls). Our probe found:
- **qwen:** both calls in one reply;
- **gpt-oss-20b:** only the first, so it needs a second step.

That's why the loop allows several calls per step *and* several steps (chapter 05). There is also a
`parallel_tool_calls: false` flag. Groq accepted it, but we don't rely on it.

## 6. The hidden cost: schemas on every request

The tool definitions are part of the prompt. Measured on Groq:

| Model | Prompt tokens without tools → with our 5 schemas |
|---|---|
| qwen/qwen3.8-27b | 57 → 737 (**+680**) |
| openai/gpt-oss-20b | 112 → 393 (**+281**) |

Different models format tools into their prompt differently, so the cost differs. On a free tier of
8,000 tokens per minute, this cost is paid **on every model step** of every reply. Chapter 04 shows how
we trimmed it, and chapter 10 how admins see it.

## 7. Errors that only exist with tools

- **`tool_use_failed` (Groq).** The model produced a call Groq couldn't accept: wrong `tool_choice`
  behaviour, or a malformed call.
  - Not streaming: an HTTP 400.
  - Streaming: **HTTP 200, then an `event: error` chunk** carrying `code: tool_use_failed` and the
    model's `failed_generation`.
- **Unknown tool name.** The model invents a tool, or calls one that wasn't offered.
- **Invalid arguments:** broken JSON, missing fields, wrong types.

The first is the provider's problem. The other two are ours to handle (chapter 06).

## 8. Why we probed before building (V4 step 0)

We wrote `backend/scripts/probe_tools.py`: 24 real requests, about 9k tokens. It recorded:
- token costs;
- stream shapes;
- `tool_choice` behaviour;
- parallel calls;
- and one test with an instruction **planted in a tool result**. gpt-oss-20b obeyed it and called
  `create_support_ticket`.

That single observation decided the security design (chapters 07–08): **confirmation for side effects
is required, not optional.**

**Lesson (project rule, CLAUDE.md):** never assume model capabilities. Probe, record the result in
`docs/providers.md`, and design from facts. Every row of the probe table changed a design decision.

---

**Check yourself**
1. Why is `arguments` a string, and what does that mean for your code?
2. How do we force a text answer without `tool_choice: "none"`?
3. Why join streamed calls by `index` even though Groq sends them whole?
