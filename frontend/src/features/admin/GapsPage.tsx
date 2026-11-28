import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { adminApi } from "../../api/admin";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

/** Unanswered questions (D3): masked, anonymous, grouped. A to-do list for missing documents. */
export function GapsPage() {
  const [status, setStatus] = useState<"open" | "resolved">("open");
  const qc = useQueryClient();
  const gaps = useQuery({ queryKey: ["admin", "gaps", status], queryFn: () => adminApi.gaps(status) });
  const done = () => qc.invalidateQueries({ queryKey: ["admin", "gaps"] });
  const update = useMutation({
    mutationFn: ({ id, s }: { id: string; s: "open" | "resolved" }) => adminApi.updateGap(id, s),
    onSettled: done,
  });
  const remove = useMutation({ mutationFn: adminApi.deleteGap, onSettled: done });

  return (
    <div>
      <PageTitle
        title="Knowledge gaps"
        description="Questions the documents couldn't answer. Emails, phone numbers and similar details are masked, and no names are stored."
      />
      <div role="tablist" className="mb-4 flex gap-1 border-b">
        {(["open", "resolved"] as const).map((s) => (
          <button
            key={s}
            role="tab"
            aria-selected={status === s}
            onClick={() => setStatus(s)}
            className={cn(
              "cursor-pointer border-b-2 px-3 py-2 text-sm capitalize",
              status === s ? "border-primary font-medium" : "border-transparent text-muted-foreground",
            )}
          >
            {s}
          </button>
        ))}
      </div>
      <ErrorText error={gaps.error ?? update.error ?? remove.error} />
      {gaps.data?.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {status === "open" ? "No unanswered questions. Nice." : "Nothing resolved yet."}
        </p>
      )}
      <ul className="space-y-2" data-testid="gaps-list">
        {gaps.data?.map((g) => (
          <li key={g.id} className="flex flex-wrap items-start gap-3 rounded-md border p-3">
            <div className="min-w-0 flex-1">
              <p className="break-words text-sm">{g.question_masked}</p>
              <p className="mt-1 text-xs text-muted-foreground">
                Asked {g.occurrences}× · last {new Date(g.last_seen_at).toLocaleDateString()}
                {g.best_score != null && ` · best match score ${g.best_score.toFixed(2)}`}
              </p>
            </div>
            <div className="flex gap-1">
              <Button
                size="sm"
                variant="outline"
                onClick={() => update.mutate({ id: g.id, s: g.status === "open" ? "resolved" : "open" })}
              >
                {g.status === "open" ? "Mark resolved" : "Reopen"}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => remove.mutate(g.id)}>
                Delete
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
