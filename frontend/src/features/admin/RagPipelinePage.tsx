import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Clock, Coins, Cpu, FlaskConical } from "lucide-react";
import { type FormEvent, useEffect, useRef } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { adminApi } from "../../api/admin";
import { ApiError } from "../../api/client";
import type { RuntimeSettings, Technique, TechniqueStatus, TechniquesResponse } from "../../api/types";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { Banner, ErrorText, PageTitle } from "./AdminLayout";
import { Badge, NumberField, Switch } from "./fields";
import { useSettingsEditor } from "./useSettingsEditor";

type Set = <K extends keyof RuntimeSettings>(key: K, value: RuntimeSettings[K]) => void;
type Problems = (f: keyof RuntimeSettings) => string[];

const STAGES: { key: Technique["stage"]; label: string; hint: string }[] = [
  { key: "query", label: "1. Query", hint: "What is searched for" },
  { key: "search", label: "2. Search", hint: "Finding candidate passages" },
  { key: "rerank", label: "3. Rerank", hint: "Putting the best first" },
  { key: "threshold", label: "4. Filter", hint: "Dropping weak matches" },
  { key: "selection", label: "5. Select", hint: "What fits in the prompt" },
];

const STATUS: Record<TechniqueStatus, { label: string; tone: "good" | "neutral" | "warn" | "info" }> = {
  on_by_default: { label: "On by default (measured)", tone: "good" },
  off_by_default: { label: "Off by default (measured)", tone: "neutral" },
  rejected_in_v3: { label: "Rejected in V3 (measured)", tone: "warn" },
  new_in_v35: { label: "New in V3.5", tone: "info" },
};

/** Is the technique doing anything with these values? (cards and the pipeline strip) */
function isOn(key: string, s: RuntimeSettings, loaded: TechniquesResponse["loaded"]): boolean {
  switch (key) {
    case "query_rewrite":
      return s.query_rewrite_enabled;
    case "hybrid":
      return s.retrieval_mode === "hybrid";
    case "rerank":
      return s.rerank_enabled && !!loaded.reranker;
    case "keyword_rescue":
      return s.keyword_rescue_top_n > 0 && s.retrieval_mode === "hybrid";
    case "mmr":
      return s.mmr_lambda < 1;
    case "compression":
      return s.compression_sentences > 0;
    default:
      return true; // threshold and budget always apply
  }
}

/** Every RAG technique in one place: switch it, see what it does, what it costs and what it measured. */
export function RagPipelinePage() {
  const editor = useSettingsEditor();
  const info = useQuery({ queryKey: ["admin", "techniques"], queryFn: adminApi.techniques });
  const { saved, draft, preview, save, set, patch, fieldProblems, dirty, blocking, notice, discard } = editor;
  const navigate = useNavigate();
  const location = useLocation();
  const incoming = location.state as { apply?: Partial<RuntimeSettings>; fromRun?: string } | null;
  const applied = useRef(false);
  useEffect(() => {
    // "Use these settings" on an evaluation: load them into the draft for review; nothing is saved yet.
    if (incoming?.apply && saved.data && !applied.current) {
      applied.current = true;
      const values = Object.fromEntries(Object.entries(incoming.apply).filter(([, v]) => v !== null && v !== undefined));
      patch(values as Partial<RuntimeSettings>);
    }
  }, [incoming, saved.data, patch]);

  if (!draft || !saved.data || !info.data) return <ErrorText error={saved.error ?? info.error} />;
  const loaded = info.data.loaded;
  const savedSettings = saved.data.settings;
  const budget = preview.data?.budget ?? saved.data.budget;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  return (
    <form onSubmit={submit}>
      <PageTitle
        title="RAG pipeline"
        description="How the assistant finds company knowledge for each message. Every technique below can be switched on or off; changes apply to every chat from the next message."
      />
      {incoming?.fromRun && (
        <Banner tone="warning">
          Loaded the settings of the evaluation “{incoming.fromRun}” into the draft. Review the cards marked “Unsaved change”, then save; nothing changes
          for customers until you do.
        </Banner>
      )}
      <Banner>
        Not sure? Try a change on the <Link to="/admin/evals" className="font-medium underline">Evaluations</Link> page first: it
        measures the draft on a test set before anyone chats with it. The numbers on each card were measured on the
        122-question Kartivo test set.
      </Banner>

      <PipelineStrip draft={draft} loaded={loaded} techniques={info.data.techniques} />
      <CostSummary draft={draft} loaded={loaded} messagesPerMinute={budget.messages_per_minute} requestTokens={budget.request_tokens} />

      <section aria-label="Presets" className="mb-6 flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">Start from a preset:</span>
        {info.data.presets.map((p) => (
          <Button key={p.key} type="button" size="sm" variant="outline" onClick={() => patch(p.values)}>
            {p.label}
          </Button>
        ))}
      </section>

      {STAGES.map((stage) => {
        const items = info.data.techniques.filter((t) => t.stage === stage.key);
        if (!items.length) return null;
        return (
          <section key={stage.key} className="mb-6" aria-labelledby={`stage-${stage.key}`}>
            <h3 id={`stage-${stage.key}`} className="mb-2 text-sm font-semibold">
              {stage.label} <span className="font-normal text-muted-foreground">· {stage.hint}</span>
            </h3>
            <div className="grid gap-4 lg:grid-cols-2">
              {items.map((t) => (
                <TechniqueCard
                  key={t.key}
                  t={t}
                  draft={draft}
                  saved={savedSettings}
                  loaded={loaded}
                  set={set}
                  fieldProblems={fieldProblems}
                />
              ))}
            </div>
          </section>
        );
      })}

      <div className="sticky bottom-0 mt-6 flex flex-wrap items-center gap-3 border-t bg-background py-3">
        <Button type="submit" disabled={!dirty || save.isPending || blocking}>
          {save.isPending ? "Saving…" : "Save pipeline"}
        </Button>
        <Button type="button" variant="ghost" disabled={!dirty} onClick={discard}>
          Discard changes
        </Button>
        <Button type="button" variant="outline" disabled={!dirty} onClick={() => navigate("/admin/evals", { state: { draft } })}>
          <FlaskConical className="size-4" /> Test the draft first
        </Button>
        {blocking && <span className="text-sm text-destructive">Fix the highlighted fields before saving.</span>}
        {notice && <span role="status" className="text-sm text-muted-foreground">{notice}</span>}
      </div>
      {save.error instanceof ApiError && save.error.code === "settings_conflict" && (
        <Banner tone="warning">Someone else saved the settings meanwhile. Their version has been loaded; re-apply your change.</Banner>
      )}
      {save.error && !(save.error instanceof ApiError && ["settings_conflict", "invalid_settings"].includes(save.error.code)) && (
        <ErrorText error={save.error} />
      )}
    </form>
  );
}

/** The pipeline as a row of steps, each lit when at least one technique in it is active. */
function PipelineStrip({ draft, loaded, techniques }: { draft: RuntimeSettings; loaded: TechniquesResponse["loaded"]; techniques: Technique[] }) {
  return (
    <ol aria-label="Pipeline" className="mb-4 flex flex-wrap items-stretch gap-1 text-xs">
      {STAGES.map((stage, i) => {
        const active = techniques.filter((t) => t.stage === stage.key && isOn(t.key, draft, loaded) && t.key !== "threshold" && t.key !== "budget");
        return (
          <li key={stage.key} className="flex items-center gap-1">
            <div className="min-w-28 rounded-md border px-2 py-1.5">
              <div className="font-medium">{stage.label}</div>
              <div className="text-muted-foreground">
                {active.length ? active.map((t) => t.name.split(" (")[0]).join(", ") : stage.key === "search" ? "Vector search" : stage.key === "query" ? "V2 follow-up rule" : stage.key === "threshold" ? `Score ≥ ${draft.retrieval_min_score}` : stage.key === "selection" ? `${draft.evidence_budget_tokens} tokens` : "Off"}
              </div>
            </div>
            {i < STAGES.length - 1 && <ArrowRight className="size-3.5 text-muted-foreground" aria-hidden />}
          </li>
        );
      })}
      <li className="flex items-center gap-1">
        <ArrowRight className="size-3.5 text-muted-foreground" aria-hidden />
        <div className="rounded-md border bg-accent px-2 py-1.5 font-medium">Model answers</div>
      </li>
    </ol>
  );
}

/** What the current draft costs per message, in plain words. */
function CostSummary({
  draft,
  loaded,
  messagesPerMinute,
  requestTokens,
}: {
  draft: RuntimeSettings;
  loaded: TechniquesResponse["loaded"];
  messagesPerMinute: number | null;
  requestTokens: number;
}) {
  const rerank = draft.rerank_enabled && !!loaded.reranker;
  // ~45 ms per reranked candidate on 2 CPU threads (10 candidates measured at +0.45 s: docs/eval/rerank.md).
  const rerankMs = rerank ? Math.round(draft.rerank_candidates * 45) : 0;
  const rewrite = draft.query_rewrite_enabled;
  const extraEvidence = draft.evidence_budget_tokens - 1200;
  return (
    <section aria-label="Cost of this configuration" className="mb-4 grid gap-3 rounded-lg border p-4 text-sm sm:grid-cols-3">
      <div className="flex gap-2">
        <Clock className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div>
          <div className="font-medium">Extra wait before the reply</div>
          <div className="text-muted-foreground">
            {rerank ? `~${(rerankMs / 1000).toFixed(2)} s reranking` : "no reranking"}
            {rewrite ? " + ~0.5 s rewriting on follow-ups" : ""}
          </div>
        </div>
      </div>
      <div className="flex gap-2">
        <Coins className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div>
          <div className="font-medium">Groq tokens per message</div>
          <div className="text-muted-foreground">
            up to {requestTokens.toLocaleString()} per request
            {rewrite ? " + ~180 per follow-up (rewriting)" : ""}
            {extraEvidence > 0 ? ` · evidence +${extraEvidence} vs the 1,200 default` : extraEvidence < 0 ? ` · evidence ${extraEvidence} vs the 1,200 default` : ""}
            {messagesPerMinute != null && ` · about ${messagesPerMinute} messages per minute on the free tier`}
          </div>
        </div>
      </div>
      <div className="flex gap-2">
        <Cpu className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div>
          <div className="font-medium">Loaded models</div>
          <div className="text-muted-foreground">
            Embeddings: {loaded.embedding_model ?? "none"} · Reranker: {loaded.reranker ?? "none loaded"}
            {rewrite && ` · Rewriting: ${loaded.rewrite_model}`}
          </div>
        </div>
      </div>
    </section>
  );
}

function TechniqueCard({
  t,
  draft,
  saved,
  loaded,
  set,
  fieldProblems,
}: {
  t: Technique;
  draft: RuntimeSettings;
  saved: RuntimeSettings;
  loaded: TechniquesResponse["loaded"];
  set: Set;
  fieldProblems: Problems;
}) {
  const on = isOn(t.key, draft, loaded);
  const changed = t.settings.some((k) => JSON.stringify(draft[k]) !== JSON.stringify(saved[k]));
  const status = STATUS[t.status];
  return (
    <article className={cn("flex flex-col rounded-lg border p-4", on ? "border-primary/40" : "opacity-90")} data-testid={`technique-${t.key}`}>
      <header className="mb-2 flex items-start justify-between gap-3">
        <div>
          <h4 className="font-medium">{t.name}</h4>
          <div className="mt-1 flex flex-wrap gap-1">
            <Badge tone={status.tone}>{status.label}</Badge>
            <Badge tone={on ? "good" : "neutral"}>{on ? "Active" : "Inactive"}</Badge>
            {changed && <Badge tone="warn">Unsaved change</Badge>}
          </div>
        </div>
        <TechniqueSwitch t={t} draft={draft} loaded={loaded} set={set} />
      </header>
      <p className="text-sm">{t.what_it_does}</p>
      <dl className="mt-2 grid gap-1 text-sm">
        <div>
          <dt className="inline font-medium">Helps with: </dt>
          <dd className="inline text-muted-foreground">{t.helps_with}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Watch out: </dt>
          <dd className="inline text-muted-foreground">{t.watch_out}</dd>
        </div>
      </dl>
      <div className="mt-3 rounded-md bg-muted/50 p-2 text-xs">
        <div className="mb-1 font-medium">Cost: {t.cost.summary}</div>
        <ul className="space-y-0.5 text-muted-foreground">
          <li>Wait: {t.cost.latency}</li>
          <li>Tokens: {t.cost.tokens}</li>
          <li>Memory: {t.cost.memory}</li>
        </ul>
      </div>
      {t.measured.length > 0 && <Measured t={t} />}
      <TechniqueParams t={t} draft={draft} loaded={loaded} set={set} fieldProblems={fieldProblems} />
      <p className="mt-auto pt-3 text-xs text-muted-foreground">
        {t.decision && <>Decision {t.decision}. </>}
        Source: {t.source}
      </p>
    </article>
  );
}

function Measured({ t }: { t: Technique }) {
  const lowerIsBetter = (metric: string) => /latency|ms\)|false/i.test(metric);
  return (
    <table className="mt-3 w-full text-xs" aria-label={`${t.name}: measured effect`}>
      <thead>
        <tr className="text-left text-muted-foreground">
          <th className="py-1 font-normal">Measured</th>
          <th className="py-1 text-right font-normal">Without</th>
          <th className="py-1 text-right font-normal">With</th>
          <th className="py-1 text-right font-normal">Change</th>
        </tr>
      </thead>
      <tbody>
        {t.measured.map((m) => {
          const delta = m.after - m.before;
          const better = lowerIsBetter(m.metric) ? delta < 0 : delta > 0;
          const fmt = (v: number) => (Math.abs(v) >= 10 ? v.toLocaleString() : v.toFixed(3));
          return (
            <tr key={m.metric} className="border-t">
              <td className="py-1 pr-2">
                {m.metric}
                {m.note && <span className="block text-muted-foreground">{m.note}</span>}
              </td>
              <td className="py-1 text-right tabular-nums">{fmt(m.before)}</td>
              <td className="py-1 text-right tabular-nums">{fmt(m.after)}</td>
              <td className={cn("py-1 text-right tabular-nums", delta === 0 ? "text-muted-foreground" : better ? "text-emerald-700 dark:text-emerald-400" : "text-destructive")}>
                {delta > 0 ? "+" : ""}
                {fmt(delta)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** The on/off switch for techniques that have one (threshold and budget are always on). */
function TechniqueSwitch({ t, draft, loaded, set }: { t: Technique; draft: RuntimeSettings; loaded: TechniquesResponse["loaded"]; set: Set }) {
  const label = `Use ${t.name}`;
  switch (t.key) {
    case "query_rewrite":
      return <Switch label={label} checked={draft.query_rewrite_enabled} onChange={(v) => set("query_rewrite_enabled", v)} />;
    case "hybrid":
      return <Switch label={label} checked={draft.retrieval_mode === "hybrid"} onChange={(v) => set("retrieval_mode", v ? "hybrid" : "vector")} />;
    case "rerank":
      return <Switch label={label} checked={draft.rerank_enabled && !!loaded.reranker} disabled={!loaded.reranker} onChange={(v) => set("rerank_enabled", v)} />;
    case "keyword_rescue":
      return (
        <Switch
          label={label}
          checked={draft.keyword_rescue_top_n > 0}
          disabled={draft.retrieval_mode !== "hybrid"}
          onChange={(v) => set("keyword_rescue_top_n", v ? 3 : 0)}
        />
      );
    case "mmr":
      return <Switch label={label} checked={draft.mmr_lambda < 1} onChange={(v) => set("mmr_lambda", v ? 0.7 : 1)} />;
    case "compression":
      return <Switch label={label} checked={draft.compression_sentences > 0} onChange={(v) => set("compression_sentences", v ? 5 : 0)} />;
    default:
      return <Badge tone="info">Always on</Badge>;
  }
}

function TechniqueParams({
  t,
  draft,
  loaded,
  set,
  fieldProblems,
}: {
  t: Technique;
  draft: RuntimeSettings;
  loaded: TechniquesResponse["loaded"];
  set: Set;
  fieldProblems: Problems;
}) {
  const grid = (children: React.ReactNode) => <div className="mt-3 grid gap-3 sm:grid-cols-2">{children}</div>;
  switch (t.key) {
    case "query_rewrite":
      return grid(
        <NumberField
          label="Earlier messages the rewriter reads"
          value={draft.query_rewrite_history_turns}
          min={1}
          max={10}
          disabled={!draft.query_rewrite_enabled}
          onChange={(v) => set("query_rewrite_history_turns", v)}
          problems={fieldProblems("query_rewrite_history_turns").concat(fieldProblems("query_rewrite_enabled"))}
        />,
      );
    case "hybrid":
      return grid(
        <>
          <NumberField label="Candidates from each search" value={draft.hybrid_candidates} min={1} max={100} disabled={draft.retrieval_mode !== "hybrid"} onChange={(v) => set("hybrid_candidates", v)} problems={fieldProblems("hybrid_candidates")} />
          <NumberField label="Fusion constant (RRF k)" hint="Higher = the two lists count more equally." value={draft.rrf_k} min={1} max={1000} disabled={draft.retrieval_mode !== "hybrid"} onChange={(v) => set("rrf_k", v)} problems={fieldProblems("rrf_k")} />
        </>,
      );
    case "rerank":
      return (
        <>
          {!loaded.reranker && (
            <p className="mt-3 text-xs text-destructive">
              No reranker model is loaded{loaded.reranker_configured ? ` (${loaded.reranker_configured} failed to load)` : " (RERANK_MODEL is empty in .env)"}, so this can't be switched on.
            </p>
          )}
          {grid(
            <NumberField
              label="Results the reranker re-orders"
              hint="Each one adds ~45 ms of CPU time."
              value={draft.rerank_candidates}
              min={2}
              max={50}
              disabled={!draft.rerank_enabled || !loaded.reranker}
              onChange={(v) => set("rerank_candidates", v)}
              problems={fieldProblems("rerank_candidates")}
            />,
          )}
        </>
      );
    case "threshold":
      return grid(
        <>
          <NumberField label="Results considered (top-k)" value={draft.retrieval_top_k} min={1} max={20} onChange={(v) => set("retrieval_top_k", v)} problems={fieldProblems("retrieval_top_k")} />
          <NumberField label="Minimum relevance score (0–1)" value={draft.retrieval_min_score} min={0} max={1} step={0.01} onChange={(v) => set("retrieval_min_score", v)} problems={fieldProblems("retrieval_min_score")} />
        </>,
      );
    case "keyword_rescue":
      return grid(
        <NumberField
          label="Keyword top N that always passes"
          hint={draft.retrieval_mode !== "hybrid" ? "Needs hybrid search." : "3 fixed the SKU case with no regression."}
          value={draft.keyword_rescue_top_n}
          min={0}
          max={10}
          disabled={draft.retrieval_mode !== "hybrid"}
          onChange={(v) => set("keyword_rescue_top_n", v)}
          problems={fieldProblems("keyword_rescue_top_n")}
        />,
      );
    case "mmr":
      return grid(
        <NumberField label="λ (1.0 = off, lower = more diverse)" value={draft.mmr_lambda} min={0} max={1} step={0.05} onChange={(v) => set("mmr_lambda", v)} problems={fieldProblems("mmr_lambda")} />,
      );
    case "compression":
      return grid(
        <NumberField label="Sentences kept per passage (0 = off)" value={draft.compression_sentences} min={0} max={20} onChange={(v) => set("compression_sentences", v)} problems={fieldProblems("compression_sentences")} />,
      );
    case "budget":
      return grid(
        <NumberField label="Evidence budget (tokens)" hint="1,600 measured best; every message gets bigger." value={draft.evidence_budget_tokens} min={0} onChange={(v) => set("evidence_budget_tokens", v)} problems={fieldProblems("evidence_budget_tokens")} />,
      );
    default:
      return null;
  }
}
