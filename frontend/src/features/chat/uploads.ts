import { useSyncExternalStore } from "react";
import { uploadWithProgress } from "../../api/admin";
import { attachmentUploadUrl } from "../../api/customer";
import type { Attachment } from "../../api/types";
import { newUuid } from "../../lib/utils";

/**
 * Uploads in flight, outside React state, so an upload started on the new-chat screen keeps
 * its progress bar after navigating to the newly created chat (§12.1).
 */
export type Upload = { id: string; conversationId: string; name: string; progress: number; error?: string };

let uploads: Upload[] = [];
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
const set = (next: Upload[]) => {
  uploads = next;
  emit();
};

export function startUpload(conversationId: string, file: File, onDone: (a: Attachment) => void) {
  const id = newUuid();
  set([...uploads, { id, conversationId, name: file.name, progress: 0 }]);
  uploadWithProgress<Attachment>(attachmentUploadUrl(conversationId), file, {}, (p) =>
    set(uploads.map((u) => (u.id === id ? { ...u, progress: p } : u))),
  )
    .then((a) => {
      // Hand the new file over before the upload disappears, so something always shows it as pending
      // (a message held for it must not slip through in between).
      onDone(a);
      set(uploads.filter((u) => u.id !== id));
    })
    .catch((err: unknown) =>
      set(uploads.map((u) => (u.id === id ? { ...u, error: err instanceof Error ? err.message : "Upload failed." } : u))),
    );
}

export const dismissUpload = (id: string) => set(uploads.filter((u) => u.id !== id));

export function useUploads(conversationId: string | undefined): Upload[] {
  const all = useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => uploads,
  );
  return conversationId ? all.filter((u) => u.conversationId === conversationId) : [];
}
