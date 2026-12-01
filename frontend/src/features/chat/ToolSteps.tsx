import { Check, CircleSlash, Clock, Loader2, Wrench } from "lucide-react";
import { useContext, useEffect, useState } from "react";
import type { ToolStep } from "../../api/types";
import { Button } from "../../components/ui/button";
import { ChatActionsContext } from "./chatActions";

/** V4: what the assistant looked up for this reply, above the reply (never raw results). */

const PROBLEM: Record<string, string> = {
  invalid_args: "couldn't use the request",
  unknown_tool: "not available",
  forbidden: "not allowed",
  timeout: "took too long",
  error: "failed",
  skipped: "skipped",
  rejected: "cancelled",
  expired: "expired",
};

export function ToolSteps({ steps, note }: { steps: ToolStep[]; note?: string }) {
  if (!steps.length) return null;
  return (
    <div className="mb-1.5 space-y-1 px-1" data-testid="tool-steps" aria-label="What the assistant looked up">
      {note && <p className="text-xs italic text-muted-foreground">{note}</p>}
      <ul className="space-y-0.5">
        {steps.map((s, i) => (
          <li
            key={`${s.step}-${i}`}
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
            data-testid="tool-step"
            data-status={s.status}
          >
            {s.status === "running" ? (
              <Loader2 className="size-3.5 animate-spin" aria-hidden />
            ) : s.status === "ok" || s.status === "confirmed" ? (
              <Check className="size-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden />
            ) : s.status === "awaiting_confirmation" ? (
              <Clock className="size-3.5" aria-hidden />
            ) : s.status in PROBLEM ? (
              <CircleSlash className="size-3.5 text-amber-600 dark:text-amber-400" aria-hidden />
            ) : (
              <Wrench className="size-3.5" aria-hidden />
            )}
            <span>{s.label}</span>
            {s.status === "running" && <span className="sr-only">(in progress)</span>}
            {s.status === "awaiting_confirmation" && <span>· waiting for your confirmation</span>}
            {PROBLEM[s.status] && <span>· {PROBLEM[s.status]}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** V4 step 5: the confirmation cards of a reply, under it. Nothing happens until the customer confirms. */
export function ActionCards({ steps, replyRunning }: { steps: ToolStep[]; replyRunning: boolean }) {
  const cards = steps.filter((s) => s.action);
  if (!cards.length) return null;
  return (
    <div className="mt-2 space-y-2">
      {cards.map((s) => (
        <ActionCard key={s.action!.id} step={s} replyRunning={replyRunning} />
      ))}
    </div>
  );
}

function ActionCard({ step, replyRunning }: { step: ToolStep; replyRunning: boolean }) {
  const { decide, isRunning } = useContext(ChatActionsContext);
  const [busy, setBusy] = useState<"confirm" | "cancel" | null>(null);
  const action = step.action!;
  const expiresAt = action.expires_at ? Date.parse(action.expires_at) : null;
  // A clock for the expiry, ticking only while the card waits (the server checks again on Confirm).
  const [now, setNow] = useState(() => Date.now());
  const waiting = step.status === "awaiting_confirmation" && expiresAt !== null;
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(t);
  }, [waiting]);
  const expired = step.status === "expired" || (waiting && expiresAt! <= now);
  const open = step.status === "awaiting_confirmation" && !expired;
  const click = async (confirm: boolean) => {
    setBusy(confirm ? "confirm" : "cancel");
    try {
      await decide(action.id, confirm);
    } finally {
      setBusy(null);
    }
  };
  const title = step.label.replace(/^Prepare /, "Create ");
  return (
    <section
      className="rounded-xl border bg-card p-3 text-sm shadow-sm"
      data-testid="action-card"
      data-status={expired ? "expired" : step.status}
      aria-label={`Confirm: ${title}`}
    >
      <h3 className="font-medium">{open ? `${title}?` : title}</h3>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        {action.summary.map((row) => (
          <div key={row.label} className="contents">
            <dt className="text-muted-foreground">{row.label}</dt>
            <dd className="whitespace-pre-wrap break-words">{row.value}</dd>
          </div>
        ))}
      </dl>
      {open && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => void click(true)} disabled={!!busy || isRunning || replyRunning}>
            {busy === "confirm" ? "Confirming…" : "Confirm"}
          </Button>
          <Button size="sm" variant="outline" onClick={() => void click(false)} disabled={!!busy || replyRunning}>
            {busy === "cancel" ? "Cancelling…" : "Cancel"}
          </Button>
          {action.expires_at && (
            <span className="text-xs text-muted-foreground">
              Nothing is done until you confirm (until{" "}
              {new Date(action.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}).
            </span>
          )}
        </div>
      )}
      {step.status === "confirmed" && (
        <p className="mt-2 flex items-center gap-1 text-xs text-emerald-700 dark:text-emerald-400" role="status">
          <Check className="size-3.5" aria-hidden /> Confirmed{action.outcome ? ` · ${action.outcome}` : ""}
        </p>
      )}
      {step.status === "rejected" && <p className="mt-2 text-xs text-muted-foreground">Cancelled. Nothing was done.</p>}
      {expired && (
        <p className="mt-2 text-xs text-muted-foreground">
          This request expired and nothing was done. Ask again if you still need it.
        </p>
      )}
    </section>
  );
}
