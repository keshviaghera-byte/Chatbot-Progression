import type { EvalRunSummary, EvalStatus } from "../../../api/types";
import { cn } from "../../../lib/utils";
import { Badge } from "../fields";
import { fmtDelta } from "./format";

const PHASES: Record<string, string> = {
  queued: "Waiting for the worker",
  starting: "Starting",
  preparing: "Preparing a clean evaluation database",
  indexing: "Indexing the documents",
  rewriting: "Rewriting follow-up questions",
  searching: "Searching",
  answering: "Answering and judging",
  done: "Finished",
};

const STATUS: Record<EvalStatus, { label: string; tone: "good" | "neutral" | "warn" | "bad" | "info" }> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "info" },
  cancelling: { label: "Cancelling", tone: "warn" },
  succeeded: { label: "Done", tone: "good" },
  failed: { label: "Failed", tone: "bad" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

export function RunStatus({ run }: { run: Pick<EvalRunSummary, "status" | "complete"> }) {
  const s = STATUS[run.status];
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

export function ProgressLine({ run }: { run: EvalRunSummary }) {
  const p = run.progress;
  const pct = p.total ? Math.round(((p.done ?? 0) / p.total) * 100) : null;
  return (
    <div className="space-y-1" aria-live="polite">
      <div className="text-xs text-muted-foreground">
        {PHASES[p.phase ?? "queued"] ?? p.phase}
        {p.batches && p.batches > 1 ? ` · batch ${p.batch} of ${p.batches}` : ""}
        {p.total ? ` · ${p.done ?? 0} of ${p.total} cases` : ""}
      </div>
      {pct !== null && (
        <div className="h-1.5 w-full overflow-hidden rounded bg-muted" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
          <div className="h-full bg-primary transition-all" style={{ width: `${pct}%` }} />
        </div>
      )}
    </div>
  );
}

export function DeltaCell({ metric, delta, better, regression }: { metric: string; delta: number; better: boolean; regression?: boolean }) {
  return (
    <span className={cn("tabular-nums", regression ? "font-semibold text-destructive" : delta === 0 ? "text-muted-foreground" : better ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400")}>
      {fmtDelta(metric, delta)}
      {regression && " ▼ regression"}
    </span>
  );
}
