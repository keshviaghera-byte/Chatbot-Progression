import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Download, FlaskConical, Pencil, Plus, Search, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { adminApi } from "../../../api/admin";
import { ApiError } from "../../../api/client";
import type { EvalCaseRecord, EvalDatasetDetail } from "../../../api/types";
import { Button } from "../../../components/ui/button";
import { Input, Textarea } from "../../../components/ui/input";
import { cn } from "../../../lib/utils";
import { Banner, ErrorText, PageTitle } from "../AdminLayout";
import { Badge, Field, Toggle } from "../fields";

const EMPTY: EvalCaseRecord = { key: "", question: "", answerable: true, expected_sources: [], evidence: [], expected_facts: [], tags: [], history: [] };
const lines = (s: string) => s.split("\n").map((l) => l.trim()).filter(Boolean);

/** One admin-made test set: its questions, their answer keys, and what's wrong with them right now. */
export function EvalDatasetPage() {
  const { datasetId = "" } = useParams();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const key = ["admin", "eval-dataset", datasetId];
  const ds = useQuery({ queryKey: key, queryFn: () => adminApi.evalDataset(datasetId) });
  const [editing, setEditing] = useState<{ original: string | null; value: EvalCaseRecord } | null>(null);
  const [importing, setImporting] = useState(false);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: key });
    void qc.invalidateQueries({ queryKey: ["admin", "eval-datasets"] });
  };
  const remove = useMutation({ mutationFn: (k: string) => adminApi.deleteEvalCase(datasetId, k), onSuccess: refresh });
  const removeSet = useMutation({
    mutationFn: () => adminApi.deleteEvalDataset(datasetId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["admin", "eval-datasets"] });
      navigate("/admin/evals/datasets");
    },
  });

  if (!ds.data) return <ErrorText error={ds.error} />;
  const d = ds.data;
  const problemCount = Object.values(d.problems).reduce((a, p) => a + p.length, 0);

  return (
    <div>
      <Link to="/admin/evals/datasets" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> Test sets
      </Link>
      <PageTitle title={d.name} description={d.description || `${d.cases.length} questions`} />
      <div className="mb-4 flex flex-wrap gap-2">
        <Button size="sm" onClick={() => setEditing({ original: null, value: { ...EMPTY } })}>
          <Plus className="size-4" /> Add question
        </Button>
        <Button size="sm" variant="outline" onClick={() => setImporting((v) => !v)}>
          <Upload className="size-4" /> Import YAML
        </Button>
        <a className="inline-flex h-8 items-center gap-2 rounded-md border px-3 text-xs font-medium hover:bg-accent" href={`/api/admin/eval-datasets/${d.id}/export`}>
          <Download className="size-4" /> Export YAML
        </a>
        <Button size="sm" variant="outline" disabled={!d.cases.length || problemCount > 0} onClick={() => navigate("/admin/evals", { state: { datasetKey: d.id } })}>
          <FlaskConical className="size-4" /> Evaluate with this set
        </Button>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={() => window.confirm(`Delete the test set “${d.name}” and its ${d.cases.length} questions?`) && removeSet.mutate()}>
          <Trash2 className="size-4" /> Delete set
        </Button>
      </div>
      <ErrorText error={remove.error ?? removeSet.error} />
      {!d.documents.length && <Banner tone="warning">The knowledge base has no indexed documents yet: add documents before writing questions about them.</Banner>}
      {problemCount > 0 && (
        <Banner tone="warning">
          {problemCount} problem{problemCount > 1 ? "s" : ""} to fix before this set can run (marked below). Usually an evidence quote that isn't in the chosen
          document word for word, or a document that was renamed or removed.
        </Banner>
      )}
      {importing && <ImportBox datasetId={d.id} onDone={() => { setImporting(false); refresh(); }} />}
      {editing && (
        <CaseEditor
          dataset={d}
          original={editing.original}
          initial={editing.value}
          onDone={() => { setEditing(null); refresh(); }}
          onCancel={() => setEditing(null)}
        />
      )}
      <ul className="divide-y rounded-lg border" data-testid="eval-dataset-cases">
        {d.cases.map((c) => {
          const problems = d.problems[c.key] ?? [];
          return (
            <li key={c.key} className="p-3">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-xs">{c.key}</span>
                    {!c.answerable && <Badge>unanswerable</Badge>}
                    {c.tags.map((t) => <Badge key={t} tone="info">{t.replace(/_/g, " ")}</Badge>)}
                    {problems.length > 0 && <Badge tone="bad"><AlertTriangle className="size-3" /> {problems.length}</Badge>}
                  </div>
                  <p className="mt-1 text-sm">{c.question}</p>
                  <p className="text-xs text-muted-foreground">
                    {c.answerable ? `Answer in: ${c.expected_sources.join(", ") || "—"} · ${c.evidence.length} evidence quote(s) · ${c.expected_facts.length} expected fact(s)` : "Should be declined"}
                  </p>
                  {problems.map((p) => <p key={p} className="text-xs text-destructive">{p}</p>)}
                </div>
                <div className="flex shrink-0 gap-1">
                  <Button size="icon-sm" variant="ghost" aria-label={`Edit ${c.key}`} onClick={() => setEditing({ original: c.key, value: c })}><Pencil className="size-4" /></Button>
                  <Button size="icon-sm" variant="ghost" aria-label={`Delete ${c.key}`} onClick={() => window.confirm(`Delete “${c.key}”?`) && remove.mutate(c.key)}><Trash2 className="size-4" /></Button>
                </div>
              </div>
            </li>
          );
        })}
        {!d.cases.length && <li className="p-3 text-sm text-muted-foreground">No questions yet. Add the questions customers ask most, and a few the documents can't answer.</li>}
      </ul>
    </div>
  );
}

function CaseEditor({
  dataset,
  original,
  initial,
  onDone,
  onCancel,
}: {
  dataset: EvalDatasetDetail;
  original: string | null;
  initial: EvalCaseRecord;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [v, setV] = useState<EvalCaseRecord>(initial);
  const [evidence, setEvidence] = useState(initial.evidence.join("\n"));
  const [facts, setFacts] = useState(initial.expected_facts.join("\n"));
  const set = <K extends keyof EvalCaseRecord>(k: K, value: EvalCaseRecord[K]) => setV((x) => ({ ...x, [k]: value }));
  const body = (): EvalCaseRecord => ({ ...v, evidence: lines(evidence), expected_facts: lines(facts) });
  const save = useMutation({
    mutationFn: () => (original === null ? adminApi.addEvalCase(dataset.id, body()) : adminApi.updateEvalCase(dataset.id, original, body())),
    onSuccess: onDone,
  });
  const search = useMutation({ mutationFn: () => adminApi.search(v.question) });
  const fieldError =
    save.error instanceof ApiError && save.error.code === "validation_error"
      ? ((save.error.details as unknown as { loc: string[]; msg: string }[] | undefined) ?? [])
          .map((e) => `${e.loc[e.loc.length - 1]}: ${e.msg.replace(/^Value error, /, "")}`)
          .join(" · ") || save.error.message
      : null;

  const takeHit = (title: string, text: string) => {
    if (!v.expected_sources.includes(title)) set("expected_sources", [...v.expected_sources, title]);
    // A short quote is enough: the first sentence of the passage, which admins can shorten further.
    const sentence = text.replace(/\s+/g, " ").split(/(?<=[.!?])\s/)[0].slice(0, 200);
    setEvidence((e) => (e ? `${e}\n${sentence}` : sentence));
  };

  return (
    <section className="mb-4 space-y-3 rounded-lg border border-primary/40 p-4" aria-label="Question editor">
      <h3 className="font-medium">{original === null ? "New question" : `Edit ${original}`}</h3>
      <div className="grid gap-3 sm:grid-cols-[14rem_1fr]">
        <Field label="Id" hint="lowercase-with-dashes">
          <Input value={v.key} maxLength={64} onChange={(e) => set("key", e.target.value)} placeholder="refund-window-shoes" />
        </Field>
        <Field label="Question (as a customer would ask it)">
          <Input value={v.question} maxLength={2000} onChange={(e) => set("question", e.target.value)} />
        </Field>
      </div>
      <Toggle
        label="The documents answer this question"
        hint="Off for questions the assistant should decline (not in the documents, or asking it to break its rules)."
        checked={v.answerable}
        onChange={(x) => set("answerable", x)}
      />
      {v.answerable && (
        <>
          <div className="rounded-md bg-muted/40 p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-sm font-medium">Find the answer in your documents</span>
              <Button size="sm" variant="outline" disabled={!v.question.trim() || search.isPending} onClick={() => search.mutate()}>
                <Search className="size-4" /> Search
              </Button>
            </div>
            <ErrorText error={search.error} />
            {search.data && (
              <ul className="max-h-64 space-y-1 overflow-y-auto text-xs">
                {search.data.hits.map((h) => (
                  <li key={`${h.title}-${h.rank}`} className="rounded border bg-background p-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">{h.rank}. {h.title}</span>
                      <Button size="sm" variant="ghost" onClick={() => takeHit(h.title, h.text)}>Use this passage</Button>
                    </div>
                    <p className="line-clamp-3 text-muted-foreground">{h.text}</p>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <fieldset>
            <legend className="mb-1 text-sm font-medium">Documents that contain the answer</legend>
            <div className="flex flex-wrap gap-1.5">
              {dataset.documents.map((t) => (
                <label key={t} className={cn("cursor-pointer rounded-full border px-2 py-0.5 text-xs", v.expected_sources.includes(t) && "border-primary bg-accent")}>
                  <input type="checkbox" className="sr-only" checked={v.expected_sources.includes(t)} onChange={() => set("expected_sources", v.expected_sources.includes(t) ? v.expected_sources.filter((x) => x !== t) : [...v.expected_sources, t])} />
                  {t}
                </label>
              ))}
            </div>
          </fieldset>
          <Field label="Evidence quotes (one per line)" hint="Short phrases copied word for word from those documents; a retrieved passage counts as right when it contains one.">
            <Textarea rows={3} value={evidence} onChange={(e) => setEvidence(e.target.value)} />
          </Field>
        </>
      )}
      <Field label="Expected facts (one per line)" hint="What a correct answer must say, e.g. “30 days”, “free return pickup”. The LLM judge checks each one.">
        <Textarea rows={3} value={facts} onChange={(e) => setFacts(e.target.value)} />
      </Field>
      <fieldset>
        <legend className="mb-1 text-sm font-medium">Type of question</legend>
        <div className="flex flex-wrap gap-1.5">
          {dataset.tags.map((t) => (
            <label key={t} className={cn("cursor-pointer rounded-full border px-2 py-0.5 text-xs", v.tags.includes(t) && "border-primary bg-accent")}>
              <input type="checkbox" className="sr-only" checked={v.tags.includes(t)} onChange={() => set("tags", v.tags.includes(t) ? v.tags.filter((x) => x !== t) : [...v.tags, t])} />
              {t.replace(/_/g, " ")}
            </label>
          ))}
        </div>
      </fieldset>
      <details>
        <summary className="cursor-pointer text-sm font-medium">Earlier messages (for a follow-up question)</summary>
        <div className="mt-2 space-y-2">
          {v.history.map((t, i) => (
            <div key={i} className="flex gap-2">
              <select aria-label="Role" className="h-9 rounded-md border bg-background px-2 text-sm" value={t.role} onChange={(e) => set("history", v.history.map((x, j) => (j === i ? { ...x, role: e.target.value as "user" | "assistant" } : x)))}>
                <option value="user">Customer</option>
                <option value="assistant">Assistant</option>
              </select>
              <Input aria-label="Message" value={t.content} onChange={(e) => set("history", v.history.map((x, j) => (j === i ? { ...x, content: e.target.value } : x)))} />
              <Button size="icon" variant="ghost" aria-label="Remove message" onClick={() => set("history", v.history.filter((_, j) => j !== i))}><Trash2 className="size-4" /></Button>
            </div>
          ))}
          <Button size="sm" variant="outline" onClick={() => set("history", [...v.history, { role: v.history.length % 2 ? "assistant" : "user", content: "" }])}>
            <Plus className="size-4" /> Add an earlier message
          </Button>
        </div>
      </details>
      <div className="flex gap-2">
        <Button disabled={!v.key || !v.question || save.isPending} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Save question"}</Button>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
      {fieldError ? <p className="text-sm text-destructive">{fieldError}</p> : <ErrorText error={save.error} />}
      <p className="text-xs text-muted-foreground">After saving, the question is checked against the documents; any problem appears in the list below.</p>
    </section>
  );
}

function ImportBox({ datasetId, onDone }: { datasetId: string; onDone: () => void }) {
  const [text, setText] = useState("");
  const [replace, setReplace] = useState(false);
  const run = useMutation({ mutationFn: () => adminApi.importEvalDataset(datasetId, text, replace), onSuccess: onDone });
  const problems = run.error instanceof ApiError ? ((run.error.details?.problems as string[]) ?? []) : [];
  return (
    <section className="mb-4 space-y-2 rounded-lg border p-4" aria-label="Import questions">
      <p className="text-sm">Paste YAML in the Kartivo format (a <code>cases:</code> list with id, question, answerable, expected_sources, evidence, expected_facts, tags, history), or choose a file.</p>
      <input
        type="file"
        accept=".yaml,.yml,text/yaml"
        className="text-sm"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          if (f) setText(await f.text());
        }}
      />
      <Textarea rows={8} value={text} onChange={(e) => setText(e.target.value)} className="font-mono text-xs" aria-label="YAML" />
      <Toggle label="Replace all questions (otherwise add, and update the ones with the same id)" checked={replace} onChange={setReplace} />
      <Button size="sm" disabled={!text.trim() || run.isPending} onClick={() => run.mutate()}>Import</Button>
      <ErrorText error={run.error} />
      {problems.map((p) => <p key={p} className="text-xs text-destructive">{p}</p>)}
    </section>
  );
}
