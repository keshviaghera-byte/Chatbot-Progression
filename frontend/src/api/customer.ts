import { request } from "./client";
import type { AssistantInfo, Attachment, MemoryItem, MemoryKind, MemoryList, MyFile } from "./types";

/** Customer-side V2 endpoints: chat attachments, "My files", assistant info (docs/v2-architecture.md §12). */
export const customerApi = {
  assistant: () => request<AssistantInfo>("GET", "/api/assistant"),
  attachments: (conversationId: string) =>
    request<Attachment[]>("GET", `/api/conversations/${conversationId}/attachments`),
  deleteAttachment: (conversationId: string, id: string) =>
    request<void>("DELETE", `/api/conversations/${conversationId}/attachments/${id}`),
  retryAttachment: (conversationId: string, id: string) =>
    request<Attachment>("POST", `/api/conversations/${conversationId}/attachments/${id}/retry`),
  myFiles: () => request<MyFile[]>("GET", "/api/attachments"),
  // V5: the customer's own memory (backend/app/api/memory.py)
  memory: () => request<MemoryList>("GET", "/api/memory"),
  setMemoryConsent: (enabled: boolean) => request<MemoryList>("PUT", "/api/memory/settings", { enabled }),
  addMemory: (kind: MemoryKind, text: string) => request<MemoryItem>("POST", "/api/memory", { kind, text }),
  editMemory: (id: string, text: string) => request<MemoryItem>("PATCH", `/api/memory/${id}`, { text }),
  deleteMemory: (id: string) => request<void>("DELETE", `/api/memory/${id}`),
  deleteAllMemory: () => request<{ deleted: number }>("DELETE", "/api/memory"),
  undoMemory: (id: string) => request<{ restored: MemoryItem | null }>("POST", `/api/memory/${id}/undo`),
};

export const memoryKey = ["memory"] as const;
export const memoryExportUrl = "/api/memory/export";

export const attachmentUploadUrl = (conversationId: string) => `/api/conversations/${conversationId}/attachments`;

/** What the file picker and the browser-side check accept (the server checks again, by content). */
export const ACCEPTED_EXTENSIONS = [".pdf", ".txt", ".md"];
