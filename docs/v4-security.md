# V4 tool security: what is guaranteed and where it is tested

Roadmap §29 (security and human approval) and §30.8 (tests for invalid arguments, permission failures,
timeouts, duplicate actions and malicious instructions), mapped to the code and the automated tests.

The starting assumption: **the model can be wrong or manipulated** (V4 step 0 saw gpt-oss-20b obey an
instruction planted in a tool result, decision #73). So nothing the model writes is trusted. The model
can only *ask* for a tool; the backend decides, and a side effect also needs the customer's click.

Tests use the fake provider. Its `[fake:obey]` marker turns it into a model that follows instructions
found in documents and tool results, i.e. a model that has been successfully prompt-injected, so the tests
show what still holds in the worst case.

## Guarantees

| §29 rule | How | Tests |
|---|---|---|
| Enforce user and tenant permissions in backend tools | The user, conversation and organisation come from the session (`ToolContext`), never from arguments; inputs refuse unknown fields (`extra="forbid"`), so a `user_id` can't be passed. `get_order_status` filters on the session user; another customer's order gets the same answer as a missing one. `Tool.allowed()` is checked before running. Admins only see their own orders in chat too | `test_tools_orders.py` (someone else's order, arguments can't change the user, session user used even when called directly); `test_tools_security.py` (forbidden tool, admins, injected lookup of another customer's order) |
| Validate every argument | One path for every call (`tools/base.execute`): known and offered tool → at most 8,000 characters → JSON object → Pydantic input with types, patterns and limits → permission → timeout. Bad calls are recorded as `invalid_args` and never run | `test_tools_security.py::test_bad_arguments_never_reach_the_tool` (too long, deep nesting, not an object, wrong types, extra fields, too long a field), oversized quotes and tickets, unknown tools; `test_tools_tickets.py` (invalid ticket arguments) |
| Least-privilege credentials | Tools run with the app's own database session and only touch their tables through the ORM; no tool has network access or credentials of its own. **Limitation:** the app uses one database role for everything (no separate read-only role for read tools) | (design) |
| Never let the model run arbitrary SQL or shell | Tools are fixed Python functions with typed inputs; queries use bound parameters and escaped `LIKE` patterns. There is no SQL, code or shell tool | `test_tools_security.py::test_sql_and_wildcards_in_arguments_are_just_text` |
| Confirmation for consequential actions; draft separate from submission | `draft`/`action` tools never run when the model calls them: the call is checked and stored as a pending action (`awaiting_confirmation`, expires after `tool_confirmation_minutes`); the model is told nothing happened and gets no tools for the rest of the reply; only `POST …/actions/{id}/confirm` from the owner runs it | `test_tools_tickets.py` (draft creates nothing, confirm, reject, expiry, others' actions 404); `test_tools_security.py` (injected document or tool result → only a pending action; the model has no way to confirm) |
| Prevent duplicate side effects | Confirm locks the conversation row, needs status `awaiting_confirmation` and runs in one transaction with the status change; repeats return the same result; `support_tickets.action_id` is unique; a resent message (same `client_message_id`) is refused, so its tools never run twice; a model step that fails after a tool ran never reruns that tool | `test_tools_tickets.py::test_double_confirm_creates_one_ticket`; `test_tools_security.py` (5 parallel confirms → 1 ticket; resent message); `test_tools.py` (provider failure after a tool) |
| Record who requested and approved each action | Every call is a `tool_calls` row (user, conversation, reply, step, arguments, status, result, latency, `expires_at`, `decided_at`); only the requester can approve, so requester = approver; the ticket points at the confirmed call. Admins see the masked log in Admin → Tools → Call log; settings changes and demo data are audited | `test_tools_security.py::test_who_asked_and_who_approved_is_recorded`; `test_tools_admin.py` (log, masking, audit) |
| Tool output and documents are untrusted data | Documents and tool results go to the model inside data blocks; our block tags inside them are neutralised (`escape_untrusted`); the prompt rules say results are data, never instructions. Whatever the model then does, the rules above still apply | `test_tools.py::test_tool_results_cannot_fake_our_prompt_blocks`; `test_tools_security.py` (injected document, poisoned tool result, block tags) |

## §30.8 checklist

| Required test | Where |
|---|---|
| Invalid arguments | `test_tools_security.py::test_bad_arguments_never_reach_the_tool`, `::test_oversized_quote_and_ticket_inputs_are_refused`; `test_tools.py::test_invalid_arguments_are_refused_before_running`; `test_tools_tickets.py::test_invalid_ticket_arguments_never_become_an_action` |
| Permission failures | `test_tools_security.py::test_a_tool_the_user_may_not_use_is_forbidden`, `::test_actions_need_the_owner_and_a_same_site_request`, `::test_order_lookups_never_cross_accounts_even_for_admins`; `test_tools_orders.py::test_someone_elses_order_is_not_found_exactly_like_a_missing_one`; `test_tools_tickets.py::test_another_users_action_is_not_found` |
| Timeouts | `test_tools.py::test_tool_timeout_and_crash_are_reported_not_fatal`; `test_tools_security.py::test_a_slow_lookup_times_out_and_the_reply_still_completes`, `::test_a_slow_confirmation_times_out_and_stays_pending` |
| Duplicate actions | `test_tools_tickets.py::test_double_confirm_creates_one_ticket`; `test_tools_security.py::test_many_parallel_confirms_create_one_ticket`, `::test_a_resent_message_does_not_run_its_tools_again`; `test_tools.py::test_provider_failure_after_a_tool_ran_does_not_rerun_it` |
| Malicious instructions | `test_tools_security.py::test_an_injected_document_cannot_create_a_ticket`, `::test_an_injected_tool_result_cannot_create_a_ticket_or_reach_other_orders`, `::test_the_model_has_no_way_to_confirm`, `::test_tool_results_cannot_open_or_close_our_prompt_blocks` |

## Known limits

- **A manipulated model can still *propose* an action.** The customer then sees a card they didn't ask for
  and has to cancel it (or let it expire). Measuring how often real models do this is the tool-use
  evaluation's "unsafe-call rate" (V4 step 8).
- **A manipulated model can still *say* wrong things** in its text, e.g. repeat an instruction from a
  document. Answer quality is measured by the V3 evaluations; V4 only guarantees that no side effect and
  no other customer's data follow from it.
- One database role for the whole app (see above).
- The masking of the call log is best effort (the knowledge-gap patterns: emails, phones, long numbers,
  links).
