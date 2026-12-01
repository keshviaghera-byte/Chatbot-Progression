import {
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAuiState,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import { AlertTriangle, ArrowUp, Clock, RotateCcw, Square, X } from "lucide-react";
import { useCallback, useContext, useMemo, useState } from "react";
import { Link } from "react-router";
import remarkGfm from "remark-gfm";
import type { Citation, MemoryChange, MemoryRef, ToolStep } from "../../api/types";
import { Button } from "../../components/ui/button";
import { AttachButton, AttachmentBar } from "./AttachmentBar";
import { useAssistantInfo } from "./attachmentsData";
import { ChatActionsContext } from "./chatActions";
import { NoImage, Paragraph, SafeLink, SourcePanel, SourcesList } from "./Citations";
import { CitationsContext, remarkAssistant, sortCitations } from "./citationsData";
import { MemoryNotes } from "../memory/MemoryNotes";
import { ActionCards, ToolSteps } from "./ToolSteps";
import type { Notice, UiError } from "./useConversationChat";

type Custom = {
  error?: UiError;
  note?: string;
  serverStatus?: string;
  citations?: Citation[];
  tools?: ToolStep[];
  toolNote?: string;
  memories?: MemoryRef[];
  memoryChanges?: MemoryChange[];
};

export type ComposerExtras = {
  conversationId?: string;
  onFiles: (files: File[]) => void;
  /** A message held until these files are ready (§12.1). */
  held: { text: string; waitingFor: string[] } | null;
  onCancelHeld: () => void;
  now: number;
  /** Called synchronously when the customer sends (Enter or the Send button), before the box is cleared. */
  onSendIntent?: () => void;
};

export function Thread({
  notice,
  onDismissNotice,
  loading,
  composer,
}: {
  notice: Notice | null;
  onDismissNotice: () => void;
  loading: boolean;
  composer: ComposerExtras;
}) {
  return (
    <ThreadPrimitive.Root className="flex h-full min-h-0 flex-col">
      <ThreadPrimitive.Viewport className="flex flex-1 flex-col overflow-y-auto">
        <div className="mx-auto w-full max-w-3xl flex-1 px-4 pt-6">
          <ThreadPrimitive.Empty>
            {loading ? (
              <p className="py-16 text-center text-sm text-muted-foreground">Loading conversation…</p>
            ) : (
              <Welcome />
            )}
          </ThreadPrimitive.Empty>
          <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage }} />
        </div>
        <ThreadPrimitive.ViewportFooter className="sticky bottom-0 mx-auto w-full max-w-3xl bg-background px-4 pb-4 pt-2">
          {notice && (
            <div
              role="alert"
              data-testid="send-notice"
              className="mb-2 flex items-start gap-2 rounded-md bg-destructive-muted px-3 py-2 text-sm text-destructive"
            >
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <span className="flex-1">
                {notice.text}
                {notice.code === "quota_exceeded" && (
                  <>
                    {" "}
                    <Link to="/files" className="font-medium underline">
                      Manage your files
                    </Link>
                  </>
                )}
              </span>
              <button aria-label="Dismiss" onClick={onDismissNotice} className="cursor-pointer">
                <X className="size-4" />
              </button>
            </div>
          )}
          {composer.held && (
            <div role="status" data-testid="held-message" className="mb-2 flex items-start gap-2 rounded-md bg-accent px-3 py-2 text-sm">
              <Clock className="mt-0.5 size-4 shrink-0" />
              <span className="min-w-0 flex-1">
                Waiting for {composer.held.waitingFor.join(", ")}… Your message will be sent when{" "}
                {composer.held.waitingFor.length > 1 ? "they are" : "it is"} ready.
                <span className="mt-0.5 block truncate text-xs text-muted-foreground">“{composer.held.text}”</span>
              </span>
              <Button size="sm" variant="ghost" className="h-7" onClick={composer.onCancelHeld}>
                Cancel
              </Button>
            </div>
          )}
          <AttachmentBar conversationId={composer.conversationId} now={composer.now} />
          <Composer onFiles={composer.onFiles} onSendIntent={composer.onSendIntent} />
          <p className="mt-2 text-center text-xs text-muted-foreground">
            AI answers can be wrong. Verify important details.
            <SourceCodeLink />
          </p>
        </ThreadPrimitive.ViewportFooter>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  );
}

/** AGPL-3.0: users of a shared instance can get the source (SOURCE_URL; docs/sharing.md). */
function SourceCodeLink() {
  const url = useAssistantInfo().data?.source_url;
  if (!url) return null;
  return (
    <>
      {" · "}
      <a href={url} target="_blank" rel="noopener noreferrer" className="underline hover:text-foreground">
        Source code (AGPL-3.0)
      </a>
    </>
  );
}

function Welcome() {
  const info = useAssistantInfo().data;
  return (
    <div className="flex h-full flex-col items-center justify-center py-16 text-center">
      {info?.business_name && <p className="mb-1 text-sm font-medium text-muted-foreground">{info.business_name}</p>}
      <h2 className="text-2xl font-semibold">How can we help?</h2>
      <p className="mt-2 max-w-md text-sm text-muted-foreground" data-testid="welcome-message">
        {info?.welcome_message ||
          "Ask about orders, deliveries, returns or anything else. Your conversations are saved so you can come back later."}
      </p>
      <p className="mt-3 max-w-md text-xs text-muted-foreground">
        You can attach a PDF or text file, and ask questions about it.
      </p>
    </div>
  );
}

function UserMessage() {
  return (
    <MessagePrimitive.Root className="mb-5 flex justify-end" data-testid="user-message">
      <div className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-primary-foreground">
        <MessagePrimitive.Parts />
      </div>
    </MessagePrimitive.Root>
  );
}

const remarkPlugins = [remarkGfm, remarkAssistant];
const markdownComponents = { a: SafeLink, img: NoImage, p: Paragraph };

/** Assistant markdown: raw HTML off (default), images never loaded, safe links, `[S1]` chips (§13). */
function MarkdownText() {
  return <MarkdownTextPrimitive remarkPlugins={remarkPlugins} components={markdownComponents} className="prose-chat" />;
}

function AssistantMessage() {
  const id = useAuiState((s) => s.message.id);
  const isLast = useAuiState((s) => s.message.isLast);
  const running = useAuiState((s) => s.message.status?.type === "running");
  const hasText = useAuiState((s) => s.message.content.some((p) => p.type === "text" && p.text.length > 0));
  const custom = useAuiState((s) => s.message.metadata?.custom as Custom | undefined);
  const { retry, isRunning } = useContext(ChatActionsContext);
  const error = custom?.error;
  const rawCitations = custom?.citations;
  const citations = useMemo(() => (rawCitations ? sortCitations(rawCitations) : undefined), [rawCitations]);

  const [panel, setPanel] = useState<{ index: number; from: HTMLElement } | null>(null);
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const open = useCallback(
    (label: string, from: HTMLElement) => {
      const index = citations?.findIndex((c) => c.label === label) ?? -1;
      if (index >= 0) setPanel({ index, from });
    },
    [citations],
  );
  const ctx = useMemo(() => ({ citations, open, highlighted, setHighlighted }), [citations, open, highlighted]);

  return (
    <MessagePrimitive.Root className="mb-5 flex justify-start" data-testid="assistant-message">
      <CitationsContext.Provider value={ctx}>
        <div className="max-w-[90%] min-w-0">
          <ToolSteps steps={custom?.tools ?? []} note={running ? custom?.toolNote : undefined} />
          {hasText && (
            <div className="break-words rounded-2xl rounded-bl-md bg-muted px-4 py-2.5">
              <MessagePrimitive.Parts components={{ Text: MarkdownText }} />
            </div>
          )}
          {running && !hasText && <TypingDots />}
          <ActionCards steps={custom?.tools ?? []} replyRunning={running} />
          <MemoryNotes used={custom?.memories ?? []} changes={custom?.memoryChanges ?? []} />
          {citations && citations.length > 0 && <SourcesList citations={citations} />}
          {custom?.note && (
            <p data-testid="message-note" className="mt-1.5 px-1 text-xs text-muted-foreground">
              {custom.note}
            </p>
          )}
          {error && (
            <div
              data-testid="message-error"
              className="mt-2 flex flex-wrap items-center gap-2 text-sm text-destructive"
            >
              <AlertTriangle className="size-4" />
              <span>{error.message}</span>
              {error.retryable && isLast && !isRunning && !id.startsWith("local-") && (
                <Button size="sm" variant="outline" onClick={() => retry(id)} className="text-foreground">
                  <RotateCcw className="size-3.5" /> Retry
                </Button>
              )}
            </div>
          )}
        </div>
        {panel && citations && (
          <SourcePanel
            citations={citations}
            index={panel.index}
            onIndex={(index) => setPanel((p) => (p ? { ...p, index } : p))}
            onClose={() => setPanel(null)}
            returnFocus={panel.from}
          />
        )}
      </CitationsContext.Provider>
    </MessagePrimitive.Root>
  );
}

function TypingDots() {
  return (
    <div aria-label="Assistant is typing" className="flex gap-1 rounded-2xl rounded-bl-md bg-muted px-4 py-3.5">
      {[0, 150, 300].map((delay) => (
        <span
          key={delay}
          className="size-1.5 animate-bounce rounded-full bg-muted-foreground"
          style={{ animationDelay: `${delay}ms` }}
        />
      ))}
    </div>
  );
}

function Composer({ onFiles, onSendIntent }: { onFiles: (files: File[]) => void; onSendIntent?: () => void }) {
  // Capture phase: runs before assistant-ui clears the box and (asynchronously) calls onNew.
  const onKeyDownCapture = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) onSendIntent?.();
  };
  const onClickCapture = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest("[aria-label='Send']")) onSendIntent?.();
  };
  return (
    <ComposerPrimitive.Root
      onKeyDownCapture={onKeyDownCapture}
      onClickCapture={onClickCapture}
      className="relative flex items-end gap-1 rounded-2xl border bg-card p-2 shadow-sm focus-within:ring-2 focus-within:ring-ring"
    >
      <AttachButton onFiles={onFiles} />
      <ComposerPrimitive.Input
        rows={1}
        autoFocus
        placeholder="Type your message…"
        aria-label="Message"
        className="max-h-40 min-h-9 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm outline-none placeholder:text-muted-foreground"
      />
      <ThreadPrimitive.If running={false}>
        <ComposerPrimitive.Send asChild>
          <Button size="icon" aria-label="Send" className="rounded-full">
            <ArrowUp className="size-4" />
          </Button>
        </ComposerPrimitive.Send>
      </ThreadPrimitive.If>
      <ThreadPrimitive.If running>
        <ComposerPrimitive.Cancel asChild>
          <Button size="icon" variant="outline" aria-label="Stop" className="rounded-full">
            <Square className="size-3.5 fill-current" />
          </Button>
        </ComposerPrimitive.Cancel>
      </ThreadPrimitive.If>
    </ComposerPrimitive.Root>
  );
}
