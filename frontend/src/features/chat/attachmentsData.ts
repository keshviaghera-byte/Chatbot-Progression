import { useQuery } from "@tanstack/react-query";
import { formatBytes } from "../../api/admin";
import { ACCEPTED_EXTENSIONS, customerApi } from "../../api/customer";
import type { Attachment } from "../../api/types";
import type { Upload } from "./uploads";

export const assistantKey = ["assistant"] as const;
export const attachmentsKey = (conversationId: string) => ["attachments", conversationId] as const;

// Errors worth retrying (the file itself is fine); the rest need a different file.
export const TRANSIENT_ERRORS = new Set(["embedding_failed", "extraction_timeout", "processing_interrupted", "extraction_failed"]);

export function useAssistantInfo() {
  return useQuery({ queryKey: assistantKey, queryFn: customerApi.assistant, staleTime: 60_000 });
}

export const unfinished = (a: Attachment) => a.status === "queued" || a.status === "processing";

export function useAttachments(conversationId: string | undefined) {
  return useQuery({
    queryKey: attachmentsKey(conversationId ?? "none"),
    queryFn: () => customerApi.attachments(conversationId!),
    enabled: !!conversationId,
    refetchInterval: (q) => (q.state.data?.some(unfinished) ? 2000 : false), // §12.2
  });
}

/** Past the wait limit, an unfinished file no longer blocks sending (§7.4). */
export const isSlow = (a: Attachment, waitMaxS: number, now: number) =>
  unfinished(a) && !a.indexed_at && now - new Date(a.created_at).getTime() >= waitMaxS * 1000;

/** Names of files the next message must wait for: uploads in flight and never-indexed files still within the wait. */
export function waitingFor(attachments: Attachment[], uploads: Upload[], waitMaxS: number, now: number): string[] {
  return [
    ...uploads.filter((u) => !u.error).map((u) => u.name),
    ...attachments.filter((a) => unfinished(a) && !a.indexed_at && !isSlow(a, waitMaxS, now)).map((a) => a.title),
  ];
}

/** Checked in the browser first (§12.1); the server checks the content again. */
export function checkFile(file: File, maxBytes: number | undefined): string | null {
  const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!ACCEPTED_EXTENSIONS.includes(ext)) return `${file.name}: only PDF, TXT and Markdown files can be attached.`;
  if (file.size === 0) return `${file.name} is empty.`;
  if (maxBytes && file.size > maxBytes) return `${file.name} is larger than ${formatBytes(maxBytes)}.`;
  return null;
}
