# 07 · Human approval for side effects

Reading data is one thing. Creating a ticket, cancelling an order or charging a card changes the world.
Roadmap §29 asks for:
- confirmation for consequential actions;
- draft creation separate from final submission;
- prevention of duplicate side effects;
- a record of who requested and approved each action.

This chapter shows how each is done, and why each piece is there.

---

## 1. The flow

```mermaid
sequenceDiagram
    participant C as Customer
    participant API as Backend
    participant M as Model
    C->>API: "My parcel never arrived, please raise a ticket"
    API->>M: step with tools
    M-->>API: create_support_ticket({topic, description})
    Note over API: validate, prepare() → NOTHING created<br/>tool_calls row: awaiting_confirmation, expires_at
    API->>M: "Nothing has been done yet; ask them to confirm" (no tools this time)
    M-->>API: "I've prepared a ticket, please confirm below."
    API-->>C: reply + confirmation card [Confirm] [Cancel]
    C->>API: POST /api/conversations/{id}/actions/{action}/confirm
    Note over API: lock, check, run, mark confirmed, add reply (one transaction)
    API-->>C: "Your support ticket TKT-000001 has been created."
```

## 2. Draft: `prepare`, not `run`

For a tool with `effect != "read"`, `execute`:
1. validates the input as usual;
2. calls `prepare(ctx, args)`, the checks that make sense *before* asking the human (for a ticket: an
   order number must be the customer's own). A problem means `invalid_args`, and no card;
3. returns status **`awaiting_confirmation`** with a result telling the model nothing happened;
4. sets `expires_at` = now + `tool_confirmation_minutes`.

The `tool_calls` row **is** the pending action. Its id (`record_id`, generated before saving, so the
card can be named while streaming) is what the Confirm button posts. No separate table: one call, one
row, one status machine:

```
awaiting_confirmation ──Confirm (in time)──► confirmed
        │                                    
        ├──Cancel──────────────────────────► rejected
        └──time passes──► (shown as "expired": computed, not stored)
```

**Why "expired" is computed, not stored:** a stored status would need a background job to update it at
the right time, and that job could be late or fail. Comparing `expires_at` with "now" on every read is
always right, and needs no scheduler.

## 3. After a draft, the model loses its tools

Once a step produces a pending action, `tools_withdrawn = True`: the model's next step has **no tools**.
- **It can't chain actions.** No "now cancel the order, now refund it", one after another, based on its
  own reasoning or an injected instruction.
- **It can only explain.** The result note says: "Nothing has been done yet… never say it is done."

And at most **one** pending action per reply: a second draft call in the same step is skipped.

## 4. Confirm: making "exactly once" true (`app/tools/actions.py` → `confirm`)

The hard part of side effects is not doing them, it's doing them **exactly once** while:
- users double-click;
- browsers retry;
- networks replay requests;
- two tabs are open.

Four layers do the work:

| Layer | Mechanism | Protects against |
|---|---|---|
| 1. Ownership | `get_owned(..., for_update=True)` and the action's `user_id` must be the caller | Someone else's action (404) |
| 2. Serialisation | the **conversation row is locked** (`SELECT … FOR UPDATE`) | Two confirms running in parallel |
| 3. Single-use status | must still be `awaiting_confirmation`; a repeat finds `confirmed` and returns the **same result** without running | Double clicks, replays |
| 4. Database constraint | `support_tickets.action_id` is **UNIQUE** | Any bug in 1–3 |

Then **one transaction** does three things:
1. run the tool (insert the ticket, with `action_id` from `ctx.action_id`);
2. mark the call `confirmed` with `decided_at` and the result;
3. add the confirmation reply message.

Commit. If anything fails in between, roll back. Nothing is half done, the action stays pending, and
the customer can click again (a test makes the tool crash right after inserting the ticket, and checks
that no ticket remains).

Two more checks:
- **Expired:** 409 `action_expired`.
- **A reply still streaming in this conversation:** 409 `conflict_in_progress`, so a confirmation can't
  jump into the middle of a streaming reply's message sequence.

A test fires **5 confirms at once** with `asyncio.gather`: 5 × HTTP 200, exactly 1 reply message,
exactly 1 ticket.

**General pattern: idempotency.** An operation is *idempotent* when doing it twice has the same effect
as doing it once. Payment APIs do this with an "idempotency key" sent by the client. Here the action id
*is* the key, and the single-use status plus the unique constraint enforce it.

## 5. Why the confirmation reply isn't written by the model (decision #78)

The plan said "after confirming, the assistant writes a short reply (one more model step)". We chose a
fixed, backend-written text instead: "Your support ticket **TKT-000001** (Delivery) has been created…".
- **Exact:** the ticket number can't be garbled or invented.
- **Free:** no Groq request, which matters at 8,000 TPM and 1,000 requests per day.
- **Simple:** no streaming, no failure modes, inside the same transaction.

When would we switch? When an action's result needs *explaining* (a refund with conditions, say). Then
one model step after the confirm would earn its cost.

## 6. Cancel, expiry and retries

- **Cancel** (`reject`): `awaiting_confirmation` becomes `rejected`. Cancelling twice is fine; a
  confirmed action can't be cancelled (409). Expired actions can still be cancelled (it tidies the card).
- **Expiry** is an admin setting (5–1,440 minutes). The card shows the deadline and switches to
  "expired" by itself (chapter 09).
- **Retry and delete:**
  - Retrying a *failed* reply deletes its tool rows, including a pending action.
  - A confirmed action always added a newer message, so its reply can't be "the latest failed reply";
    a retry can never wipe a confirmed action.
  - Deleting the chat deletes its tool rows. The ticket survives, with `action_id` set to NULL by the
    foreign key, because tickets belong to the business, not the chat.

## 7. Who requested and who approved

- **Requested:** `tool_calls.user_id`, the session user of the turn.
- **Approved:** only that same user can confirm, so requester = approver, and `decided_at` records when.
- The ticket points to the confirmed call (`action_id`).
- Admins see it all in Admin → Tools → Call log and Admin → Tickets; closing or reopening a ticket is
  audited.

In a business with staff approvals (an agent proposes, a manager approves), you'd add an `approved_by`
column and a role check. The status machine stays the same.

---

**Check yourself**
1. Name the four layers that make "one click = one ticket", and what each protects against.
2. Why is "expired" not a stored status?
3. Why does the model lose its tools after preparing an action?
