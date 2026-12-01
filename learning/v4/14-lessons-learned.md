# 14 · Lessons learned in V4

Real problems from building V4, in the same pattern as [v1/15](../v1/15-lessons-learned.md) and
[v2/09](../v2/09-lessons-learned.md): **symptom → cause → fix → lesson**.

---

## Model and provider

### 1. `tool_choice` that turns into errors (step 0)

- **Symptom:** in the probe, `tool_choice: "none"`, `"required"` and a named tool each gave HTTP 400
  `tool_use_failed` on gpt-oss-20b.
- **Cause:** the model ignored the constraint, and Groq rejected the mismatch instead of fixing it.
- **Fix:** only ever `auto`; to force text, send no tools (decision #73).
- **Lesson:** API parameters are requests to the model, not guarantees. Probe them per model.

### 2. An error that arrives after HTTP 200 (step 1)

- **Symptom:** a streamed `tool_use_failed` showed up as a retryable "provider unavailable", and would
  have been retried unchanged.
- **Cause:** in streaming, the HTTP status was already 200. The error came as an `event: error` chunk,
  and all mid-stream errors had been mapped to "unavailable".
- **Fix:** parse the chunk's `code` and map `tool_use_failed` to its own error, never retried as-is.
- **Lesson:** in streaming APIs, the status code only describes the start. Errors live in the stream.

### 3. The model believed the documents over its tools (step 8)

- **Symptom:** in the first real evaluation the model told customers to check the website for their
  order, even with the order number in hand.
- **Cause:** a Kartivo document said "the chat assistant cannot look up a specific order". The model
  treated the knowledge base as the truth about itself.
- **Fix:** the sentence was removed from the guide and the FAQ (decision #82).
- **Lesson:** new abilities make old documents wrong. Audit for self-descriptions ("we can't…", "the
  bot doesn't…") whenever capabilities change.

## Design

### 4. Schemas bigger than the question (step 4)

- **Symptom:** four tools estimated at about 1,015 tokens per step, an eighth of the per-minute budget.
- **Cause:** Pydantic's schemas are verbose (titles, `anyOf` with null, defaults, `$defs`, limits).
- **Fix:** `compact_schema` trims what the model doesn't need, and the backend still enforces
  everything. About 780 for four tools, about 1,045 for five.
- **Lesson:** the schema you show and the schema you enforce can differ. Show what helps it choose;
  enforce everything.

### 5. "Wrong details" that were really "no call" (step 8)

- **Symptom:** argument accuracy 0.54 in the first real run.
- **Cause:** cases where the tool wasn't called at all counted as wrong details. One "wrong" case was
  "A, A" instead of "2 × A", the same order.
- **Fix:** score details only where the right tool was called; sum duplicate SKUs like the quote tool
  does. Result 1.00.
- **Lesson:** separate metrics for separate failure modes, and compare by meaning, not by spelling.

### 6. The extra model step we didn't take (step 5)

- **Symptom (in the plan):** "after confirming, the assistant writes a short reply" meant one more Groq
  request per confirmation.
- **Fix:** a fixed backend text with the ticket number (decision #78).
- **Lesson:** not every message has to come from the model. Exact, free and transactional beats
  eloquent.

## Backend bugs

### 7. `MissingGreenlet` after a rollback (step 5)

- **Symptom:** the "confirm fails halfway" test crashed with SQLAlchemy's `MissingGreenlet` instead of
  returning 502.
- **Cause:** after `db.rollback()` the ORM object is *expired*. Reading `rec.tool` for the log line
  triggered a lazy reload, which async SQLAlchemy can't do implicitly.
- **Fix:** log `tool.name` (a plain value we already had) instead of reading the expired row.
- **Lesson:** after rollback or commit, treat ORM objects as stale. Capture what you need first.

### 8. Arguments that could crash the parser (step 7)

- **Symptom:** the security suite asked: what about 50 KB of arguments, or 3,000 nested brackets?
- **Cause:** we parsed whatever came, and only `JSONDecodeError` was caught. Deep nesting can raise
  `RecursionError`.
- **Fix:** refuse more than 8,000 characters before parsing; catch `RecursionError` too.
- **Lesson:** a model is an untrusted client. Give its input the limits you'd give a public HTTP body.

### 9. A placeholder check that matched everything (step 8)

- **Symptom:** after a scorer fix, one case still scored "wrong".
- **Cause:** "does this contain a placeholder?" was tested as `"{" in json.dumps(raw)`, and every JSON
  object contains `{`.
- **Fix:** look for the actual pattern `\{(order|other_order):\d\}`.
- **Lesson:** a check that is always true looks like it works. Test the negative case.

### 10. Changing a test set's file changes its identity (step 8)

- **Symptom (caught before committing):** adding a comment to the Kartivo `dataset.yaml` would have made
  every future run "a different test set" from the V3 history.
- **Cause:** results record a hash of the dataset file's bytes.
- **Fix:** put the note in the docs instead. Later, when the knowledge-base documents had to change
  (#82), we accepted the new KB hash and wrote it down.
- **Lesson:** know what your fingerprints cover before editing "just a comment".

## Frontend and tests

### 11. Text typed during a navigation was lost (step 3)

- **Symptom:** 3 of 55 browser runs lost text typed right after attaching a file on the new-chat screen.
- **Cause:** React Router navigations are transitions. The old screen stays interactive about 200 ms
  after `navigate()`, and we captured the draft at the start.
- **Fix:** hand over at unmount; record sends in the capture phase (decision #76).
- **Lesson:** "after navigate" ≠ "old page gone". Hand off state at unmount.

### 12. `new Date()` in render (step 5)

- **Symptom:** the linter's React Compiler rule flagged the card's expiry check.
- **Cause:** impure calls in render give different results on re-render.
- **Fix:** a `now` in state that ticks only while needed.
- **Lesson:** time is state.

### 13. Pacing the fake (step 8)

- **Symptom:** an 8-case fake-provider job took 8 minutes.
- **Cause:** the token pacer waited as if the fake used Groq quota.
- **Fix:** no pacing for the fake provider.
- **Lesson:** rate limiting belongs to the real dependency, not to every code path that looks like it.

### 14. The test that couldn't start the run (step 8)

- **Symptom:** the browser test waited 4 minutes for an enabled Start button.
- **Cause:** runs that use LLM quota need the admin to tick "I understand this uses about N tokens".
- **Fix:** the test ticks it.
- **Lesson:** don't weaken a safety step for tests; make tests behave like the careful user.

## Tooling and environment

### 15. Out of memory, again

- **Symptom:** runs killed with exit 137, or stopped by the harness for low memory.
- **Cause:** about 7 GB of RAM, with the app stack, the test stack and the e2e stack each wanting up to
  2 GB.
- **Fix:** one heavy job at a time, the app stopped for e2e, the backend suite in halves, leftovers
  removed before retrying.
- **Lesson:** design your workflow for your machine. Write the routine down (it's now in CLAUDE.md).

### 16. Shell quoting traps

- **Symptom:**
  - in Python strings written through a bash heredoc, `\b` became a backspace;
  - a PowerShell argument `a,b,c` arrived as three arguments;
  - a sed edit silently dropped the backslashes of a regex.
- **Fix:** write edit scripts to files; quote comma lists in PowerShell; use an editor tool for regexes.
- **Lesson:** when text passes through two interpreters, assume one of them will eat something.

### 17. YAML's `?`

- **Symptom:** the tool test set failed to load: "expected ',' or '}', but got '?'".
- **Cause:** in a YAML *flow mapping* (`{role: user, content: How much is it?}`), `?` is syntax.
- **Fix:** quote the string.
- **Lesson:** quote free text in YAML, always.

### 18. An escape sequence in a test string (step 7)

- **Symptom:** a `SyntaxWarning: invalid escape sequence '\%'` in a test.
- **Fix:** `r"\%"`.
- **Lesson:** treat warnings in test output as bugs. This one would become an error in a future Python.
