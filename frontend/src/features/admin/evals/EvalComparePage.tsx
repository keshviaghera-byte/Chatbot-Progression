import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { adminApi } from "../../../api/admin";
import { Banner, ErrorText, PageTitle } from "../AdminLayout";
import { fmtMetric, fmtSetting, fmtWhen, METRIC_INFO, TECHNIQUE_LABELS } from "./format";
import { DeltaCell } from "./shared";

/** Two runs side by side: what changed in the settings, and what that did to every metric. */
export function EvalComparePage() {
  const [params] = useSearchParams();
  const a = params.get("a") ?? "";
  const b = params.get("b") ?? "";
  const cmp = useQuery({ queryKey: ["admin", "evals", "compare", a, b], queryFn: () => adminApi.compareEvals(a, b), enabled: !!a && !!b });
  if (!cmp.data) return <ErrorText error={cmp.error} />;
  const c = cmp.data;
  return (
    <div>
      <Link to="/admin/evals" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> All evaluations
      </Link>
      <PageTitle title="Compare evaluations" description={`A = ${c.a.label} (${fmtWhen(c.a.created_at)}) · B = ${c.b.label} (${fmtWhen(c.b.created_at)})`} />
      {!c.same_cases && (
        <Banner tone="warning">
          The runs used different questions, so both are compared on the {c.compared_cases} question{c.compared_cases === 1 ? "" : "s"} they share (their numbers
          below are recomputed on those). Few shared questions make every difference noisy.
        </Banner>
      )}
      {c.same_cases && !c.same_dataset && <Banner tone="warning">The test set's answer key changed between the runs.</Banner>}
      {!c.same_kb && <Banner tone="warning">The documents changed between the runs: differences may come from the documents, not the settings.</Banner>}
      {c.regressions.length > 0 ? (
        <Banner tone="error">B is worse than A on: {c.regressions.map((m) => METRIC_INFO[m]?.label ?? m).join(", ")}.</Banner>
      ) : (
        <Banner>No metric got worse by more than the noise limit{c.a.kind === "retrieval" ? " (0.02)" : " (0.05)"}.</Banner>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <section aria-labelledby="cmp-settings">
          <h3 id="cmp-settings" className="mb-2 text-sm font-semibold">What changed in the settings</h3>
          {c.config_diff.length ? (
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr><th className="py-1 font-normal">Setting</th><th className="py-1 font-normal">A</th><th className="py-1 font-normal">B</th></tr>
              </thead>
              <tbody>
                {c.config_diff.map((d) => (
                  <tr key={d.setting} className="border-t">
                    <td className="py-1">{TECHNIQUE_LABELS[d.setting] ?? d.setting}</td>
                    <td className="py-1 tabular-nums">{fmtSetting(d.a)}</td>
                    <td className="py-1 font-medium tabular-nums">{fmtSetting(d.b)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-muted-foreground">Same technique settings: differences come from code, documents or chance.</p>
          )}
          {c.lost_at_hit5 && (
            <div className="mt-4 space-y-1 text-sm">
              <p><span className="font-medium">Newly found in the top 5 by B:</span> {c.gained_at_hit5?.join(", ") || "none"}</p>
              <p><span className="font-medium">Newly missed by B:</span> {c.lost_at_hit5.join(", ") || "none"}</p>
            </div>
          )}
          {c.worse_cases && (
            <div className="mt-4 text-sm">
              <span className="font-medium">Answers clearly worse in B:</span>{" "}
              {c.worse_cases.length ? c.worse_cases.map((w) => `${w.id} (${w.metric} ${w.a} → ${w.b})`).join(", ") : "none"}
            </div>
          )}
        </section>

        <section aria-labelledby="cmp-metrics">
          <h3 id="cmp-metrics" className="mb-2 text-sm font-semibold">Results</h3>
          <table className="w-full text-sm" data-testid="compare-metrics">
            <thead className="text-left text-xs text-muted-foreground">
              <tr><th className="py-1 font-normal">Metric</th><th className="py-1 text-right font-normal">A</th><th className="py-1 text-right font-normal">B</th><th className="py-1 text-right font-normal">Change</th></tr>
            </thead>
            <tbody>
              {c.metrics.map((m) => (
                <tr key={m.metric} className="border-t">
                  <td className="py-1" title={METRIC_INFO[m.metric]?.help}>{METRIC_INFO[m.metric]?.label ?? m.metric}</td>
                  <td className="py-1 text-right tabular-nums">{fmtMetric(m.metric, m.old)}</td>
                  <td className="py-1 text-right tabular-nums">{fmtMetric(m.metric, m.new)}</td>
                  <td className="py-1 text-right"><DeltaCell metric={m.metric} delta={m.delta} better={m.better} regression={m.regression} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>

      {c.by_tag && (
        <section className="viz-root mt-6" aria-labelledby="cmp-tags">
          <h3 id="cmp-tags" className="mb-2 text-sm font-semibold">Right passage in the top 5, by question type</h3>
          <div className="space-y-1.5">
            {c.by_tag.filter((t) => t.b !== null).map((t) => (
              <div key={t.tag} className="grid grid-cols-[10rem_1fr_8rem] items-center gap-2 text-xs">
                <div className="truncate">{t.tag.replace(/_/g, " ")} <span className="text-muted-foreground">({t.n})</span></div>
                <div className="space-y-0.5">
                  <div className="h-2.5 rounded bg-muted"><div className="h-full rounded bg-[var(--series-3)]" style={{ width: `${(t.a ?? 0) * 100}%` }} title={`A ${t.a}`} /></div>
                  <div className="h-2.5 rounded bg-muted"><div className="h-full rounded bg-[var(--series-1)]" style={{ width: `${(t.b ?? 0) * 100}%` }} title={`B ${t.b}`} /></div>
                </div>
                <div className="tabular-nums text-muted-foreground">A {fmtMetric("hit@5", t.a)} · B {fmtMetric("hit@5", t.b)}</div>
              </div>
            ))}
          </div>
          <ul className="mt-2 flex gap-4 text-xs text-muted-foreground">
            <li className="flex items-center gap-1.5"><span className="inline-block size-2.5 rounded-sm bg-[var(--series-3)]" aria-hidden /> A</li>
            <li className="flex items-center gap-1.5"><span className="inline-block size-2.5 rounded-sm bg-[var(--series-1)]" aria-hidden /> B</li>
          </ul>
        </section>
      )}
    </div>
  );
}
