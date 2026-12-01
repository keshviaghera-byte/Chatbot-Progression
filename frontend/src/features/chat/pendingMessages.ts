import { useSyncExternalStore } from "react";

/**
 * The first message typed on the new-chat screen, handed to the chat page it creates (§12.1).
 *
 * Not router state: a file attached on that screen also navigates to the chat (with the typed draft), and
 * the two navigations can land in either order; consuming one router state must never erase the other.
 */
let pending: Record<string, string> = {};
const listeners = new Set<() => void>();

export function handOver(conversationId: string, text: string) {
  pending = { ...pending, [conversationId]: text };
  listeners.forEach((l) => l());
}

/** Read and remove the message waiting for this chat. */
export function takeOver(conversationId: string): string | undefined {
  const text = pending[conversationId];
  if (text === undefined) return undefined;
  const { [conversationId]: _, ...rest } = pending;
  pending = rest;
  listeners.forEach((l) => l());
  return text;
}

/**
 * A draft typed on the new-chat screen, for the chat an attached file created. Handed over when that screen
 * actually unmounts (not when the navigation starts: React Router renders navigations as transitions, and
 * the old screen stays usable meanwhile, so text typed then would be lost).
 */
let drafts: Record<string, string> = {};

export function handDraft(conversationId: string, text: string) {
  drafts = { ...drafts, [conversationId]: text };
}

export function takeDraft(conversationId: string): string | undefined {
  const text = drafts[conversationId];
  if (text === undefined) return undefined;
  const { [conversationId]: _, ...rest } = drafts;
  drafts = rest;
  return text;
}

export function useHandedOver(conversationId: string | undefined): string | undefined {
  const all = useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => pending,
  );
  return conversationId ? all[conversationId] : undefined;
}
