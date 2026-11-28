import { AssistantRuntimeProvider, useExternalStoreRuntime, type ThreadMessageLike } from "@assistant-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import { Settings2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { api } from "../../api/client";
import { Button } from "../../components/ui/button";
import { conversationsKey, useConversation } from "../conversations/queries";
import { attachmentsKey, checkFile, unfinished, useAssistantInfo, useAttachments, waitingFor } from "./attachmentsData";
import { SettingsPanel } from "./SettingsPanel";
import { ChatActionsContext } from "./chatActions";
import { Thread } from "./Thread";
import { startUpload, useUploads } from "./uploads";
import { toNotice, useConversationChat, type Notice, type UiMessage } from "./useConversationChat";

type PendingState = { pendingMessage?: string; draft?: string } | null;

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
    metadata: { custom: { error: m.error, note: m.note, serverStatus: m.status, citations: m.citations } },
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
  const location = useLocation();
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [localNotice, setLocalNotice] = useState<Notice | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [held, setHeld] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const sentPending = useRef(false);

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

  // Deliver the first message typed on the "new chat" screen once its conversation exists.
  const state = location.state as PendingState;
  const pending = state?.pendingMessage;
  useEffect(() => {
    if (!conversationId || !pending || sentPending.current || chat.isLoading) return;
    sentPending.current = true;
    navigate(location.pathname, { replace: true, state: null });
    void chat.send(pending);
  }, [conversationId, pending, chat, navigate, location.pathname]);

  // A held message goes out as soon as nothing blocks it any more (files ready or the wait is over).
  useEffect(() => {
    if (!held || waiting.length > 0 || chat.isRunning) return;
    const text = held;
    void Promise.resolve().then(() => {
      setHeld(null);
      return chat.send(text);
    });
  }, [held, waiting.length, chat]);

  const onNew = async (text: string) => {
    if (conversationId) {
      if (waiting.length > 0) {
        setHeld(text); // §12.1: "Waiting for invoice.pdf…"
        return;
      }
      await chat.send(text);
      return;
    }
    setCreating(true);
    setLocalNotice(null);
    try {
      const conv = await api.createConversation();
      void qc.invalidateQueries({ queryKey: conversationsKey });
      navigate(`/c/${conv.id}`, { state: { pendingMessage: text } });
    } catch (err) {
      setLocalNotice(toNotice(err));
      setCreating(false);
    }
  };

  const runtime = useExternalStoreRuntime({
    messages: chat.messages,
    isRunning: chat.isRunning || creating,
    isDisabled: chat.isLoading,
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

  // Restore a draft typed on the new-chat screen before a file was attached there.
  const draft = state?.draft;
  useEffect(() => {
    if (!draft) return;
    runtime.thread.composer.setText(draft);
    navigate(location.pathname, { replace: true, state: null });
  }, [draft, runtime, navigate, location.pathname]);

  const onFiles = async (picked: File[]) => {
    setLocalNotice(null);
    const problems = picked.map((f) => checkFile(f, info?.attachment_max_bytes)).filter(Boolean) as string[];
    const ok = picked.filter((f) => !checkFile(f, info?.attachment_max_bytes));
    if (problems.length) setLocalNotice({ text: problems.join(" ") });
    if (!ok.length) return;
    let cid = conversationId;
    if (!cid) {
      // Attaching on the new-chat screen creates the chat first, titled with the file name
      // until the first message renames it (§12.1).
      try {
        const conv = await api.createConversation({ title: ok[0].name.slice(0, 200) });
        cid = conv.id;
        void qc.invalidateQueries({ queryKey: conversationsKey });
      } catch (err) {
        setLocalNotice(toNotice(err));
        return;
      }
    }
    const target = cid;
    for (const f of ok) startUpload(target, f, () => void qc.invalidateQueries({ queryKey: attachmentsKey(target) }));
    if (!conversationId) {
      navigate(`/c/${target}`, { state: { draft: runtime.thread.composer.getState().text } });
    }
  };

  if (chat.loadError) {
    return (
      <div className="flex h-full items-center justify-center p-6 text-center text-sm text-muted-foreground">
        This conversation could not be loaded. It may have been deleted.
      </div>
    );
  }

  return (
    <ChatActionsContext.Provider value={{ retry: (id) => void chat.retry(id), isRunning: chat.isRunning }}>
      <AssistantRuntimeProvider runtime={runtime}>
        <div className="flex h-full min-h-0 flex-col">
          <header className="flex h-12 shrink-0 items-center gap-2 border-b px-4 md:px-6">
            <h1 className="flex-1 truncate text-sm font-medium" data-testid="conversation-title">
              {conversationId ? (conversation.data?.title ?? "…") : "New conversation"}
            </h1>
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
          <div className="flex min-h-0 flex-1">
            <div className="min-w-0 flex-1">
              <Thread
                loading={chat.isLoading || !!pending}
                notice={chat.notice ?? localNotice}
                onDismissNotice={() => {
                  chat.dismissNotice();
                  setLocalNotice(null);
                }}
                composer={{
                  conversationId,
                  onFiles: (f) => void onFiles(f),
                  held: held ? { text: held, waitingFor: waiting } : null,
                  onCancelHeld: () => setHeld(null),
                  now,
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
