import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { adminApi, compact } from "../../api/admin";
import type { UsageReport } from "../../api/types";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

const RANGES = [
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
];

const isoDay = (d: Date) => d.toISOString().slice(0, 10);

/** Usage per day, model and user (§11.6), from llm_calls. Token counts only; never chat content. */
export function UsageDashboard() {
  const [days, setDays] = useState(30);
  const [now] = useState(() => Date.now()); // fixed per visit, so the range doesn't drift between renders
  const to = isoDay(new Date(now));
  const from = isoDay(new Date(now - (days - 1) * 86_400_000));
  const byDay = useQuery({ queryKey: ["admin", "usage", "day", from, to], queryFn: () => adminApi.usage({ from, to, group_by: "day" }) });
  const byUser = useQuery({ queryKey: ["admin", "usage", "user", from, to], queryFn: () => adminApi.usage({ from, to, group_by: "user" }) });
  const byModel = useQuery({ queryKey: ["admin", "usage", "model", from, to], queryFn: () => adminApi.usage({ from, to, group_by: "model" }) });
  const t = byDay.data?.totals;

  return (
    <div>
      <PageTitle title="Usage" description={byDay.data ? `Days are counted in ${byDay.data.timezone}.` : undefined} />
      <div role="radiogroup" aria-label="Date range" className="mb-4 inline-flex rounded-md border p-0.5">
        {RANGES.map((r) => (
          <button
            key={r.days}
            role="radio"
            aria-checked={days === r.days}
            onClick={() => setDays(r.days)}
            className={cn("cursor-pointer rounded px-3 py-1 text-sm", days === r.days ? "bg-accent font-medium" : "text-muted-foreground")}
          >
            {r.label}
          </button>
        ))}
      </div>
      <ErrorText error={byDay.error ?? byUser.error ?? byModel.error} />
      {t && (
        <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4" data-testid="usage-tiles">
          <Tile label="Total tokens" value={compact(t.total_tokens)} sub={`${compact(t.input_tokens)} in · ${compact(t.output_tokens)} out`} />
          <Tile label="Requests" value={t.requests.toLocaleString()} sub={`${t.cancelled} cancelled`} />
          <Tile
            label="Errors"
            value={t.errors.toLocaleString()}
            sub={Object.entries(t.errors_by_code).map(([k, v]) => `${k} ${v}`).join(" · ") || "none"}
          />
          <Tile
            label="Response time"
            value={t.avg_latency_ms != null ? `${(t.avg_latency_ms / 1000).toFixed(1)} s` : "—"}
            sub={t.p95_latency_ms != null ? `p95 ${(t.p95_latency_ms / 1000).toFixed(1)} s` : "average"}
          />
        </div>
      )}
      {byDay.data && <DailyChart report={byDay.data} from={from} days={days} />}
      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <BreakdownTable title="By user" report={byUser.data} keyLabel="User" testId="usage-by-user" />
        <BreakdownTable title="By model" report={byModel.data} keyLabel="Model" testId="usage-by-model" />
      </div>
      {byDay.data && <LimitsPanel report={byDay.data} />}
    </div>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border p-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
      {sub && <div className="mt-0.5 truncate text-xs text-muted-foreground" title={sub}>{sub}</div>}
    </div>
  );
}

/** Tokens per day: a single-series column chart (one hue, no legend; the title names it), with a table view. */
function DailyChart({ report, from, days }: { report: UsageReport; from: string; days: number }) {
  const [view, setView] = useState<"chart" | "table">("chart");
  const [hover, setHover] = useState<number | null>(null);
  const data = useMemo(() => {
    const byKey = new Map(report.rows.map((r) => [r.key.slice(0, 10), r]));
    const start = new Date(`${from}T00:00:00Z`).getTime();
    return Array.from({ length: days }, (_, i) => {
      const key = isoDay(new Date(start + i * 86_400_000));
      const r = byKey.get(key);
      return { key, tokens: r?.total_tokens ?? 0, requests: r?.requests ?? 0 };
    });
  }, [report, from, days]);
  const max = Math.max(1, ...data.map((d) => d.tokens));
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1];
  const H = 180;

  return (
    <section className="viz-root rounded-lg border p-4" aria-labelledby="daily-title">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 id="daily-title" className="text-sm font-medium">Tokens per day</h3>
        <div className="flex gap-1 text-xs">
          {(["chart", "table"] as const).map((v) => (
            <button key={v} onClick={() => setView(v)} aria-pressed={view === v} className={cn("cursor-pointer rounded px-2 py-0.5 capitalize", view === v ? "bg-accent font-medium" : "text-muted-foreground")}>
              {v}
            </button>
          ))}
        </div>
      </div>
      {view === "table" ? (
        <div className="max-h-72 overflow-y-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr><th className="py-1 font-medium">Day</th><th className="py-1 text-right font-medium">Tokens</th><th className="py-1 text-right font-medium">Requests</th></tr>
            </thead>
            <tbody>
              {data.map((d) => (
                <tr key={d.key} className="border-t"><td className="py-1">{d.key}</td><td className="py-1 text-right tabular-nums">{d.tokens.toLocaleString()}</td><td className="py-1 text-right tabular-nums">{d.requests}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="relative flex gap-2">
          <div className="relative w-10 shrink-0 text-right text-[11px] tabular-nums text-muted-foreground" style={{ height: H }}>
            {ticks.map((v) => (
              <span key={v} className="absolute right-0 -translate-y-1/2" style={{ top: H - (v / top) * H }}>{compact(v)}</span>
            ))}
          </div>
          <div className="relative min-w-0 flex-1" style={{ height: H }} onMouseLeave={() => setHover(null)}>
            {ticks.map((v) => (
              <div key={v} className="absolute inset-x-0 border-t border-border/60" style={{ top: H - (v / top) * H }} aria-hidden />
            ))}
            <div className="absolute inset-0 flex items-end gap-[2px]" role="img" aria-label={`Tokens per day, ${data[0]?.key} to ${data[data.length - 1]?.key}. Peak ${max.toLocaleString()} tokens.`}>
              {data.map((d, i) => (
                <div key={d.key} className="flex h-full min-w-0 flex-1 cursor-default items-end justify-center" onMouseEnter={() => setHover(i)}>
                  <div
                    className={cn("w-full max-w-6 rounded-t-[4px] bg-[var(--series-1)]", hover !== null && hover !== i && "opacity-60")}
                    style={{ height: d.tokens ? Math.max(2, (d.tokens / top) * H) : 0 }}
                  />
                </div>
              ))}
            </div>
            {hover !== null && (
              <div
                className="pointer-events-none absolute -top-2 z-10 -translate-x-1/2 -translate-y-full whitespace-nowrap rounded-md border bg-background px-2 py-1 text-xs shadow"
                style={{ left: `${((hover + 0.5) / data.length) * 100}%` }}
                role="tooltip"
              >
                <div className="font-medium">{data[hover].key}</div>
                <div className="tabular-nums">{data[hover].tokens.toLocaleString()} tokens · {data[hover].requests} requests</div>
              </div>
            )}
          </div>
        </div>
      )}
      {view === "chart" && (
        <div className="ml-12 mt-1 flex justify-between text-[11px] text-muted-foreground">
          <span>{data[0]?.key}</span>
          <span>{data[data.length - 1]?.key}</span>
        </div>
      )}
    </section>
  );
}

function niceTicks(max: number): number[] {
  const raw = max / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  return [0, 1, 2, 3, 4].map((i) => i * step);
}

function BreakdownTable({ title, report, keyLabel, testId }: { title: string; report?: UsageReport; keyLabel: string; testId: string }) {
  const rows = [...(report?.rows ?? [])].sort((a, b) => b.total_tokens - a.total_tokens);
  return (
    <section className="rounded-lg border">
      <h3 className="border-b px-3 py-2 text-sm font-medium">{title}</h3>
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-sm" data-testid={testId}>
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="px-3 py-1.5 font-medium">{keyLabel}</th>
              <th className="px-3 py-1.5 text-right font-medium">Tokens</th>
              <th className="px-3 py-1.5 text-right font-medium">Requests</th>
              <th className="px-3 py-1.5 text-right font-medium">Limit hits</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key} className="border-t">
                <td className="max-w-56 truncate px-3 py-1.5" title={r.label ?? r.key}>{r.label ?? r.key}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{r.total_tokens.toLocaleString()}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{r.requests}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{r.limit_hits}</td>
              </tr>
            ))}
            {report && rows.length === 0 && (
              <tr><td colSpan={4} className="px-3 py-4 text-center text-muted-foreground">No usage in this range.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function LimitsPanel({ report }: { report: UsageReport }) {
  const { daily_limit: dl, free_tier: ft } = report;
  return (
    <section className="mt-6 grid gap-3 rounded-lg border p-4 text-sm sm:grid-cols-2">
      <div>
        <h3 className="mb-1 font-medium">Daily limit per customer</h3>
        <p className="text-muted-foreground">
          {dl.limit_per_user ? `${dl.limit_per_user.toLocaleString()} tokens per day` : "No limit"} · resets{" "}
          {new Date(dl.resets_at).toLocaleString()}
        </p>
      </div>
      <div>
        <h3 className="mb-1 font-medium">Groq free tier ({ft.model})</h3>
        <p className="text-muted-foreground">
          {ft.tokens_per_minute ? `${ft.tokens_per_minute.toLocaleString()} tokens per minute` : "Rate limit not seen yet"}
        </p>
        {ft.last_seen && (
          <ul className="mt-1 text-xs text-muted-foreground">
            {Object.entries(ft.last_seen).filter(([, v]) => v != null).map(([k, v]) => (
              <li key={k}><span className="font-mono">{k}</span>: {v}</li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
