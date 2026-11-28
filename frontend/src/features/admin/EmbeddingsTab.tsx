import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { adminApi } from "../../api/admin";
import { Button } from "../../components/ui/button";
import { Banner, ErrorText } from "./AdminLayout";

const key = ["admin", "embedding-model"] as const;

/** Safe embedding-model switch (§8.4): search keeps using the active model until every document is ready. */
export function EmbeddingsTab() {
  const qc = useQueryClient();
  const status = useQuery({
    queryKey: key,
    queryFn: adminApi.embeddingStatus,
    refetchInterval: (q) => (q.state.data?.target ? 2000 : false),
  });
  const [choice, setChoice] = useState("");
  const onDone = (data: Awaited<ReturnType<typeof adminApi.embeddingStatus>>) => qc.setQueryData(key, data);
  const start = useMutation({ mutationFn: adminApi.startSwitch, onSuccess: onDone });
  const cancel = useMutation({ mutationFn: adminApi.cancelSwitch, onSuccess: onDone });
  const retry = useMutation({ mutationFn: adminApi.retrySwitch, onSuccess: onDone });
  const s = status.data;
  if (!s) return <ErrorText error={status.error} />;
  const others = s.bundled.filter((m) => m !== s.active);
  const p = s.progress;

  return (
    <div className="space-y-4" data-testid="embeddings-tab">
      <div>
        <div className="text-xs text-muted-foreground">Active model (used for search)</div>
        <div className="font-mono text-sm">{s.active ?? "not loaded"}</div>
      </div>

      {s.target && p ? (
        <section className="rounded-lg border p-4" aria-label="Switch progress">
          <p className="text-sm">
            Switching to <span className="font-mono">{s.target}</span>: {p.done} of {p.total} documents ready.
          </p>
          <progress className="mt-2 h-2 w-full" value={p.done} max={Math.max(1, p.total)} aria-label="Documents ready" />
          {!s.target_loaded && <Banner tone="error">The target model couldn't be loaded. Cancel the switch.</Banner>}
          {(p.failed > 0 || p.retrying > 0) && (
            <Banner tone="warning">
              {p.failed + p.retrying} document(s) failed for the new model. The switch waits until they succeed.
            </Banner>
          )}
          <p className="mt-2 text-xs text-muted-foreground">
            Answers keep using the active model until every document is ready; then the switch completes in one step.
          </p>
          <div className="mt-3 flex gap-2">
            {(p.failed > 0 || p.retrying > 0) && (
              <Button type="button" size="sm" variant="outline" disabled={retry.isPending} onClick={() => retry.mutate()}>
                Retry failed documents
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={cancel.isPending}
              onClick={() => window.confirm("Cancel the switch? The new model's index is deleted.") && cancel.mutate()}
            >
              Cancel switch
            </Button>
          </div>
        </section>
      ) : others.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No other embedding model is bundled in this image. Add one to EMBEDDING_MODELS_BUNDLED and rebuild to switch.
        </p>
      ) : (
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-sm">
            <span className="mb-1.5 block font-medium">Switch to</span>
            <select className="h-9 rounded-md border bg-background px-2 text-sm" value={choice} onChange={(e) => setChoice(e.target.value)}>
              <option value="">Choose a model…</option>
              {others.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </label>
          <Button
            type="button"
            disabled={!choice || start.isPending}
            onClick={() =>
              window.confirm(`Re-index every document with ${choice}? Search keeps working meanwhile.`) && start.mutate(choice)
            }
          >
            Start switch
          </Button>
        </div>
      )}
      <ErrorText error={start.error ?? cancel.error ?? retry.error} />
    </div>
  );
}
