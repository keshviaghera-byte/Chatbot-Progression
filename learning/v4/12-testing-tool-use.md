# 12 · Testing tool use

V4 added about 110 backend tests and 5 browser tests. This chapter is about *how* tool features are
tested. The map from each requirement to its tests is in `docs/test-matrix.md` → V4.

---

## 1. The layers

| Layer | Tool | What it proves | Example |
|---|---|---|---|
| Unit | pytest + `respx` (fake HTTP) | The Groq adapter's parsing and error mapping | `test_stream_joins_fragmented_arguments_by_index` |
| Unit-ish | pytest, `SimpleNamespace` records | Scoring logic, without a database | `test_scoring_a_case`, `test_argument_matching` |
| Integration | pytest + the real app over ASGI + the test database + the fake provider | The loop, validation, permissions, confirmations, admin APIs | `test_tools_*.py` |
| Live | `pytest -m live` | Real Groq accepts our payloads | `test_tools_live.py` |
| Browser | Playwright in a throw-away Docker stack | What a customer and an admin see and click | `tools.spec.ts`, `evals.spec.ts` |
| Measurement | The tool evaluation | What a real model actually does | `docs/eval/tools.md` |

## 2. Driving the model in tests

The fake provider's markers (chapter 03) make the "model" deterministic:

```python
cid, events = await chat(alice, 'Price? [fake:tool:lookup_product {"sku": "EL-PH-2210"}]')
[result] = tool_results(app)          # what the model was sent back
assert result["result"]["products"][0]["price"] == "₹19,999"
```

Helpers worth copying:
- `chat()`: create a chat, send a message, parse the SSE events;
- `records()`: the `tool_calls` rows of a chat, in order;
- `tool_results()`: the `tool` messages of the last provider request;
- `shop` fixture: tools on and demo products loaded, returns the admin client.

## 3. Testing what must *not* happen

Most V4 tests assert absences:
- no ticket after a draft;
- no other customer's data in any event;
- the tool not run on bad input (a `ctx_factory` that raises if opened);
- no second ticket after five parallel confirms.

A pattern: **make the forbidden path loud.** In `test_bad_arguments_never_reach_the_tool`, the context
factory raises `AssertionError("the tool must not run")`. If validation ever lets something through,
the test fails at the exact spot.

## 4. Races, on purpose

```python
results = await asyncio.gather(*(client.post(f".../actions/{aid}/confirm") for _ in range(5)))
assert sum(r.json()["message"] is not None for r in results) == 1
assert await ticket_count(app) == 1
```

Concurrency bugs are about timing. `asyncio.gather` makes the requests overlap for real, against a real
PostgreSQL that does the real locking. Don't mock the database for these.

## 5. Monkeypatching failures in

To test failure handling without breaking real code, patch the tool for one test:
- `BusinessInfo.run` replaced by something slow, with `timeout_s` set to 0.05: a timeout;
- `CreateSupportTicket.run` that inserts the ticket **then** raises: proves the transaction rolls back;
- `BusinessInfo.allowed` returning admins only: a `forbidden` call;
- `BusinessInfo.run` returning a poisoned contact: an injection through a tool result.

`monkeypatch` restores everything after the test.

## 6. Browser tests: what only a browser shows

- Tool steps above the reply, and still there after a reload.
- The progress note not inside the answer bubble.
- The confirm card: cancel, then confirm, the ticket number in the reply, and the ticket in Admin →
  Tickets, where it can be closed.
- Switching a tool off in Admin → Tools: the next reply has no step for it; the call log lists the
  calls.
- A tool-use evaluation started from the browser, followed to "Done", with a case opened.

The evaluation test reminded us that the GUI asks for a quota acknowledgement before a run that uses
LLM tokens. The test ticks it, as an admin would, rather than bypassing it.

## 7. Testing on a small machine

This project runs on about 7 GB of RAM, often with less than 1 GB free. What we learned:
- **Never run the backend suite and the browser suite at the same time.** The kernel killed one (exit
  137).
- **Stop the app stack before e2e** (`dev.ps1 down`): each stack wants up to 2 GB.
- **Run the backend suite in two halves**, in the foreground. Background shells were stopped under
  memory pressure.
- **After an interrupted run, remove the leftover containers** (`ai-assistant-tests-run-*`, the e2e
  project) before retrying.
- **Don't pace the fake provider.** An 8-case job took 8 minutes until pacing was skipped for the fake.

## 8. When a test is flaky

Treat it as a bug. In step 3 a browser test failed 3 times in 55 runs. A Playwright trace showed the
real cause, a React transition (chapter 09). The first "fix" just guessed (and still failed 3 of 55);
the trace-based fix passed 60 of 60.

Repeat suspicious tests (`--repeat-each 5`) after fixing, to show the fix holds.

---

**Check yourself**
1. Why test parallel confirms against a real database instead of a mock?
2. How does a raising `ctx_factory` make a "must not run" test stronger?
3. Why tick the quota checkbox in the e2e test instead of disabling it in the test stack?
