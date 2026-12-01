# 04 · Designing tools

A tool is a small API whose user is a language model. Good tool design looks a lot like good API design,
with three extra constraints:
- **every word costs tokens**;
- **the caller can't be trusted**;
- **the caller misunderstands vague names**.

---

## 1. Anatomy of a tool in our code (`app/tools/base.py` → `Tool`)

| Part | Example (`get_order_status`) | Purpose |
|---|---|---|
| `name` | `get_order_status` | What the model calls. Verb + object, no ambiguity |
| `description` | "Status of one of the signed-in customer's own orders, by order number." | When to use it. Short, because it's sent on every step |
| `Input` | Pydantic model: `order_number: str` (pattern `KRT-` + 6 digits) | The only accepted arguments. The JSON schema sent to the model is generated from it |
| `effect` | `read` | `read` runs now; `draft`/`action` need the customer's confirmation (chapter 07) |
| `timeout_s` | 5 | Hard limit |
| `title`, `audience` | "Order status", "Signed-in customers, for their own orders only" | For Admin → Tools |
| `label(arguments)` | "Look up order KRT-104213" | What the customer sees for this step |
| `allowed(ctx)` | everyone signed in | Backend permission check |
| `run(ctx, args)` | the query | Gets the user from `ctx`, never from `args` |

## 2. Naming and describing

- **One job per tool.** `lookup_product` doesn't also quote prices; `calculate_quote` does. Models choose
  better among clearly different tools.
- **Say when to use it, not how it works.** "Use it for every total" in `calculate_quote`'s description
  tells the model to stop doing arithmetic itself, which models are bad at.
- **Put an example in the parameter description.** "like EL-PH-2210" improved argument extraction more
  than any sentence of explanation.
- **Keep it short.** Our five descriptions are each one line, because they are paid for on every step
  (chapter 02 §6).

## 3. Inputs: strict, small, and never about identity

```python
class OrderQuery(ToolInput):          # ToolInput: extra="forbid", strings stripped
    order_number: str = Field(max_length=20, description="Like KRT-104213")

    @field_validator("order_number")
    def _shape(cls, v): ...            # upper-case, must match ^KRT-\d{6}$
```

The rules we followed:

| Rule | Why |
|---|---|
| `extra="forbid"` | A model (or an injected instruction) can't add `user_id`, `status` or `price` |
| Patterns and limits | `KRT-1` or a 50 KB string are refused before any query |
| **No identity fields, ever** | Who is asking comes from the session (chapter 06) |
| **No prices or amounts as input** | `calculate_quote` takes SKUs and quantities; prices come from the database |
| Normalise kindly | `el-ph-2210` is accepted and upper-cased: be strict about meaning, lenient about form |
| Optional fields really optional | `coupon: str | None`; the schema shows it as not required |

## 4. Trimming the schema for the model (`compact_schema`)

Pydantic's JSON Schema is verbose:
- `title` on every field;
- `anyOf: [{type: string}, {type: null}]` for every optional field;
- `default: null`;
- `$defs` with `$ref` for nested models;
- `maxLength`/`minimum` everywhere.

The model doesn't need most of it, so `compact_schema`:
- inlines `$defs`;
- turns `Optional[X]` into `X` (it's simply not required);
- drops titles, defaults and size limits.

**Measured:** the four tools of step 4 went from about 1,015 to about 780 estimated tokens. All five
tools are now about 1,045.

**The key point:** the limits still apply. They're enforced by the full Pydantic `Input` in the backend.
The schema you *show* the model and the schema you *enforce* don't have to be the same. Show what helps
it choose; enforce everything.

`spec_tokens` estimates the cost as the JSON length ÷ 2 + 20. That deliberately over-counts plain JSON,
because Groq's internal formatting is more verbose. It was calibrated against the probe's measured +680.

## 5. Effects: read, draft, action

| Effect | Example | When the model calls it |
|---|---|---|
| `read` | lookups, quotes | Runs at once; the result goes back to the model |
| `draft` | `create_support_ticket` | Checked, then stored as a **pending action**; only the customer's Confirm runs it |
| `action` | (none yet: payments, cancellations…) | Same as draft; reserved for things that change data directly |

Classify a tool by its *worst* effect. Ask: "if the model calls this because a document told it to,
what's the damage?" If the answer isn't "none", it needs confirmation.

## 6. Deterministic business logic beats model reasoning

`calculate_quote` (`app/tools/orders.py` → `quote`) is plain Python implementing Kartivo's documented
rules:
- **coupon:** `NEW100` gives ₹100 off from ₹499, on a first order only;
- **bank offer:** 10% from ₹5,000, capped at ₹1,500;
- **delivery fees** by speed and membership;
- **large items:** scheduled delivery only;
- **Seller Fulfilled items:** the seller sets the fee, and they earn no Coins;
- **Kartivo Coins:** 1% or 5%.

Why not let the model compute from the policy documents? Because:
- **it's exact,** and the same input always gives the same total;
- **it's testable,** with a test that reproduces the documents' own worked example
  (`test_quote_follows_the_documented_kartivo_example`);
- **it's safe:** the model can't talk it into a discount.

The general pattern: **let the model understand the request, let code do the arithmetic and the
rules.** The result carries `notes` explaining why a coupon didn't apply, so the model can explain it
well.

Where the documents were ambiguous, we decided, documented and tested (decision #77). Example: whether
the bank offer is computed before or after the coupon. Write such choices down; they come up later.

## 7. Results: small, structured, honest

- **Return a small dict, not prose.** `{"found": false, "note": "..."}` is easier for the model than a
  paragraph, and cheaper.
- **Cap the size.** `normalise` cuts results to 1,200 characters and marks them `truncated`.
- **Say "not found" explicitly,** so the model doesn't invent an answer.
- **Format money for humans** (`"₹5,999"`): the model repeats what it sees.
- **Leave out what the customer shouldn't see.** The tracking ID (AWB) only appears once an order has
  shipped.

## 8. Labels: what the customer sees

Each tool builds its own step label from the *unvalidated* arguments ("Look up product EL-PH-2210",
"Look up “Zyro Note”"). Rules:
- **Read the arguments defensively.** The label is shown even for calls that fail validation.
- **Keep it short.** Cut to 100 characters.
- **Never put results in labels.** Labels go to the browser; results may hold data.

## 9. Demo data

Tools need data. We built it from the Kartivo documents themselves:
- **Products:** `scripts/build_demo_products.py` turns the catalogues into
  `app/tools/data/kartivo_products.json` (36 products). A test checks every product against the
  catalogue text, so tools and documents agree.
- **Orders:** 5 per account, with stable per-account numbers (a hash of the user id). Loading them
  twice updates, never duplicates. They never take over another account's number.

Lesson: when tools and documents describe the same facts, **generate one from the other and test that
they match**. Otherwise you are testing the model's ability to pick between contradictions.

---

**Check yourself**
1. Why does `calculate_quote` have no price field?
2. The model sees `sku: {type: string}` without a length limit. Is a 9,000-character SKU safe?
3. A new tool "cancel_order": which effect is it, and what follows from that?
