import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Trash2 } from "lucide-react";
import { Link } from "react-router";
import { DOCUMENT_ERRORS, formatBytes } from "../../api/admin";
import { customerApi } from "../../api/customer";
import type { MyFile } from "../../api/types";
import { Button } from "../../components/ui/button";

const STATUS: Record<MyFile["status"], string> = {
  queued: "Processing…",
  processing: "Processing…",
  indexed: "Ready",
  failed: "Failed",
};

/** Every file the customer attached, across chats (§12.4). Each is still used only in its own chat. */
export function MyFilesPage() {
  const qc = useQueryClient();
  const files = useQuery({
    queryKey: ["my-files"],
    queryFn: customerApi.myFiles,
    refetchInterval: (q) => (q.state.data?.some((f) => f.status === "queued" || f.status === "processing") ? 2000 : false),
  });
  const remove = useMutation({
    mutationFn: (f: MyFile) => customerApi.deleteAttachment(f.conversation_id, f.id),
    onSettled: (_d, _e, f) => {
      void qc.invalidateQueries({ queryKey: ["my-files"] });
      void qc.invalidateQueries({ queryKey: ["attachments", f.conversation_id] });
    },
  });

  return (
    <div className="h-full overflow-y-auto">
      <header className="flex h-12 items-center border-b px-4 md:px-6">
        <h1 className="text-sm font-medium">My files</h1>
      </header>
      <div className="mx-auto max-w-4xl p-4 md:p-6">
        <p className="mb-4 text-sm text-muted-foreground">
          Files you attached to your chats. Each file is used only in its own chat. Deleting a file removes it permanently;
          past answers keep their text.
        </p>
        {files.error && (
          <p role="alert" className="text-sm text-destructive">
            {files.error.message}
          </p>
        )}
        {remove.error && (
          <p role="alert" className="mb-2 text-sm text-destructive">
            {remove.error.message}
          </p>
        )}
        {files.data?.length === 0 && <p className="text-sm text-muted-foreground">You haven't attached any files yet.</p>}
        <ul className="divide-y rounded-md border" data-testid="my-files">
          {files.data?.map((f) => (
            <li key={f.id} className="flex flex-wrap items-center gap-3 p-3 text-sm" data-testid="my-file-row">
              <FileText className="size-5 shrink-0 text-muted-foreground" />
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{f.title}</div>
                <div className="text-xs text-muted-foreground">
                  <Link to={`/c/${f.conversation_id}`} className="underline hover:text-foreground">
                    {f.conversation_title}
                  </Link>{" "}
                  · {formatBytes(f.size_bytes)} · {new Date(f.created_at).toLocaleDateString()}
                </div>
              </div>
              <span className={f.status === "failed" ? "text-destructive" : "text-muted-foreground"} title={f.error_code ? DOCUMENT_ERRORS[f.error_code] : undefined}>
                {STATUS[f.status]}
              </span>
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={`Delete ${f.title}`}
                disabled={remove.isPending}
                onClick={() => window.confirm(`Delete "${f.title}" permanently?`) && remove.mutate(f)}
              >
                <Trash2 className="size-4" />
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
