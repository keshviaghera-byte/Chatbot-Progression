# 04 · The admin area

V1 had one kind of user. V2 adds **admins**, who run the business side: the knowledge base, the assistant's settings, users, usage and the unanswered-question log. This chapter explains roles, runtime settings, the audit log, usage limits and the safe embedding-model switch. The pages themselves are in [chapter 06](06-frontend-in-v2.md).

---

## 4.1 Roles

```mermaid
flowchart LR
    U[users] -->|1:1| M["memberships<br/>role: admin | customer<br/>role_source: env | cli | admin | signup"]
    M --> O["organizations<br/>(one row in V2)"]
```

- **One organisation, prepared for more.** V2 serves one business, but roles live in `memberships` (user, organisation, role), so several businesses (V6) don't need a redesign (decision #33).
- **Admin endpoints answer 403** to customers: [`deps.py:107` `require_admin`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/api/deps.py#L107). It's 403, not V1's "404 for other people's things", because the admin routes aren't secret (owner decision D8). Every `/api/admin/*` route is tested for it.
- **The role is read from the database on every request**, never from the cookie, so a demotion or a disable takes effect immediately.

### The first admin, without a takeover window

The obvious approach ("the first account to register becomes admin") has a race: whoever registers first owns the shop. Instead (owner decision D7):
1. You list your email in `ADMIN_EMAILS` in `.env`.
2. **Public sign-up refuses those emails** (`email_reserved`), so nobody can claim them first.
3. You create the account with the CLI, which reads the password from a prompt or stdin, never from a command-line argument (arguments end up in shell history and process lists): [`cli.py:47` `create_admin`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/cli.py#L47).
4. At every start and login, env admins are re-synced: removing an email from `ADMIN_EMAILS` turns that account back into a customer ([`orgs.py:39` `sync_env_admins`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/orgs.py#L39)).

Rules in [`users.py:92` `update_user`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/users.py#L92): env admins can't be changed in the UI (`env_managed`), and there's always at least one active admin (`last_admin`). **Disabling a user** deletes their sessions and cancels their replies in progress through an in-process registry ([`generations.py:16` `GenerationRegistry`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/core/generations.py#L16)). It behaves exactly like a client disconnect, so V1's shielded finalise still records `cancelled`.

**What admins can't do:** read customers' chats or files. The admin API only exposes numbers about usage and masked, anonymous gap questions.

---

## 4.2 Runtime settings

V1 configured everything in `.env`, which means a restart for every change. V2 moves business behaviour into **one database row** that admins edit live:

| Area | Examples |
|---|---|
| Assistant | business name, instructions, support contact, welcome message, general answers on or off |
| Models | default model, models customers may choose, default temperature and reply length, summarisation |
| Token budget & retrieval | context budget, evidence budget and minimum, customer-file share, top-k, minimum score |
| Access & limits | sign-up open, daily token limit per customer, time zone for "today", gap log on or off |
| Embeddings | the active embedding model and a switch in progress (server-owned, §4.6) |

How it works ([`runtime.py:43` `RuntimeSettings`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py#L43), [`runtime.py:259` `RuntimeSettingsStore`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py#L259)):
- **Seeded from `.env` once.** On first start the row is created from `.env`; afterwards the admin panel is the source of truth. (So changing `.env` later doesn't change an existing installation: a common surprise.)
- **Two kinds of rules.** *Field rules* (ranges, lengths) always apply. *Cross-field rules* (does the budget fit the instructions, the evidence minimum and the reply?) are checked on save: [`runtime.py:173` `problems`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py#L173), with the budget bar computed by [`runtime.py:153` `budget_preview`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py#L153).
- **Live preview without saving:** the settings page posts each draft to `/api/admin/settings/preview` and gets the same problems and budget a save would. One rule set, used for both (decision #50).
- **Optimistic concurrency.** Each save sends the `version` it read. If someone saved meanwhile, it fails with `settings_conflict` instead of silently overwriting their change.
- **Lenient loading.** A stored value that no longer validates (say, a model removed from `models.toml`) falls back to its seed instead of breaking every chat: [`runtime.py:229` `merge_lenient`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py#L229).
- **Cached in the process.** Chats read the settings from memory, not the database (single process, decision #8).

---

## 4.3 The audit log

Every admin change writes an `audit_events` row: who, what, when, and before/after values ([`audit.py:20` `record`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/audit.py#L20)). Long texts (instructions, welcome message) are only listed as "changed", so the log doesn't become a second copy of them. It's written **in the same transaction** as the change, so there's never a change without its audit entry, or an entry for a change that rolled back.

---

## 4.4 Usage and limits

V1's `llm_calls` ledger (one row per AI call) already had everything needed. V2 builds two features on it:

**The daily token limit per customer** ([`usage.py:71` `check_daily_limit`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/usage.py#L71), decision #37):
- "Today" starts at local midnight in the configured time zone ([`usage.py:38` `day_window`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/usage.py#L38)), not UTC, so the reset happens when the business expects.
- A call counts what the provider actually billed. A cancelled reply without provider numbers counts its estimate, and a call that failed before any output counts 0, so customers aren't charged for our failures.
- A refused request is stored as a `rejected` row (no provider call), so the dashboard can show limit hits. The error says when the limit resets (`daily_limit_reached`, 429).
- Admins are exempt; 0 means no limit.

**The usage report** groups by day, model or user, and never returns message content ([`usage.py:168` `usage_report`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/usage.py#L168)). The last Groq rate-limit headers are kept in memory for the dashboard's free-tier panel.

---

## 4.5 The knowledge-gap log

Questions the documents couldn't answer appear under **Knowledge gaps**: masked, anonymous, grouped, with how often they were asked ([chapter 03](03-retrieval-and-answers.md#35-honest-i-dont-know)). It's a to-do list: upload the missing document, then mark the gap resolved.

---

## 4.6 Switching the embedding model safely

Vectors from different models can't be compared. Switch models naively and search returns garbage until everything is re-embedded. V2 does it in phases, and search never goes without an index (decision #54; [`model_switch.py:53` `ModelSwitcher`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/model_switch.py#L53)):

```mermaid
stateDiagram-v2
    [*] --> Active: model A answers
    Active --> Switching: admin picks model B (start)
    Switching --> Switching: model_switch jobs add B-chunks next to A-chunks<br/>(A keeps answering; new uploads get both)
    Switching --> Switching: a job failed → wait (retry)
    Switching --> Active: every document has B-chunks →<br/>ONE transaction: B active, A-chunks deleted, audit
    Switching --> Active: cancel → B-chunks deleted, A stays
```

- **Start** ([`model_switch.py:151` `start`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/model_switch.py#L151)): only models baked into the image (`EMBEDDING_MODELS_BUNDLED`) with 384 dimensions are accepted. A different dimension would need a database migration.
- **The jobs** re-chunk the *stored pages* with the target model's tokenizer; there's no need to extract the file again ([`runner.py:378` `_process_switch`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L378)).
- **Finish** ([`model_switch.py:199` `maybe_finish`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/model_switch.py#L199)) runs after every job and acts only when nothing is missing and nothing is running. Then the in-memory query embedder is swapped; chat reads it on each request.
- **Server-owned fields.** The active and target model live in the settings row, but a normal settings save can't change them ([`settings.py:31` `_keep_server_owned`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/api/admin/settings.py#L31)). Otherwise a stale settings page could undo a switch.

---

## 4.7 Exercises

1. Put an email in `ADMIN_EMAILS` and try to register it through the sign-up page. Which error appears, and why is refusing it safer than letting it register?
2. Open Settings in two browser tabs, save in one, then save in the other. What happens, and what would happen without the `version` check?
3. Set the context budget to 600 on the settings page. Read the problem message and find the rule that produced it in `problems`.
4. Why does the daily limit count an estimate for a cancelled reply, but 0 for a call that failed before any output?

**Next:** [05 · Security in V2 →](05-security-in-v2.md)
