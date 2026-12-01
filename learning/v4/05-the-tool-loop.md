# 05 · The tool loop

A reply with tools is a little conversation between our backend and the model. This chapter walks
through `ChatService.generate` (`backend/app/chat/service.py`) and every guard rail in it.

---

## 1. The shape

```mermaid
flowchart TD
    S[prepare the turn: retrieval, prompt, budget, tools offered] --> A{offer tools?}
    A -->|tools on, step < max, not withdrawn, fits| R1[model step WITH tools]
    A -->|otherwise| R2[model step WITHOUT tools]
    R1 --> B{tool calls?}
    B -->|no| DONE[the text is the reply]
    B -->|yes| N[text so far = progress note]
    N --> T[run the calls: execute each]
    T --> P{a pending action?}
    P -->|yes| W[withdraw tools]
    P -->|no| L[add call + results to messages]
    W --> L
    L --> A
    R2 --> DONE
```

It's a plain `while True` loop, about 80 lines, with no agent framework. With at most 3 steps, an
explicit loop is easier to read, bound, test and debug than a graph library (decision #72).

## 2. Deciding whether to offer tools on a step

Tools are offered only if **all** of these hold:
1. tools are on and the model supports them (`tools_for_turn`);
2. fewer than `tool_max_steps` tool steps have run;
3. tools haven't been **withdrawn** (after `tool_use_failed`, or after a pending action);
4. the request still **fits**: messages + schemas + reply room ≤ the model's per-request limit
   (`_fits`).

Otherwise the step goes **without tools**, which forces a text answer (chapter 02 §3). So even a model
that wants to call tools forever ends with a reply.

## 3. Progress notes vs the reply

qwen writes "Let me check…" before calling. If we streamed that into the bubble and then the real answer
after it, the saved reply would read "Let me check.The Zyro Note 12 costs…".

So:
- each model step starts a fresh `parts` buffer;
- if the step ends in tool calls, its text becomes a **note**. It is sent in `tool_started`, shown in
  grey while the reply runs, and **not saved**;
- only the **last step's text** is the reply.

The UI resets the bubble when `tool_started` arrives (chapter 09).

## 4. Running a step's calls (`_run_tools`)

- Calls run **in order**, each with **its own database session** (a slow or failing call can't poison
  another's transaction).
- Calls beyond `tool_max_calls_per_step` get status `skipped` (the model is told why).
- **Only one pending action per reply.** A second draft call in the same step is `skipped`: "One action
  at a time". A customer decides on one card, not a list.
- Every outcome is collected with its step number and position, and **written when the reply is
  saved** (`_finalise`). The rows are `tool_calls`.

## 5. Feeding results back

The next request gets two kinds of extra messages:
- an **assistant message** with the `tool_calls` (and the note as its text);
- one **`tool` message per call**: `{"status": ..., "result": ...}` or `{"status": ..., "error": ...}`,
  passed through `escape_untrusted` so our prompt tags can't be faked (chapter 08).

The model always learns what happened: "Invalid arguments: order_number: must look like KRT-104213",
"timeout", "not allowed", "skipped". It can fix the call, or apologise.

## 6. When things go wrong

| Event | What happens | Why |
|---|---|---|
| `tool_use_failed` on a step with tools | That step is retried **once, without tools** | No tool ran in that step, so a retry is safe; without tools it can only answer |
| A tool times out or crashes | Status `timeout`/`error`, and the loop continues | One bad tool shouldn't kill the reply |
| The provider fails **after** a tool ran | The reply ends as failed or partial; **the tool is never run again** in this turn | Retrying a model call is fine; repeating side effects isn't |
| The customer presses **Stop** during a tool | The reply is saved as cancelled, **without the note** and without half-done calls | The note was never the answer |
| Retry of a failed reply | Its old `tool_calls` rows are deleted, and the tools run fresh | Otherwise the UI would show steps from two attempts |

All of this sits inside V1's guarantee: `generate` always ends in `_finalise`, shielded from
cancellation, so **exactly one outcome is saved** whatever happens.

## 7. Usage and the daily limit

Every model step uses tokens. We add up the usage of all steps (`_add_usage`) and write **one**
`llm_calls` row per reply:
- the Usage page stays comparable with V1–V3 (one row = one reply);
- the daily token limit still counts every step.

The trade-off: you can't see per-step usage in Usage (a `step` column would be the next step, decision
#74). The per-step facts are in the turn's log trace (`tools` section) and in `tool_calls`.

## 8. History: replies, not raw results (decision #75)

When the customer sends the next message, the history contains earlier **replies only**. The tool
results are not replayed. Why:
- **Tokens.** A result can be 300 tokens; three of them per turn add up fast under 8,000 TPM.
- **Privacy and consistency.** The history holds only what the customer actually saw. The reply already
  states what the tools found ("Your order KRT-104213 is in transit…").
- **Fewer injection surfaces.** A poisoned result doesn't keep travelling with every later turn.

The cost: for "and what about the other one?", the model may need to look something up again. For a
support bot that's acceptable; for long agentic tasks it wouldn't be (chapter 15).

## 9. SSE events

```
user_message → assistant_started
  → tool_started {step, note, calls: [{id, name, label}]}
  → tool_finished {step, id, name, status}       (one per call)
  → confirmation_required {step, id, action}     (for a pending action)
  … more steps …
→ delta* → citations → usage → done
```

The messages API returns the same steps for every saved reply (`tools`: step, name, label, status,
action card), so a reload shows exactly what streaming showed.

## 10. A worked example

"What would 2 × EL-AC-0201 cost with standard delivery?"

1. **Step 0** (tools offered). qwen: "Let me work that out." plus `calculate_quote({"items":
   [{"sku":"EL-AC-0201","quantity":2}]})`.
2. **Backend.** The note goes in `tool_started`; the input is validated; prices come from `products`
   (₹299 × 2 = ₹598); free delivery from ₹499. The result is
   `{"subtotal":"₹598","delivery":"free","total":"₹598",…}`.
3. **Step 1** (tools still offered). The model now has the result and writes: "Two USB-C cables come to
   ₹598, with free standard delivery…".
4. **Saved.** The reply text, one `tool_calls` row (`ok`) and one usage row (both steps added up).

---

**Check yourself**
1. What stops a model that always calls tools from looping forever?
2. Why is the note not saved when the customer presses Stop during a tool?
3. Give two reasons why history holds replies rather than tool results.
