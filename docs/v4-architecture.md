# V4 architecture: tool use

How the assistant uses tools. Plan: `docs/v4-plan.md`. Decisions #72–#81 in `docs/decisions.md`.
Security: `docs/v4-security.md`. Measurement: `docs/eval/tools.md`.

## The idea in one paragraph

The model never *does* anything: it can only **ask** for a tool, by name and with JSON arguments. The
backend decides everything else:
- whether the tool exists and is switched on;
- whether the arguments are valid;
- whether this user may use it;
- how long it may run;
- what the model gets back.

Reading tools run at once. A tool with a side effect (a support ticket) only prepares a **pending
action**, which the customer has to confirm with a click. That click is a normal authenticated HTTP
request, not something the model can produce.

## The pieces

```
chat turn (ChatService.generate)
  RAG retrieval (as in V3) ─► model step ─┬─ text ─────────────────────────────► reply
                                          └─ tool calls ─► tools/base.execute ─► results (as data) ─► model step …
                                                              │ unknown? JSON? Pydantic input? allowed? timeout?
                                                              │ read tool  → run now
                                                              │ draft tool → pending action (awaiting_confirmation)
                                                              ▼
                                                        tool_calls rows (one per call)
customer clicks Confirm ─► POST /actions/{id}/confirm ─► tools/actions.confirm ─► run once ─► reply added
```

| Part | Where | Role |
|---|---|---|
| Provider layer | `app/providers/base.py`, `groq.py`, `fake.py` | `ChatRequest.tools`, streamed `ToolCallEvent`s assembled by index, `tool` messages, `ProviderToolUseFailed` (Groq's `tool_use_failed`, also when it comes mid-stream). Always `tool_choice: auto`; a forced text step is a request **without** tools (decision #73) |
| Tool framework | `app/tools/base.py` | `Tool` (name, description, `Input`, `effect`, `timeout_s`, `label`, `allowed`, `run`; for draft tools `prepare`, `summary`, `done_message`), `execute()` (the one validation path), `ToolOutcome`, `compact_schema`, `spec_tokens` |
| Tools | `app/tools/catalog.py`, `orders.py`, `tickets.py` | `get_business_info`, `lookup_product`, `get_order_status` (session user's orders only), `calculate_quote` (deterministic shop rules), `create_support_ticket` (draft) |
| Registry | `app/tools/registry.py` | All tools; `tools_for_turn()` = none when tools are off or the model can't call them, minus `disabled_tools` |
| The loop | `app/chat/service.py` (`generate`, `_run_tools`, `_finalise`) | At most `tool_max_steps` tool steps and `tool_max_calls_per_step` calls; the last step and the step after `tool_use_failed` go without tools; a step is skipped if it wouldn't fit the request limit; a pending action ends the tool steps; usage of all steps is added up into one `llm_calls` row |
| Confirmations | `app/tools/actions.py`, `api/conversations.py` | Confirm/reject: owner only, conversation row locked, single-use status change, tool + status + reply in one transaction, expiry |
| Admin | `api/admin/tools.py`, `api/admin/tickets.py`, `features/admin/ToolsPage.tsx`, `TicketsPage.tsx` | Switches and limits (runtime settings, audited), cost and stats, masked call log, demo data, tickets |
| Chat UI | `features/chat/ToolSteps.tsx`, `useConversationChat.ts` | Steps above the reply, progress note outside the bubble, confirmation cards under the reply |
| Evaluation | `app/evaluation/tools.py`, `docs/eval/tools/` | Kind `tools` in the eval worker and Admin → Evaluations |

## Data

| Table | What | Notes |
|---|---|---|
| `tool_calls` | One row per call: conversation, reply message, user, tool, step, position, arguments (validated, or the raw text cut to 500 characters), status, result, error, latency, `expires_at`, `decided_at` | Statuses: `ok`, `invalid_args`, `unknown_tool`, `forbidden`, `timeout`, `error`, `skipped`, `awaiting_confirmation`, `confirmed`, `rejected`. "Expired" is computed. Deleted with the chat, and with a retried reply |
| `products` | Demo catalogue (36 Kartivo products) | `scripts/build_demo_products.py` builds it from the Kartivo catalogues, and a test checks it against them |
| `orders` | Demo orders: number `KRT-######`, status from the Kartivo tracking guide, item snapshot | Per account; loaded by `dev.sh demo-data --orders-for` or Admin → Tools |
| `support_tickets` | `TKT-######`, topic, description, own order number, open/closed | `action_id` is unique, so one confirmation gives exactly one ticket. Survives the chat's deletion |
| `eval_runs.kind` | `retrieval`, `answers`, `tools` | |

## What the model sees

- **System prompt.** `TOOL_RULES` is added only when tools are offered (`retrieval/prompt.py`). It covers:
  - when to use a tool;
  - that tool results are data;
  - that totals always go through the quote tool;
  - that a ticket only exists after the customer confirms.
- **Tool descriptions.** Trimmed JSON schemas: no titles, defaults, `null` branches or size limits, and
  `$defs` inlined. The backend still validates the full input. The 5 tools are estimated at ~1,045
  tokens per step (`spec_tokens`). Admin → Tools shows each tool's share.
- **Tool results.** A small JSON object (at most 1,200 characters), with our block tags escaped like
  documents.
- **History.** Later turns see only earlier **replies**, never raw tool results (decision #75).

## Limits (Groq free tier: 8,000 tokens per minute, 1,000 requests per day)

| Setting | Default | Range |
|---|---|---|
| `tools_enabled` | off (seed `TOOLS_ENABLED`) | — |
| `tool_max_steps` | 3 | 1–5 |
| `tool_max_calls_per_step` | 3 | 1–5 |
| `tool_confirmation_minutes` | 30 | 5–1440 |
| `disabled_tools` | none | known tool names |

Measured in the first real evaluation: about 3,470 tokens and 0.33 tool steps per reply on average
(`docs/eval/tools.md`).

## What V4 does not do

- No agent framework.
- No model-written SQL or shell.
- No real payments, email or external APIs.
- No background actions.
- Membership (Kartivo Plus) isn't stored: a quote "for a Plus member" relies on what the customer says.
