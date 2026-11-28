import { request } from "./client";
import type { AssistantInfo, Attachment, MyFile } from "./types";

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
};

export const attachmentUploadUrl = (conversationId: string) => `/api/conversations/${conversationId}/attachments`;

/** What the file picker and the browser-side check accept (the server checks again, by content). */
export const ACCEPTED_EXTENSIONS = [".pdf", ".txt", ".md"];
