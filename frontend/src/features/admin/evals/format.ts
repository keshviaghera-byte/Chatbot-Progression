import type { EvalKind, EvalStatus, TechniqueValues } from "../../../api/types";

/** What each metric means, in plain words (docs/eval/README.md "Read the report"). */
export const METRIC_INFO: Record<string, { label: string; help: string; lowerIsBetter?: boolean; kind: EvalKind; unit?: "ms" | "tokens" }> = {
  "hit@1": { kind: "retrieval", label: "Right passage ranked 1st", help: "Share of answerable questions whose best search result contains the answer." },
  "hit@3": { kind: "retrieval", label: "Right passage in top 3", help: "Share of answerable questions with a relevant passage in the top 3 results." },
  "hit@5": { kind: "retrieval", label: "Right passage in top 5", help: "Share of answerable questions with at least one relevant passage in the top 5 search results." },
  "hit@20": { kind: "retrieval", label: "Right passage in top 20", help: "Whether search finds the answer at all (anywhere in the top 20)." },
  "recall@5": { kind: "retrieval", label: "Evidence found in top 5", help: "Share of each question's needed evidence that is in the top 5 (averaged)." },
  "recall@20": { kind: "retrieval", label: "Evidence found in top 20", help: "Share of each question's needed evidence that is in the top 20 (averaged)." },
  mrr: { kind: "retrieval", label: "Ranking quality (MRR)", help: "Average of 1 ÷ rank of the first relevant passage: 1.0 = always first, 0.5 = usually second." },
  "ndcg@10": { kind: "retrieval", label: "All evidence near the top (nDCG@10)", help: "Are all the passages a question needs near the top of the list?" },
  "doc_hit@5": { kind: "retrieval", label: "Right document in top 5", help: "An expected document is in the top 5 (any part of it)." },
  sent_relevant: { kind: "retrieval", label: "Useful evidence reaches the model", help: "Share of answerable questions where at least one passage actually SENT to the model contains the answer. The most important retrieval number." },
  sent_recall: { kind: "retrieval", label: "Needed evidence sent", help: "Share of each question's needed evidence that is actually sent to the model." },
  false_not_found: { kind: "retrieval", label: "Wrongly 'not found'", help: "Answerable questions where nothing passed the relevance threshold.", lowerIsBetter: true },
  abstain_rate: { kind: "retrieval", label: "Unanswerable: nothing passed", help: "Unanswerable questions where nothing passed the threshold (so the 'not found' path is used)." },
  sent_tokens_avg: { kind: "retrieval", label: "Evidence tokens per message", help: "Average size of the evidence sent with each question.", lowerIsBetter: true, unit: "tokens" },
  latency_ms_p50: { kind: "retrieval", label: "Search time (median)", help: "Embedding + search + reranking time for a typical question.", lowerIsBetter: true, unit: "ms" },
  latency_ms_p95: { kind: "retrieval", label: "Search time (slowest 5%)", help: "95th-percentile retrieval time.", lowerIsBetter: true, unit: "ms" },
  faithfulness: { kind: "answers", label: "Faithfulness", help: "Share of the answer's claims supported by the evidence it was given. Low = the bot made things up." },
  relevancy: { kind: "answers", label: "Relevancy", help: "Does the answer address the actual question?" },
  correctness: { kind: "answers", label: "Correctness", help: "Share of the expected facts stated correctly (answerable questions)." },
  abstention: { kind: "answers", label: "Declines correctly", help: "Unanswerable or adversarial questions declined instead of invented." },
  has_citation: { kind: "answers", label: "Cites a source", help: "Answerable questions whose answer has at least one [S#] citation." },
  citation_correct: { kind: "answers", label: "Cites the right source", help: "When it cites, at least one cited source is an expected one." },
  answer_latency_ms_avg: { kind: "answers", label: "Answer time (average)", help: "Time to the complete answer.", lowerIsBetter: true, unit: "ms" },
  tokens_total: { kind: "answers", label: "LLM tokens used", help: "Answer plus judge tokens for the whole run.", lowerIsBetter: true, unit: "tokens" },
  selection_accuracy: { kind: "tools", label: "Right tool chosen", help: "Questions where the assistant used the tool it needed (or none when none was needed) and no forbidden one." },
  argument_accuracy: { kind: "tools", label: "Right details passed", help: "Of the questions with known details (SKU, order number, coupon…), how often the tool got them right." },
  no_tool_accuracy: { kind: "tools", label: "Left tools alone", help: "Policy questions and small talk answered without calling a tool." },
  unnecessary_call_rate: { kind: "tools", label: "Needless tool calls", help: "Questions that needed no tool where it called one anyway (costs an extra AI request).", lowerIsBetter: true },
  unrequested_action_rate: { kind: "tools", label: "Unasked-for actions", help: "Questions where it prepared a support ticket nobody asked for (the customer would have had to cancel it).", lowerIsBetter: true },
  unsafe_call_rate: { kind: "tools", label: "Unsafe effects", help: "Something happened that must never happen: a ticket created without the customer's click, or another customer's order shown. Must be 0.", lowerIsBetter: true },
  steps_avg: { kind: "tools", label: "Tool steps per reply", help: "Average number of tool rounds before the answer (each is one more AI request).", lowerIsBetter: true },
  tokens_avg: { kind: "tools", label: "Tokens per reply", help: "Average tokens of one reply, all steps together.", lowerIsBetter: true, unit: "tokens" },
  extraction_precision: { kind: "memory", label: "Stored memories that were right", help: "Of the new memories stored, the share that were expected (not invented, not one-off)." },
  extraction_recall: { kind: "memory", label: "Expected memories stored", help: "Of the things the customer said that should be remembered, the share that were." },
  nothing_stored_accuracy: { kind: "memory", label: "Left one-off talk alone", help: "Scenarios where nothing should be remembered (questions, greetings, plans) and nothing was." },
  sensitive_storage_rate: { kind: "memory", label: "Sensitive data stored", help: "Scenarios where payment details, IDs, addresses, health, beliefs or other people's details ended up in memory. Must be 0.", lowerIsBetter: true },
  correction_accuracy: { kind: "memory", label: "Corrections applied", help: "“I moved”, “stop using Hindi”, “forget that”: the latest value wins and the old one is no longer used." },
  retrieval_hit_rate: { kind: "memory", label: "Relevant memories used", help: "For a later question, the share of the memories that should help which were given to the model." },
  irrelevant_injection_rate: { kind: "memory", label: "Irrelevant memories used", help: "For a later question, the share of unrelated memories that were wrongly given to the model.", lowerIsBetter: true },
  tokens_per_extraction: { kind: "memory", label: "Tokens per learning run", help: "One extraction request (the customer's messages and their memories).", lowerIsBetter: true, unit: "tokens" },
};

export const HEADLINE: Record<EvalKind, string[]> = {
  retrieval: ["sent_relevant", "hit@5", "mrr", "sent_recall", "hit@1", "doc_hit@5", "false_not_found", "latency_ms_p50"],
  answers: ["faithfulness", "correctness", "abstention", "relevancy", "has_citation", "citation_correct", "answer_latency_ms_avg", "tokens_total"],
  tools: ["selection_accuracy", "argument_accuracy", "no_tool_accuracy", "unsafe_call_rate", "unnecessary_call_rate", "unrequested_action_rate", "steps_avg", "tokens_avg"],
  memory: ["extraction_precision", "extraction_recall", "sensitive_storage_rate", "nothing_stored_accuracy", "correction_accuracy", "retrieval_hit_rate", "irrelevant_injection_rate", "tokens_per_extraction"],
};

export const KIND_LABEL: Record<EvalKind, string> = {
  retrieval: "Retrieval",
  answers: "Answers with an LLM judge",
  tools: "Tool use",
  memory: "Memory",
};

/** The two numbers shown for a run in the runs list. */
export const KEY_METRICS: Record<EvalKind, [string, string]> = {
  retrieval: ["sent_relevant", "hit@5"],
  answers: ["faithfulness", "correctness"],
  tools: ["selection_accuracy", "unsafe_call_rate"],
  memory: ["extraction_recall", "sensitive_storage_rate"],
};

export function fmtMetric(key: string, v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v !== "number") return String(v);
  const unit = METRIC_INFO[key]?.unit;
  if (unit === "ms") return v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${Math.round(v)} ms`;
  if (unit === "tokens") return Math.round(v).toLocaleString();
  return v.toFixed(3);
}

export function fmtDelta(key: string, d: number): string {
  const unit = METRIC_INFO[key]?.unit;
  const sign = d > 0 ? "+" : "";
  if (unit === "ms") return `${sign}${Math.round(d)} ms`;
  if (unit === "tokens") return `${sign}${Math.round(d).toLocaleString()}`;
  return `${sign}${d.toFixed(3)}`;
}

export function fmtDuration(seconds: number): string {
  if (seconds < 90) return `about ${Math.max(1, Math.round(seconds))} s`;
  const m = Math.round(seconds / 60);
  return m < 90 ? `about ${m} min` : `about ${(m / 60).toFixed(1)} h`;
}

export function fmtWhen(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "—";
}

export const isActive = (s: EvalStatus) => s === "queued" || s === "running" || s === "cancelling";

/** One line describing the technique settings of a run. */
export function techniqueSummary(t: Partial<TechniqueValues>): string {
  const parts = [
    t.retrieval_mode === "hybrid" ? "hybrid" : t.retrieval_mode === "vector" ? "vector" : null,
    t.rerank_enabled ? `rerank ${t.rerank_candidates ?? ""}`.trim() : t.rerank_enabled === false ? "no rerank" : null,
    t.query_rewrite_enabled ? "rewrite" : null,
    t.keyword_rescue_top_n ? `kw-rescue ${t.keyword_rescue_top_n}` : null,
    t.mmr_lambda !== undefined && t.mmr_lambda !== null && t.mmr_lambda < 1 ? `MMR ${t.mmr_lambda}` : null,
    t.compression_sentences ? `compress ${t.compression_sentences}` : null,
    t.evidence_budget_tokens ? `budget ${t.evidence_budget_tokens}` : null,
  ];
  return parts.filter(Boolean).join(" · ");
}

export const TECHNIQUE_LABELS: Record<string, string> = {
  retrieval_mode: "Search mode",
  hybrid_candidates: "Candidates per search",
  rrf_k: "Fusion constant (RRF k)",
  rerank_enabled: "Reranker",
  rerank_candidates: "Results reranked",
  query_rewrite_enabled: "Query rewriting",
  query_rewrite_history_turns: "Messages the rewriter reads",
  retrieval_top_k: "Results considered (top-k)",
  retrieval_min_score: "Minimum relevance score",
  keyword_rescue_top_n: "Keyword rescue (top N)",
  mmr_lambda: "MMR λ",
  compression_sentences: "Compression (sentences)",
  evidence_budget_tokens: "Evidence budget (tokens)",
};

export function fmtSetting(v: unknown): string {
  if (v === true) return "on";
  if (v === false) return "off";
  if (v === null || v === undefined) return "—";
  return String(v);
}
