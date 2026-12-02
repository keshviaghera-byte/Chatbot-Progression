import { ApiError, request, toApiError } from "./client";
import type {
  AdminUser,
  AuditEvent,
  ChunkText,
  KnowledgeDocument,
  KnowledgeGap,
  SupportTicket,
  DemoDataResult,
  MemoryStats,
  ToolCallList,
  ToolsResponse,
  PageText,
  EmbeddingStatus,
  EvalCaseInfo,
  EvalCaseRecord,
  EvalDatasetDetail,
  EvalDatasetSummary,
  EvalCompare,
  EvalEstimate,
  EvalRunDetail,
  EvalRunSummary,
  EvalStartBody,
  RuntimeSettings,
  TechniqueValues,
  SearchResult,
  SettingsResponse,
  TechniquesResponse,
  UsageReport,
  OperationsReport,
} from "./types";

const qs = (params: Record<string, string | number | undefined | null>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const out = s.toString();
  return out ? `?${out}` : "";
};

export const adminApi = {
  documents: (p: { status?: string; category?: string; q?: string } = {}) =>
    request<{ items: KnowledgeDocument[] }>("GET", `/api/admin/documents${qs(p)}`),
  document: (id: string) => request<KnowledgeDocument>("GET", `/api/admin/documents/${id}`),
  updateDocument: (id: string, body: { title?: string; category?: string | null; enabled?: boolean }) =>
    request<KnowledgeDocument>("PATCH", `/api/admin/documents/${id}`, body),
  deleteDocument: (id: string) => request<void>("DELETE", `/api/admin/documents/${id}`),
  reindex: (id: string) => request<KnowledgeDocument>("POST", `/api/admin/documents/${id}/reindex`),
  reindexOutdated: () => request<{ queued: number }>("POST", "/api/admin/documents/reindex-outdated"),
  pages: (id: string, offset = 0, limit = 20) =>
    request<{ items: PageText[]; total: number }>("GET", `/api/admin/documents/${id}/pages${qs({ offset, limit })}`),
  chunks: (id: string, offset = 0, limit = 20) =>
    request<{ items: ChunkText[]; total: number }>("GET", `/api/admin/documents/${id}/chunks${qs({ offset, limit })}`),
  search: (query: string) => request<SearchResult>("POST", "/api/admin/search", { query }),
  settings: () => request<SettingsResponse>("GET", "/api/admin/settings"),
  techniques: () => request<TechniquesResponse>("GET", "/api/admin/techniques"),
  previewSettings: (version: number, settings: RuntimeSettings) =>
    request<SettingsResponse>("POST", "/api/admin/settings/preview", { version, settings }),
  saveSettings: (version: number, settings: RuntimeSettings) =>
    request<SettingsResponse>("PUT", "/api/admin/settings", { version, settings }),
  embeddingStatus: () => request<EmbeddingStatus>("GET", "/api/admin/settings/embedding-model"),
  startSwitch: (model: string) => request<EmbeddingStatus>("POST", "/api/admin/settings/embedding-model", { model }),
  cancelSwitch: () => request<EmbeddingStatus>("POST", "/api/admin/settings/embedding-model/cancel"),
  retrySwitch: () => request<EmbeddingStatus>("POST", "/api/admin/settings/embedding-model/retry"),
  users: (p: { query?: string; cursor?: string } = {}) =>
    request<{ items: AdminUser[]; next_cursor: string | null }>("GET", `/api/admin/users${qs(p)}`),
  updateUser: (id: string, body: { role?: "admin" | "customer"; disabled?: boolean }) =>
    request<AdminUser>("PATCH", `/api/admin/users/${id}`, body),
  usage: (p: { from?: string; to?: string; group_by?: "day" | "model" | "user" }) =>
    request<UsageReport>("GET", `/api/admin/usage${qs(p)}`),
  operations: (hours: number) => request<OperationsReport>("GET", `/api/admin/operations${qs({ hours })}`),
  gaps: (status?: "open" | "resolved") => request<KnowledgeGap[]>("GET", `/api/admin/knowledge-gaps${qs({ status })}`),
  updateGap: (id: string, status: "open" | "resolved") =>
    request<KnowledgeGap>("PATCH", `/api/admin/knowledge-gaps/${id}`, { status }),
  deleteGap: (id: string) => request<void>("DELETE", `/api/admin/knowledge-gaps/${id}`),
  tools: () => request<ToolsResponse>("GET", "/api/admin/tools"),
  memoryStats: () => request<MemoryStats>("GET", "/api/admin/memory/stats"),
  memoryAccount: (email: string) =>
    request<{ email: string; enabled: boolean | null; memories: number }>("GET", `/api/admin/memory/account${qs({ email })}`),
  deleteAccountMemory: (email: string) =>
    request<{ email: string; deleted: number }>("POST", "/api/admin/memory/account/delete", { email }),
  toolCalls: (p: { tool?: string; status?: string; user?: string; cursor?: string | null }) =>
    request<ToolCallList>("GET", `/api/admin/tool-calls${qs(p)}`),
  loadDemoProducts: () => request<DemoDataResult>("POST", "/api/admin/demo-data/products"),
  loadDemoOrders: (email: string) => request<DemoDataResult>("POST", "/api/admin/demo-data/orders", { email }),
  tickets: (status?: "open" | "closed") => request<SupportTicket[]>("GET", `/api/admin/tickets${qs({ status })}`),
  updateTicket: (id: string, status: "open" | "closed") =>
    request<SupportTicket>("PATCH", `/api/admin/tickets/${id}`, { status }),
  // V3.5 evaluations
  evalRuns: () => request<{ items: EvalRunSummary[] }>("GET", "/api/admin/evals"),
  evalRun: (id: string) => request<EvalRunDetail>("GET", `/api/admin/evals/${id}`),
  evalWorker: () => request<{ alive: boolean; queued: number; running: number }>("GET", "/api/admin/evals/worker"),
  evalCases: (datasetKey: string) =>
    request<{ dataset_key: string; name: string; cases: EvalCaseInfo[]; tags: string[] }>(
      "GET",
      `/api/admin/evals/cases${qs({ dataset_key: datasetKey })}`,
    ),
  evalEstimate: (body: EvalStartBody) =>
    request<{ estimate: EvalEstimate; techniques: TechniqueValues; case_ids: string[] }>("POST", "/api/admin/evals/estimate", body),
  startEval: (body: EvalStartBody) => request<EvalRunSummary>("POST", "/api/admin/evals", body),
  cancelEval: (id: string) => request<EvalRunSummary>("POST", `/api/admin/evals/${id}/cancel`),
  deleteEval: (id: string) => request<void>("DELETE", `/api/admin/evals/${id}`),
  compareEvals: (a: string, b: string) => request<EvalCompare>("GET", `/api/admin/evals/compare${qs({ a, b })}`),
  evalDatasets: () => request<{ items: EvalDatasetSummary[] }>("GET", "/api/admin/eval-datasets"),
  evalDataset: (id: string) => request<EvalDatasetDetail>("GET", `/api/admin/eval-datasets/${id}`),
  createEvalDataset: (body: { name: string; description?: string }) =>
    request<EvalDatasetSummary>("POST", "/api/admin/eval-datasets", body),
  updateEvalDataset: (id: string, body: { name?: string; description?: string }) =>
    request<EvalDatasetSummary>("PATCH", `/api/admin/eval-datasets/${id}`, body),
  deleteEvalDataset: (id: string) => request<void>("DELETE", `/api/admin/eval-datasets/${id}`),
  addEvalCase: (id: string, body: EvalCaseRecord) => request<EvalCaseRecord>("POST", `/api/admin/eval-datasets/${id}/cases`, body),
  updateEvalCase: (id: string, key: string, body: EvalCaseRecord) =>
    request<EvalCaseRecord>("PUT", `/api/admin/eval-datasets/${id}/cases/${encodeURIComponent(key)}`, body),
  deleteEvalCase: (id: string, key: string) =>
    request<void>("DELETE", `/api/admin/eval-datasets/${id}/cases/${encodeURIComponent(key)}`),
  importEvalDataset: (id: string, yaml: string, replace: boolean) =>
    request<{ added: number; updated: number }>("POST", `/api/admin/eval-datasets/${id}/import`, { yaml, replace }),
  audit: (p: { action?: string; cursor?: string } = {}) =>
    request<{ items: AuditEvent[]; next_cursor: string | null }>("GET", `/api/admin/audit${qs(p)}`),
};

/**
 * Multipart upload with progress (fetch can't report upload progress; XHR can).
 * nginx's own HTML 413 page (body over its limit) becomes the same friendly `file_too_large` error.
 */
export function uploadWithProgress<T>(
  url: string,
  file: File,
  fields: Record<string, string> = {},
  onProgress?: (fraction: number) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const [k, v] of Object.entries(fields)) if (v) form.append(k, v);
    form.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
    xhr.onerror = () =>
      reject(new ApiError(0, { code: "network_error", message: "Cannot reach the server. Check your connection." }));
    xhr.onload = async () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as T);
        return;
      }
      const isJson = (xhr.getResponseHeader("content-type") ?? "").includes("application/json");
      if (xhr.status === 413 && !isJson) {
        reject(new ApiError(413, { code: "file_too_large", message: "This file is too large." }));
        return;
      }
      reject(await toApiError(new Response(xhr.responseText, { status: xhr.status, headers: { "content-type": "application/json" } })));
    };
    xhr.send(form);
  });
}

export const formatBytes = (n: number) =>
  n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;

export const compact = (n: number) =>
  new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(n);

/** Plain-language reasons for document error codes (shared by admin and customer views). */
export const DOCUMENT_ERRORS: Record<string, string> = {
  encrypted_pdf: "This PDF is password-protected. Remove the password and upload it again.",
  corrupt_file: "This file couldn't be read. It may be damaged.",
  too_many_pages: "This document has too many pages.",
  too_much_content: "This document contains too much text.",
  no_extractable_text: "This looks like a scanned document. Please upload a text-based PDF or a TXT file.",
  extraction_timeout: "Reading this file took too long.",
  extraction_failed: "This file couldn't be read.",
  embedding_failed: "Processing failed. Try again.",
  file_missing: "The stored file is missing. Upload it again.",
  processing_interrupted: "Processing was interrupted. Try again.",
};

/** Plain-language document warnings (pages without text, low quality, missing file). */
export function warningText(warnings: Record<string, unknown>): string[] {
  const out: string[] = [];
  const pages = warnings.pages_without_text;
  if (Array.isArray(pages) && pages.length) out.push(`No readable text on page${pages.length > 1 ? "s" : ""} ${pages.join(", ")}`);
  if (warnings.low_text_quality) out.push("Some text may not have been read correctly");
  if (warnings.file_missing) out.push("The stored file is missing");
  return out;
}
