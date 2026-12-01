# 13 · Rebuild roadmap for V4

Rebuild V4 yourself on top of a working V3.5 (the V1–V3 guides end there). Ten stages, the same order
we used. Each ends with a **checkpoint**: don't continue until it passes.

---

### Stage 0: probe before you build

Write a script that sends a handful of real requests with tool definitions. Record:
- the prompt tokens with and without tools;
- the stream shape of a call (one delta or many? `index`? `finish_reason`?);
- each `tool_choice` value's behaviour;
- whether two needed tools come in one reply;
- what happens with an instruction planted in a tool result.

Write the results down.

**Checkpoint:** a table like `docs/providers.md` → "Tool calling", and a list of design decisions it
forces.

### Stage 1: provider layer

Add `ToolSpec`, `ToolCall` (arguments as a string), the `tool` role, `ChatRequest.tools`, a
`ToolCallEvent`, and a dedicated error for the provider's "tool use failed". Assemble streamed calls by
`index`. Teach the fake provider to call tools from markers.

**Checkpoint:** unit tests with fake HTTP for fragments, invalid JSON, missing names, and the error
mid-stream.

### Stage 2: framework and two read tools

- A `Tool` base and one `execute()`: known → length → JSON → Pydantic input (`extra="forbid"`) →
  permission → timeout → capped result.
- A `tool_calls` table.
- `get_business_info` and `lookup_product`, with demo products generated from your documents.
- One tool step in chat.

**Checkpoint:** a chat turn calls a tool, answers from the result, and the call is recorded; invalid
arguments never reach the tool.

### Stage 3: the bounded loop and the UI

- Steps up to a limit, calls per step up to a limit, the last step without tools, a size check.
- Progress notes; usage added up; failure rules: retry `tool_use_failed` once without tools, never
  rerun a tool.
- SSE events, steps above the reply, saved and reloaded.

**Checkpoint:** tests for the step limit, stop during a tool, and a provider failure after a tool;
browser test: steps visible and still there after a reload.

### Stage 4: orders and quotes

- `orders` with demo data per account.
- `get_order_status` filtered by the session user, with identical "not found" for others' orders.
- `calculate_quote` as deterministic code over your rules, with no price input.

**Checkpoint:** others' orders not found; the documented worked example reproduced exactly; extra
fields like `user_id` refused.

### Stage 5: actions with confirmation

- Draft tools become pending actions with expiry.
- Confirm/reject endpoints: owner only, row lock, single-use status, one transaction, a unique
  constraint on the result's action id.
- Tools withdrawn after a draft.
- A card in the chat; an admin list of tickets.

**Checkpoint:** 5 parallel confirms make 1 ticket; reject, expiry and others' actions (404) all
covered; browser test of the card.

### Stage 6: admin

Per-tool switches in runtime settings (validated, audited), cost per tool, 7-day stats, a masked call
log, demo data buttons.

**Checkpoint:** switching a tool off removes it from the next model request.

### Stage 7: security suite

Give the fake a mode that obeys injected instructions. Test:
- an injected document;
- a poisoned tool result;
- SQL and LIKE wildcards;
- oversized and nested arguments;
- forbidden tools, cross-account and cross-site confirms;
- timeouts, duplicates, and requester/approver records.

**Checkpoint:** a document mapping each of roadmap §29/§30.8 to tests, all passing.

### Stage 8: evaluation

A test set with expected and forbidden tools, expected arguments, no-tool cases and traps. Score by
code from the call records and the database. Batches, pacing, merge, compare, GUI.

**Checkpoint:** a fake-provider job runs end to end; one real run recorded and its misses read one by
one.

### Stage 9: documents and acceptance

Architecture, security, evaluation results, acceptance review with "not verified" written honestly.
Audit your knowledge base for statements the new abilities made false.

---

## Time and quota we actually used

| | |
|---|---|
| Probe | 24 requests, about 9k tokens |
| Live test | a few requests |
| First real evaluation | about 53 requests, about 139k tokens, about 40 minutes |
| Everything else | the fake provider (no quota) |
