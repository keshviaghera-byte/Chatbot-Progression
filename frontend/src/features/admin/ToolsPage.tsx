import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { adminApi } from "../../api/admin";
import { ApiError } from "../../api/client";
import type { ToolInfo } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { cn } from "../../lib/utils";
import { Banner, ErrorText, PageTitle } from "./AdminLayout";
import { Field, NumberField, Toggle } from "./fields";
import { useSettingsEditor } from "./useSettingsEditor";

type Tab = "tools" | "calls" | "demo";
const TABS: { id: Tab; label: string }[] = [
  { id: "tools", label: "Tools" },
  { id: "calls", label: "Call log" },
  { id: "demo", label: "Demo data" },
];
const TPM = 8000; // Groq free tier, tokens per minute (docs/providers.md)

/** V4 step 6: which tools the assistant may use, what each costs, what they did, and demo data. */
export function ToolsPage() {
  const [tab, setTab] = useState<Tab>("tools");
  return (
    <div>
      <PageTitle
        title="Tools"
        description="Tools let the assistant look things up in your shop's data and prepare actions the customer confirms."
      />
      <div role="tablist" className="mb-4 flex flex-wrap gap-1 border-b">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={cn(
              "cursor-pointer border-b-2 px-3 py-2 text-sm",
              tab === t.id ? "border-primary font-medium" : "border-transparent text-muted-foreground",
            )}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "tools" && <ToolsTab />}
      {tab === "calls" && <CallLog />}
      {tab === "demo" && <DemoData />}
    </div>
  );
}

function ToolsTab() {
  const { saved, draft, save, set, fieldProblems, dirty, blocking, notice, discard } = useSettingsEditor();
  const tools = useQuery({ queryKey: ["admin", "tools", saved.data?.version], queryFn: adminApi.tools });
  if (!draft || !saved.data || !tools.data) return <ErrorText error={saved.error ?? tools.error} />;

  const off = new Set(draft.disabled_tools);
  const enabled = tools.data.tools.filter((t) => !off.has(t.name));
  // Same estimate as the backend (spec_tokens): each tool's share, plus a constant once.
  const perRequest = draft.tools_enabled && enabled.length ? enabled.reduce((n, t) => n + t.schema_tokens - 20, 20) : 0;
  const toggleTool = (name: string, on: boolean) =>
    set("disabled_tools", on ? draft.disabled_tools.filter((n) => n !== name) : [...draft.disabled_tools, name]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  return (
    <form onSubmit={submit} className="space-y-5">
      <div className="space-y-4 rounded-lg border p-4">
        <Toggle
          label="Let the assistant use tools"
          hint="Off: the assistant answers from the documents only, as before. On: every reply may take extra AI requests (one per tool step)."
          checked={draft.tools_enabled}
          onChange={(v) => set("tools_enabled", v)}
        />
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberField label="Tool steps per reply" hint="After the last step the assistant must answer without tools." value={draft.tool_max_steps} min={1} max={5} onChange={(v) => set("tool_max_steps", v)} problems={fieldProblems("tool_max_steps")} />
          <NumberField label="Tool calls per step" hint="Extra calls in one step are skipped." value={draft.tool_max_calls_per_step} min={1} max={5} onChange={(v) => set("tool_max_calls_per_step", v)} problems={fieldProblems("tool_max_calls_per_step")} />
          <NumberField label="Minutes to confirm an action" hint="A prepared action (a support ticket) is only done if the customer confirms in time." value={draft.tool_confirmation_minutes} min={5} max={1440} onChange={(v) => set("tool_confirmation_minutes", v)} problems={fieldProblems("tool_confirmation_minutes")} />
        </div>
        <p className="text-sm" data-testid="tools-cost">
          {perRequest
            ? `The switched-on tools add about ${perRequest} tokens to every AI request (${Math.round((perRequest / TPM) * 100)}% of the ${TPM.toLocaleString()} tokens per minute the free tier allows), and each tool step is one more request.`
            : "No tool descriptions are sent: tools add nothing to requests."}
        </p>
        {fieldProblems("disabled_tools").map((p) => (
          <p key={p} className="text-xs text-destructive">{p}</p>
        ))}
      </div>

      <ul className="grid gap-3 md:grid-cols-2">
        {tools.data.tools.map((t) => (
          <ToolCard key={t.name} tool={t} on={!off.has(t.name)} masterOn={draft.tools_enabled} days={tools.data.stats_days} onToggle={(v) => toggleTool(t.name, v)} />
        ))}
      </ul>

      <div className="sticky bottom-0 flex flex-wrap items-center gap-3 border-t bg-background py-3">
        <Button type="submit" disabled={!dirty || save.isPending || blocking}>
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
        <Button type="button" variant="ghost" disabled={!dirty} onClick={discard}>
          Discard changes
        </Button>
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

function ToolCard({ tool, on, masterOn, days, onToggle }: { tool: ToolInfo; on: boolean; masterOn: boolean; days: number; onToggle: (v: boolean) => void }) {
  const s = tool.stats;
  return (
    <li className={cn("rounded-lg border p-4", (!on || !masterOn) && "opacity-70")} data-testid="tool-card" data-tool={tool.name}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{tool.title}</h3>
        <code className="text-xs text-muted-foreground">{tool.name}</code>
        <span className={cn("rounded px-1.5 py-0.5 text-xs", tool.needs_confirmation ? "bg-amber-100 text-amber-950 dark:bg-amber-950 dark:text-amber-100" : "bg-accent")}>
          {tool.needs_confirmation ? "Needs the customer's confirmation" : "Read-only"}
        </span>
      </div>
      <p className="mt-1 text-sm">{tool.description}</p>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        <dt>Who</dt>
        <dd>{tool.audience}</dd>
        <dt>Cost</dt>
        <dd>~{tool.schema_tokens - 20} tokens on every AI request while on · time limit {tool.timeout_s} s</dd>
        <dt>Last {days} days</dt>
        <dd data-testid="tool-stats">
          {s.calls === 0
            ? "not used"
            : [
                `${s.calls} call${s.calls === 1 ? "" : "s"}`,
                s.ok && `${s.ok} ok`,
                s.problems && `${s.problems} couldn't run`,
                s.confirmed && `${s.confirmed} confirmed`,
                s.rejected && `${s.rejected} cancelled`,
                s.awaiting && `${s.awaiting} waiting or expired`,
                s.avg_latency_ms != null && `avg ${s.avg_latency_ms} ms`,
              ]
                .filter(Boolean)
                .join(" · ")}
        </dd>
      </dl>
      <div className="mt-3">
        <Toggle label={`Use “${tool.title}”`} checked={on} onChange={onToggle} />
      </div>
    </li>
  );
}

const STATUSES = ["ok", "invalid_args", "forbidden", "timeout", "error", "skipped", "unknown_tool", "awaiting_confirmation", "confirmed", "rejected"];

function CallLog() {
  const tools = useQuery({ queryKey: ["admin", "tools"], queryFn: adminApi.tools });
  const [filters, setFilters] = useState({ tool: "", status: "", user: "" });
  const [applied, setApplied] = useState(filters);
  const calls = useInfiniteQuery({
    queryKey: ["admin", "tool-calls", applied],
    queryFn: ({ pageParam }) => adminApi.toolCalls({ ...applied, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = calls.data?.pages.flatMap((p) => p.items) ?? [];
  const select = "h-9 rounded-md border bg-background px-2 text-sm";

  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">
        Every tool call the assistant made. Emails, phone and long numbers (like order numbers) are masked; results are never shown.
      </p>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied(filters);
        }}
      >
        <label className="text-xs">
          <span className="mb-1 block text-muted-foreground">Tool</span>
          <select className={select} value={filters.tool} onChange={(e) => setFilters({ ...filters, tool: e.target.value })} aria-label="Filter by tool">
            <option value="">All tools</option>
            {tools.data?.tools.map((t) => (
              <option key={t.name} value={t.name}>{t.title}</option>
            ))}
          </select>
        </label>
        <label className="text-xs">
          <span className="mb-1 block text-muted-foreground">Status</span>
          <select className={select} value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })} aria-label="Filter by status">
            <option value="">All statuses</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>{s.replace(/_/g, " ")}</option>
            ))}
          </select>
        </label>
        <label className="text-xs">
          <span className="mb-1 block text-muted-foreground">Account email</span>
          <Input value={filters.user} onChange={(e) => setFilters({ ...filters, user: e.target.value })} placeholder="customer@example.com" className="h-9 w-56" />
        </label>
        <Button type="submit" size="sm" variant="outline">Filter</Button>
      </form>
      <ErrorText error={calls.error} />
      {calls.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">No tool calls match.</p>}
      {items.length > 0 && (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-left text-sm" data-testid="tool-calls">
            <thead className="bg-muted/50 text-xs text-muted-foreground">
              <tr>
                <th className="px-3 py-2 font-medium">When</th>
                <th className="px-3 py-2 font-medium">Call</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Account</th>
                <th className="px-3 py-2 font-medium">Time</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id} className="border-t align-top" data-testid="tool-call">
                  <td className="whitespace-nowrap px-3 py-2 text-xs">{new Date(c.created_at).toLocaleString()}</td>
                  <td className="px-3 py-2">
                    <div>{c.label}</div>
                    <code className="block break-all text-xs text-muted-foreground">{c.tool} {JSON.stringify(c.arguments)}</code>
                    {c.error && <div className="text-xs text-destructive">{c.error}</div>}
                  </td>
                  <td className="px-3 py-2 text-xs">{c.status.replace(/_/g, " ")}</td>
                  <td className="px-3 py-2 text-xs">{c.user_email ?? "deleted account"}</td>
                  <td className="whitespace-nowrap px-3 py-2 text-xs">{c.latency_ms != null ? `${c.latency_ms} ms` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {calls.hasNextPage && (
        <Button variant="outline" size="sm" onClick={() => void calls.fetchNextPage()} disabled={calls.isFetchingNextPage}>
          {calls.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </div>
  );
}

function DemoData() {
  const [email, setEmail] = useState("");
  const products = useMutation({ mutationFn: adminApi.loadDemoProducts });
  const orders = useMutation({ mutationFn: adminApi.loadDemoOrders });
  return (
    <div className="space-y-5">
      <Banner>
        Demo data is fictional (Kartivo, the shop of the evaluation documents). Use it to try the tools; loading it again
        updates it and never adds duplicates.
      </Banner>
      <section className="space-y-2">
        <h3 className="font-medium">Products</h3>
        <p className="text-sm text-muted-foreground">36 products from the Kartivo catalogues, used by product lookup and price quotes.</p>
        <Button size="sm" variant="outline" onClick={() => products.mutate()} disabled={products.isPending}>
          {products.isPending ? "Loading…" : "Load demo products"}
        </Button>
        {products.data && <p role="status" className="text-sm">Loaded {products.data.products} products.</p>}
        <ErrorText error={products.error} />
      </section>
      <section className="space-y-2">
        <h3 className="font-medium">Orders for an account</h3>
        <p className="text-sm text-muted-foreground">
          Five demo orders (delivered, on the way, packed, cancelled, from a seller). The customer can then ask about them
          in chat; nobody else can see them.
        </p>
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (email.trim()) orders.mutate(email.trim());
          }}
        >
          <Field label="Account email">
            <Input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="customer@example.com" className="w-64" />
          </Field>
          <Button type="submit" size="sm" disabled={orders.isPending || !email.trim()}>
            {orders.isPending ? "Creating…" : "Give demo orders"}
          </Button>
        </form>
        {orders.data && (
          <p role="status" className="text-sm" data-testid="demo-orders">
            Orders for {orders.data.email}: {orders.data.orders.join(", ")}
          </p>
        )}
        <ErrorText error={orders.error} />
      </section>
    </div>
  );
}

