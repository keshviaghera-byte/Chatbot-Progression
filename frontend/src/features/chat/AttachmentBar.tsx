import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileText, Loader2, Paperclip, RotateCcw, X } from "lucide-react";
import { useRef, useState } from "react";
import { DOCUMENT_ERRORS, warningText } from "../../api/admin";
import { ACCEPTED_EXTENSIONS, customerApi } from "../../api/customer";
import { TRANSIENT_ERRORS, attachmentsKey, isSlow, unfinished, useAssistantInfo, useAttachments } from "./attachmentsData";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { dismissUpload, useUploads } from "./uploads";

/** One chip per file above the composer (§12.2). */
export function AttachmentBar({ conversationId, now }: { conversationId?: string; now: number }) {
  const qc = useQueryClient();
  const attachments = useAttachments(conversationId);
  const uploads = useUploads(conversationId);
  const waitMax = useAssistantInfo().data?.attachment_wait_max_s ?? 120;
  const refresh = () => qc.invalidateQueries({ queryKey: attachmentsKey(conversationId ?? "none") });
  const remove = useMutation({
    mutationFn: (id: string) => customerApi.deleteAttachment(conversationId!, id),
    onSettled: refresh,
  });
  const retry = useMutation({ mutationFn: (id: string) => customerApi.retryAttachment(conversationId!, id), onSettled: refresh });
  const files = attachments.data ?? [];
  if (!files.length && !uploads.length) return null;

  return (
    <ul aria-label="Attached files" className="mb-2 flex flex-wrap gap-2" data-testid="attachment-bar">
      {uploads.map((u) => (
        <li key={u.id} className={cn("flex max-w-full items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs", u.error && "border-destructive/50")}>
          <FileText className="size-4 shrink-0 text-muted-foreground" />
          <span className="truncate font-medium">{u.name}</span>
          {u.error ? (
            <>
              <span className="text-destructive">{u.error}</span>
              <button className="cursor-pointer" aria-label={`Dismiss ${u.name}`} onClick={() => dismissUpload(u.id)}>
                <X className="size-3.5" />
              </button>
            </>
          ) : (
            <progress className="h-1.5 w-16" value={u.progress} max={1} aria-label={`Uploading ${u.name}`} />
          )}
        </li>
      ))}
      {files.map((a) => {
        const warnings = warningText(a.warnings);
        const slow = isSlow(a, waitMax, now);
        return (
          <li
            key={a.id}
            data-testid="attachment-chip"
            className={cn("flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-lg border px-2.5 py-1.5 text-xs", a.status === "failed" && "border-destructive/50")}
          >
            <FileText className="size-4 shrink-0 text-muted-foreground" />
            <span className="max-w-48 truncate font-medium" title={a.title}>{a.title}</span>
            <span role="status" className={cn(a.status === "failed" ? "text-destructive" : "text-muted-foreground")}>
              {a.status === "indexed" && "Ready"}
              {unfinished(a) && (
                <span className="inline-flex items-center gap-1">
                  <Loader2 className="size-3 animate-spin" />
                  {slow ? "Processing is taking longer than usual" : "Processing…"}
                </span>
              )}
              {a.status === "failed" && (DOCUMENT_ERRORS[a.error_code ?? ""] ?? "This file couldn't be read.")}
            </span>
            {warnings.map((w) => (
              <span key={w} className="text-amber-700 dark:text-amber-300">{w}</span>
            ))}
            {a.status === "failed" && TRANSIENT_ERRORS.has(a.error_code ?? "") && (
              <Button size="sm" variant="ghost" className="h-6 px-1.5 text-xs" onClick={() => retry.mutate(a.id)} disabled={retry.isPending}>
                <RotateCcw className="size-3" /> Retry
              </Button>
            )}
            <button
              className="cursor-pointer rounded p-0.5 hover:bg-accent"
              aria-label={`Remove ${a.title}`}
              disabled={remove.isPending}
              onClick={() => remove.mutate(a.id)}
            >
              <X className="size-3.5" />
            </button>
          </li>
        );
      })}
    </ul>
  );
}

const PRIVACY_KEY = "attachments-privacy-ack";
const readAck = () => {
  try {
    return localStorage.getItem(PRIVACY_KEY) === "1";
  } catch {
    return false;
  }
};

/** Paperclip button; shows the privacy notice once, before the first file picker (§12.1). */
export function AttachButton({ onFiles, disabled }: { onFiles: (files: File[]) => void; disabled?: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  const [notice, setNotice] = useState(false);
  const open = () => (readAck() ? input.current?.click() : setNotice(true));
  return (
    <>
      <Button type="button" size="icon" variant="ghost" className="rounded-full" aria-label="Attach a file" disabled={disabled} onClick={open}>
        <Paperclip className="size-4" />
      </Button>
      <input
        ref={input}
        type="file"
        hidden
        multiple
        accept={ACCEPTED_EXTENSIONS.join(",")}
        data-testid="attach-input"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length) onFiles(files);
        }}
      />
      {notice && (
        <div role="dialog" aria-modal="false" aria-labelledby="privacy-title" className="absolute inset-x-0 bottom-full mb-2 rounded-xl border bg-background p-4 text-sm shadow-lg">
          <h2 id="privacy-title" className="mb-1 font-medium">About attached files</h2>
          <p className="text-muted-foreground">
            Files you attach are stored on our server, used only in this chat, and deleted when you remove them or delete the
            chat. Relevant parts of your files and messages are sent to our AI provider to answer you. If our documents can't
            answer a question, the question (with personal details masked) may be shown to our team so we can improve our help
            content. Usage is measured per account.
          </p>
          <div className="mt-3 flex justify-end">
            <Button
              size="sm"
              autoFocus
              onClick={() => {
                try {
                  localStorage.setItem(PRIVACY_KEY, "1");
                } catch {
                  /* private mode: the notice shows again next time */
                }
                setNotice(false);
                input.current?.click();
              }}
            >
              Got it
            </Button>
          </div>
        </div>
      )}
    </>
  );
}
