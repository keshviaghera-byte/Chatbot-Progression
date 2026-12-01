# 01 · What changed since V3

V3 and V3.5 made the assistant answer *well* from documents and let admins measure and tune that. V4
adds a second source of truth: **the shop's live data**, reached through **tools**.

---

## The new picture

```mermaid
flowchart TB
    U[Customer] -->|message| API[FastAPI api]
    API --> RAG[RAG retrieval, as in V3]
    API <-->|chat + tool calls| LLM[Groq model]
    API --> EX["tools/base.execute<br/>(validate, permit, run)"]
    EX --> DB[(PostgreSQL)]
    EX -->|results as data| API
    U -->|Confirm click| ACT[tools/actions.confirm]
    ACT --> DB
    ADM[Admin] --> TP[Admin → Tools / Tickets]
    TP --> DB
    W[eval-worker] -->|kind tools| API2[throw-away app on assistant_eval]
```

## What's new, piece by piece

| Area | New | Where |
|---|---|---|
| Provider | Tool definitions in requests, tool calls in streamed replies, `tool` messages, a dedicated error for Groq's `tool_use_failed` | `app/providers/base.py`, `groq.py`, `fake.py` |
| Tool framework | `Tool` base class, `execute()`, `ToolOutcome`, compact schemas, token estimates | `app/tools/base.py` |
| Tools | `get_business_info`, `lookup_product`, `get_order_status`, `calculate_quote`, `create_support_ticket` | `app/tools/catalog.py`, `orders.py`, `tickets.py` |
| Chat | A bounded loop of model steps and tool steps; new SSE events; tool steps saved per reply | `app/chat/service.py` → `generate`, `_run_tools`, `_finalise` |
| Approval | Pending actions and the confirm/reject endpoints | `app/tools/actions.py`, `app/api/conversations.py` |
| Data | Tables `tool_calls`, `products`, `orders`, `support_tickets`; `eval_runs.kind` gains `tools` | 4 migrations: `a7d3e9c1b5f2`, `b3c8e1f4a6d2`, `c9d4f2a7e1b3`, `d5e2a8c4f7b9` |
| Admin | Admin → Tools (switches, cost, stats, call log, demo data), Admin → Tickets | `api/admin/tools.py`, `tickets.py`, `features/admin/ToolsPage.tsx`, `TicketsPage.tsx` |
| Chat UI | Tool steps above the reply, progress note, confirmation cards under it | `features/chat/ToolSteps.tsx`, `useConversationChat.ts` |
| Evaluation | Kind `tools`: 40 built-in cases, scored by code | `app/evaluation/tools.py`, `docs/eval/tools/` |
| Security | A suite that uses a model which *obeys* injected instructions | `tests/integration/test_tools_security.py`, `docs/v4-security.md` |
| Scripts | `dev.sh demo-data [--orders-for EMAIL]`, `dev.sh tools-eval` | `scripts/dev.sh`, `dev.ps1` |

## New runtime settings (Admin → Tools)

They are stored in the same JSONB settings row as V2/V3.5, so no migration was needed.

| Setting | Default | Why it exists |
|---|---|---|
| `tools_enabled` | off (seed `TOOLS_ENABLED`) | Tools cost tokens and change behaviour: an owner opts in |
| `tool_max_steps` | 3 | Bounds the loop (requests per reply) |
| `tool_max_calls_per_step` | 3 | Bounds the work per step |
| `tool_confirmation_minutes` | 30 | How long a prepared action can wait for the customer's click |
| `disabled_tools` | none | Switch single tools off (and stop paying for their schema) |

## Statements from earlier guides that changed

- **"The assistant can't look up orders."** That was true until V4, and the Kartivo documents even said
  so. With tools on, it looks up the signed-in customer's own orders. The sentence was removed from the
  Kartivo documents (decision #82) after the evaluation showed the model believing it over its tool.
  This is chapter 11's best story.
- **"One model request per reply."** With tools, a reply can take up to 4 requests: 3 tool steps plus a
  final one. Usage still records **one row per reply**, with the steps added up (decision #74).
- **"History is the previous messages."** Still true, but the history holds only the assistant's
  replies, **never raw tool results** (decision #75). Chapter 05 explains why.
- **"Answer evaluations measure the assistant as deployed."** Answer runs now force tools **off**, so the
  V3 numbers stay comparable. Tool use has its own evaluation (chapter 11).

## The ten build steps

Each step was a separate, tested commit, now on `main`:

| Step | What |
|---|---|
| 0 | Probe Groq's tool calling (chapter 02) |
| 1 | Provider layer (chapter 03) |
| 2 | Tool framework, first two tools, one tool step in chat |
| 3 | The bounded loop, UI steps, stop and failure handling |
| 4 | Orders and quotes |
| 5 | Tickets with confirmation |
| 6 | Admin → Tools |
| 7 | Security suite |
| 8 | Tool-use evaluation |
| 9 | Docs |

Chapter 13 turns this into a rebuild plan.
