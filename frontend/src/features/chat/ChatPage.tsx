import { AssistantRuntimeProvider, useExternalStoreRuntime, type ThreadMessageLike } from "@assistant-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import { Settings2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../../api/client";
import type { Attachment } from "../../api/types";
import { Button } from "../../components/ui/button";
import { conversationsKey, useConversation } from "../conversations/queries";
import { attachmentsKey, checkFile, unfinished, useAssistantInfo, useAttachments, waitingFor } from "./attachmentsData";
import { MemoryOptIn } from "../memory/MemoryOptIn";
import { SettingsPanel } from "./SettingsPanel";
import { ChatActionsContext } from "./chatActions";
import { Thread } from "./Thread";
import { handDraft, handOver, takeDraft, takeOver, useHandedOver } from "./pendingMessages";
import { startUpload, useUploads } from "./uploads";
import { messagesKey, toNotice, useConversationChat, type Notice, type UiMessage } from "./useConversationChat";

function toThreadMessage(m: UiMessage): ThreadMessageLike {
  const status: ThreadMessageLike["status"] =
    m.role === "user"
      ? undefined
      : m.status === "streaming"
        ? { type: "running" }
        : m.status === "complete"
          ? { type: "complete", reason: "stop" }
          : m.status === "cancelled"
            ? { type: "incomplete", reason: "cancelled" }
            : { type: "incomplete", reason: "error", error: m.error?.message ?? null };
  return {
    id: m.id,
    role: m.role,
    content: [{ type: "text", text: m.content }],
    status,
    metadata: {
      custom: {
        error: m.error,
        note: m.note,
        serverStatus: m.status,
        citations: m.citations,
        tools: m.tools,
        toolNote: m.toolNote,
        memories: m.memories,
        memoryChanges: m.memoryChanges,
      },
    },
  };
}

/**
 * One conversation (`/c/:id`), or a not-yet-created one (`/`): the conversation is created
 * on the first message (or the first attached file), then we navigate to it.
 */
export function ChatPage({ conversationId }: { conversationId?: string }) {
  const chat = useConversationChat(conversationId);
  const conversation = useConversation(conversationId);
  const info = useAssistantInfo().data;
  const attachments = useAttachments(conversationId);
  const uploads = useUploads(conversationId);
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [localNotice, setLocalNotice] = useState<Notice | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  // V5: a new chat can be temporary (no memory read or written); chosen before the first message.
  const [temporary, setTemporary] = useState(false);
  const [held, setHeld] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  // New-chat screen: the chat an attached file is creating (with its uploads started), so a message sent
  // meanwhile goes to the SAME chat instead of creating a second one; and whether it did.
  const attachFlow = useRef<Promise<string | null> | null>(null);
  const messageQueued = useRef(false);
  // The text the customer just sent here, recorded before assistant-ui clears the box. assistant-ui calls
  // onNew only after a few async steps and drops it if this page unmounts first, which the file flow's
  // navigation can cause: then the unmount hands this text over itself (§12.1).
  const sending = useRef<string | null>(null);
  const handedByFiles = useRef(false);
  // The chat the attached file created (set once its uploads started).
  const attachTarget = useRef<string | null>(null);

  const waitMax = info?.attachment_wait_max_s ?? 120;
  const files = attachments.data ?? [];
  const waiting = waitingFor(files, uploads, waitMax, now);
  const ticking = !!held || uploads.length > 0 || files.some(unfinished);

  // A clock for "taking longer than usual" and the end of the wait (§7.4), only while something is pending.
  useEffect(() => {
    if (!ticking) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [ticking]);

  const handed = useHandedOver(conversationId);

  // A held message goes out as soon as nothing blocks it any more (files ready or the wait is over).
  useEffect(() => {
    // Also wait until the chat's file list has loaded: before that, "nothing pending" isn't known yet.
    if (!held || waiting.length > 0 || chat.isRunning || chat.isLoading || attachments.isLoading) return;
    const text = held;
    void Promise.resolve().then(() => {
      setHeld(null);
      return chat.send(text);
    });
  }, [held, waiting.length, chat, attachments.isLoading]); // chat.isLoading is part of `chat`

  const onNew = async (text: string) => {
    if (conversationId) {
      // §12.1: "Waiting for invoice.pdf…". Also while the chat is still loading (just opened): sending
      // then would be dropped, and the text is already gone from the box.
      if (waiting.length > 0 || chat.isLoading) {
        setHeld(text);
        return;
      }
      await chat.send(text);
      return;
    }
    if (handedByFiles.current) return; // the file flow already handed this message to the new chat
    sending.current = null;
    setCreating(true);
    setLocalNotice(null);
    messageQueued.current = true;
    try {
      // A file attached a moment ago is already creating this chat: use it, don't create another.
      const fromAttach = attachFlow.current ? await attachFlow.current : null;
      const id = fromAttach ?? (await api.createConversation({ temporary })).id;
      void qc.invalidateQueries({ queryKey: conversationsKey });
      handOver(id, text);
      navigate(`/c/${id}`);
    } catch (err) {
      messageQueued.current = false;
      setLocalNotice(toNotice(err));
      setCreating(false);
    }
  };

  const runtime = useExternalStoreRuntime({
    messages: chat.messages,
    isRunning: chat.isRunning || creating,
    // Not disabled while the chat loads: a message sent then is held and goes out once it has loaded.
    isDisabled: false,
    isSendDisabled: chat.serverBusy || !!held,
    convertMessage: toThreadMessage,
    onNew: async (message) => {
      const text = message.content
        .map((p) => (p.type === "text" ? p.text : ""))
        .join("")
        .trim();
      if (text) await onNew(text);
    },
    onCancel: async () => chat.cancel(),
  });

  // Deliver the first message typed on the "new chat" screen once its conversation exists. It goes through
  // the hold, so it also waits for a file attached on that screen (§12.1).
  useEffect(() => {
    if (!conversationId || handed === undefined || chat.isLoading) return;
    const text = takeOver(conversationId);
    if (text === undefined) return;
    // The same text may also have arrived as the restored draft (typed, then a file navigated): it was sent.
    if (runtime.thread.composer.getState().text.trim() === text) runtime.thread.composer.setText("");
    void Promise.resolve().then(() => setHeld(text));
  }, [conversationId, handed, chat.isLoading, runtime]);

  // Restore a draft typed on the new-chat screen while a file attached there was creating this chat.
  useEffect(() => {
    if (!conversationId) return;
    const draft = takeDraft(conversationId);
    if (draft) runtime.thread.composer.setText(draft);
  }, [conversationId, runtime]);

  // New-chat screen, leaving for the chat a file created: hand over what is in flight, as late as possible.
  const runtimeRef = useRef(runtime);
  useEffect(() => {
    runtimeRef.current = runtime;
  }, [runtime]);
  useEffect(() => {
    if (conversationId) return;
    return () => {
      const target = attachTarget.current;
      if (!target || messageQueued.current) return;
      if (sending.current) {
        // Sent (Enter / Send) but onNew never ran: deliver it in the new chat.
        handedByFiles.current = true;
        handOver(target, sending.current);
        return;
      }
      const text = runtimeRef.current.thread.composer.getState().text;
      if (text.trim()) handDraft(target, text);
    };
  }, [conversationId]);

  const onFiles = async (picked: File[]) => {
    setLocalNotice(null);
    const problems = picked.map((f) => checkFile(f, info?.attachment_max_bytes)).filter(Boolean) as string[];
    const ok = picked.filter((f) => !checkFile(f, info?.attachment_max_bytes));
    if (problems.length) setLocalNotice({ text: problems.join(" ") });
    if (!ok.length) return;
    const upload = (target: string) => {
      for (const f of ok)
        startUpload(target, f, (a) => {
          // The upload's response is the file's row ("queued"): show it at once, then refresh from the server.
          qc.setQueryData<Attachment[]>(attachmentsKey(target), (old) => [...(old ?? []).filter((x) => x.id !== a.id), a]);
          void qc.invalidateQueries({ queryKey: attachmentsKey(target) });
        });
    };
    if (conversationId) {
      upload(conversationId);
      return;
    }
    // Attaching on the new-chat screen creates the chat first, titled with the file name until the first
    // message renames it (§12.1). The uploads start before anyone navigates, so the next page sees them.
    const flow =
      attachFlow.current ??
      api
        .createConversation({ title: ok[0].name.slice(0, 200), temporary })
        .then((conv) => {
          void qc.invalidateQueries({ queryKey: conversationsKey });
          return conv.id;
        })
        .catch((err: unknown) => {
          setLocalNotice(toNotice(err));
          attachFlow.current = null;
          return null;
        });
    attachFlow.current = flow;
    const target = await flow;
    if (!target) return;
    upload(target);
    attachTarget.current = target;
    // A message sent meanwhile navigates itself (with the message); otherwise go to the chat, and the
    // unmount of this screen hands over whatever was typed or sent until then.
    if (messageQueued.current) return;
    navigate(`/c/${target}`);
  };

  // V4 step 5: Confirm / Cancel on an action card. The server decides (once); the history shows the result.
  const decide = async (actionId: string, confirm: boolean) => {
    if (!conversationId) return;
    setLocalNotice(null);
    try {
      await (confirm ? api.confirmAction : api.rejectAction)(conversationId, actionId);
    } catch (err) {
      setLocalNotice(toNotice(err));
    }
    await qc.invalidateQueries({ queryKey: messagesKey(conversationId) });
  };

  if (chat.loadError) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-center text-sm text-muted-foreground">
        This conversation could not be loaded. It may have been deleted.
      </div>
    );
  }

  return (
    <ChatActionsContext.Provider value={{ retry: (id) => void chat.retry(id), isRunning: chat.isRunning, decide }}>
      <AssistantRuntimeProvider runtime={runtime}>
        <div className="flex h-full min-h-0 flex-col">
          <header className="flex h-12 shrink-0 items-center gap-2 border-b px-4 md:px-6">
            <h1 className="flex-1 truncate text-sm font-medium" data-testid="conversation-title">
              {conversationId ? (conversation.data?.title ?? "…") : "New conversation"}
            </h1>
            {conversationId && conversation.data?.temporary && (
              <span className="rounded bg-accent px-1.5 py-0.5 text-xs" data-testid="temporary-badge">
                Temporary: not remembered
              </span>
            )}
            {!conversationId && (
              <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <input type="checkbox" className="size-4 accent-primary" checked={temporary} onChange={(e) => setTemporary(e.target.checked)} />
                Temporary chat
              </label>
            )}
            {conversationId && conversation.data && (
              <span className="hidden text-xs text-muted-foreground sm:inline">{conversation.data.settings.model}</span>
            )}
            {conversationId && (
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="Conversation settings"
                aria-expanded={showSettings}
                onClick={() => setShowSettings((v) => !v)}
              >
                <Settings2 className="size-4" />
              </Button>
            )}
          </header>
          {!temporary && !conversation.data?.temporary && <MemoryOptIn />}
          <div className="flex min-h-0 flex-1">
            <div className="min-w-0 flex-1">
              <Thread
                loading={chat.isLoading || handed !== undefined}
                notice={chat.notice ?? localNotice}
                onDismissNotice={() => {
                  chat.dismissNotice();
                  setLocalNotice(null);
                }}
                composer={{
                  conversationId,
                  onFiles: (f) => void onFiles(f),
                  held: held && waiting.length > 0 ? { text: held, waitingFor: waiting } : null,
                  onCancelHeld: () => setHeld(null),
                  now,
                  onSendIntent: () => {
                    if (conversationId) return;
                    const text = runtime.thread.composer.getState().text.trim();
                    if (text) sending.current = text;
                  },
                }}
              />
            </div>
            {showSettings && conversation.data && (
              <SettingsPanel conversation={conversation.data} onClose={() => setShowSettings(false)} />
            )}
          </div>
        </div>
      </AssistantRuntimeProvider>
    </ChatActionsContext.Provider>
  );
}
