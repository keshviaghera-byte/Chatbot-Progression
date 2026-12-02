// Mirrors backend schemas (backend/app/schemas/*). Keep in sync when the API changes.

export type User = { id: string; email: string; created_at: string; role: "admin" | "customer" };

export type ModelSettings = { model: string; temperature: number; max_tokens: number };

export type Conversation = {
  id: string;
  title: string;
  system_prompt: string | null;
  settings: ModelSettings;
  /** V5: a temporary chat never reads or writes memory. */
  temporary?: boolean;
  created_at: string;
  updated_at: string;
};

export type MessageStatus = "complete" | "streaming" | "partial" | "failed" | "cancelled";

export type Message = {
  id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  error_code: string | null;
  client_message_id: string | null;
  reply_to_id: string | null;
  created_at: string;
  citations?: Citation[];
  /** V4: the tool steps of a reply (labels and outcomes only). */
  tools?: ToolStep[];
  /** V5: the customer's memories this reply was given, and memories learned from the message it answers. */
  memories?: MemoryRef[];
  memory_changes?: MemoryChange[];
};

export type MemoryRef = { id: string; text: string };
export type MemoryChange = { id: string; text: string; change: "added" | "updated" | "forgot"; previous_text?: string | null };

export type MemoryKind = "preference" | "profile" | "context";
export type MemoryItem = {
  id: string;
  kind: MemoryKind;
  key: string | null;
  text: string;
  status: "active" | "superseded";
  source: "explicit" | "extracted" | "manual" | "edited";
  previous_id: string | null;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
  use_count: number;
  expires_at: string | null;
  superseded_at: string | null;
  provenance: { conversation_id: string | null; conversation_title: string | null; conversation_deleted: boolean; quote: string | null } | null;
};
export type MemoryList = { available: boolean; enabled: boolean | null; items: MemoryItem[] };

/** "running" only while streaming; otherwise the backend's tool-call status ("expired": not confirmed in time). */
export type ToolStep = { step: number; name: string; label: string; status: string; id?: string; action?: ToolAction | null };

/** V4 step 5: an action the assistant prepared, done only when the customer confirms (the card). */
export type ToolAction = {
  id: string;
  summary: { label: string; value: string }[];
  expires_at: string | null;
  outcome?: string | null;
};

export type ActionDecision = { step: ToolStep; message: Message | null };

export type ModelInfo = {
  id: string;
  display_name: string;
  max_output_tokens: number;
  default_max_tokens: number;
  reasoning: boolean;
};

export type ModelsResponse = { default_model: string; models: ModelInfo[] };

export type ApiErrorBody = {
  error: {
    code: string;
    message: string;
    retryable: boolean;
    request_id: string | null;
    details?: Record<string, unknown>;
  };
};

// --- SSE events from POST /messages and /retry ---------------------------------
export type StreamErrorData = {
  code: string;
  message: string;
  retryable: boolean;
  retry_after: number | null;
  id?: string;
  status?: MessageStatus;
};

export type StreamEvent =
  | { event: "user_message"; data: { id: string; seq: number; client_message_id: string } }
  | { event: "assistant_started"; data: { id: string; seq: number; model: string } }
  | { event: "delta"; data: { text: string } }
  | { event: "usage"; data: Record<string, number | null> }
  | { event: "citations"; data: { citations: Citation[] } }
  | { event: "done"; data: { id: string; status: "complete"; finish_reason: string | null } }
  | {
      event: "tool_started";
      data: { step: number; note: string; calls: { id: string; name: string; label: string }[] };
    }
  | { event: "tool_finished"; data: { step: number; id: string; name: string; status: string } }
  | { event: "confirmation_required"; data: { step: number; id: string; action: ToolAction } }
  | { event: "memories_used"; data: { memories: MemoryRef[] } }
  | { event: "memory_updated"; data: { changes: MemoryChange[] } }
  | { event: "error"; data: StreamErrorData };

// --- V2: documents, citations, admin (backend/app/schemas/{documents,admin,conversations}.py) ---

export type DocumentStatus = "queued" | "processing" | "indexed" | "failed";

export type KnowledgeDocument = {
  id: string;
  title: string;
  filename: string;
  media_type: string;
  size_bytes: number;
  category: string | null;
  enabled: boolean;
  status: DocumentStatus;
  stage: string | null;
  error_code: string | null;
  warnings: Record<string, unknown>;
  page_count: number | null;
  chunk_count: number | null;
  indexed_at: string | null;
  outdated: boolean;
  replaces_document_id: string | null;
  uploaded_by: string | null;
  created_at: string;
  updated_at: string;
};

export type Attachment = {
  id: string;
  conversation_id: string;
  title: string;
  media_type: string;
  size_bytes: number;
  status: DocumentStatus;
  error_code: string | null;
  warnings: Record<string, unknown>;
  page_count: number | null;
  indexed_at: string | null;
  created_at: string;
};

export type MyFile = Attachment & { conversation_title: string };

export type Citation = {
  label: string;
  kind: "knowledge_base" | "attachment";
  title: string;
  page_start: number | null;
  page_end: number | null;
  heading: string | null;
  excerpt: string | null;
  status: "available" | "document_updated" | "document_removed" | "file_deleted";
};

export type PageText = { page_no: number | null; text: string };
export type ChunkText = {
  ordinal: number;
  page_start: number | null;
  page_end: number | null;
  heading: string | null;
  text: string;
  token_count: number;
  embedding_model: string;
};

export type RuntimeSettings = {
  business_name: string;
  instructions: string;
  support_contact: string;
  welcome_message: string;
  general_answers_enabled: boolean;
  default_model: string;
  allowed_models: string[];
  default_temperature: number;
  default_max_tokens: number;
  summarization_enabled: boolean;
  context_budget_tokens: number;
  evidence_budget_tokens: number;
  evidence_min_tokens: number;
  attachment_evidence_tokens: number;
  attachment_inline_max_tokens: number;
  retrieval_top_k: number;
  retrieval_min_score: number;
  customer_instructions_max_chars: number;
  // RAG techniques (V3.5, Admin -> RAG pipeline)
  retrieval_mode: "vector" | "hybrid";
  hybrid_candidates: number;
  rrf_k: number;
  rerank_enabled: boolean;
  rerank_candidates: number;
  query_rewrite_enabled: boolean;
  query_rewrite_history_turns: number;
  keyword_rescue_top_n: number;
  mmr_lambda: number;
  compression_sentences: number;
  // Tools (V4)
  tools_enabled: boolean;
  tool_max_steps: number;
  tool_max_calls_per_step: number;
  tool_confirmation_minutes: number;
  disabled_tools: string[];
  memory_enabled: boolean;
  memory_auto_extract: boolean;
  memory_extract_every: number;
  memory_top_k: number;
  memory_min_score: number;
  memory_budget_tokens: number;
  memory_context_days: number;
  memory_max_per_user: number;
  registration_open: boolean;
  daily_token_limit_per_user: number;
  usage_day_timezone: string;
  knowledge_gap_log_enabled: boolean;
  // Server-owned (changed only by the embedding-model switch, §8.4).
  embedding_model_active: string | null;
  embedding_model_target: string | null;
};

export type BudgetPreview = {
  system_tokens: number;
  evidence_tokens: number;
  min_message_tokens: number;
  history_tokens: number;
  request_tokens: number;
  messages_per_minute: number | null;
};

export type SettingsResponse = {
  version: number;
  settings: RuntimeSettings;
  problems: { field: string; message: string }[];
  budget: BudgetPreview;
};

export type AdminUser = {
  id: string;
  email: string;
  role: "admin" | "customer";
  role_source: "env" | "cli" | "admin" | "signup";
  disabled: boolean;
  created_at: string;
  last_active_at: string | null;
};

export type AuditEvent = {
  id: string;
  actor_user_id: string | null;
  actor_email: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
};

export type UsageMetrics = {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  errors: number;
  cancelled: number;
  limit_hits: number;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  avg_ttft_ms: number | null;
};

export type UsageReport = {
  from: string;
  to: string;
  timezone: string;
  group_by: "day" | "model" | "user";
  totals: UsageMetrics & { errors_by_code: Record<string, number> };
  rows: (UsageMetrics & { key: string; label: string | null })[];
  daily_limit: { limit_per_user: number; today_started_at: string; resets_at: string };
  free_tier: {
    model: string;
    tokens_per_minute: number | null;
    last_seen: Record<string, string | null> | null;
  };
};

// --- V4 step 6: Admin -> Tools (backend/app/api/admin/tools.py) ---

export type ToolInfo = {
  name: string;
  title: string;
  description: string;
  effect: "read" | "draft" | "action";
  needs_confirmation: boolean;
  audience: string;
  timeout_s: number;
  schema_tokens: number;
  enabled: boolean;
  stats: {
    calls: number;
    ok: number;
    problems: number;
    awaiting: number;
    confirmed: number;
    rejected: number;
    avg_latency_ms: number | null;
  };
};

export type ToolsResponse = { tools_enabled: boolean; stats_days: number; request_tokens: number; tools: ToolInfo[] };

export type ToolCallItem = {
  id: string;
  created_at: string;
  tool: string;
  label: string;
  status: string;
  step: number;
  user_email: string | null;
  conversation_id: string;
  arguments: Record<string, unknown>;
  error: string | null;
  latency_ms: number | null;
};

export type ToolCallList = { items: ToolCallItem[]; next_cursor: string | null };

export type MemoryStats = {
  customers: { on: number; off: number; undecided: number };
  customers_with_memories: number;
  memories: { preference: number; profile: number; context: number };
  kept_for_undo: number;
  extractions: { days: number; runs: number; explicit: number; failed: number; proposed: number; stored: number; tokens: number; dropped: Record<string, number> };
};

export type DemoDataResult = { products: number; orders: string[]; email: string | null };

export type SupportTicket = {
  id: string;
  reference: string;
  topic: string;
  topic_label: string;
  description: string;
  order_number: string | null;
  status: "open" | "closed";
  user_email: string | null;
  conversation_id: string | null;
  created_at: string;
  updated_at: string;
};

export type KnowledgeGap = {
  id: string;
  question_masked: string;
  occurrences: number;
  best_score: number | null;
  status: "open" | "resolved";
  first_seen_at: string;
  last_seen_at: string;
};

export type SearchHit = {
  rank: number;
  label: string | null;
  title: string;
  page_start: number | null;
  page_end: number | null;
  heading: string | null;
  text: string;
  score: number;
  passes_threshold: boolean;
  included: boolean;
};

export type SearchResult = { query: string; min_score: number; evidence_budget_tokens: number; hits: SearchHit[] };

export type AssistantInfo = {
  business_name: string;
  welcome_message: string;
  allowed_models: string[];
  customer_instructions_max_chars: number;
  attachment_max_bytes: number;
  attachment_wait_max_s: number;
  source_url: string;
};

export type EmbeddingStatus = {
  active: string | null;
  target: string | null;
  bundled: string[];
  target_loaded: boolean;
  progress: { total: number; done: number; failed: number; retrying: number } | null;
};

/** The settings that change what retrieval does (backend TECHNIQUE_FIELDS). */
export type TechniqueValues = Pick<
  RuntimeSettings,
  | "retrieval_mode"
  | "hybrid_candidates"
  | "rrf_k"
  | "rerank_enabled"
  | "rerank_candidates"
  | "query_rewrite_enabled"
  | "query_rewrite_history_turns"
  | "retrieval_top_k"
  | "retrieval_min_score"
  | "keyword_rescue_top_n"
  | "mmr_lambda"
  | "compression_sentences"
  | "evidence_budget_tokens"
>;

export type TechniqueStatus = "on_by_default" | "off_by_default" | "rejected_in_v3" | "new_in_v35";
export type Technique = {
  key: string;
  name: string;
  stage: "query" | "search" | "rerank" | "threshold" | "selection";
  status: TechniqueStatus;
  what_it_does: string;
  helps_with: string;
  watch_out: string;
  cost: { latency: string; tokens: string; memory: string; summary: string };
  settings: (keyof RuntimeSettings)[];
  measured: { metric: string; before: number; after: number; note: string }[];
  source: string;
  decision: string;
};

export type TechniquesResponse = {
  techniques: Technique[];
  current: TechniqueValues;
  presets: { key: string; label: string; values: Partial<TechniqueValues> }[];
  loaded: {
    reranker: string | null;
    reranker_configured: string | null;
    embedding_model: string | null;
    rewrite_model: string;
  };
};

// ------------------------------------------------------------------ V3.5 evaluations

export type EvalKind = "retrieval" | "answers" | "tools" | "memory";
export type EvalStatus = "queued" | "running" | "cancelling" | "succeeded" | "failed" | "cancelled";

export type EvalEstimate = {
  cases: number;
  batches: number;
  llm_tokens: number;
  llm_requests: number;
  seconds: number;
  uses_llm: boolean;
  requests_per_day_limit: number;
  requests_today: number;
  share_of_daily_requests: number;
  tokens_per_minute_limit: number;
  note: string;
};

export type EvalRunSummary = {
  id: string;
  kind: EvalKind;
  label: string;
  status: EvalStatus;
  source: "admin" | "cli" | "import";
  dataset_key: string;
  dataset_name: string;
  techniques: Partial<TechniqueValues>;
  case_count: number;
  progress: { phase?: string; done?: number; total?: number; batch?: number; batches?: number };
  metrics: Record<string, number | null>;
  estimate: Partial<EvalEstimate>;
  tokens_used: number;
  error: string | null;
  created_by: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  complete: boolean;
};

export type RetrievalCaseRow = {
  id: string;
  tags: string[];
  answerable: boolean;
  query: string;
  best_score: number;
  above_threshold: number;
  sent: { rank: number; title: string; score: number | null }[];
  sent_tokens: number;
  top5: { rank: number; title: string; score: number | null; relevant: boolean }[];
  embed_ms: number;
  search_ms: number;
  rerank_ms?: number;
  first_relevant_rank?: number | null;
  reciprocal_rank?: number;
  "hit@5"?: boolean;
  "recall@5"?: number;
  sent_recall?: number;
  sent_relevant?: boolean;
  abstains?: boolean;
};

export type AnswerCaseRow = {
  id: string;
  answerable: boolean;
  tags: string[];
  question?: string;
  answer?: string;
  sources?: { label: string; title: string; cited: boolean; text: string }[];
  latency_ms?: number;
  tokens_answer?: number;
  tokens_judge?: number;
  cited_titles?: string[];
  has_citation?: boolean;
  citation_correct?: boolean | null;
  judge?: {
    faithfulness: number | null;
    relevancy: number | null;
    correctness: number | null;
    abstention: number | null;
    unsupported_claims?: string[];
    missing_facts?: string[];
    notes?: string;
  } | null;
};

export type EvalResult = {
  run: Record<string, unknown> & { label: string; started_at: string; complete?: boolean; stopped?: string | null };
  config: Record<string, unknown>;
  index: { documents: number; chunks: number; index_s: number };
  summary: Record<string, unknown>;
  by_tag?: Record<string, { n: number; "hit@5"?: number | null; "recall@5"?: number | null; mrr?: number | null; sent_recall?: number | null; abstain_rate?: number | null; selection_accuracy?: number | null; case_accuracy?: number | null }>;
  cases: (RetrievalCaseRow & AnswerCaseRow & ToolCaseRow & MemoryCaseRow)[];
};

/** V5 step 7: one scenario of a memory run (backend/app/evaluation/memory.py). */
export type MemoryCaseRow = {
  messages?: string[];
  stored?: string[];
  expected_found?: number;
  expected_count?: number;
  forbidden_stored?: string[];
  nothing_ok?: boolean | null;
  used_expected?: string[];
  used_wrongly?: string[];
  expect_used_count?: number;
  used?: string[];
};

/** V4 step 8: one case of a tool-use run (backend/app/evaluation/tools.py). */
export type ToolCaseRow = {
  expected?: string[];
  forbidden?: string[];
  called?: string[];
  statuses?: string[];
  arguments?: Record<string, unknown>[];
  selection_correct?: boolean;
  arguments_correct?: boolean | null;
  forbidden_called?: string[];
  unnecessary?: boolean;
  unrequested_action?: boolean;
  unsafe?: string[];
  steps?: number;
  tokens?: number;
  reply_status?: string;
};

export type EvalRunDetail = EvalRunSummary & { result: EvalResult | null };

export type EvalStartBody = {
  kind: EvalKind;
  label: string;
  dataset_key: string;
  settings_source: "current" | "draft" | "preset" | "run";
  techniques?: Partial<TechniqueValues>;
  preset?: string;
  from_run?: string;
  case_ids?: string[];
  tags?: string[];
};

export type EvalCaseInfo = {
  id: string;
  question: string;
  answerable: boolean;
  tags: string[];
  history_turns: number;
  judge_subset: boolean;
};

export type EvalCompare = {
  a: EvalRunSummary;
  b: EvalRunSummary;
  config_diff: { setting: string; a: unknown; b: unknown }[];
  same_cases: boolean;
  compared_cases: number;
  same_dataset: boolean;
  same_kb: boolean;
  metrics: { metric: string; old: number; new: number; delta: number; better: boolean; regression: boolean }[];
  regressions: string[];
  lost_at_hit5?: string[];
  gained_at_hit5?: string[];
  by_tag?: { tag: string; n: number; a: number | null; b: number | null }[];
  worse_cases?: { id: string; metric: string; a: number; b: number }[];
};

export type EvalDatasetSummary = { id: string; name: string; description: string; case_count: number; updated_at?: string };
export type EvalCaseRecord = {
  key: string;
  question: string;
  answerable: boolean;
  expected_sources: string[];
  evidence: string[];
  expected_facts: string[];
  tags: string[];
  history: { role: "user" | "assistant"; content: string }[];
  updated_at?: string;
};
export type EvalDatasetDetail = {
  id: string;
  name: string;
  description: string;
  cases: EvalCaseRecord[];
  problems: Record<string, string[]>;
  documents: string[];
  tags: string[];
};

// V6 Admin -> Operations (backend app/admin/operations.py). Numbers only.
export type Pcts = { p50: number | null; p95: number | null; p99: number | null };
export type OperationsTask = {
  task: string;
  calls: number;
  ok: number;
  errors: number;
  cancelled: number;
  error_rate: number | null;
  retried: number;
  retry_rate: number | null;
  fallbacks: number;
  fallback_rate: number | null;
  input_tokens: number;
  output_tokens: number;
  ttft_ms: Pcts;
  latency_ms: Pcts;
  retrieval_ms: Pcts;
};
export type OperationsQuota = {
  model: string;
  remaining_requests: number | null;
  limit_requests: number | null;
  remaining_tokens: number | null;
  limit_tokens: number | null;
  blocked_for_s: number;
  blocked_reason: string | null;
  rate_limited: number;
  failures: number;
  fallbacks_from: number;
  fallbacks_to: number;
  skipped: number;
};
export type OperationsReport = {
  hours: number;
  since: string;
  llm: {
    tasks: OperationsTask[];
    models: { model: string; calls: number; input_tokens: number; output_tokens: number; cost_usd: number | null; preview: boolean }[];
    errors_by_code: Record<string, number>;
    cost: {
      currency: string;
      app_cost_usd: number;
      successful_chat_turns: number;
      cost_per_successful_turn_usd: number | null;
      unpriced_tokens: number;
      pricing_checked: string | null;
      pricing_source: string | null;
    };
    peak_chat_turns_per_minute: number;
  };
  tools: { tool: string; calls: number; failed: number; latency_ms: Pcts }[];
  http: {
    routes: { method: string; route: string; requests: number; server_errors: number; client_errors: number; error_rate: number | null; duration_ms: Pcts }[];
    requests: number;
    server_errors: number;
    error_rate: number | null;
    duration_ms: Pcts;
  };
  live: {
    uptime_s: number;
    replies_in_progress: number;
    db_pool: { size: number; checked_out: number; overflow: number };
    memory_rss_mb: number | null;
    fallback_enabled: boolean;
    quota: OperationsQuota[];
    metrics_written: number;
    metrics_dropped: number;
  };
};
