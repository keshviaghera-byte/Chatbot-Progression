import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { DOCUMENT_ERRORS, adminApi, formatBytes, warningText } from "../../api/admin";
import { StatusBadge } from "../../components/StatusBadge";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

const PAGE = 10;

/** Document detail with the extracted-text preview (§11.2): exactly what the bot reads, as plain text. */
export function DocumentDetail() {
  const { documentId = "" } = useParams();
  const [tab, setTab] = useState<"pages" | "chunks">("pages");
  const [offset, setOffset] = useState(0);
  const doc = useQuery({
    queryKey: ["admin", "document", documentId],
    queryFn: () => adminApi.document(documentId),
    refetchInterval: (q) => (q.state.data && ["queued", "processing"].includes(q.state.data.status) ? 3000 : false),
  });
  const pages = useQuery({
    queryKey: ["admin", "document", documentId, "pages", offset, doc.data?.indexed_at],
    queryFn: () => adminApi.pages(documentId, offset, PAGE),
    enabled: !!doc.data && tab === "pages",
  });
  const chunks = useQuery({
    queryKey: ["admin", "document", documentId, "chunks", offset, doc.data?.indexed_at],
    queryFn: () => adminApi.chunks(documentId, offset, PAGE),
    enabled: !!doc.data && tab === "chunks",
  });
  const d = doc.data;
  const total = (tab === "pages" ? pages.data?.total : chunks.data?.total) ?? 0;
  const empty = (tab === "pages" ? pages.data?.items.length : chunks.data?.items.length) === 0;

  return (
    <div>
      <Link to="/admin/knowledge" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> Knowledge base
      </Link>
      <ErrorText error={doc.error} />
      {d && (
        <>
          <PageTitle title={d.title} description={`${d.filename} · ${formatBytes(d.size_bytes)} · ${d.media_type}`} />
          <dl className="mb-4 grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
            <div>
              <dt className="text-xs text-muted-foreground">Status</dt>
              <dd>
                <StatusBadge status={d.status} stage={d.stage} errorCode={d.error_code} indexed={!!d.indexed_at} outdated={d.outdated} />
              </dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">Category</dt>
              <dd>{d.category ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">Pages · chunks</dt>
              <dd className="tabular-nums">
                {d.page_count ?? "—"} · {d.chunk_count ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">Used in answers</dt>
              <dd>{d.enabled ? "Yes" : "No (disabled)"}</dd>
            </div>
          </dl>
          {d.error_code && <p className="mb-2 text-sm text-destructive">{DOCUMENT_ERRORS[d.error_code] ?? d.error_code}</p>}
          {warningText(d.warnings).map((w) => (
            <p key={w} className="mb-2 text-sm text-amber-700 dark:text-amber-300">
              {w}
            </p>
          ))}

          <div role="tablist" className="mt-4 flex gap-1 border-b">
            {(["pages", "chunks"] as const).map((t) => (
              <button
                key={t}
                role="tab"
                aria-selected={tab === t}
                onClick={() => {
                  setTab(t);
                  setOffset(0);
                }}
                className={cn(
                  "cursor-pointer border-b-2 px-3 py-2 text-sm",
                  tab === t ? "border-primary font-medium" : "border-transparent text-muted-foreground",
                )}
              >
                {t === "pages" ? "Extracted text" : "Chunks"}
              </button>
            ))}
          </div>
          <div className="mt-3 space-y-3" data-testid="document-preview">
            {empty && <p className="text-sm text-muted-foreground">Nothing extracted yet.</p>}
            {tab === "pages" &&
              pages.data?.items.map((p, i) => (
                <section key={`${p.page_no}-${i}`} className="rounded-md border p-3">
                  <h3 className="mb-1 text-xs font-medium text-muted-foreground">{p.page_no ? `Page ${p.page_no}` : "Text"}</h3>
                  <pre className="whitespace-pre-wrap break-words font-sans text-sm">{p.text}</pre>
                </section>
              ))}
            {tab === "chunks" &&
              chunks.data?.items.map((c) => (
                <section key={`${c.embedding_model}-${c.ordinal}`} className="rounded-md border p-3">
                  <h3 className="mb-1 text-xs font-medium text-muted-foreground">
                    #{c.ordinal + 1}
                    {c.page_start ? ` · p. ${c.page_start}${c.page_end && c.page_end !== c.page_start ? `–${c.page_end}` : ""}` : ""}
                    {c.heading ? ` · ${c.heading}` : ""} · {c.token_count} tokens
                  </h3>
                  <pre className="whitespace-pre-wrap break-words font-sans text-sm">{c.text}</pre>
                </section>
              ))}
          </div>
          {total > PAGE && (
            <div className="mt-3 flex items-center gap-2 text-sm">
              <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </Button>
              <span className="text-muted-foreground">
                {offset + 1}–{Math.min(offset + PAGE, total)} of {total}
              </span>
              <Button size="sm" variant="outline" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
