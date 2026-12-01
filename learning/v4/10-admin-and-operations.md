# 10 · Admin and operations

Tools change cost, behaviour and risk, so owners must be able to:
- switch them;
- see what they cost;
- see what they did;
- handle what they produced (tickets).

---

## 1. Admin → Tools

| Section | What | Backend |
|---|---|---|
| Master switch and limits | Tools on/off, steps per reply, calls per step, minutes to confirm | Runtime settings (validated, versioned, audited) |
| One card per tool | What the model reads, read-only vs needs confirmation, who may use it, **tokens per request**, time limit, last 7 days (calls, ok, couldn't run, confirmed, cancelled, average latency) | `GET /api/admin/tools` |
| Cost line | "The switched-on tools add about N tokens to every AI request (X% of 8,000 per minute)" | computed from the draft |
| Call log | Every call: when, label, masked arguments, status, account, latency; filter by tool, status or account; cursor pages | `GET /api/admin/tool-calls` |
| Demo data | Load products; give an account the 5 demo orders | `POST /api/admin/demo-data/*` (audited) |

**Why switches live in runtime settings and not a new table:** V2 and V3.5 already have the machinery
(one JSONB row, optimistic `version`, server-side checks, audit on save, cache applied from the next
message). `disabled_tools` is a list of names. `problems()` refuses unknown names, so a typo can't
silently leave a tool on. No migration was needed.

**Why per-tool switches matter:** each tool's schema is paid for on every step. A shop that doesn't do
quotes shouldn't pay for `calculate_quote`'s schema on every step (each card shows its share).

## 2. Stats without a metrics system

The 7-day stats are one `GROUP BY tool, status` over `tool_calls`, with the average latency weighted by
count. No new infrastructure (project rule: no Prometheus or Redis without a demonstrated need). With
very large volumes you'd pre-aggregate; at our scale a query is fine.

## 3. Tickets

Admin → Tickets lists `TKT-######` with topic, description, own order number, account and date, under
Open/Closed tabs. Close and reopen are audited. The number is a database **identity column**, so it's
unique and increasing without a race. `reference` formats it.

## 4. The masked log, revisited

`_masked()` walks the arguments recursively and masks every string. Labels are masked too, because
"Look up order KRT-104213" contains the number. Results are never returned. Admins see **what was asked
and how it went**, enough to debug behaviour, without browsing customer data.

## 5. Database changes

Four migrations, one per step that changed the schema:

| Migration | Adds |
|---|---|
| `a7d3e9c1b5f2` | `products`, `tool_calls` (with `position` for a stable order within a step) |
| `b3c8e1f4a6d2` | `orders` |
| `c9d4f2a7e1b3` | `tool_calls.expires_at`, `decided_at`, new statuses; `support_tickets` |
| `d5e2a8c4f7b9` | `eval_runs.kind` may be `tools` |

Tips we followed:
- **Check constraints for status columns,** listing every allowed value. A typo in code fails loudly
  instead of storing garbage. Changing the list means drop and recreate the constraint.
- **Widen columns before adding longer values.** `tool_calls.status` grew from 16 to 24 characters for
  `awaiting_confirmation` (21).
- **Downgrades remove rows that wouldn't fit the old constraint** before restoring it.
- **Never edit a released migration.** We edited `a7d3e9c1b5f2` once, *before* it was released, to add
  `position`. After release you add a new migration.

## 6. Operating it

| Task | How |
|---|---|
| Start | `dev.ps1 up` (applies migrations) |
| Demo data | Admin → Tools → Demo data, or `dev.ps1 demo-data --orders-for you@example.com` |
| Switch tools on | Admin → Tools |
| See what happened in a turn | The `chat.turn_finished` log line has a `tools` trace (offered, steps, calls with status and ms) |
| Measure | Admin → Evaluations → Tool use, or `dev.ps1 tools-eval` |
| Change the documents | Admin → Knowledge base → Replace. The old version answers until the new one is indexed (V2) |

---

**Check yourself**
1. Why are tool switches a list in the settings row and not columns or a table?
2. Why are labels masked in the call log?
3. What do you have to do when a status column gets a new value?
