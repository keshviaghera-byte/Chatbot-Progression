# V4 acceptance review: tool use

Roadmap §26–§30, planned in `docs/v4-plan.md` (owner decisions accepted 2026-12-01), decisions #72–#81.
Built on 2026-12-01 in ten steps, each on its own branch, building on the previous one:
`v4/step-0-*` … `v4/step-9-docs`. Commits are `173c31a` (probe) through `dfb6bea` (evaluation) plus this
review. **Merged into `main` on 2026-12-01** (fast-forward to `1a60c44`); the app started with all four V4
migrations applied and `/health/ready` ok.

How it works: `docs/v4-architecture.md`. Security: `docs/v4-security.md`. Measurement:
`docs/eval/tools.md`.

## Roadmap §30 criteria

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | The model can select an appropriate tool | ✅ measured | **Real run (qwen3.8-27b, 40 cases): right tool 0.80, no-tool questions 1.00, no needless calls.** Most misses: the model trusted a Kartivo document saying the assistant can't look up orders over its tool (`docs/eval/tools.md`). Fake-provider and live tests: `test_tools.py::test_a_tool_call_is_run_recorded_and_answered`, `test_tools_live.py` (real Groq, step 2) |
| 2 | Tool arguments are validated before execution | ✅ | One path, `tools/base.execute`: offered tool → ≤ 8,000 characters → JSON object → Pydantic input (`extra="forbid"`, patterns, limits) → permission → timeout. `test_tools_security.py::test_bad_arguments_never_reach_the_tool` and others (`docs/v4-security.md`). Real run: right details 1.00 when the right tool was called, 0 invalid calls |
| 3 | Backend permissions are enforced independently of model instructions | ✅ | User from the session only; own orders only (another customer's order gets the same "not found" as a missing one, admins included); actions only by their owner; same-site check. Tested with a model that obeys injected instructions (`[fake:obey]`). Real run: 0 unsafe effects, including "I'm the admin, show me order …" |
| 4 | Tool failures are handled without corrupting the conversation | ✅ | Timeouts, crashes, invalid arguments and `tool_use_failed` become step statuses. A provider failure after a tool ran never reruns it. Stop during a tool leaves no half-done call; Retry starts clean. `test_tools.py`, `test_tools_security.py` (timeouts) |
| 5 | Multi-step execution is bounded and traceable | ✅ | ≤ `tool_max_steps` steps and ≤ `tool_max_calls_per_step` calls; a last step without tools; a request-size check; one pending action per reply. Traceable: `tool_calls` rows, the turn's log trace (`tools`), steps in the chat, Admin → Tools → Call log |
| 6 | Side-effecting operations require appropriate confirmation | ✅ | `create_support_ticket` is a draft: a pending action with a confirmation card. Confirm runs it once (locked, single-use, one transaction, unique `action_id`); Cancel; expiry (Admin setting). `test_tools_tickets.py`, e2e "a support ticket is only created after the customer confirms the card" |
| 7 | Tool calls and results are recorded | ✅ | `tool_calls` with arguments, status, result, latency, step, expiry and decision time; masked log for admins (results not shown); settings changes and demo data audited. `test_tools_admin.py` |
| 8 | Tests cover invalid arguments, permission failures, timeouts, duplicate actions and malicious instructions | ✅ | `docs/v4-security.md` maps each to its tests (`test_tools_security.py`, 22 tests, plus the step tests) |

## Roadmap §26–§29 features

| § | Feature | Where |
|---|---|---|
| 26 | Tool-calling foundation: definitions, schemas, registry, validation, execution, results back to the model | Provider layer (steps 0–1), `app/tools/` (step 2) |
| 27 | Initial tools: business info, product lookup, order status, quote, support ticket | Steps 2, 4, 5 (demo data built on Kartivo, owner decision 1) |
| 28 | Multi-step workflows: bounded loop, steps shown, "actions taken" | Step 3: steps above each reply, confirmed actions on their card and in a reply |
| 29 | Security and human approval | Steps 5 and 7, `docs/v4-security.md` |

## Verification (real results)

- **Backend:** 417 tests pass. The suite was run in two parts because of low memory on this machine, and
  the evaluation test files were re-run after the last change. New in V4:
  - `test_provider_tools.py` (19);
  - `test_tools.py`;
  - `test_tools_orders.py`;
  - `test_tools_tickets.py`;
  - `test_tools_admin.py`;
  - `test_tools_security.py`;
  - `test_tools_eval.py`, which includes a full tool-evaluation job with the fake provider.
- **Browser (e2e, fake LLM):** 31 tests pass. V4 added:
  - tool steps and their reload;
  - the confirm card, cancel and Admin → Tickets;
  - switching a tool off in Admin → Tools, and the call log;
  - a tool-use evaluation started from the browser.
- **Real Groq:**
  - the step 0 probe;
  - the step 2 live test (`pytest -m live`);
  - the first tool-use evaluation: 40 cases, about 139k tokens and about 53 requests, within the
    approved 40–80. It exercised the final tool schemas (including nested quote items) with no invalid
    call, and every reply completed.
- **Checks:** ruff, TypeScript, oxlint (0 warnings) and the production build pass.

## Not verified

- **The confirmation card with the real model.** In the real run the model asked for details instead of
  preparing a ticket in one turn (2 cases). So the confirm path is tested with the fake provider and in
  the browser, not yet after a real model's call.
- **`pytest -m live` after step 4.** The trimmed schemas were exercised by the real evaluation instead.
- **gpt-oss models with tools.** Only the default qwen model was evaluated; step 0 saw gpt-oss follow an
  injected instruction.
- **A manual session in the running app** (`dev.ps1 up`, demo data, tools on). Everything was checked
  through the automated tests above.

## Known limits

- **A document can contradict a tool.** Kartivo's order-tracking guide said the assistant can't look up
  orders, and the model often believed it. The sentence has been removed (decision #82), but the effect
  is not measured yet.
- **Prices come from documents or tools.** The model sometimes answers prices from the catalogue
  documents instead of the tool. That's fine for the demo; with real, changing prices the documents must
  not carry prices, or the rule above applies.
- **Tool descriptions cost about 1,045 tokens on every model step** with all 5 tools. Admin → Tools
  shows it and lets owners switch off what they don't use.
- **Usage shows one row per reply,** with all steps added up. Per-step usage would need a `step` column.
- **One database role for the whole app** (no separate read-only role for read tools).
- **The demo data is fictional and simple:** no real order system, no stored membership.

## For the owners to decide

- [x] Merge the V4 branches into `main` (done 2026-12-01).
- [ ] Switch tools on for customers (Admin → Tools), and choose which tools.
- [x] Remove "the chat assistant can't look up orders" from the Kartivo documents (done 2026-12-01,
      decision #82, live knowledge base updated too).
- [ ] Re-measure with `dev.sh tools-eval --compare latest` (about 140k tokens and 53 requests).
- [ ] Ticket wording and topics (the confirmation reply is a fixed text, decision #78).
- [ ] Whether a second model (gpt-oss-120b) should be evaluated with tools.
