import { useQueryClient } from "@tanstack/react-query";
import { Brain, Undo2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { customerApi, memoryKey } from "../../api/customer";
import type { MemoryChange, MemoryRef } from "../../api/types";

/** V5: under a reply, what it remembered from the customer ("Memory updated · Undo") and what it used. */
export function MemoryNotes({ used, changes }: { used: MemoryRef[]; changes: MemoryChange[] }) {
  if (!used.length && !changes.length) return null;
  return (
    <div className="mt-1.5 space-y-1 px-1 text-xs text-muted-foreground">
      {changes.map((c) => (
        <ChangeNote key={c.id} change={c} />
      ))}
      {used.length > 0 && (
        <details data-testid="memories-used">
          <summary className="cursor-pointer">
            Used {used.length} {used.length === 1 ? "memory" : "memories"}
          </summary>
          <ul className="ml-4 mt-1 list-disc space-y-0.5">
            {used.map((m) => (
              <li key={m.id}>{m.text}</li>
            ))}
          </ul>
          <Link to="/memory" className="underline">
            Manage memory
          </Link>
        </details>
      )}
    </div>
  );
}

function ChangeNote({ change }: { change: MemoryChange }) {
  const qc = useQueryClient();
  const [state, setState] = useState<"idle" | "busy" | "undone" | "error">("idle");
  const undo = async () => {
    setState("busy");
    try {
      await customerApi.undoMemory(change.id);
      setState("undone");
      void qc.invalidateQueries({ queryKey: memoryKey });
      void qc.invalidateQueries({ queryKey: ["messages"] });
    } catch {
      setState("error");
    }
  };
  const what =
    change.change === "forgot"
      ? `Forgot: ${change.text}`
      : change.change === "updated" && change.previous_text
        ? `Memory updated: ${change.text} (was: ${change.previous_text})`
        : `Memory updated: ${change.text}`;
  return (
    <p className="flex flex-wrap items-center gap-1.5" data-testid="memory-change" data-change={change.change}>
      <Brain className="size-3.5" aria-hidden />
      <span>{state === "undone" ? `Undone: ${change.text}` : what}</span>
      {state !== "undone" && (
        <button type="button" className="inline-flex items-center gap-0.5 underline" onClick={() => void undo()} disabled={state === "busy"}>
          <Undo2 className="size-3" aria-hidden /> Undo
        </button>
      )}
      <Link to="/memory" className="underline">
        Manage
      </Link>
      {state === "error" && <span className="text-destructive">Couldn't undo; try the Memory page.</span>}
    </p>
  );
}
