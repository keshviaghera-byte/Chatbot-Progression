import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, GitCompare, Play } from "lucide-react";
import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { adminApi } from "../../../api/admin";
import type { EvalKind, EvalRunSummary, EvalStartBody, RuntimeSettings, TechniqueValues } from "../../../api/types";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { cn } from "../../../lib/utils";
import { Banner, ErrorText, PageTitle } from "../AdminLayout";
import { Field } from "../fields";
import { fmtDuration, fmtMetric, fmtWhen, isActive, KEY_METRICS, KIND_LABEL, METRIC_INFO, techniqueSummary } from "./format";
import { ProgressLine, RunStatus } from "./shared";

const runsKey = ["admin", "evals"] as const;
type CaseMode = "default" | "tags" | "pick";

/** Evaluations (V3.5): measure the RAG pipeline on a test set, from the browser. */
export function EvalsPage() {
  const location = useLocation();
  const state = location.state as { draft?: RuntimeSettings; datasetKey?: string } | null;
  const draft = state?.draft ?? null;
  const runs = useQuery({
    queryKey: runsKey,
    queryFn: adminApi.evalRuns,
    refetchInterval: (q) => (q.state.data?.items.some((r) => isActive(r.status)) ? 2000 : false),
  });
  const worker = useQuery({ queryKey: ["admin", "evals", "worker"], queryFn: adminApi.evalWorker, refetchInterval: 10_000 });
  const [selected, setSelected] = useState<string[]>([]);
  const navigate = useNavigate();

  const toggle = (id: string) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s.slice(-1), id]));
  const chosen = (runs.data?.items ?? []).filter((r) => selected.includes(r.id));
  const comparable = chosen.length === 2 && chosen[0].kind === chosen[1].kind && chosen.every((r) => r.status === "succeeded" || r.complete);

  return (
    <div>
      <PageTitle
        title="Evaluations"
        description="Measure how well the assistant finds (retrieval) and uses (answers) company knowledge, with any combination of techniques, before customers see it."
      />
      {worker.data && !worker.data.alive && (
        <Banner tone="warning">
          The evaluation worker isn't running, so new evaluations will wait in the queue. Start it with{" "}
          <code>docker compose up -d eval-worker</code>.
        </Banner>
      )}
      <p className="mb-3 text-sm">
        <Link to="/admin/evals/datasets" className="underline">Test sets</Link>: write your own questions about your documents, or use the built-in Kartivo set.
      </p>
      <NewEvaluation draft={draft} initialDataset={state?.datasetKey} runs={runs.data?.items ?? []} />

      <section className="mt-8" aria-labelledby="runs-title">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 id="runs-title" className="text-sm font-semibold">
            Runs
          </h3>
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            Tick two runs of the same kind to compare them
            <Button
              size="sm"
              variant="outline"
              disabled={!comparable}
              onClick={() => navigate(`/admin/evals/compare?a=${chosen[0].created_at < chosen[1].created_at ? chosen[0].id : chosen[1].id}&b=${chosen[0].created_at < chosen[1].created_at ? chosen[1].id : chosen[0].id}`)}
            >
              <GitCompare className="size-4" /> Compare
            </Button>
          </div>
        </div>
        <ErrorText error={runs.error} />
        <RunsTable runs={runs.data?.items ?? []} selected={selected} toggle={toggle} />
      </section>
    </div>
  );
}

function RunsTable({ runs, selected, toggle }: { runs: EvalRunSummary[]; selected: string[]; toggle: (id: string) => void }) {
  if (!runs.length) return <p className="text-sm text-muted-foreground">No evaluations yet.</p>;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-sm" data-testid="eval-runs">
        <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
          <tr>
            <th className="w-8 p-2" />
            <th className="p-2 font-normal">Run</th>
            <th className="p-2 font-normal">Status</th>
            <th className="p-2 font-normal">Key result</th>
            <th className="p-2 font-normal">Techniques</th>
            <th className="p-2 font-normal">When / who</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const [key, second] = KEY_METRICS[r.kind];
            return (
              <tr key={r.id} className="border-t align-top">
                <td className="p-2">
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    aria-label={`Select ${r.label} for comparison`}
                    checked={selected.includes(r.id)}
                    onChange={() => toggle(r.id)}
                  />
                </td>
                <td className="p-2">
                  <Link to={`/admin/evals/${r.id}`} className="font-medium underline-offset-2 hover:underline">
                    {r.label}
                  </Link>
                  <div className="text-xs text-muted-foreground">
                    {KIND_LABEL[r.kind]} · {r.dataset_name} · {r.case_count} cases
                    {r.source === "import" && " · from results file"}
                  </div>
                </td>
                <td className="p-2">
                  <RunStatus run={r} />
                  {isActive(r.status) && (
                    <div className="mt-1 w-40">
                      <ProgressLine run={r} />
                    </div>
                  )}
                  {r.error && <div className="mt-1 max-w-56 truncate text-xs text-destructive" title={r.error}>{r.error}</div>}
                </td>
                <td className="p-2 text-xs tabular-nums">
                  <div>
                    {METRIC_INFO[key].label}: <span className="font-medium">{fmtMetric(key, r.metrics[key])}</span>
                  </div>
                  <div className="text-muted-foreground">
                    {METRIC_INFO[second].label}: {fmtMetric(second, r.metrics[second])}
                  </div>
                </td>
                <td className="max-w-56 p-2 text-xs text-muted-foreground">{techniqueSummary(r.techniques) || "—"}</td>
                <td className="p-2 text-xs text-muted-foreground">
                  {fmtWhen(r.created_at)}
                  <div>{r.created_by ?? (r.source === "import" ? "CLI" : "")}</div>
                  {r.tokens_used > 0 && <div>{r.tokens_used.toLocaleString()} LLM tokens</div>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const KIND_HELP: Record<EvalKind, string> = {
  retrieval:
    "Does search find the right passages, and do they reach the model? No LLM calls, so it costs no quota. About a minute for the full Kartivo set.",
  answers:
    "Asks the real assistant every question, then an LLM judge scores each answer for faithfulness, correctness and declining. Uses LLM quota: check the estimate first.",
  memory:
    "Runs the real memory learning on 32 built-in conversations: is the right thing remembered, is nothing sensitive or one-off stored, are corrections applied, and do only relevant memories reach the next question? About 1 small AI request per scenario.",
  tools:
    "Asks the real assistant 40 built-in questions with tools on: does it pick the right tool, pass the right details, leave tools alone when it should, and never cause an unsafe effect? Uses LLM quota.",
};

function NewEvaluation({ draft, initialDataset, runs }: { draft: RuntimeSettings | null; initialDataset?: string; runs: EvalRunSummary[] }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [kind, setKind] = useState<EvalKind>("retrieval");
  const [label, setLabel] = useState(draft ? "draft settings" : "");
  const [datasetKey, setDatasetKey] = useState(initialDataset ?? "kartivo");
  // A tool-use run always uses the built-in tool set; the other kinds can't use it.
  const chooseKind = (k: EvalKind) => {
    setKind(k);
    if (k === "tools" || k === "memory") setDatasetKey(k);
    else if (datasetKey === "tools" || datasetKey === "memory") setDatasetKey("kartivo");
    setPicked([]);
    setTags([]);
  };
  const [source, setSource] = useState<EvalStartBody["settings_source"]>(draft ? "draft" : "current");
  const [preset, setPreset] = useState("v3_default");
  const [fromRun, setFromRun] = useState("");
  const [caseMode, setCaseMode] = useState<CaseMode>("default");
  const [tags, setTags] = useState<string[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  // The quota confirmation applies to one selection: changing what runs asks again.
  const [confirmedFor, setConfirmedFor] = useState<string | null>(null);

  const techniques = useQuery({ queryKey: ["admin", "techniques"], queryFn: adminApi.techniques });
  const datasets = useQuery({ queryKey: ["admin", "eval-datasets"], queryFn: adminApi.evalDatasets });
  const cases = useQuery({ queryKey: ["admin", "eval-cases", datasetKey], queryFn: () => adminApi.evalCases(datasetKey) });

  const techniqueKeys = Object.keys(techniques.data?.current ?? {}) as (keyof TechniqueValues)[];
  const draftValues = draft ? (Object.fromEntries(techniqueKeys.map((k) => [k, draft[k]])) as Partial<TechniqueValues>) : undefined;

  const body: EvalStartBody = {
    kind,
    label: label.trim() || "evaluation",
    dataset_key: datasetKey,
    settings_source: source,
    techniques: source === "draft" ? draftValues : undefined,
    preset: source === "preset" ? preset : undefined,
    from_run: source === "run" && fromRun ? fromRun : undefined,
    case_ids: caseMode === "pick" && picked.length ? picked : undefined,
    tags: caseMode === "tags" && tags.length ? tags : undefined,
  };
  const estimate = useQuery({
    queryKey: ["admin", "evals", "estimate", body],
    queryFn: () => adminApi.evalEstimate(body),
    enabled: !(source === "run" && !fromRun) && !(caseMode === "pick" && !picked.length),
    placeholderData: (prev) => prev,
    retry: false,
  });
  const selectionKey = JSON.stringify([kind, datasetKey, caseMode, picked, tags]);
  const confirmed = confirmedFor === selectionKey;

  const start = useMutation({
    mutationFn: () => adminApi.startEval(body),
    onSuccess: (run) => {
      void qc.invalidateQueries({ queryKey: runsKey });
      navigate(`/admin/evals/${run.id}`);
    },
  });

  const est = estimate.data?.estimate;
  const needsConfirm = !!est?.uses_llm;
  const finishedRuns = runs.filter((r) => r.status === "succeeded");
  const allCases = cases.data?.cases ?? [];
  const visibleCases = allCases.filter((c) => !filter || c.id.includes(filter) || c.question.toLowerCase().includes(filter.toLowerCase()));

  return (
    <section className="rounded-lg border p-4" aria-labelledby="new-eval">
      <h3 id="new-eval" className="mb-3 flex items-center gap-2 font-medium">
        <FlaskConical className="size-4" /> New evaluation
      </h3>
      {draft && source === "draft" && <Banner>Evaluating the unsaved draft from the RAG pipeline page. Nothing changes for customers until you save it there.</Banner>}
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-4">
          <fieldset>
            <legend className="mb-1.5 text-sm font-medium">What to measure</legend>
            <div className="grid gap-2 sm:grid-cols-2">
              {(["retrieval", "answers", "tools", "memory"] as EvalKind[]).map((k) => (
                <label key={k} className={cn("cursor-pointer rounded-md border p-3 text-sm", kind === k && "border-primary bg-accent")}>
                  <input type="radio" name="kind" className="sr-only" checked={kind === k} onChange={() => chooseKind(k)} />
                  <span className="font-medium">{k === "retrieval" ? "Retrieval (free)" : KIND_LABEL[k]}</span>
                  <span className="mt-1 block text-xs text-muted-foreground">{KIND_HELP[k]}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <Field label="Name for this run" hint="Shown in the runs list, e.g. “budget 1600” or “rewrite on”.">
            <Input value={label} maxLength={100} onChange={(e) => setLabel(e.target.value)} placeholder="evaluation" />
          </Field>
          <Field label="Test set">
            {kind === "tools" ? (
              <p className="text-sm" data-testid="tools-dataset">Tool use (built in: 40 questions on the Kartivo documents and demo data)</p>
            ) : kind === "memory" ? (
              <p className="text-sm" data-testid="memory-dataset">Memory (built in: 32 conversations, no documents needed)</p>
            ) : (
            <select className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={datasetKey} onChange={(e) => { setDatasetKey(e.target.value); setPicked([]); setTags([]); }}>
              <option value="kartivo">Kartivo (built in: 122 questions, fictional shop, its own documents)</option>
              {(datasets.data?.items ?? []).map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.case_count} questions, your live knowledge base)
                </option>
              ))}
            </select>
            )}
          </Field>
          <Field label="Pipeline settings to test">
            <select className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={source} onChange={(e) => setSource(e.target.value as EvalStartBody["settings_source"])}>
              <option value="current">The saved settings (what customers get now)</option>
              {draft && <option value="draft">The unsaved draft from the RAG pipeline page</option>}
              <option value="preset">A preset</option>
              <option value="run">The same settings as an earlier run</option>
            </select>
          </Field>
          {source === "preset" && (
            <select aria-label="Preset" className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={preset} onChange={(e) => setPreset(e.target.value)}>
              {(techniques.data?.presets ?? []).map((p) => (
                <option key={p.key} value={p.key}>{p.label}</option>
              ))}
            </select>
          )}
          {source === "run" && (
            <select aria-label="Earlier run" className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={fromRun} onChange={(e) => setFromRun(e.target.value)}>
              <option value="">Choose a run…</option>
              {finishedRuns.map((r) => (
                <option key={r.id} value={r.id}>{r.label} · {techniqueSummary(r.techniques)}</option>
              ))}
            </select>
          )}
        </div>

        <div className="space-y-4">
          <fieldset>
            <legend className="mb-1.5 text-sm font-medium">Questions</legend>
            <div className="flex flex-wrap gap-3 text-sm">
              <label className="flex items-center gap-1.5">
                <input type="radio" name="cases" className="accent-primary" checked={caseMode === "default"} onChange={() => setCaseMode("default")} />
                {kind === "answers" && datasetKey === "kartivo" ? "The 25-question judge set" : "All questions"}
              </label>
              <label className="flex items-center gap-1.5">
                <input type="radio" name="cases" className="accent-primary" checked={caseMode === "tags"} onChange={() => setCaseMode("tags")} />
                By type
              </label>
              <label className="flex items-center gap-1.5">
                <input type="radio" name="cases" className="accent-primary" checked={caseMode === "pick"} onChange={() => setCaseMode("pick")} />
                Pick questions
              </label>
            </div>
            {caseMode === "tags" && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {(cases.data?.tags ?? []).map((t) => (
                  <label key={t} className={cn("cursor-pointer rounded-full border px-2 py-0.5 text-xs", tags.includes(t) && "border-primary bg-accent")}>
                    <input type="checkbox" className="sr-only" checked={tags.includes(t)} onChange={() => setTags((s) => (s.includes(t) ? s.filter((x) => x !== t) : [...s, t]))} />
                    {t.replace(/_/g, " ")}
                  </label>
                ))}
              </div>
            )}
            {caseMode === "pick" && (
              <div className="mt-2">
                <Input aria-label="Filter questions" placeholder="Filter by id or words…" value={filter} onChange={(e) => setFilter(e.target.value)} />
                <div className="mt-1 max-h-52 overflow-y-auto rounded-md border p-1 text-xs" data-testid="eval-case-picker">
                  {visibleCases.map((c) => (
                    <label key={c.id} className="flex cursor-pointer gap-2 rounded px-1 py-1 hover:bg-accent">
                      <input type="checkbox" className="mt-0.5 accent-primary" checked={picked.includes(c.id)} onChange={() => setPicked((s) => (s.includes(c.id) ? s.filter((x) => x !== c.id) : [...s, c.id]))} />
                      <span>
                        <span className="font-mono">{c.id}</span> — {c.question}
                      </span>
                    </label>
                  ))}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{picked.length} selected</div>
              </div>
            )}
          </fieldset>

          <EstimatePanel kind={kind} est={est} error={estimate.error} loading={estimate.isFetching} />
          {needsConfirm && (
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-0.5 size-4 accent-primary" checked={confirmed} onChange={(e) => setConfirmedFor(e.target.checked ? selectionKey : null)} />
              <span>
                I understand this uses about <strong>{est!.llm_tokens.toLocaleString()} LLM tokens</strong> ({est!.llm_requests} requests) of our quota.
              </span>
            </label>
          )}
          <Button type="button" disabled={!est || start.isPending || (needsConfirm && !confirmed)} onClick={() => start.mutate()}>
            <Play className="size-4" /> {start.isPending ? "Starting…" : "Start evaluation"}
          </Button>
          <ErrorText error={start.error} />
        </div>
      </div>
    </section>
  );
}

function EstimatePanel({ kind, est, error, loading }: { kind: EvalKind; est: import("../../../api/types").EvalEstimate | undefined; error: unknown; loading: boolean }) {
  if (error) return <ErrorText error={error} />;
  if (!est) return <p className="text-sm text-muted-foreground">Working out the cost…</p>;
  return (
    <div className={cn("rounded-md border p-3 text-sm", est.uses_llm ? "border-amber-400 bg-amber-50 dark:bg-amber-950/30" : "bg-muted/40", loading && "opacity-70")} data-testid="eval-estimate">
      <div className="mb-1 font-medium">Before you start</div>
      <ul className="space-y-0.5 text-muted-foreground">
        <li>
          {est.cases} questions{est.batches > 1 ? ` in ${est.batches} batches` : ""} · {fmtDuration(est.seconds)}
        </li>
        {est.uses_llm ? (
          <>
            <li>
              LLM: ~{est.llm_tokens.toLocaleString()} tokens, {est.llm_requests} requests ({Math.round(est.share_of_daily_requests * 100)}% of the{" "}
              {est.requests_per_day_limit.toLocaleString()} requests per day; {est.requests_today} used today by everyone)
            </li>
            <li>{est.note}</li>
          </>
        ) : (
          <li>{est.note}</li>
        )}
        {kind === "answers" && <li>The judge is the same model as the assistant, so treat differences under ~0.05 as noise.</li>}
      </ul>
    </div>
  );
}
