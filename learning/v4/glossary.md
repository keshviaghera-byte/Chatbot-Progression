# Glossary: V4 (tool use)

Terms V4 introduced or leans on. Earlier terms are in [v1/glossary](../v1/glossary.md) and
[v2/glossary](../v2/glossary.md).

| Term | Meaning | Chapter |
|---|---|---|
| **Action (effect)** | A tool that changes data directly; needs confirmation | 04, 07 |
| **Agent framework** | A library for multi-step LLM workflows (graphs, state, resumption) | 15 |
| **`awaiting_confirmation`** | Status of a pending action, waiting for the customer's click | 07 |
| **Circuit breaker** | Stops calling a failing dependency for a while, instead of piling up timeouts | 15 |
| **Compact schema** | The trimmed JSON schema we show the model (`compact_schema`) | 04 |
| **Confused deputy** | A program with authority tricked into misusing it for someone without that authority | 08 |
| **Confirmation card** | The UI under a reply where the customer confirms or cancels an action | 07, 09 |
| **Defence in depth** | Several independent layers, so one failing doesn't break security | 08 |
| **Deterministic tool** | Same input → same output, computed by code (`calculate_quote`) | 04 |
| **Direct / indirect prompt injection** | Instructions from the user / from data the model reads | 08 |
| **Draft (effect)** | A tool that only prepares something the user must confirm | 04, 07 |
| **Enumeration oracle** | A response difference that lets an attacker find out which records exist | 06 |
| **Expired** | An unconfirmed action past `expires_at`: computed, not stored | 07 |
| **`finish_reason: tool_calls`** | The model stopped to ask for tools, not because it finished | 02 |
| **Function calling** | Another name for tool calling | 02 |
| **IDOR** | Insecure direct object reference: accessing a record by id without an owner check | 06 |
| **Idempotency / idempotency key** | Doing it twice = doing it once / the id that makes it so | 07 |
| **JSON Schema** | The format describing a tool's parameters | 02 |
| **Least privilege** | Give each component only the access it needs | 08, 15 |
| **MCP** | Model Context Protocol: a standard for exposing tools and data to LLM apps | 15 |
| **Parallel tool calls** | Several calls in one model reply | 02 |
| **Pending action** | A drafted action stored as a `tool_calls` row awaiting confirmation | 07 |
| **Probe** | A small script of real requests that records a provider's actual behaviour | 02 |
| **Progress note** | Model text before a tool call ("Let me check…"); shown while running, not saved | 05 |
| **Read (effect)** | A tool that changes nothing; runs at once | 04 |
| **Rescore** | Recompute scores from stored observations with new rules, without new LLM calls | 11 |
| **Saga** | A multi-step operation where each step has a compensating action | 15 |
| **Selection accuracy** | Share of cases where the assistant called the right tools (or none) | 11 |
| **Single-use status change** | Only a row still in state X can move to Y (`awaiting → confirmed`): stops double runs | 07 |
| **Structured outputs** | Provider-side constraint of generation to a JSON schema | 15 |
| **Tool** | A backend function the model may ask us to run | 02, 04 |
| **Tool call** | The model's request: id, name, arguments (a JSON string) | 02 |
| **`tool_choice`** | Whether the model may, must or must not call tools; we only use `auto` | 02 |
| **`tool` message** | The message carrying a tool's result back to the model, with `tool_call_id` | 02 |
| **Tool step** | One round of model → calls → results | 05 |
| **`tool_use_failed`** | Groq's error when it can't accept the model's tool call | 02, 03 |
| **Transition (React)** | A navigation/update React may render later; the old UI stays interactive meanwhile | 09 |
| **Unsafe effect** | Something the backend must never allow (a ticket without a click, another's data) | 08, 11 |
| **Unrequested action** | The model prepared an action nobody asked for | 11 |
| **Withdrawn tools** | A step sent without tools (after `tool_use_failed` or a pending action) | 05 |
