# 06 · Validation and permissions

> "A model-generated tool call is a request, not authorization." (roadmap §25)

Everything the model sends is untrusted input, exactly like a form posted by a stranger. This chapter
is about the one function every call goes through, and about where identity comes from.

---

## 1. One door: `execute` (`app/tools/base.py`)

```mermaid
flowchart TD
    C[ToolCall from the model] --> K{offered this turn?}
    K -->|no| UT[unknown_tool]
    K -->|yes| L{"≤ 8,000 characters?"}
    L -->|no| IA1[invalid_args: too long]
    L -->|yes| J{a JSON object?}
    J -->|no| IA2[invalid_args: not valid JSON / not an object]
    J -->|yes| V{"Pydantic Input valid?<br/>(types, patterns, limits, no extra fields)"}
    V -->|no| IA3[invalid_args + which field and why]
    V -->|yes| A{"allowed(ctx)?"}
    A -->|no| F[forbidden]
    A -->|yes| E{effect read?}
    E -->|no| PA["prepare() → pending action (chapter 07)"]
    E -->|yes| R["run(ctx, args) with timeout"]
    R -->|too slow| TO[timeout]
    R -->|exception| ER[error]
    R -->|ok| N["normalise: small JSON, ≤ 1,200 chars"]
```

Why **one** function?
- **Uniformity.** Every tool gets the same checks for free. A new tool can't forget them.
- **Testability.** One place to test the order of checks (`test_bad_arguments_never_reach_the_tool`).
- **Records.** Every path ends in a `ToolOutcome` with a status, so every call lands in `tool_calls`,
  including the refused ones.

Two details found by the security suite (chapter 14):
- **Length is checked before parsing.** A hostile model can send megabytes, and parsing them is work.
- **`RecursionError` from absurdly deep JSON is caught** as invalid arguments, not left to crash the
  turn.

For unparseable arguments we store `{"_raw": "<first 500 characters>"}`. That's enough to debug, not
enough to fill the database.

## 2. Identity comes from the session (`ToolContext`)

```python
@dataclass(frozen=True)
class ToolContext:
    db: AsyncSession
    user_id: uuid.UUID          # from the login session
    conversation_id: uuid.UUID  # the conversation the turn belongs to
    runtime: RuntimeSettings
    is_admin: bool = False
    action_id: uuid.UUID | None = None   # only when a confirmed action runs
```

The chat service builds it from the authenticated turn. A tool's `run(ctx, args)` reads *who* from
`ctx` and *what* from `args`, and never mixes them.

The classic bug this prevents is called **IDOR** (insecure direct object reference): "get order 123"
returning order 123 whoever asks. The fix is always the same: **filter by owner in the query itself**:

```sql
SELECT … FROM orders WHERE order_number = :number AND user_id = :session_user
```

not "load the order, then check the owner". A query that can't return someone else's row can't leak it
through a forgotten `if`.

## 3. "Not found" that reveals nothing

Ask for someone else's order and you get **exactly** the same answer as for a number that doesn't
exist:

```json
{"found": false, "note": "No order with this number on the customer's account."}
```

If the answers differed ("this order belongs to someone else"), the tool would become an
**enumeration oracle**: try numbers until one says "someone else's", and you know which orders exist.
The same rule applies to:
- `create_support_ticket` with an order number: `prepare` uses the same wording;
- the confirm/reject endpoints, where another user's action is a **404**, not a 403 (V1's rule for
  every resource: others' things don't exist for you).

**Admins too.** In chat, an admin only sees their own orders. Admin powers live in admin pages, where
they are explicit and audited, not in a conversational interface that can be talked into things.

## 4. Permission checks: `allowed(ctx)`

Every tool has `allowed(ctx)`, checked by `execute` before running. Today all five tools allow any
signed-in user, because the per-row rules above do the real work. The hook exists so that, for example,
an admin-only tool is one line, and the check can't be skipped. A test monkeypatches it to "admins
only" and checks that a customer's call becomes `forbidden` without running.

## 5. Timeouts and output caps

- `timeout_s` per tool (5 s by default), enforced with `asyncio.wait_for`. A slow database or a future
  HTTP integration can't hang a reply.
- The result is cut to 1,200 characters (`MAX_RESULT_CHARS`, about 300 tokens) and marked `truncated`.
  A lookup returning 500 rows can't blow the context budget.
- Product search returns at most 3 matches, and adds "more match; ask for a more specific name or the
  SKU".

## 6. SQL safety

The model never writes SQL. Tools build queries with SQLAlchemy and **bound parameters**. One subtle
case: `LIKE` patterns. A name of `%%` would match every product if passed through, so `_like()` escapes
`%`, `_` and `\` before building `ILIKE '%…%'`. The security suite checks that:
- `'; DROP TABLE products; --` is just searched for as words;
- `%%` finds nothing.

## 7. What the model is told

Refusals are explained in the `tool` message ("Invalid arguments: order_number: must look like
KRT-104213"), so the model can correct itself or tell the customer what it needs. Errors that would
reveal internals ("The lookup failed.") stay generic; the details go to our logs.

---

**Check yourself**
1. Why filter by owner *in the query* rather than after loading the row?
2. What is an enumeration oracle, and how does our "not found" wording prevent one?
3. Why is the argument length checked before JSON parsing?
