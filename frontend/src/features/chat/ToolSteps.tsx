import { Check, CircleSlash, Loader2, Wrench } from "lucide-react";
import type { ToolStep } from "../../api/types";

/** V4: what the assistant looked up for this reply, above the reply (never raw results). */

const PROBLEM: Record<string, string> = {
  invalid_args: "couldn't use the request",
  unknown_tool: "not available",
  forbidden: "not allowed",
  timeout: "took too long",
  error: "failed",
  skipped: "skipped",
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
            ) : s.status === "ok" ? (
              <Check className="size-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden />
            ) : s.status in PROBLEM ? (
              <CircleSlash className="size-3.5 text-amber-600 dark:text-amber-400" aria-hidden />
            ) : (
              <Wrench className="size-3.5" aria-hidden />
            )}
            <span>{s.label}</span>
            {s.status === "running" && <span className="sr-only">(in progress)</span>}
            {PROBLEM[s.status] && <span>· {PROBLEM[s.status]}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}
