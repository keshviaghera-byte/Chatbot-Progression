import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";
import { adminApi } from "../../api/admin";
import { ApiError } from "../../api/client";
import type { BudgetPreview, RuntimeSettings } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Input, Label, Textarea } from "../../components/ui/input";
import { cn } from "../../lib/utils";
import { useModels } from "../conversations/queries";
import { Banner, ErrorText, PageTitle } from "./AdminLayout";
import { EmbeddingsTab } from "./EmbeddingsTab";

const settingsKey = ["admin", "settings"] as const;
type Tab = "assistant" | "models" | "budget" | "access" | "embeddings";
const TABS: { id: Tab; label: string }[] = [
  { id: "assistant", label: "Assistant" },
  { id: "models", label: "Models" },
  { id: "budget", label: "Token budget & retrieval" },
  { id: "access", label: "Access & limits" },
  { id: "embeddings", label: "Embeddings" },
];

/** Runtime settings in five areas (§11.4): validated, versioned and audited by the backend. */
export function SettingsPage() {
  const qc = useQueryClient();
  const saved = useQuery({ queryKey: settingsKey, queryFn: adminApi.settings });
  const [tab, setTab] = useState<Tab>("assistant");
  // Local edits; null means "no edits yet", so the draft is the saved settings.
  const [edits, setDraft] = useState<RuntimeSettings | null>(null);
  const draft = edits ?? saved.data?.settings ?? null;
  const [notice, setNotice] = useState<string | null>(null);
  const [problems, setProblems] = useState<{ field: string; message: string }[]>([]);

  // Live budget bar and rule check for the draft (no save).
  const preview = useQuery({
    queryKey: [...settingsKey, "preview", draft],
    queryFn: () => adminApi.previewSettings(saved.data!.version, draft!),
    enabled: !!draft && !!saved.data,
    placeholderData: (prev) => prev,
  });

  const save = useMutation({
    mutationFn: () => adminApi.saveSettings(saved.data!.version, draft!),
    onSuccess: (data) => {
      qc.setQueryData(settingsKey, data);
      setDraft(data.settings);
      setProblems([]);
      setNotice("Saved. The new settings apply from the next message.");
    },
    onError: (err) => {
      setNotice(null);
      if (err instanceof ApiError && err.code === "invalid_settings") {
        setProblems((err.details?.problems as { field: string; message: string }[]) ?? []);
      }
      if (err instanceof ApiError && err.code === "settings_conflict") {
        void qc.invalidateQueries({ queryKey: settingsKey });
        setDraft(null);
      }
    },
  });

  const set = <K extends keyof RuntimeSettings>(key: K, value: RuntimeSettings[K]) => {
    setNotice(null);
    setDraft((d) => {
      const base = d ?? saved.data?.settings;
      return base ? { ...base, [key]: value } : null;
    });
  };
  const fieldProblems = (field: keyof RuntimeSettings) =>
    [...problems, ...(preview.data?.problems ?? [])].filter((p) => p.field === field).map((p) => p.message);
  const dirty = useMemo(() => JSON.stringify(draft) !== JSON.stringify(saved.data?.settings), [draft, saved.data]);
  const blocking = (preview.data?.problems ?? []).length > 0;

  if (!draft || !saved.data) return <ErrorText error={saved.error} />;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };

  return (
    <form onSubmit={submit}>
      <PageTitle title="Settings" description="Changes apply to every chat from the next message." />
      <div role="tablist" className="mb-4 flex flex-wrap gap-1 border-b">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={cn("cursor-pointer border-b-2 px-3 py-2 text-sm", tab === t.id ? "border-primary font-medium" : "border-transparent text-muted-foreground")}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "assistant" && (
        <div className="space-y-4">
          <Field label="Business name" problems={fieldProblems("business_name")}>
            <Input value={draft.business_name} maxLength={100} onChange={(e) => set("business_name", e.target.value)} />
          </Field>
          <Field label="Instructions for the assistant" hint={`${draft.instructions.length}/2000 · tone, persona, what to focus on. The platform rules always apply after these.`} problems={fieldProblems("instructions")}>
            <Textarea rows={6} value={draft.instructions} maxLength={2000} onChange={(e) => set("instructions", e.target.value)} />
          </Field>
          <Field label="Support contact" hint="Shown whenever the documents don't answer a question." problems={fieldProblems("support_contact")}>
            <Input value={draft.support_contact} maxLength={300} placeholder="support@example.com or +91 …" onChange={(e) => set("support_contact", e.target.value)} />
          </Field>
          <Field label="Welcome message" problems={fieldProblems("welcome_message")}>
            <Input value={draft.welcome_message} maxLength={500} onChange={(e) => set("welcome_message", e.target.value)} />
          </Field>
          <Toggle
            label="Allow labelled general answers"
            hint="When off (strict mode), the assistant only says it couldn't find the answer and gives the support contact."
            checked={draft.general_answers_enabled}
            onChange={(v) => set("general_answers_enabled", v)}
          />
        </div>
      )}

      {tab === "models" && <ModelsTab draft={draft} set={set} fieldProblems={fieldProblems} />}

      {tab === "budget" && (
        <div className="space-y-4">
          <BudgetBar budget={preview.data?.budget ?? saved.data.budget} total={draft.context_budget_tokens} />
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField label="Context budget (tokens per request)" value={draft.context_budget_tokens} min={256} onChange={(v) => set("context_budget_tokens", v)} problems={fieldProblems("context_budget_tokens")} />
            <NumberField label="Evidence budget (tokens)" value={draft.evidence_budget_tokens} min={0} onChange={(v) => set("evidence_budget_tokens", v)} problems={fieldProblems("evidence_budget_tokens")} />
            <NumberField label="Minimum evidence (tokens)" hint="A message that leaves less room than this is refused instead of answered without documents." value={draft.evidence_min_tokens} min={0} onChange={(v) => set("evidence_min_tokens", v)} problems={fieldProblems("evidence_min_tokens")} />
            <NumberField label="Customer-file share (tokens)" value={draft.attachment_evidence_tokens} min={0} onChange={(v) => set("attachment_evidence_tokens", v)} problems={fieldProblems("attachment_evidence_tokens")} />
            <NumberField label="Include a whole customer file up to (tokens)" value={draft.attachment_inline_max_tokens} min={0} onChange={(v) => set("attachment_inline_max_tokens", v)} problems={fieldProblems("attachment_inline_max_tokens")} />
            <NumberField label="Customer instructions limit (characters)" value={draft.customer_instructions_max_chars} min={0} max={4000} onChange={(v) => set("customer_instructions_max_chars", v)} problems={fieldProblems("customer_instructions_max_chars")} />
            <NumberField label="Search candidates (top-k)" value={draft.retrieval_top_k} min={1} max={20} onChange={(v) => set("retrieval_top_k", v)} problems={fieldProblems("retrieval_top_k")} />
            <NumberField label="Minimum relevance score (0–1)" value={draft.retrieval_min_score} min={0} max={1} step={0.01} onChange={(v) => set("retrieval_min_score", v)} problems={fieldProblems("retrieval_min_score")} />
          </div>
        </div>
      )}

      {tab === "access" && (
        <div className="space-y-4">
          <Toggle label="Sign-up open" hint="When closed, new accounts can't register." checked={draft.registration_open} onChange={(v) => set("registration_open", v)} />
          <NumberField label="Daily token limit per customer (0 = no limit)" hint="Admins are exempt." value={draft.daily_token_limit_per_user} min={0} onChange={(v) => set("daily_token_limit_per_user", v)} problems={fieldProblems("daily_token_limit_per_user")} />
          <Field label="Time zone for “today”" hint="IANA name, e.g. UTC or Asia/Kolkata." problems={fieldProblems("usage_day_timezone")}>
            <Input value={draft.usage_day_timezone} onChange={(e) => set("usage_day_timezone", e.target.value)} />
          </Field>
          <Toggle label="Keep the knowledge-gap log" hint="Unanswered questions, masked and without names, help you add missing documents." checked={draft.knowledge_gap_log_enabled} onChange={(v) => set("knowledge_gap_log_enabled", v)} />
        </div>
      )}

      {tab === "embeddings" && <EmbeddingsTab />}

      <div className={cn("sticky bottom-0 mt-6 flex flex-wrap items-center gap-3 border-t bg-background py-3", tab === "embeddings" && "hidden")}>
        <Button type="submit" disabled={!dirty || save.isPending || blocking}>
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
        <Button type="button" variant="ghost" disabled={!dirty} onClick={() => { setDraft(null); setProblems([]); }}>
          Discard changes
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

function ModelsTab({
  draft,
  set,
  fieldProblems,
}: {
  draft: RuntimeSettings;
  set: <K extends keyof RuntimeSettings>(k: K, v: RuntimeSettings[K]) => void;
  fieldProblems: (f: keyof RuntimeSettings) => string[];
}) {
  const models = useModels();
  const all = models.data?.models ?? [];
  return (
    <div className="space-y-4">
      <Field label="Default model" problems={fieldProblems("default_model")}>
        <select className="h-9 w-full rounded-md border bg-background px-2 text-sm" value={draft.default_model} onChange={(e) => set("default_model", e.target.value)}>
          {all.map((m) => (
            <option key={m.id} value={m.id}>
              {m.display_name}
            </option>
          ))}
        </select>
      </Field>
      <fieldset>
        <legend className="text-sm font-medium">Models customers may choose</legend>
        <div className="mt-2 space-y-1">
          {all.map((m) => (
            <label key={m.id} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="size-4 accent-primary"
                checked={draft.allowed_models.includes(m.id)}
                onChange={(e) =>
                  set("allowed_models", e.target.checked ? [...draft.allowed_models, m.id] : draft.allowed_models.filter((x) => x !== m.id))
                }
              />
              {m.display_name}
            </label>
          ))}
        </div>
        {fieldProblems("allowed_models").map((p) => (
          <p key={p} className="mt-1 text-xs text-destructive">{p}</p>
        ))}
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <NumberField label="Default temperature" value={draft.default_temperature} min={0} max={2} step={0.1} onChange={(v) => set("default_temperature", v)} problems={fieldProblems("default_temperature")} />
        <NumberField label="Default max reply tokens" value={draft.default_max_tokens} min={1} onChange={(v) => set("default_max_tokens", v)} problems={fieldProblems("default_max_tokens")} />
      </div>
      <Toggle label="Summarise long conversations" hint="An extra background AI call when old messages no longer fit the budget." checked={draft.summarization_enabled} onChange={(v) => set("summarization_enabled", v)} />
    </div>
  );
}

/** Where one request's context budget goes (a segmented bar: one whole split into parts). */
function BudgetBar({ budget, total }: { budget: BudgetPreview; total: number }) {
  const parts = [
    { label: "System message", value: budget.system_tokens, cls: "bg-[var(--series-1)]" },
    { label: "Evidence", value: budget.evidence_tokens, cls: "bg-[var(--series-2)]" },
    { label: "Minimum message", value: budget.min_message_tokens, cls: "bg-[var(--series-3)]" },
    { label: "History (what's left)", value: budget.history_tokens, cls: "bg-muted-foreground/30" },
  ];
  const sum = Math.max(total, parts.reduce((a, p) => a + p.value, 0));
  return (
    <section className="viz-root rounded-lg border p-4" aria-label="Context budget">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2 text-sm">
        <span className="font-medium">Context budget: {total.toLocaleString()} tokens per request</span>
        <span className="text-muted-foreground">
          Request incl. reply: {budget.request_tokens.toLocaleString()} tokens
          {budget.messages_per_minute != null && ` · about ${budget.messages_per_minute} messages per minute on the free tier`}
        </span>
      </div>
      <div className="flex h-7 w-full gap-[2px] overflow-hidden rounded" role="img" aria-label={parts.map((p) => `${p.label} ${p.value} tokens`).join(", ")}>
        {parts.map((p) =>
          p.value > 0 ? (
            <div
              key={p.label}
              className={cn("h-full rounded-[4px]", p.cls)}
              style={{ width: `${(p.value / sum) * 100}%` }}
              title={`${p.label}: ${p.value.toLocaleString()} tokens`}
            />
          ) : null,
        )}
      </div>
      <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {parts.map((p) => (
          <li key={p.label} className="flex items-center gap-1.5">
            <span className={cn("inline-block size-2.5 rounded-sm", p.cls)} aria-hidden />
            {p.label} <span className="tabular-nums text-foreground">{p.value.toLocaleString()}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Field({ label, hint, problems = [], children }: { label: string; hint?: string; problems?: string[]; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Label className="block">
        <span className="mb-1.5 block">{label}</span>
        {children}
      </Label>
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      {problems.map((p) => (
        <p key={p} className="text-xs text-destructive">{p}</p>
      ))}
    </div>
  );
}

function NumberField({
  label,
  hint,
  value,
  onChange,
  min,
  max,
  step = 1,
  problems,
}: {
  label: string;
  hint?: string;
  value: number;
  onChange: (v: number) => void;
  min?: number;
  max?: number;
  step?: number;
  problems?: string[];
}) {
  return (
    <Field label={label} hint={hint} problems={problems}>
      <Input type="number" value={value} min={min} max={max} step={step} onChange={(e) => onChange(Number(e.target.value))} />
    </Field>
  );
}

function Toggle({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div>
      <label className="flex items-center gap-2 text-sm font-medium">
        <input type="checkbox" className="size-4 accent-primary" checked={checked} onChange={(e) => onChange(e.target.checked)} />
        {label}
      </label>
      {hint && <p className="ml-6 text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
