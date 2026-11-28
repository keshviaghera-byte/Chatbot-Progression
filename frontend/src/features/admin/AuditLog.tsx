import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { adminApi } from "../../api/admin";
import { Button } from "../../components/ui/button";
import { ErrorText, PageTitle } from "./AdminLayout";

const ACTIONS = [
  "settings.update",
  "user.role_change",
  "user.disable",
  "user.enable",
  "document.upload",
  "document.update",
  "document.delete",
  "document.replace",
  "document.reindex",
  "documents.reindex_outdated",
  "gap.resolve",
  "gap.delete",
  "admin.created_cli",
  "admin.env_sync",
];

/** Who changed what (§11.7). Read-only; long texts are recorded as "changed", not their contents. */
export function AuditLog() {
  const [action, setAction] = useState("");
  const audit = useInfiniteQuery({
    queryKey: ["admin", "audit", action],
    queryFn: ({ pageParam }) => adminApi.audit({ action: action || undefined, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = audit.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div>
      <PageTitle title="Audit log" description="Every admin change, newest first." />
      <label className="mb-4 flex items-center gap-2 text-sm">
        <span className="text-muted-foreground">Action</span>
        <select className="h-9 rounded-md border bg-background px-2" value={action} onChange={(e) => setAction(e.target.value)}>
          <option value="">All</option>
          {ACTIONS.map((a) => (
            <option key={a} value={a}>
              {a}
            </option>
          ))}
        </select>
      </label>
      <ErrorText error={audit.error} />
      <ul className="divide-y rounded-md border" data-testid="audit-list">
        {rows.map((e) => (
          <li key={e.id} className="p-3 text-sm">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className="font-mono text-xs">{e.action}</span>
              <span className="text-muted-foreground">{e.actor_email ?? "system"}</span>
              <span className="ml-auto text-xs text-muted-foreground">{new Date(e.created_at).toLocaleString()}</span>
            </div>
            {Object.keys(e.details).length > 0 && (
              <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words rounded bg-muted/50 p-2 text-xs">
                {JSON.stringify(e.details, null, 2)}
              </pre>
            )}
          </li>
        ))}
        {!audit.isLoading && rows.length === 0 && <li className="p-6 text-center text-sm text-muted-foreground">No events.</li>}
      </ul>
      {audit.hasNextPage && (
        <Button className="mt-3" variant="outline" size="sm" disabled={audit.isFetchingNextPage} onClick={() => audit.fetchNextPage()}>
          Load more
        </Button>
      )}
    </div>
  );
}
