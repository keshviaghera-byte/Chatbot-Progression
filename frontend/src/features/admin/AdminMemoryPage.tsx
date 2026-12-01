import { useMutation, useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { adminApi } from "../../api/admin";
import { ApiError } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Banner, ErrorText, PageTitle } from "./AdminLayout";
import { Field, NumberField, Toggle } from "./fields";
import { useSettingsEditor } from "./useSettingsEditor";

const DROP_REASONS: Record<string, string> = {
  quote_not_from_customer: "not in the customer's own words",
  duplicate: "already remembered",
  payment: "payment details",
  secret: "passwords / OTPs",
  government_id: "ID numbers",
  contact_details: "contact details",
  address: "addresses",
  health: "health",
  sensitive_category: "beliefs and other sensitive topics",
  other_people: "about other people",
  identity_claim: "role or identity claims",
  unknown_key: "not an allowed kind of fact",
  unknown_kind: "not an allowed kind",
  unknown_ref: "update of an unknown memory",
  too_many: "over 3 changes in one run",
  limit: "customer at the memory limit",
  invalid_json: "unreadable model answer",
  json_validate_failed: "model couldn't produce JSON",
  daily_limit: "customer over the daily limit",
};

/** V5 step 5: memory settings, numbers only (never what customers' memories say), and deletion on request. */
export function AdminMemoryPage() {
  const { saved, draft, save, set, fieldProblems, dirty, blocking, notice, discard } = useSettingsEditor();
  const stats = useQuery({ queryKey: ["admin", "memory-stats"], queryFn: adminApi.memoryStats });
  if (!draft || !saved.data) return <ErrorText error={saved.error} />;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  const s = stats.data;

  return (
    <div className="space-y-6">
      <PageTitle
        title="Memory"
        description="The assistant can remember a few useful things each customer tells it (preferences, city, sizes, open issues) and use them in later chats. Customers opt in, see and delete everything on their Memory page. Admins never see what is remembered."
      />
      <form onSubmit={submit} className="space-y-4 rounded-lg border p-4">
        <Toggle
          label="Remember things about customers"
          hint="Off: nothing is learned or used. On: each customer is asked once in the chat and can turn it off."
          checked={draft.memory_enabled}
          onChange={(v) => set("memory_enabled", v)}
        />
        <Toggle
          label="Learn automatically from conversations"
          hint="Off: only when a customer asks (“remember that…”) or adds a memory themselves. Each run is one small AI request (about 500 tokens)."
          checked={draft.memory_auto_extract}
          onChange={(v) => set("memory_auto_extract", v)}
        />
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberField label="Learn every N customer messages" value={draft.memory_extract_every} min={1} max={20} onChange={(v) => set("memory_extract_every", v)} problems={fieldProblems("memory_extract_every")} />
          <NumberField label="Memories per reply (most relevant)" value={draft.memory_top_k} min={1} max={10} onChange={(v) => set("memory_top_k", v)} problems={fieldProblems("memory_top_k")} />
          <NumberField label="Minimum relevance (0–1)" hint="Higher = fewer, more related memories in each reply." value={draft.memory_min_score} min={0} max={1} step={0.01} onChange={(v) => set("memory_min_score", v)} problems={fieldProblems("memory_min_score")} />
          <NumberField label="Memory tokens per request" hint="Dropped before documents when space is short." value={draft.memory_budget_tokens} min={50} max={1000} onChange={(v) => set("memory_budget_tokens", v)} problems={fieldProblems("memory_budget_tokens")} />
          <NumberField label="Forget ongoing issues after (days)" value={draft.memory_context_days} min={7} max={365} onChange={(v) => set("memory_context_days", v)} problems={fieldProblems("memory_context_days")} />
          <NumberField label="Memories per customer (at most)" value={draft.memory_max_per_user} min={10} max={1000} onChange={(v) => set("memory_max_per_user", v)} problems={fieldProblems("memory_max_per_user")} />
        </div>
        <div className="flex flex-wrap items-center gap-3 border-t pt-3">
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
      </form>

      <section className="rounded-lg border p-4" aria-labelledby="memory-stats" data-testid="memory-stats">
        <h3 id="memory-stats" className="mb-2 font-medium">In numbers</h3>
        <ErrorText error={stats.error} />
        {s && (
          <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            <dt className="text-muted-foreground">Customers with memory on / off / not asked yet</dt>
            <dd>{s.customers.on} / {s.customers.off} / {s.customers.undecided}</dd>
            <dt className="text-muted-foreground">Customers with memories</dt>
            <dd>{s.customers_with_memories}</dd>
            <dt className="text-muted-foreground">Memories: preferences / about the customer / ongoing issues</dt>
            <dd>{s.memories.preference} / {s.memories.profile} / {s.memories.context}</dd>
            <dt className="text-muted-foreground">Earlier versions kept for Undo (30 days)</dt>
            <dd>{s.kept_for_undo}</dd>
            <dt className="text-muted-foreground">Learning runs, last {s.extractions.days} days (asked / failed)</dt>
            <dd>{s.extractions.runs} ({s.extractions.explicit} asked, {s.extractions.failed} failed) · {s.extractions.tokens.toLocaleString()} tokens</dd>
            <dt className="text-muted-foreground">Proposed by the model / stored</dt>
            <dd>{s.extractions.proposed} / {s.extractions.stored}</dd>
            <dt className="text-muted-foreground">Not stored, and why</dt>
            <dd data-testid="memory-dropped">
              {Object.keys(s.extractions.dropped).length === 0
                ? "—"
                : Object.entries(s.extractions.dropped)
                    .map(([reason, n]) => `${n} ${DROP_REASONS[reason] ?? reason}`)
                    .join(" · ")}
            </dd>
          </dl>
        )}
      </section>

      <AccountMemory />
    </div>
  );
}

function AccountMemory() {
  const [email, setEmail] = useState("");
  const [confirm, setConfirm] = useState(false);
  const lookup = useMutation({ mutationFn: adminApi.memoryAccount, onSuccess: () => setConfirm(false) });
  const remove = useMutation({ mutationFn: adminApi.deleteAccountMemory, onSuccess: () => lookup.reset() });
  return (
    <section className="space-y-2 rounded-lg border p-4" aria-labelledby="memory-account">
      <h3 id="memory-account" className="font-medium">Delete a customer's memories</h3>
      <p className="text-sm text-muted-foreground">For a customer who asks you to. You see how many memories there are, never what they say. Audited.</p>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (email.trim()) lookup.mutate(email.trim());
        }}
      >
        <Field label="Account email">
          <Input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="customer@example.com" className="w-64" />
        </Field>
        <Button type="submit" size="sm" variant="outline" disabled={!email.trim() || lookup.isPending}>Look up</Button>
      </form>
      {lookup.data && (
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="memory-account">
          <span>
            {lookup.data.email}: {lookup.data.memories} {lookup.data.memories === 1 ? "memory" : "memories"} · memory{" "}
            {lookup.data.enabled === null ? "not decided" : lookup.data.enabled ? "on" : "off"}
          </span>
          {lookup.data.memories > 0 &&
            (!confirm ? (
              <Button size="sm" variant="outline" onClick={() => setConfirm(true)}>Delete all</Button>
            ) : (
              <Button size="sm" variant="destructive" onClick={() => remove.mutate(lookup.data!.email)} disabled={remove.isPending}>
                Yes, delete {lookup.data.memories}
              </Button>
            ))}
        </div>
      )}
      {remove.data && <p role="status" className="text-sm">Deleted {remove.data.deleted} memories of {remove.data.email}.</p>}
      <ErrorText error={lookup.error ?? remove.error} />
    </section>
  );
}
