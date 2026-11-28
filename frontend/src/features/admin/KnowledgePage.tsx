import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Pencil, RefreshCw, Replace, Trash2, Upload } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";
import { Link } from "react-router";
import { DOCUMENT_ERRORS, adminApi, formatBytes, uploadWithProgress, warningText } from "../../api/admin";
import type { KnowledgeDocument } from "../../api/types";
import { StatusBadge } from "../../components/StatusBadge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Banner, ErrorText, PageTitle } from "./AdminLayout";

const docsKey = ["admin", "documents"] as const;
const ACCEPT = ".pdf,.txt,.md";
const MAX_MB = 25;

type UploadRow = { name: string; progress: number; error?: string; done?: boolean };

function unfinished(docs: KnowledgeDocument[] | undefined) {
  return !!docs?.some((d) => d.status === "queued" || d.status === "processing");
}

/** Company knowledge base (docs/v2-architecture.md §11.1). */
export function KnowledgePage() {
  const qc = useQueryClient();
  const [filter, setFilter] = useState({ status: "", category: "", q: "" });
  const docs = useQuery({
    queryKey: [...docsKey, filter],
    queryFn: () => adminApi.documents(filter),
    refetchInterval: (q) => (unfinished(q.state.data?.items) ? 3000 : false),
  });
  const items = docs.data?.items ?? [];
  const outdated = items.filter((d) => d.outdated).length;
  const refresh = () => qc.invalidateQueries({ queryKey: docsKey });
  const reindexAll = useMutation({ mutationFn: adminApi.reindexOutdated, onSuccess: refresh });

  return (
    <div>
      <PageTitle title="Knowledge base" description="Company documents the assistant answers from." />
      <Banner tone="warning">
        Customers can read cited excerpts of these documents. Don't upload internal-only material.
      </Banner>
      {docs.isSuccess && items.length === 0 && !filter.q && !filter.status && !filter.category && (
        <Banner>Customers will only get general answers and your support contact until you add documents.</Banner>
      )}
      {outdated > 0 && (
        <Banner tone="warning">
          {outdated} document{outdated > 1 ? "s were" : " was"} indexed with older settings.{" "}
          <Button size="sm" variant="outline" className="ml-2" onClick={() => reindexAll.mutate()} disabled={reindexAll.isPending}>
            <RefreshCw className="size-3.5" /> Re-index all outdated
          </Button>
        </Banner>
      )}
      <UploadDropzone onUploaded={refresh} />

      <div className="mt-6 flex flex-wrap items-end gap-2">
        <Input
          aria-label="Search by title"
          placeholder="Search by title"
          className="w-56"
          value={filter.q}
          onChange={(e) => setFilter((f) => ({ ...f, q: e.target.value }))}
        />
        <select
          aria-label="Filter by status"
          className="h-9 rounded-md border bg-background px-2 text-sm"
          value={filter.status}
          onChange={(e) => setFilter((f) => ({ ...f, status: e.target.value }))}
        >
          <option value="">All statuses</option>
          <option value="queued">Queued</option>
          <option value="processing">Processing</option>
          <option value="indexed">Ready</option>
          <option value="failed">Failed</option>
        </select>
        <Input
          aria-label="Filter by category"
          placeholder="Category"
          className="w-40"
          value={filter.category}
          onChange={(e) => setFilter((f) => ({ ...f, category: e.target.value }))}
        />
      </div>
      <ErrorText error={docs.error} />
      <div className="mt-3 overflow-x-auto rounded-lg border">
        <table className="w-full text-sm" data-testid="kb-table">
          <thead className="bg-muted/60 text-left text-xs text-muted-foreground">
            <tr>
              <th className="px-3 py-2 font-medium">Title</th>
              <th className="px-3 py-2 font-medium">Category</th>
              <th className="px-3 py-2 font-medium">Status</th>
              <th className="px-3 py-2 text-right font-medium">Pages</th>
              <th className="px-3 py-2 text-right font-medium">Chunks</th>
              <th className="px-3 py-2 font-medium">Enabled</th>
              <th className="px-3 py-2 font-medium">Updated</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {items.map((d) => (
              <DocumentRow key={d.id} doc={d} onChanged={refresh} />
            ))}
            {docs.isSuccess && items.length === 0 && (
              <tr>
                <td colSpan={8} className="px-3 py-6 text-center text-muted-foreground">
                  No documents.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function DocumentRow({ doc, onChanged }: { doc: KnowledgeDocument; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(doc.title);
  const [category, setCategory] = useState(doc.category ?? "");
  const replaceInput = useRef<HTMLInputElement>(null);
  const update = useMutation({
    mutationFn: (body: { title?: string; category?: string | null; enabled?: boolean }) =>
      adminApi.updateDocument(doc.id, body),
    onSuccess: () => {
      setEditing(false);
      onChanged();
    },
  });
  const reindex = useMutation({ mutationFn: () => adminApi.reindex(doc.id), onSuccess: onChanged });
  const remove = useMutation({ mutationFn: () => adminApi.deleteDocument(doc.id), onSuccess: onChanged });
  const replace = useMutation({
    mutationFn: (file: File) => uploadWithProgress(`/api/admin/documents/${doc.id}/replace`, file),
    onSuccess: onChanged,
  });
  const warnings = warningText(doc.warnings);
  const error = update.error ?? reindex.error ?? remove.error ?? replace.error;
  const busy = doc.status === "queued" || doc.status === "processing";

  return (
    <tr className="border-t align-top" data-testid="kb-row">
      <td className="px-3 py-2">
        {editing ? (
          <Input aria-label="Title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} className="h-8" />
        ) : (
          <Link to={`/admin/knowledge/${doc.id}`} className="font-medium hover:underline">
            {doc.title}
          </Link>
        )}
        <div className="text-xs text-muted-foreground">
          {doc.filename} · {formatBytes(doc.size_bytes)}
        </div>
        {doc.replaces_document_id && <div className="text-xs text-muted-foreground">New version of a document</div>}
        {warnings.map((w) => (
          <div key={w} className="text-xs text-amber-700 dark:text-amber-300">
            {w}
          </div>
        ))}
        {doc.status === "failed" && doc.error_code && (
          <div className="text-xs text-destructive">{DOCUMENT_ERRORS[doc.error_code] ?? doc.error_code}</div>
        )}
        <ErrorText error={error} />
      </td>
      <td className="px-3 py-2">
        {editing ? (
          <Input aria-label="Category" value={category} maxLength={64} onChange={(e) => setCategory(e.target.value)} className="h-8 w-32" />
        ) : (
          (doc.category ?? <span className="text-muted-foreground">—</span>)
        )}
      </td>
      <td className="px-3 py-2">
        <StatusBadge status={doc.status} stage={doc.stage} errorCode={doc.error_code} indexed={!!doc.indexed_at} outdated={doc.outdated} />
      </td>
      <td className="px-3 py-2 text-right tabular-nums">{doc.page_count ?? "—"}</td>
      <td className="px-3 py-2 text-right tabular-nums">{doc.chunk_count ?? "—"}</td>
      <td className="px-3 py-2">
        <input
          type="checkbox"
          aria-label={`Use ${doc.title} in answers`}
          checked={doc.enabled}
          onChange={(e) => update.mutate({ enabled: e.target.checked })}
          className="size-4 accent-primary"
        />
      </td>
      <td className="whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">{new Date(doc.updated_at).toLocaleString()}</td>
      <td className="px-3 py-2">
        <div className="flex justify-end gap-0.5">
          {editing ? (
            <>
              <Button size="sm" onClick={() => update.mutate({ title: title.trim(), category: category.trim() || null })}>
                Save
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            </>
          ) : (
            <>
              <Button size="icon-sm" variant="ghost" aria-label={`Edit ${doc.title}`} onClick={() => setEditing(true)}>
                <Pencil className="size-3.5" />
              </Button>
              <Button size="icon-sm" variant="ghost" aria-label={`Replace ${doc.title}`} disabled={busy} onClick={() => replaceInput.current?.click()}>
                <Replace className="size-3.5" />
              </Button>
              <input
                ref={replaceInput}
                type="file"
                accept={ACCEPT}
                hidden
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) replace.mutate(file);
                  e.target.value = "";
                }}
              />
              <Button size="icon-sm" variant="ghost" aria-label={`Re-index ${doc.title}`} disabled={busy || reindex.isPending} onClick={() => reindex.mutate()}>
                <RefreshCw className="size-3.5" />
              </Button>
              <a
                href={`/api/admin/documents/${doc.id}/file`}
                aria-label={`Download ${doc.title}`}
                className="inline-flex size-7 items-center justify-center rounded-md hover:bg-accent"
              >
                <Download className="size-3.5" />
              </a>
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={`Delete ${doc.title}`}
                onClick={() => window.confirm(`Delete "${doc.title}"? It will no longer be used in answers.`) && remove.mutate()}
              >
                <Trash2 className="size-3.5" />
              </Button>
            </>
          )}
        </div>
      </td>
    </tr>
  );
}

function UploadDropzone({ onUploaded }: { onUploaded: () => void }) {
  const [rows, setRows] = useState<UploadRow[]>([]);
  const [category, setCategory] = useState("");
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const start = (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      const ext = file.name.toLowerCase().slice(file.name.lastIndexOf("."));
      const local =
        ![".pdf", ".txt", ".md"].includes(ext)
          ? "This file type isn't supported. Please upload a PDF, TXT or MD file."
          : file.size > MAX_MB * 1024 * 1024
            ? `This file is too large. The limit is ${MAX_MB} MB.`
            : null;
      setRows((r) => [...r.filter((row) => row.name !== file.name), { name: file.name, progress: 0, error: local ?? undefined }]);
      if (local) continue;
      uploadWithProgress("/api/admin/documents", file, { category }, (p) =>
        setRows((r) => r.map((row) => (row.name === file.name ? { ...row, progress: p } : row))),
      )
        .then(() => {
          setRows((r) => r.map((row) => (row.name === file.name ? { ...row, progress: 1, done: true } : row)));
          onUploaded();
        })
        .catch((err: unknown) =>
          setRows((r) =>
            r.map((row) => (row.name === file.name ? { ...row, error: err instanceof Error ? err.message : "Upload failed." } : row)),
          ),
        );
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files.length) start(e.dataTransfer.files);
  };

  return (
    <div>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`flex flex-col items-center gap-2 rounded-lg border-2 border-dashed p-6 text-center ${dragging ? "border-primary bg-accent" : ""}`}
      >
        <Upload className="size-6 text-muted-foreground" />
        <p className="text-sm">Drag PDF, TXT or MD files here, or</p>
        <div className="flex flex-wrap items-center justify-center gap-2">
          <Input
            aria-label="Category for new uploads"
            placeholder="Category (optional)"
            className="h-8 w-44"
            value={category}
            maxLength={64}
            onChange={(e) => setCategory(e.target.value)}
          />
          <Button size="sm" onClick={() => input.current?.click()}>
            Choose files
          </Button>
        </div>
        <input
          ref={input}
          data-testid="kb-upload-input"
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          onChange={(e) => {
            if (e.target.files) start(e.target.files);
            e.target.value = "";
          }}
        />
        <p className="text-xs text-muted-foreground">Up to {MAX_MB} MB per file.</p>
      </div>
      {rows.length > 0 && (
        <ul className="mt-2 space-y-1 text-sm" aria-label="Uploads">
          {rows.map((r, i) => (
            <li key={`${r.name}-${i}`} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate">{r.name}</span>
              {r.error ? (
                <span className="text-destructive">{r.error}</span>
              ) : r.done ? (
                <span className="text-muted-foreground">Uploaded, processing…</span>
              ) : (
                <progress className="h-2 w-32" value={r.progress} max={1} aria-label={`Uploading ${r.name}`} />
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
