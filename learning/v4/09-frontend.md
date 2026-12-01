# 09 · The frontend for tools

The customer should see **what the assistant did**, never the raw data, and should never be left
staring at a silent spinner while a tool runs.

---

## 1. State per reply (`features/chat/useConversationChat.ts`)

`UiMessage` gained:
- `tools`: steps `{step, id, name, label, status, action?}`;
- `toolNote`: the model's progress note while it runs.

The stream handler maps events to state:

| Event | Update |
|---|---|
| `assistant_started` | Reset `tools` and `toolNote` (also on Retry) |
| `tool_started` | Clear the bubble's text (it was a note), set `toolNote`, append the calls as `running` |
| `tool_finished` | Set that call's status (`ok`, `invalid_args`, …) |
| `confirmation_required` | Attach the action card data and set the status to `awaiting_confirmation` |
| after the stream | Refetch the messages: the server's saved record wins |

The last row is a V1 principle: **the server is the source of truth**. Streaming state is a preview;
after every stream the history is reloaded, so ids, statuses and cards match what was saved.

## 2. Tool steps (`ToolSteps.tsx`)

A small list above the reply. Each step has:
- an icon: spinner, ✓, clock (waiting) or ⊘ (problem);
- its label: "Look up order KRT-104213";
- a plain-language problem for failures: "couldn't use the request", "took too long", "cancelled",
  "expired".

`data-testid="tool-step"` and `data-status` make it testable. The progress note shows in italic grey
only while the reply runs.

## 3. Confirmation cards (`ActionCards`)

Under the reply, one card per action. It shows:
- a title ("Create a support ticket?");
- the **summary rows** built by the backend from the validated arguments (Topic, Order, Description);
- **Confirm** and **Cancel** buttons;
- the deadline ("Nothing is done until you confirm (until 14:35)").

After a decision it shows "Confirmed · Ticket TKT-000001", "Cancelled. Nothing was done." or "This
request expired".

Design choices:
- **The summary comes from the server,** rebuilt from stored arguments, never from the model's text. What
  you confirm is exactly what will run.
- **The buttons are disabled while a reply streams,** matching the server's 409.
- **The click calls `decide(actionId, confirm)`** from `ChatActionsContext` (provided by `ChatPage`).
  It posts, shows a notice on errors (for example "expired"), then refetches the messages. The new
  confirmation reply and the card's new state come from the server.

## 4. A React purity lesson: time in render

The first card computed `expired = new Date(expires_at) <= new Date()` during render. The React
Compiler's lint flagged it: `Date()` is **impure**. Rendering twice can give different results, and
React may skip or repeat renders. The fix:
- keep `now` in state, initialised once (`useState(() => Date.now())`);
- tick it every 15 s **only while the card is waiting**;
- compute `expired` from that.

Time becomes data that changes through state, like everything else. The server still checks expiry on
Confirm, so the UI clock is a convenience, not a security boundary.

## 5. Admin pages

- **Tools page.**
  - It reuses `useSettingsEditor` (draft → live validation → versioned save, from V3.5), so the tool
    switches get conflict detection and audit for free.
  - It computes the cost of the *draft* (the sum of the enabled tools' schema tokens) so admins see the
    effect before saving.
  - The call log uses `useInfiniteQuery` with the backend's cursor ("Load more").
- **Tickets page:** the same list pattern as the knowledge-gap page, with open/closed tabs.
- **Evaluations:** the new kind `tools` gets its own:
  - metric tiles (with "lower is better" marked);
  - per-type bars;
  - a case table sorted problems first (unsafe, wrong tool, wrong details).

  `KIND_LABEL` and `KEY_METRICS` replaced the `kind === "retrieval" ? … : …` ternaries, so a fourth kind
  won't need another round of edits.

## 6. The bug that wasn't about tools: transitions (decision #76)

While testing step 3, a browser test failed 3 times in 55 runs. The text typed on the new-chat screen
while an attached file was creating the chat was lost.

- **Cause:** React Router performs navigations as **transitions**. After `navigate()`, the old screen
  stays mounted and **interactive for about 200 ms**. We captured the draft when the navigation
  *started*, so anything typed in those 200 ms was lost.
- **Fix:** hand the draft over when the old screen actually **unmounts**, through a small module store.
  Also record a send at the start of the Enter or Send event (capture phase), before assistant-ui clears
  the box.
- **Result:** 60 of 60 repeats.

Lesson: concurrent React means "after navigate()" is not "after the old page is gone". Hand off state at
unmount, not at intent. And a flaky test is a bug report: we found this one with a Playwright trace and
screencast, not by retrying.

---

**Check yourself**
1. Why does the card's summary come from the server instead of the model's reply text?
2. What's wrong with `new Date()` inside a component's render?
3. Why is refetching after every stream not wasteful?
