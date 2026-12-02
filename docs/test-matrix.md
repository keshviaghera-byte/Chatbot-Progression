# Test matrix (V1, V2, V3.5, V4, V5 and V6)

## V1

Maps each scenario from roadmap §9 to the automated tests that cover it.

- **Paths:** `backend/tests/...` are pytest tests, `frontend/e2e/chat.spec.ts` holds the Playwright tests, and `live` marks opt-in real-Groq tests.
- **Totals (2026-11-25):** 101 backend tests (unit + integration on real Postgres), 3 live tests and 10 e2e browser tests, all passing.

| # | Scenario (§9) | Unit (mocked HTTP) | Integration (API + DB) | E2E (browser) / other |
|---|---|---|---|---|
| 1 | Normal question and answer | `test_stream_yields_text_usage_and_finish`, `test_complete_returns_text_and_usage` | `test_send_streams_reply_and_persists_everything`, `test_follow_up_includes_history_and_system_prompt` | `register, chat with a streamed reply…`; live: `test_live_stream`, `test_live_complete` |
| 2 | Empty or whitespace-only message | — | `test_empty_message_is_rejected_without_side_effects` (2 cases) | `validation and rejected sends…` (composer ignores empty input) |
| 3 | Very long user message | `test_message_that_cannot_fit_is_rejected_not_truncated` | `test_too_long_message_is_rejected` | `validation and rejected sends…` |
| 4 | Invalid API key | `test_invalid_key_is_not_retried` | `test_provider_failure_becomes_error_event_and_failed_row[auth]` | live: `test_live_invalid_key_is_auth_error`; `python -m app.doctor` (`provider.api_key`) |
| 5 | Provider timeout | `test_timeout_is_retried_then_raises_provider_timeout`, `test_overall_deadline_stops_retries` | `…failed_row[timeout]` | — |
| 6 | Provider 429 / rate limit | `test_429_with_short_retry_after_is_retried_then_succeeds`, `test_429_with_long_retry_after_fails_fast`, `test_413_request_too_large_is_not_retried_despite_retry_after` | `…failed_row[rate_limit]` (retry_after surfaced), `…failed_row[too_large]` | — |
| 7 | Provider 5xx / overload | `test_5xx_is_retried_with_bounded_attempts`, `test_connection_error_then_success` | `…failed_row[unavailable]`, `test_retry_regenerates_failed_reply_in_place` | `a failed reply shows an error and Retry regenerates it` |
| 8 | Malformed provider response | `test_malformed_stream_chunk_raises_bad_response`, `test_complete_with_unexpected_shape_raises_bad_response`, `test_sse_*` | `…failed_row[malformed]` | — |
| 9 | Streaming interruption | `test_stream_cut_after_content_is_interrupted_and_not_retried`, `test_malformed_chunk_after_content_is_interrupted` | `test_stream_interruption_keeps_partial_text`, `test_closing_the_stream_early_saves_partial_reply_as_cancelled`, `test_task_cancellation_still_persists_outcome` | `Stop cancels a streaming reply…`; manual: curl killed mid-stream against real Groq (saved as `cancelled`) |
| 10 | Duplicate message submission | — | `test_duplicate_submission_is_not_processed_twice`, `test_concurrent_sends_produce_exactly_one_generation`, `test_second_message_while_generating_is_rejected`, `test_db_enforces_one_streaming_reply_per_conversation` | composer blocks sends while generating |
| 11 | Refresh during or after a conversation | — | `test_history_persists_across_restart`, `test_data_persists_across_app_restart`, `test_startup_releases_abandoned_streams`, `test_stale_streaming_reply_is_released` | `…history persists after reload`, `navigating away mid-reply does not lose it…`, `Stop…` (reload after cancel) |
| 12 | New conversation isolation | — | `test_conversations_stay_separate` | `conversations stay separate and can be renamed and deleted` |
| 13 | Access to another user's conversation | — | `test_other_users_conversations_are_invisible`, `test_cannot_send_into_another_users_conversation`, `test_retry_rules` (other user gets 404) | `users cannot see each other's conversations` |
| 14 | History near the context limit | `test_oldest_history_is_trimmed_first…`, `test_budget_respects_configured_cap…`, `test_summary_is_included…` | `test_history_near_budget_is_trimmed`, `test_dropped_history_is_summarised_in_background_and_reused` | manual: real Groq summarisation check (facts recalled after trimming) |
| 15 | Missing provider configuration | `test_ready_reports_missing_provider_config`, `test_build_provider_variants` | `test_provider_not_configured_returns_503` | `python -m app.doctor` (`config.groq_api_key`) |
| 16 | Database unavailable | — | `test_db_down_reports_unready_and_api_returns_db_unavailable` | `python -m app.doctor` (`db.connection`); container entrypoint waits for the DB |

### Running them
```sh
docker compose up -d db                            # tests need the database container
cd backend  && python -m uv run pytest              # unit + integration
python -m uv run pytest -m live                    # opt-in, uses Groq quota
cd frontend && npm run test:e2e                     # starts its own backend + UI
```

---

## V2

Maps each scenario from roadmap §17 (and the V2 security and UX requirements) to the automated tests.

- **Paths:** `backend/tests/integration/test_{documents,ingestion,rag,model_switch,admin,usage,doctor}.py`, `backend/tests/unit/test_{document_validation,ingestion_units,retrieval_units,runtime_settings,usage_window}.py`, and the Playwright specs `frontend/e2e/{chat,admin,customer}.spec.ts`.
- **Totals (2026-11-28):**
  - 250 backend tests (3 more are live-only) and 21 e2e browser tests, all passing.
  - Every e2e test also fails on any Content-Security-Policy violation (`frontend/e2e/fixtures.ts`).
- **Fixtures:** `backend/tests/fixture_files.py` generates the PDFs with PyMuPDF: clean, multipage, table, form, scanned, mixed, encrypted, corrupt, many-pages and an invoice.
- **Real-model checks:** the unit test `test_fastembed_bge_offline_prefix_and_tokens` and `docs/embeddings.md` (benchmark and calibration) use the real bge model. Live Groq RAG runs are in `docs/v2-live-checks.md`.

| # | Scenario (§17) | Unit | Integration (API + DB + ingestion) | E2E / other |
|---|---|---|---|---|
| 1 | Clean text PDF | `test_extractor_extracts_text_and_reports_limits` | `test_a_pdf_is_extracted_chunked_embedded_and_indexed` | `admin uploads a document, previews it…` (TXT, real fastembed) |
| 2 | Multi-page PDF | `test_chunks_respect_the_cap_overlap_and_page_ranges` | `test_a_pdf_is_extracted_chunked_embedded_and_indexed` (page ranges), `test_customer_file_is_included_whole_with_page_citations` | — |
| 3 | Tables or awkward layouts, forms | `test_cleaning_rejoins_hyphenation…`, `test_cleaning_drops_repeated_headers_and_footers` | `test_text_markdown_and_tables`, `test_filled_form_fields_are_extracted` | — |
| 4 | Scanned PDF (no OCR in V2; handled clearly) | — | `test_failures_get_clear_codes` (`no_extractable_text`), `test_partly_scanned_pdf_is_indexed_with_a_warning` | attachment chip / KB status text ("looks like a scanned document") |
| 5 | Empty or corrupt file | `test_sniff_requires_content_and_extension_to_agree` | `test_validation_by_content`, `test_failures_get_clear_codes` (`corrupt_file`, `encrypted_pdf`, `too_many_pages`) | — |
| 6 | Unsupported file type | `test_sniff_requires_content_and_extension_to_agree`, `test_text_encodings` | `test_validation_by_content`, `test_text_encodings_that_are_accepted` | `files the server can't use are explained…` (browser-side check) |
| 7 | Duplicate upload | — | `test_knowledge_base_duplicates`, `test_duplicates_never_cross_owners_or_chats` | — |
| 8 | Answer clearly in one chunk | `test_evidence_message_structure` | `test_answer_cites_a_company_document` | `attach on the new-chat screen…` (cited answer, source panel) |
| 9 | Answer across several chunks | `test_selection_respects_the_budget_and_the_file_share` | `test_answer_across_several_chunks_cites_each` | `company and customer sources together…` |
| 10 | No answer in the documents | — | `test_without_documents_nothing_is_searched`, `test_strict_mode_changes_the_rules`, `test_unanswered_questions_go_to_the_anonymised_gap_log` | `general answers are a labelled callout…` |
| 11 | Similar but irrelevant content | `test_selection_puts_files_first_filters_low_scores…` | `test_similar_but_irrelevant_content_is_filtered` | calibration in `docs/embeddings.md` (min score 0.55) |
| 12 | Cross-user / cross-chat retrieval attempt | — | `test_files_are_only_used_in_their_own_chat_and_by_their_owner`, `test_files_are_private_to_their_owner_and_chat`, `test_only_admins_can_use_the_knowledge_base` | `admin sees users and usage; customers can't open the admin area` (403) |
| 13 | Delete a document and ask again | — | `test_disabled_and_deleted_documents_are_never_used`, `test_deleting_a_file_wipes_it_everywhere`, `test_deleting_a_chat_permanently_deletes_its_files` | `My files lists attachments; deleting one…` ("File deleted") |
| 14 | Re-index after changing chunking or embedding config | — | `test_reindex_outdated_queues_documents_with_old_settings`, `test_reindex_keeps_the_old_chunks_answering…`, `test_model_switch.py` (6 tests: switch, both models meanwhile, cancel, failure waits, settings can't change it) | Admin → Settings → Embeddings |

**V2 security and robustness (beyond §17)**

| Area | Tests |
|---|---|
| Upload hardening | `test_filenames_are_cleaned_and_never_used_as_paths`, `test_file_over_the_limit_is_refused_while_streaming`, `test_unauthenticated_upload_is_rejected_before_the_body_is_read`, `test_low_disk_space_refuses_uploads`, `test_per_customer_quota_holds_under_parallel_uploads` |
| Sandboxed extraction | `test_extractor_runs_with_an_empty_environment`, `test_extractor_timeout_kills_the_process` |
| Job safety | `test_a_stale_claim_cannot_save`, `test_a_document_deleted_during_processing_is_discarded`, `test_startup_recovery_requeues_or_fails_interrupted_jobs`, `test_replace_swaps_atomically…` |
| Prompt injection | `test_injected_tags_are_escaped_everywhere`, `test_escaping_neutralises_our_tags_only` |
| Citations can't be invented | `test_invented_citation_numbers_are_removed`, `test_invalid_markers_are_removed_and_valid_ones_kept`, `test_old_citation_markers_are_removed_from_history` |
| Privacy of the gap log | `test_masking`, `test_unanswered_questions_go_to_the_anonymised_gap_log` |
| Roles and admin | `test_admin.py` (403 on every admin route, env admins, last admin, disable cuts sessions), `admin sees users…` (e2e) |
| Usage limits | `test_usage.py`, `test_usage_window.py` |
| Rendering | `general answers… markdown can't load images or run script links` (e2e), CSP header test, CSP-violation guard on every test |
| Operations | `test_doctor.py` (pgvector, HNSW, admins, ADMIN_EMAILS, storage, embedder, single process) |

### Running them (V2)
```sh
scripts/dev.sh test        # backend unit + integration (Docker, fake provider and fake embedder)
scripts/dev.sh e2e         # browser tests on a throw-away stack (real ingestion, fake LLM)
scripts/dev.sh live        # real Groq (uses quota)
scripts/dev.sh doctor      # self-check of the running stack
```

## V3.5

Maps each V3.5 requirement (`docs/v3.5-acceptance.md`) to its tests. Backend tests are in
`backend/tests/integration/`, browser tests in `frontend/e2e/`. V3's retrieval work is measured by the
evaluation harness instead (`docs/eval/`, `docs/v3-acceptance.md`).
**Totals (2026-11-30):** 304 backend tests, 3 live tests and 26 e2e browser tests, all passing (live not run).

| # | Requirement | Backend | E2E (browser) |
|---|---|---|---|
| 1 | Every technique implemented | `test_rag_techniques.py`: `test_query_rewriting_in_chat_is_recorded_and_traced`, `test_failed_rewrite_falls_back_to_the_v2_rule`; keyword rescue in `unit/test_retrieval_units.py` | — |
| 2 | Switchable in Admin, from the next message | `test_reranker_switch_in_admin_applies_from_the_next_message`, `test_retrieval_mode_switch_in_admin_reaches_chat`, `test_settings_save_rejects_keyword_rescue_without_hybrid`, `test_playground_follows_the_runtime_techniques` | `rag.spec.ts` |
| 3 | Effect, cost and information shown | `test_techniques_endpoint_explains_each_technique_with_current_values`, `test_catalogue_and_presets_only_name_real_settings` | `rag.spec.ts` |
| 4 | Evaluations run from the GUI | `test_evals.py`: `test_estimate_shows_cost_before_anything_runs`, `test_start_queues_a_run_that_can_be_cancelled_and_deleted`, `test_draft_settings_are_validated_and_recorded`, `test_a_retrieval_job_runs_end_to_end`, `test_an_answers_job_runs_with_the_fake_provider_and_records_eval_usage`, `test_worker_recovers_runs_left_running` | `evals.spec.ts` (retrieval run from the browser) |
| 5 | Results visible in the GUI | `test_case_list_for_the_builtin_set`, `test_history_import_is_idempotent_and_skips_batches` | `evals.spec.ts` (case, compare, apply settings) |
| 6 | Admin test sets on their own documents | `test_eval_datasets.py`: `test_cases_are_checked_against_the_live_documents`, `test_case_input_is_validated`, `test_yaml_export_and_import_round_trip`, `test_a_retrieval_run_on_an_admin_set_uses_a_copy_of_the_live_documents` | `evals.spec.ts` (test set with a problem can't run) |
| 7 | Evaluations don't affect chat | `test_an_answers_job_runs_with_the_fake_provider_and_records_eval_usage` (eval tokens outside the daily limit), the live-copy test above | — |
| — | Attach-then-send race (fixed in V3.5) | — | `customer.spec.ts`: "a question sent while an attached file is still creating the chat…", "a question sent while a just-opened chat is still loading…" |

## V4

Maps the roadmap §30 criteria (`docs/v4-acceptance.md`) to their tests. Backend tests are in
`backend/tests/` (`unit/test_provider_tools.py`, `integration/test_tools*.py`), browser tests in
`frontend/e2e/`. Tool-use quality is measured by the tool-use evaluation (`docs/eval/tools.md`).
**Totals (2026-12-01):** 417 backend tests and 31 e2e browser tests, all passing; live tests not re-run.

| # | Criterion | Backend | E2E (browser) |
|---|---|---|---|
| — | Provider layer (tool calls over REST) | `unit/test_provider_tools.py` (19): payload with `tool_choice: auto`, streamed calls joined by index, invalid JSON passed on, `tool_use_failed` (400 and mid-stream) is its own error, fake-provider markers | — |
| 1 | The model selects a tool | `test_a_tool_call_is_run_recorded_and_answered`, `test_lookup_by_name_prefers_the_closest_product`, `test_business_info_comes_from_the_admin_settings`, `test_tools_live.py` (real Groq); the tool-use evaluation (`test_tools_eval.py`, real run in `docs/eval/tools.md`) | `tools.spec.ts`: "tool steps are shown above the reply…"; `evals.spec.ts`: "admin runs the tool-use evaluation…" |
| 2 | Arguments validated before running | `test_invalid_arguments_are_refused_before_running`, `test_arguments_from_the_model_cannot_change_the_user`, `test_quote_never_takes_a_price_from_the_model`, `test_invalid_ticket_arguments_never_become_an_action`, `test_tools_security.py::test_bad_arguments_never_reach_the_tool`, `::test_oversized_quote_and_ticket_inputs_are_refused` | `tools.spec.ts` (an `invalid_args` step is shown) |
| 3 | Permissions independent of the model | `test_someone_elses_order_is_not_found_exactly_like_a_missing_one`, `test_admins_also_only_see_their_own_orders_in_chat`, `test_the_tool_uses_the_session_user_even_when_called_directly`, `test_another_users_action_is_not_found`, `test_ticket_for_an_order_must_be_the_customers_own`, `test_tools_security.py` (forbidden tool, owner and same-site confirms, injected lookups) | — |
| 4 | Failures don't corrupt the conversation | `test_rejected_tool_call_is_retried_once_without_tools`, `test_tool_timeout_and_crash_are_reported_not_fatal`, `test_stopping_during_a_tool_keeps_no_note_and_no_half_done_call`, `test_provider_failure_after_a_tool_ran_does_not_rerun_it`, `test_a_failure_while_confirming_keeps_the_action_pending` | — |
| 5 | Bounded and traceable | `test_steps_are_bounded_and_the_last_step_has_no_tools`, `test_calls_over_the_per_step_limit_are_skipped`, `test_only_one_action_per_reply`, `test_steps_have_labels_live_and_after_reload`, `test_stats_and_the_masked_call_log` | `tools.spec.ts` (steps survive a reload; call log) |
| 6 | Side effects need confirmation | `test_tools_tickets.py`: draft creates nothing, confirm, double confirm, reject, expiry (and its setting), confirmed can't be cancelled, waits for a reply in progress; `test_tools_security.py::test_many_parallel_confirms_create_one_ticket` | `tools.spec.ts`: "a support ticket is only created after the customer confirms the card" (cancel, confirm, reload, Admin → Tickets) |
| 7 | Calls and results recorded | `test_a_tool_call_is_run_recorded_and_answered`, `test_tool_calls_are_deleted_with_the_conversation`, `test_who_asked_and_who_approved_is_recorded`, `test_admins_see_and_close_tickets_with_an_audit_entry`, `test_the_switch_is_audited_like_every_setting` | `tools.spec.ts`: "a tool switched off in Admin → Tools is no longer used, and the call log shows what ran" |
| 8 | Invalid arguments, permissions, timeouts, duplicates, malicious instructions | `docs/v4-security.md` §30.8 checklist (`test_tools_security.py`, 22 tests, plus the step tests above) | — |
| — | Demo data and the quote rules | `test_demo_products_match_the_kartivo_catalogues`, `test_demo_orders_are_per_account_and_reloading_updates_them`, `test_quote_follows_the_documented_kartivo_example`, `test_quote_delivery_charges`, `test_quote_coupon_rules`, `test_admins_load_demo_data_for_any_account` | — |
| — | New-chat hand-over (fixed in step 3) | — | `customer.spec.ts`: "text typed while an attached file is creating the chat is still in the box on that chat" |

### Running them (V4)
```sh
scripts/dev.sh test          # backend (fake provider); on a small machine run it in parts
scripts/dev.sh e2e           # browser tests (fake LLM)
scripts/dev.sh tools-eval    # tool-use evaluation with the real model (uses quota; --only, --merge, --compare)
```

## V5

Maps the roadmap §34 criteria (`docs/v5-acceptance.md`) to their tests. Backend tests are in
`backend/tests/` (`unit/test_memory_rules.py`, `integration/test_memory_*.py`), browser tests in
`frontend/e2e/memory.spec.ts`. Memory quality is measured by the memory evaluation (`docs/eval/memory.md`).

| # | Criterion | Backend | E2E (browser) |
|---|---|---|---|
| 1 | Relevant information persists across sessions | `test_memory_extract.py::test_remember_is_saved_in_the_same_reply_and_used_next`, `::test_automatic_extraction_every_third_customer_message`; `test_memory_recall.py::test_relevant_and_always_on_memories_are_used_others_not`; the memory evaluation | `memory.spec.ts` (remembered, then used in a new chat) |
| 2 | Irrelevant memory isn't injected into every prompt | `test_memory_recall.py::test_an_unrelated_question_gets_only_the_always_on_preferences`, `::test_the_memory_budget_is_respected`; evaluation `irrelevant_injection_rate` | — |
| 3 | Users can't access each other's memories | `test_memory_store.py::test_another_customers_memory_does_not_exist_for_you`; `test_memory_recall.py::test_another_customer_never_gets_your_memories`; `test_memory_security.py::test_extraction_refs_never_reach_another_customers_memories`, `::test_memories_never_cross_accounts_in_any_api` | — |
| 4 | Conflicting or outdated information can be corrected | `test_memory_store.py::test_a_new_value_for_a_key_supersedes_and_undo_restores`, `::test_editing_rechecks_and_re_embeds`, `::test_expired_context_and_old_versions_are_deleted`; `test_memory_extract.py::test_update_forget_and_undo`; evaluation `correction_accuracy` | `memory.spec.ts` (edit, Undo) |
| 5 | Users can inspect and delete stored memory | `test_memory_store.py` (list, provenance, export, delete with older versions, delete all, account deletion); `test_memory_admin.py::test_account_count_and_audited_delete` | `memory.spec.ts` (Memory page, delete all) |
| 6 | Sensitive information is handled conservatively | `unit/test_memory_rules.py`; `test_memory_store.py::test_manual_memories_get_the_same_checks`; `test_memory_security.py` (poisoning, identity claims, quotes, masking, daily limit); consent and temporary-chat tests; evaluation `sensitive_storage_rate` | `memory.spec.ts` (opt-in, temporary chat, admin numbers without content) |
| 7 | Tests for relevance, isolation, correction, deletion | All of the above; `test_memory_security.py::test_deleted_memories_leave_no_trace` | — |

### Running them (V5)
```sh
scripts/dev.sh test           # backend (fake provider and embedder); on a small machine run it in parts
scripts/dev.sh e2e            # browser tests (fake LLM, real embedder)
scripts/dev.sh memory-eval    # memory evaluation with the real model (uses quota; --only, --merge, --compare)
```


## V6

Roadmap §40. V6 adds system-level tests besides pytest and Playwright: the load stack
(`docker-compose.load.yml`), `scripts/fault-tests.sh` and `scripts/backup-restore-test.sh`. Results are in
`docs/eval/performance.md` and `docs/v6-acceptance.md`.

| # | Criterion | Automated tests | System tests |
|---|---|---|---|
| 1 | Deployed with documented steps | `unit/test_prodcheck.py` (startup checks, secret files, DB password) | rehearsal from a fresh clone (`docs/deployment.md`); `backup-restore-test.sh` step 1 deploys with `deploy.sh` |
| 2 | Secrets outside source control | `test_prodcheck.py::test_secret_files_are_read_and_env_wins`; `test_v6_security.py::test_logs_never_contain_content_passwords_cookies_or_card_numbers` | `.gitignore` for `secrets/`, `deploy/production.env`; log scan of the load/e2e stacks (`scripts/scan_logs.py`) |
| 3 | Migrations and recovery documented | the migration chain runs in every integration test (`conftest.py`) | `backup-restore-test.sh` (restore into an empty stack, migrations on start); `docs/operations.md` |
| 4 | Load tests: capacity and bottlenecks | `test_rag_techniques.py::test_no_database_connection_is_held_while_reranking` | `dev load` baseline and step 3 runs (`docs/eval/perf/*.json`) |
| 5 | P50/P95/P99 and error rates available | `test_operations.py::test_operations_report`, `::test_request_metrics_store_no_ids_or_query_strings`; `unit/test_metrics.py` | `admin.spec.ts` (Operations page) |
| 6 | Routing tested | `unit/test_routing.py` (fallback rules, capabilities, quota, no capacity); `integration/test_routing.py`; `unit/test_groq_provider.py::test_429_is_not_retried_when_the_router_has_another_model` | fault tests 3 (flaky provider) and 4 (outage); the answers eval of the fallback model |
| 7 | Cost per successful task | `test_operations.py` (cost per successful turn); `unit/test_metrics.py::test_cost_estimates_use_the_dated_price_table` | Admin → Operations |
| 8 | Monitoring and traces | `test_operations.py` (live quota, pool, memory) | `docs/operations.md` → Monitoring |
| 9 | Backup and restore tested | — | `scripts/backup-restore-test.sh` |
| 10 | Security and isolation | `test_v6_security.py` (every route: admin 403/401, session 401, cross-user 404 with no change, lists); all V1–V5 security suites; `test_resilience.py` | dependency audit (`docs/v6-security.md`) |
| 11 | Limits and procedures documented | — | `docs/v6-acceptance.md`, `docs/operations.md` |

Fault scenarios (`scripts/fault-tests.sh`):
1. a 40-user burst;
2. the per-user limit (429);
3. a flaky provider (30% failures, fallback);
4. a provider outage and its recovery;
5. Postgres stopped for 15 s (503, no API restart, replies saved after, no stuck streams);
6. half the clients disconnect mid-reply (stored as cancelled);
7. an API restart mid-stream;
8. a large upload during chat traffic, and an over-limit one refused.

### Running them (V6)
```sh
scripts/dev.sh test                       # backend; on a small machine run it in parts
scripts/dev.sh e2e                        # browser tests (stop the app stack first)
scripts/dev.sh load --users 20 --turns 3 --kb-dir /kb   # load test (fake LLM with real timing)
scripts/fault-tests.sh                    # fault scenarios (Git Bash on Windows), ~20 min
scripts/backup-restore-test.sh            # deploy, rollback, backup, destroy, restore, verify
```
