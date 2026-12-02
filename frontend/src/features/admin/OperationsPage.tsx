import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { adminApi, compact } from "../../api/admin";
import type { OperationsReport, Pcts } from "../../api/types";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

const RANGES = [
  { hours: 1, label: "1 hour" },
  { hours: 24, label: "24 hours" },
  { hours: 24 * 7, label: "7 days" },
  { hours: 24 * 30, label: "30 days" },
];

const TASK_LABELS: Record<string, string> = {
  chat: "Chat replies",
  rewrite: "Query rewriting",
  summary: "Summaries",
  memory_extract: "Memory extraction",
  memory: "Memory extraction",
  eval: "Evaluations",
};

const ms = (v: number | null | undefined) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`);
const pct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(v < 0.01 && v > 0 ? 2 : 1)}%`);
const usd = (v: number | null | undefined) => (v == null ? "unknown" : v < 0.01 ? `$${v.toFixed(5)}` : `$${v.toFixed(2)}`);
const p3 = (p: Pcts) => `${ms(p.p50)} · ${ms(p.p95)} · ${ms(p.p99)}`;

function uptime(s: number) {
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}

/** V6 (roadmap §37): latency percentiles, error/retry/fallback rates, cost and live quota. Numbers only. */
export function OperationsPage() {
  const [hours, setHours] = useState(24);
  const q = useQuery({
    queryKey: ["admin", "operations", hours],
    queryFn: () => adminApi.operations(hours),
    refetchInterval: 30_000,
  });
  const r = q.data;
  return (
    <div>
      <PageTitle
        title="Operations"
        description="Response times as P50 · P95 · P99 (half, 95% and 99% of requests were faster). Refreshes every 30 s."
      />
      <div role="radiogroup" aria-label="Time range" className="mb-4 inline-flex rounded-md border p-0.5">
        {RANGES.map((x) => (
          <button
            key={x.hours}
            role="radio"
            aria-checked={hours === x.hours}
            onClick={() => setHours(x.hours)}
            className={cn("cursor-pointer rounded px-3 py-1 text-sm", hours === x.hours ? "bg-accent font-medium" : "text-muted-foreground")}
          >
            {x.label}
          </button>
        ))}
      </div>
      <ErrorText error={q.error} />
      {r && <Report r={r} />}
    </div>
  );
}

function Report({ r }: { r: OperationsReport }) {
  const chat = r.llm.tasks.find((t) => t.task === "chat");
  const cost = r.llm.cost;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4" data-testid="ops-tiles">
        <Tile label="First token (chat)" value={ms(chat?.ttft_ms.p50)} sub={chat ? `P95 ${ms(chat.ttft_ms.p95)} · P99 ${ms(chat.ttft_ms.p99)}` : "no chats yet"} />
        <Tile label="Whole reply (chat)" value={ms(chat?.latency_ms.p50)} sub={chat ? `P95 ${ms(chat.latency_ms.p95)} · P99 ${ms(chat.latency_ms.p99)}` : undefined} />
        <Tile
          label="Chat errors"
          value={pct(chat?.error_rate)}
          sub={chat ? `${chat.errors} of ${chat.calls} · retried ${pct(chat.retry_rate)} · fallback ${pct(chat.fallback_rate)}` : undefined}
        />
        <Tile
          label="Cost per successful reply"
          value={usd(cost.cost_per_successful_turn_usd)}
          sub={`${usd(cost.app_cost_usd)} for ${cost.successful_chat_turns} replies (estimate)`}
        />
      </div>

      <Section title="AI calls by task" testId="ops-tasks">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-normal">Task</th>
              <th className="py-1 pr-3 text-right font-normal">Calls</th>
              <th className="py-1 pr-3 text-right font-normal">Errors</th>
              <th className="py-1 pr-3 text-right font-normal">Retried</th>
              <th className="py-1 pr-3 text-right font-normal">Fallback</th>
              <th className="py-1 pr-3 font-normal">First token</th>
              <th className="py-1 pr-3 font-normal">Whole call</th>
              <th className="py-1 font-normal">Search</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {r.llm.tasks.map((t) => (
              <tr key={t.task} className="border-t">
                <td className="py-1 pr-3">{TASK_LABELS[t.task] ?? t.task}</td>
                <td className="py-1 pr-3 text-right">{t.calls}</td>
                <td className="py-1 pr-3 text-right">{pct(t.error_rate)}</td>
                <td className="py-1 pr-3 text-right">{pct(t.retry_rate)}</td>
                <td className="py-1 pr-3 text-right">{pct(t.fallback_rate)}</td>
                <td className="py-1 pr-3 whitespace-nowrap">{t.ttft_ms.p50 == null ? "—" : p3(t.ttft_ms)}</td>
                <td className="py-1 pr-3 whitespace-nowrap">{p3(t.latency_ms)}</td>
                <td className="py-1 whitespace-nowrap">{t.retrieval_ms.p50 == null ? "—" : p3(t.retrieval_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {Object.keys(r.llm.errors_by_code).length > 0 && (
          <p className="mt-2 text-xs text-muted-foreground">
            Errors: {Object.entries(r.llm.errors_by_code).map(([k, v]) => `${k} ${v}`).join(" · ")}
          </p>
        )}
        <p className="mt-1 text-xs text-muted-foreground">Busiest minute: {r.llm.peak_chat_turns_per_minute} chat replies.</p>
      </Section>

      <div className="grid gap-6 lg:grid-cols-2">
        <Section title="Models and estimated cost" testId="ops-models">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <th className="py-1 pr-3 font-normal">Model</th>
                <th className="py-1 pr-3 text-right font-normal">Calls</th>
                <th className="py-1 pr-3 text-right font-normal">Tokens in · out</th>
                <th className="py-1 text-right font-normal">Cost</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {r.llm.models.map((m) => (
                <tr key={m.model} className="border-t">
                  <td className="py-1 pr-3">
                    {m.model}
                    {m.preview && (
                      <span className="ml-1.5 rounded border px-1 text-[10px] text-muted-foreground" title="The provider marks this model as a preview, not for production">
                        preview
                      </span>
                    )}
                  </td>
                  <td className="py-1 pr-3 text-right">{m.calls}</td>
                  <td className="py-1 pr-3 text-right">
                    {compact(m.input_tokens)} · {compact(m.output_tokens)}
                  </td>
                  <td className="py-1 text-right">{usd(m.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-muted-foreground">
            Estimated at the provider's paid prices (checked {cost.pricing_checked ?? "never"}). The free tier costs nothing.
          </p>
        </Section>

        <Section title="Model quota right now" testId="ops-quota">
          {r.live.quota.length === 0 ? (
            <p className="text-sm text-muted-foreground">No AI calls since the server started.</p>
          ) : (
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-normal">Model</th>
                  <th className="py-1 pr-3 text-right font-normal">Requests left</th>
                  <th className="py-1 pr-3 text-right font-normal">Tokens left (minute)</th>
                  <th className="py-1 font-normal">State</th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {r.live.quota.map((x) => (
                  <tr key={x.model} className="border-t">
                    <td className="py-1 pr-3">{x.model}</td>
                    <td className="py-1 pr-3 text-right">{x.remaining_requests ?? "—"}{x.limit_requests ? ` / ${x.limit_requests}` : ""}</td>
                    <td className="py-1 pr-3 text-right">{x.remaining_tokens ?? "—"}{x.limit_tokens ? ` / ${x.limit_tokens}` : ""}</td>
                    <td className="py-1">
                      {x.blocked_for_s > 0 ? (
                        <span className="text-destructive">paused {Math.ceil(x.blocked_for_s)} s ({x.blocked_reason?.replace("_", " ")})</span>
                      ) : (
                        "available"
                      )}
                      <span className="ml-1 text-xs text-muted-foreground">
                        · {x.rate_limited} rate limits · {x.fallbacks_from} handed over
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="mt-2 text-xs text-muted-foreground">
            Fallback to another model is {r.live.fallback_enabled ? "on" : "off"}. Up {uptime(r.live.uptime_s)} · {r.live.replies_in_progress} replies in progress · database
            connections {r.live.db_pool.checked_out}/{r.live.db_pool.size}
            {r.live.memory_rss_mb != null && ` · memory ${Math.round(r.live.memory_rss_mb)} MB`}
          </p>
        </Section>
      </div>

      <Section title="API requests" testId="ops-http">
        <p className="mb-2 text-xs text-muted-foreground">
          {r.http.requests.toLocaleString()} requests · server errors {pct(r.http.error_rate)} · {p3(r.http.duration_ms)}. A chat message's time is the
          whole streamed reply.
        </p>
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-normal">Route</th>
              <th className="py-1 pr-3 text-right font-normal">Requests</th>
              <th className="py-1 pr-3 text-right font-normal">4xx · 5xx</th>
              <th className="py-1 font-normal">P50 · P95 · P99</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {r.http.routes.map((x) => (
              <tr key={`${x.method} ${x.route}`} className="border-t">
                <td className="max-w-0 truncate py-1 pr-3 font-mono text-xs" title={`${x.method} ${x.route}`}>
                  {x.method} {x.route}
                </td>
                <td className="py-1 pr-3 text-right">{x.requests}</td>
                <td className="py-1 pr-3 text-right">
                  {x.client_errors} · {x.server_errors}
                </td>
                <td className="py-1 whitespace-nowrap">{p3(x.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>

      {r.tools.length > 0 && (
        <Section title="Tools" testId="ops-tools">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground">
              <tr>
                <th className="py-1 pr-3 font-normal">Tool</th>
                <th className="py-1 pr-3 text-right font-normal">Calls</th>
                <th className="py-1 pr-3 text-right font-normal">Failed</th>
                <th className="py-1 font-normal">P50 · P95 · P99</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {r.tools.map((t) => (
                <tr key={t.tool} className="border-t">
                  <td className="py-1 pr-3">{t.tool}</td>
                  <td className="py-1 pr-3 text-right">{t.calls}</td>
                  <td className="py-1 pr-3 text-right">{t.failed}</td>
                  <td className="py-1 whitespace-nowrap">{p3(t.latency_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}
    </div>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border p-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
      {sub && (
        <div className="mt-0.5 truncate text-xs text-muted-foreground" title={sub}>
          {sub}
        </div>
      )}
    </div>
  );
}

function Section({ title, testId, children }: { title: string; testId: string; children: ReactNode }) {
  return (
    <section className="overflow-x-auto rounded-lg border p-4" data-testid={testId}>
      <h2 className="mb-2 text-sm font-medium">{title}</h2>
      {children}
    </section>
  );
}
