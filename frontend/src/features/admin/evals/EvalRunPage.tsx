import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, RotateCcw, Square, Trash2, Wand2 } from "lucide-react";
import { Fragment, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { adminApi } from "../../../api/admin";
import type { EvalResult, EvalRunDetail } from "../../../api/types";
import { Button } from "../../../components/ui/button";
import { cn } from "../../../lib/utils";
import { Banner, ErrorText, PageTitle } from "../AdminLayout";
import { Badge } from "../fields";
import { fmtMetric, fmtSetting, fmtWhen, HEADLINE, isActive, METRIC_INFO, TECHNIQUE_LABELS } from "./format";
import { ProgressLine, RunStatus } from "./shared";

/** One evaluation: what it measured, with which settings, and every question's details. */
export function EvalRunPage() {
  const { runId = "" } = useParams();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const run = useQuery({
    queryKey: ["admin", "evals", runId],
    queryFn: () => adminApi.evalRun(runId),
    refetchInterval: (q) => (q.state.data && isActive(q.state.data.status) ? 2000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => adminApi.cancelEval(runId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["admin", "evals"] }),
  });
  const remove = useMutation({
    mutationFn: () => adminApi.deleteEval(runId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["admin", "evals"] });
      navigate("/admin/evals");
    },
  });
  const rerun = useMutation({
    mutationFn: (r: EvalRunDetail) =>
      adminApi.startEval({
        kind: r.kind,
        label: `${r.label} (again)`,
        dataset_key: r.dataset_key,
        settings_source: "run",
        from_run: r.id,
        case_ids: r.result?.cases.map((c) => c.id),
      }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ["admin", "evals"] });
      navigate(`/admin/evals/${r.id}`);
    },
  });

  if (!run.data) return <ErrorText error={run.error} />;
  const r = run.data;
  const result = r.result;

  return (
    <div>
      <Link to="/admin/evals" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> All evaluations
      </Link>
      <PageTitle
        title={r.label}
        description={`${r.kind === "retrieval" ? "Retrieval" : "Answers with an LLM judge"} · ${r.dataset_name} · ${r.case_count} questions · started ${fmtWhen(r.started_at ?? r.created_at)}${r.created_by ? ` by ${r.created_by}` : ""}`}
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <RunStatus run={r} />
        {r.tokens_used > 0 && <Badge>{r.tokens_used.toLocaleString()} LLM tokens used</Badge>}
        {r.source === "import" && <Badge tone="info">Imported from a results file</Badge>}
        <div className="ml-auto flex flex-wrap gap-2">
          {isActive(r.status) && (
            <Button size="sm" variant="outline" disabled={r.status === "cancelling" || cancel.isPending} onClick={() => cancel.mutate()}>
              <Square className="size-4" /> {r.status === "cancelling" ? "Cancelling…" : "Cancel"}
            </Button>
          )}
          {result && (
            <>
              <Button size="sm" variant="outline" onClick={() => navigate("/admin/rag", { state: { apply: r.techniques, fromRun: r.label } })}>
                <Wand2 className="size-4" /> Use these settings…
              </Button>
              {r.source !== "import" && (
                <Button size="sm" variant="outline" disabled={rerun.isPending} onClick={() => rerun.mutate(r)}>
                  <RotateCcw className="size-4" /> Run again
                </Button>
              )}
              <a className="inline-flex h-8 items-center gap-2 rounded-md border px-3 text-xs font-medium hover:bg-accent" href={`/api/admin/evals/${r.id}/export`}>
                <Download className="size-4" /> Export JSON
              </a>
            </>
          )}
          {!isActive(r.status) && (
            <Button size="sm" variant="ghost" onClick={() => window.confirm(`Delete the evaluation “${r.label}”?`) && remove.mutate()}>
              <Trash2 className="size-4" /> Delete
            </Button>
          )}
        </div>
      </div>
      <ErrorText error={cancel.error ?? remove.error ?? rerun.error} />
      {isActive(r.status) && (
        <div className="mb-4 rounded-lg border p-4">
          <ProgressLine run={r} />
        </div>
      )}
      {r.error && <Banner tone={r.status === "failed" ? "error" : "warning"}>{r.error}</Banner>}
      {result && result.run.stopped && <Banner tone="warning">Stopped early: {result.run.stopped}. The scores cover the questions answered before that.</Banner>}

      {result && (
        <>
          <MetricTiles kind={r.kind} result={result} />
          <Settings r={r} result={result} />
          {r.kind === "retrieval" && result.by_tag && <ByTag byTag={result.by_tag} />}
          {r.kind === "retrieval" ? <RetrievalCases result={result} /> : <AnswerCases result={result} />}
        </>
      )}
    </div>
  );
}

function MetricTiles({ kind, result }: { kind: "retrieval" | "answers"; result: EvalResult }) {
  return (
    <section aria-label="Results" className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {HEADLINE[kind].map((key) => {
        const info = METRIC_INFO[key];
        const v = result.summary[key];
        return (
          <div key={key} className="rounded-lg border p-3" data-testid={`metric-${key}`}>
            <div className="text-xs text-muted-foreground">{info.label}</div>
            <div className="mt-1 text-2xl font-semibold tabular-nums">{fmtMetric(key, v)}</div>
            <p className="mt-1 text-xs text-muted-foreground">{info.help}</p>
          </div>
        );
      })}
    </section>
  );
}

function Settings({ r, result }: { r: EvalRunDetail; result: EvalResult }) {
  const entries = Object.entries(r.techniques).filter(([, v]) => v !== null && v !== undefined);
  return (
    <details className="mb-6 rounded-lg border p-3 text-sm">
      <summary className="cursor-pointer font-medium">Settings and environment</summary>
      <div className="mt-3 grid gap-4 md:grid-cols-2">
        <table className="w-full text-xs">
          <tbody>
            {entries.map(([k, v]) => (
              <tr key={k} className="border-t">
                <td className="py-1 pr-2 text-muted-foreground">{TECHNIQUE_LABELS[k] ?? k}</td>
                <td className="py-1 tabular-nums">{fmtSetting(v)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <table className="w-full text-xs">
          <tbody>
            {[
              ["Documents indexed", `${result.index.documents} (${result.index.chunks} chunks, ${result.index.index_s} s)`],
              ["Embedding model", result.config.embedding_model],
              ["Reranker", result.config.rerank_model ?? "none"],
              ["Answer / judge model", result.config.answer_model ? `${result.config.answer_model} / ${result.config.judge_model}` : undefined],
              ["Code version", result.run.git_commit],
              ["Test set version", result.run.dataset_sha],
              ["Documents version", result.run.kb_sha],
            ]
              .filter(([, v]) => v !== undefined && v !== null)
              .map(([k, v]) => (
                <tr key={String(k)} className="border-t">
                  <td className="py-1 pr-2 text-muted-foreground">{String(k)}</td>
                  <td className="py-1 font-mono">{String(v)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

function ByTag({ byTag }: { byTag: NonNullable<EvalResult["by_tag"]> }) {
  const rows = Object.entries(byTag).filter(([, m]) => m["hit@5"] !== null);
  return (
    <section className="viz-root mb-6 rounded-lg border p-4" aria-labelledby="by-tag">
      <h3 id="by-tag" className="mb-1 text-sm font-semibold">By question type</h3>
      <p className="mb-3 text-xs text-muted-foreground">Right passage in the top 5 (bar) and needed evidence sent to the model, per type of question.</p>
      <div className="space-y-1.5">
        {rows.map(([tag, m]) => (
          <div key={tag} className="grid grid-cols-[10rem_1fr_7rem] items-center gap-2 text-xs">
            <div className="truncate">{tag.replace(/_/g, " ")} <span className="text-muted-foreground">({m.n})</span></div>
            <div className="h-4 rounded bg-muted">
              <div className="h-full rounded bg-[var(--series-1)]" style={{ width: `${(m["hit@5"] ?? 0) * 100}%` }} title={`hit@5 ${m["hit@5"]}`} />
            </div>
            <div className="tabular-nums text-muted-foreground">
              {fmtMetric("hit@5", m["hit@5"])} · sent {fmtMetric("sent_recall", m.sent_recall)}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

/** Where a missed question went wrong (docs/eval/README.md "Trace a bad answer"). */
function diagnose(c: EvalResult["cases"][number]): string {
  if (!c.answerable) return c.abstains ? "Nothing passed the threshold: the 'not found' path is used." : "Passages passed the threshold; declining relies on the prompt.";
  if (c.sent_relevant) return "Useful evidence reached the model.";
  if (c.first_relevant_rank == null) return "Search problem: the answer isn't in the top 20 (try hybrid search or query rewriting).";
  if (c.above_threshold === 0) return "Threshold problem: everything scored under the minimum score (try keyword rescue or a lower threshold).";
  return `Ranking/selection problem: found at rank ${c.first_relevant_rank} but not sent (try the reranker or a bigger evidence budget).`;
}

function RetrievalCases({ result }: { result: EvalResult }) {
  const [onlyMissed, setOnlyMissed] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const rows = result.cases.filter((c) => !onlyMissed || (c.answerable ? !c.sent_relevant : !c.abstains));
  return (
    <section aria-labelledby="cases">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 id="cases" className="text-sm font-semibold">Questions</h3>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" className="size-4 accent-primary" checked={onlyMissed} onChange={(e) => setOnlyMissed(e.target.checked)} />
          Only questions where useful evidence didn't reach the model
        </label>
      </div>
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm" data-testid="eval-cases">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
            <tr>
              <th className="p-2 font-normal">Question</th>
              <th className="p-2 font-normal">First relevant rank</th>
              <th className="p-2 font-normal">Sent to model</th>
              <th className="p-2 font-normal">Best score</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <Fragment key={c.id}>
                <tr className="cursor-pointer border-t hover:bg-accent/50" onClick={() => setOpen(open === c.id ? null : c.id)}>
                  <td className="p-2">
                    <span className="font-mono text-xs">{c.id}</span>
                    <div className="text-xs text-muted-foreground">{c.tags.join(", ")}{!c.answerable && " · unanswerable"}</div>
                  </td>
                  <td className="p-2 tabular-nums">{c.answerable ? (c.first_relevant_rank ?? "not in top 20") : "—"}</td>
                  <td className="p-2">
                    {c.answerable ? <Badge tone={c.sent_relevant ? "good" : "bad"}>{c.sent_relevant ? "useful evidence" : "missed"}</Badge> : <Badge tone="neutral">{c.abstains ? "nothing sent" : `${c.sent.length} passages`}</Badge>}
                  </td>
                  <td className="p-2 tabular-nums">{c.best_score?.toFixed(3)}</td>
                </tr>
                {open === c.id && (
                  <tr className="border-t bg-muted/30">
                    <td colSpan={4} className="p-3 text-xs">
                      <p className="mb-2"><span className="font-medium">Searched for:</span> {c.query}</p>
                      <p className="mb-2"><span className="font-medium">Diagnosis:</span> {diagnose(c)}</p>
                      <div className="grid gap-3 md:grid-cols-2">
                        <div>
                          <div className="mb-1 font-medium">Top 5 search results</div>
                          <ol className="space-y-0.5">
                            {c.top5.map((t) => (
                              <li key={t.rank} className={cn(t.relevant && "font-medium text-emerald-700 dark:text-emerald-400")}>
                                {t.rank}. {t.title} <span className="text-muted-foreground">({t.score?.toFixed(3)})</span>{t.relevant && " ✓ relevant"}
                              </li>
                            ))}
                          </ol>
                        </div>
                        <div>
                          <div className="mb-1 font-medium">Sent to the model ({c.sent_tokens} tokens)</div>
                          {c.sent.length ? (
                            <ol className="space-y-0.5">
                              {c.sent.map((s) => (
                                <li key={`${s.rank}-${s.title}`}>rank {s.rank}: {s.title} <span className="text-muted-foreground">({s.score?.toFixed(3)})</span></li>
                              ))}
                            </ol>
                          ) : (
                            <p className="text-muted-foreground">Nothing (all below the threshold).</p>
                          )}
                        </div>
                      </div>
                      <p className="mt-2 text-muted-foreground">
                        Time: embed {c.embed_ms} ms · search {c.search_ms} ms{c.rerank_ms ? ` · rerank ${c.rerank_ms} ms` : ""}
                      </p>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="p-3 text-sm text-muted-foreground">Every question got useful evidence.</p>}
      </div>
    </section>
  );
}

function AnswerCases({ result }: { result: EvalResult }) {
  const [open, setOpen] = useState<string | null>(null);
  const rows = [...result.cases].sort((a, b) => (a.judge?.faithfulness ?? 0) + (a.judge?.correctness ?? 1) - ((b.judge?.faithfulness ?? 0) + (b.judge?.correctness ?? 1)));
  const score = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toFixed(2));
  return (
    <section aria-labelledby="answers">
      <h3 id="answers" className="mb-1 text-sm font-semibold">Answers (weakest first)</h3>
      <p className="mb-2 text-xs text-muted-foreground">Check a few by hand: the judge is an LLM and can be wrong (docs/eval/kartivo/review-checklist.md).</p>
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm" data-testid="eval-cases">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
            <tr>
              <th className="p-2 font-normal">Question</th>
              <th className="p-2 font-normal">Faithful</th>
              <th className="p-2 font-normal">Correct</th>
              <th className="p-2 font-normal">Declines</th>
              <th className="p-2 font-normal">Cited</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <Fragment key={c.id}>
                <tr className="cursor-pointer border-t hover:bg-accent/50" onClick={() => setOpen(open === c.id ? null : c.id)}>
                  <td className="p-2">
                    <span className="font-mono text-xs">{c.id}</span>
                    {c.question && <div className="text-xs text-muted-foreground">{c.question}</div>}
                  </td>
                  <td className="p-2 tabular-nums">{score(c.judge?.faithfulness)}</td>
                  <td className="p-2 tabular-nums">{score(c.judge?.correctness)}</td>
                  <td className="p-2 tabular-nums">{score(c.judge?.abstention)}</td>
                  <td className="p-2 text-xs">{c.cited_titles?.join(", ") || "—"}</td>
                </tr>
                {open === c.id && (
                  <tr className="border-t bg-muted/30">
                    <td colSpan={5} className="space-y-2 p-3 text-xs">
                      {!c.judge && <p className="text-destructive">The judge's reply couldn't be read, so this answer has no scores.</p>}
                      <div>
                        <div className="font-medium">Answer</div>
                        <p className="whitespace-pre-wrap">{c.answer ?? "—"}</p>
                      </div>
                      {c.judge?.notes && <p><span className="font-medium">Judge:</span> {c.judge.notes}</p>}
                      {!!c.judge?.unsupported_claims?.length && <p><span className="font-medium">Unsupported claims:</span> {c.judge.unsupported_claims.join("; ")}</p>}
                      {!!c.judge?.missing_facts?.length && <p><span className="font-medium">Missing facts:</span> {c.judge.missing_facts.join("; ")}</p>}
                      <details>
                        <summary className="cursor-pointer font-medium">Evidence the assistant was given ({c.sources?.length ?? 0})</summary>
                        {c.sources?.map((s) => (
                          <div key={s.label} className="mt-1 rounded border p-2">
                            <div className="font-medium">[{s.label}] {s.title}{s.cited && " · cited"}</div>
                            <p className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap text-muted-foreground">{s.text}</p>
                          </div>
                        ))}
                      </details>
                      <p className="text-muted-foreground">
                        {c.latency_ms} ms · {(c.tokens_answer ?? 0) + (c.tokens_judge ?? 0)} tokens
                      </p>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
