import { AlertTriangle, CheckCircle2, Clock, Loader2, XCircle } from "lucide-react";
import { DOCUMENT_ERRORS } from "../api/admin";
import type { DocumentStatus } from "../api/types";
import { cn } from "../lib/utils";

const STAGES: Record<string, string> = {
  extracting: "reading",
  cleaning: "cleaning",
  chunking: "splitting",
  embedding: "indexing",
  saving: "saving",
};

/**
 * Document state with an icon and a word, never colour alone (§11.1, §12.2).
 * A failed re-index of a document that still has a live index says so.
 */
export function StatusBadge({
  status,
  stage,
  errorCode,
  indexed,
  outdated,
}: {
  status: DocumentStatus;
  stage?: string | null;
  errorCode?: string | null;
  indexed?: boolean;
  outdated?: boolean;
}) {
  let icon = <Clock className="size-3.5" />;
  let label = "Queued";
  let tone = "bg-muted text-muted-foreground";
  if (status === "processing") {
    icon = <Loader2 className="size-3.5 animate-spin" />;
    label = `Processing${stage ? ` (${STAGES[stage] ?? stage})` : ""}`;
    tone = "bg-accent text-foreground";
  } else if (status === "indexed") {
    icon = outdated ? <AlertTriangle className="size-3.5" /> : <CheckCircle2 className="size-3.5" />;
    label = outdated ? "Outdated" : "Ready";
    tone = outdated
      ? "bg-amber-100 text-amber-950 dark:bg-amber-950 dark:text-amber-100"
      : "bg-emerald-100 text-emerald-950 dark:bg-emerald-950 dark:text-emerald-100";
  } else if (status === "failed") {
    icon = <XCircle className="size-3.5" />;
    label = indexed ? "Re-index failed, previous version in use" : "Failed";
    tone = "bg-destructive-muted text-destructive";
  }
  return (
    <span
      className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium", tone)}
      title={errorCode ? (DOCUMENT_ERRORS[errorCode] ?? errorCode) : undefined}
    >
      {icon}
      {label}
    </span>
  );
}

