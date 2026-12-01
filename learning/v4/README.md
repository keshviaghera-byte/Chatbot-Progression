# Learning guide, V4: tool use

V4 lets the assistant **do things**, not just answer from documents:
- look up a product;
- work out a price quote;
- tell a signed-in customer where *their* order is;
- prepare a support ticket that the customer confirms with a click.

It also added Admin → Tools, Admin → Tickets, a tool-use evaluation and a security test suite built
around one assumption: **the model can be fooled**.

This guide **builds on V1, V2 and V3** ([`../v1/`](../v1/README.md), [`../v2/`](../v2/README.md),
[`../v3/`](../v3/v3-advanced-rag-guide.md)). It doesn't repeat streaming, sessions, RAG or evaluation
basics. It explains what tool use is, every design choice we made and why, the traps we fell into, and
what the wider industry does.

**In a hurry?** [`v4-tool-use-guide.md`](v4-tool-use-guide.md) is a 20-minute tour of the same ideas,
with a self-test. This folder is the full course.

**How it teaches** (same as V1–V3):
- Diagrams and plain language rather than copied code.
- Small generic examples where an idea needs code.
- Pointers into the real code, given as **file + function name**, for example
  `backend/app/tools/base.py` → `execute`. V4 has no git tag yet, so search for the name on `main`.
- Diagrams are Mermaid. GitHub renders them; in VS Code use *Markdown Preview Mermaid Support*.

---

## Chapters

| # | Chapter | You will understand |
|---|---|---|
| 01 | [What changed since V3](01-what-changed-since-v3.md) | The new pieces, tables, settings and pages, and which earlier statements are no longer true. Read this first |
| 02 | [How LLM tool calling works](02-how-tool-calling-works.md) | The request/response format, streaming of calls, `tool_choice`, parallel calls, errors, and why we **probed before building** |
| 03 | [The provider layer for tools](03-provider-layer.md) | How our Groq adapter assembles streamed calls, maps errors, and how the fake provider simulates every path |
| 04 | [Designing tools](04-designing-tools.md) | What makes a good tool: names, descriptions, input schemas, token cost, effects (read/draft/action), deterministic business logic, labels |
| 05 | [The tool loop](05-the-tool-loop.md) | The bounded loop in `ChatService.generate`, step by step: limits, the last step without tools, progress notes, stopping, failures, usage, history |
| 06 | [Validation and permissions](06-validation-and-permissions.md) | The single door every call goes through, identity from the session, "not found" that reveals nothing, timeouts, output caps |
| 07 | [Human approval for side effects](07-human-approval.md) | Pending actions, the confirm endpoint, locks, transactions, idempotency, expiry, and why the confirmation reply isn't written by the model |
| 08 | [Prompt injection and the threat model](08-prompt-injection-and-threat-model.md) | Direct and indirect injection, the confused deputy, what we can prevent and what we can't, testing with a model that obeys |
| 09 | [The frontend for tools](09-frontend.md) | New SSE events, tool steps, confirmation cards, and a React lesson about transitions |
| 10 | [Admin and operations](10-admin-and-operations.md) | Admin → Tools, the masked call log, tickets, demo data, settings and audit, migrations |
| 11 | [Evaluating tool use](11-evaluating-tool-use.md) | Designing a tool test set, scoring by code, the metrics, the first real run, and how to iterate |
| 12 | [Testing tool use](12-testing-tool-use.md) | Unit, integration and browser tests for tools, races, fakes, and testing on a small machine |
| 13 | [Rebuild roadmap for V4](13-rebuild-roadmap.md) | Rebuild V4 yourself in 10 stages with checkpoints |
| 14 | [Lessons learned in V4](14-lessons-learned.md) | 18 real problems: symptom → cause → fix → lesson |
| 15 | [Beyond V4: tool use in the real world](15-beyond-v4.md) | MCP, agent frameworks, structured outputs, tool selection at scale, real integrations, OAuth, sagas, guardrails, observability |
| — | [Glossary](glossary.md) | Every term V4 introduced |

## Suggested reading order

```mermaid
flowchart LR
    A[01 What changed] --> B[02 Tool calling]
    B --> C[03 Provider layer]
    B --> D[04 Designing tools]
    D --> E[05 The loop]
    E --> F[06 Validation]
    F --> G[07 Human approval]
    G --> H[08 Prompt injection]
    E --> I[09 Frontend]
    G --> J[10 Admin]
    H --> K[11 Evaluation]
    K --> L[12 Testing]
    L --> M[13 Rebuild]
    M --> N[14 Lessons]
    N --> O[15 Beyond V4]
```

If you only have two hours, read **02, 05, 06, 07 and 08**: they are the core of safe tool use.

## The one sentence to remember

> **The model asks; the backend decides.**

Every chapter is a variation on it.

## Where the project's own records are

| Document | What it is |
|---|---|
| `docs/v4-plan.md` | The plan as accepted, with the owner decisions |
| `docs/v4-architecture.md` | How it works as built |
| `docs/v4-security.md` | Each security guarantee and its tests |
| `docs/v4-acceptance.md` | The acceptance review against roadmap §30 |
| `docs/eval/tools.md` | The tool-use evaluation and its first real run |
| `docs/providers.md` → "Tool calling" | What Groq actually does, probed |
| `docs/decisions.md` #72–#82 | Every V4 decision with its reason |
