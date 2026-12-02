# V6 security run (roadmap §38, §40.10)

V6 strengthens and re-tests the controls built since V1 (roadmap §41.6: security is not a final-version
feature). This run covers authorization over the **whole** API, prompt injection, sensitive data in logs and
traces, production configuration, and known-vulnerable dependencies. Results from 2026-12-02.

## 1. Authorization over every route (new, automated)

`backend/tests/integration/test_v6_security.py` walks the app's route table instead of listing routes by
hand. A route added later without the right checks fails these tests even if nobody wrote a test for it.

| Test | What it proves | Result |
|---|---|---|
| `test_every_admin_route_refuses_customers_and_anonymous_callers` | each `/api/admin/*` route (all methods) answers 403 to a customer and 401 without a session | ✅ |
| `test_every_customer_route_needs_a_session` | each other `/api/*` route answers 401 without a session, except five public ones listed with reasons (register, login, logout, assistant info, model list) | ✅ |
| `test_another_customers_ids_are_404_everywhere_and_change_nothing` | every customer route that takes an id answers **404** for another customer's chat, message, attachment, memory or action (valid bodies, so it is the authorization decision and not a 422). The other customer's data is unchanged afterwards | ✅ |
| `test_list_routes_show_only_your_own_data` | no list endpoint shows another customer's ids, titles, messages or memories | ✅ |

These add to the feature suites from earlier versions:
- V1 chats and auth (`test_conversations.py`, `test_auth.py`);
- V2 documents and attachments (`test_documents.py`);
- V4 tools (`test_tools_security.py`, `docs/v4-security.md`);
- V5 memory (`test_memory_security.py`, `docs/v5-security.md`).

## 2. Prompt injection

Covered by the existing suites, which all pass in the V6 runs:

| Through | Tests | What the backend still prevents |
|---|---|---|
| The customer's message | `test_rag.py` (escaping of data blocks), `test_tools_security.py` | data blocks can't be closed by the user; tools validate arguments and permissions |
| Retrieved documents | `test_tools_security.py`, `test_memory_security.py` with the `[fake:obey]` model that *follows* injected instructions | an injected tool call can't act on another customer or skip the confirmation; injected text never becomes a memory |
| Tool results | `test_tools_security.py` | tool output is data; actions still need the customer's click |
| Stored memories | `test_memory_security.py` | a memory with instructions is escaped and cannot change the rules |

V6 adds no new injection surface. The router sends the **same** messages to a fallback model, and the
fallback check showed the same abstention on the adversarial case (`adv-fake-policy`).

## 3. Sensitive data in logs and traces

- **Test** `test_logs_never_contain_content_passwords_cookies_or_card_numbers` runs with INFO logging. It
  registers, chats with a card number, a phone number and a unique marker, and fails a login. Then it
  checks the captured logs for the password, the session cookie, the card and phone numbers, the marker
  and the wrong password, and checks that no JSON log line has `content` or `password` fields. ✅
- **Scanner** `backend/scripts/scan_logs.py` checks real container logs for:
  - API keys and bearer tokens;
  - cookies and password fields;
  - Luhn-valid card numbers, Indian phone numbers, Aadhaar-like numbers;
  - e-mail addresses (test domains can be allowed);
  - message-content fields.

  Results are in §6.
- **Traces:** the `chat.turn_finished` trace holds query *lengths*, scores, titles and labels, never the
  question or the answer (V3 design; `LOG_CONTENT` stays false, and the production checks refuse `true`).
- **Request metrics** (new in V6) store only method, route *template*, status and duration
  (`test_request_metrics_store_no_ids_or_query_strings`).

## 4. Production configuration

- **Secrets** live in files (Docker secrets), never in images, git or logs (`docs/deployment.md`).
- **Startup checks** (`app/core/prodcheck.py`, `tests/unit/test_prodcheck.py`). The API refuses to start
  with:
  - a development or short database password;
  - a missing key;
  - the fake provider;
  - `LOG_CONTENT=true`;
  - https without secure cookies;
  - a `PUBLIC_URL` missing from the allowed origins.

  The refusal message lists the problems **without** secret values.
- No database port is published in production. Session cookies are httpOnly and SameSite=Lax (V1), and
  Secure with HTTPS. The CSRF origin check is unchanged.

## 5. Dependencies

- **Python:** `pip-audit` 2.9.0 over the 210 locked packages (`uv export --frozen`, dev tools included):
  **no known vulnerabilities**.
- **Frontend:** `npm audit` with and without dev dependencies: **0 vulnerabilities**.

Re-run before every deploy that changes dependencies (commands in `docs/operations.md` → Everyday).

## 6. Results of the run (2026-12-02)

| Check | Result |
|---|---|
| Route-table authorization tests (4 tests, every `/api` route) | ✅ pass |
| V1–V5 isolation and injection suites (part of the 562 backend tests) | ✅ pass |
| Log test at INFO level | ✅ pass |
| Log scan: load and fault stacks (219 lines, WARNING level) | ✅ nothing found |
| Log scan: production rehearsal, all five containers at INFO (143 lines, incl. a real Groq chat) | ✅ nothing found (no API key, cookies, passwords or message text) |
| Production startup checks (`test_prodcheck.py`) | ✅ pass; the refusal message contains no secrets |
| HTTPS behind Caddy (local certificate) | ✅ Secure + HttpOnly + SameSite=Lax cookie; foreign origin refused (403) |
| pip-audit / npm audit | ✅ no known vulnerabilities |

**Finding kept by design:** `GET /api/models` answers without a session (V2 decision: anonymous callers
see the admin-allowed models and their capabilities, now including published prices). Nothing secret.
