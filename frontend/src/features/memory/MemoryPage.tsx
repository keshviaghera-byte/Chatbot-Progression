import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, Download, Pencil, Trash2, Undo2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { ApiError } from "../../api/client";
import { customerApi, memoryExportUrl, memoryKey } from "../../api/customer";
import type { MemoryItem, MemoryKind } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

const KINDS: { kind: MemoryKind; title: string; hint: string }[] = [
  { kind: "preference", title: "Preferences", hint: "How you like answers and deliveries." },
  { kind: "profile", title: "About you", hint: "Your city, sizes, devices, membership: never your address or contact details." },
  { kind: "context", title: "Ongoing issues", hint: "Open refunds or tickets. Forgotten automatically after a while." },
];

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" }) : "";
}

/** V5: everything the assistant remembers about you, to see, correct, delete or export (roadmap §34.5). */
export function MemoryPage() {
  const qc = useQueryClient();
  const memory = useQuery({ queryKey: memoryKey, queryFn: customerApi.memory });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: memoryKey });
    void qc.invalidateQueries({ queryKey: ["messages"] });
  };
  const consent = useMutation({ mutationFn: customerApi.setMemoryConsent, onSuccess: (d) => qc.setQueryData(memoryKey, d) });
  const removeAll = useMutation({ mutationFn: customerApi.deleteAllMemory, onSuccess: refresh });
  const [confirmAll, setConfirmAll] = useState(false);
  const data = memory.data;
  const active = data?.items.filter((m) => m.status === "active") ?? [];
  const earlier = data?.items.filter((m) => m.status === "superseded") ?? [];

  return (
    <div className="h-full overflow-y-auto">
      <header className="flex h-12 items-center gap-2 border-b px-4 md:px-6">
        <Brain className="size-4" aria-hidden />
        <h1 className="text-sm font-medium">Memory</h1>
      </header>
      <div className="mx-auto max-w-3xl space-y-6 p-4 md:p-6">
        {memory.error && <p role="alert" className="text-sm text-destructive">{memory.error.message}</p>}
        {data && (
          <section className="space-y-2 rounded-lg border p-4">
            <p className="text-sm">
              The assistant can remember a few useful things you tell it, like your preferred language or your city, and use
              them in later chats when they're relevant. It only learns from what you write, never stores payment details,
              passwords, ID numbers, addresses, contact details, health, beliefs or anything about other people, and you can
              change or delete everything here. Temporary chats are never remembered.
            </p>
            {!data.available ? (
              <p className="text-sm text-muted-foreground" data-testid="memory-unavailable">
                Memory is switched off for this assistant. You can still see, delete and export what is stored.
              </p>
            ) : (
              <label className="flex items-center gap-2 text-sm font-medium">
                <input
                  type="checkbox"
                  className="size-4 accent-primary"
                  checked={data.enabled === true}
                  onChange={(e) => consent.mutate(e.target.checked)}
                  aria-label="Let the assistant remember"
                />
                Let the assistant remember
                {data.enabled === false && <span className="font-normal text-muted-foreground">(off: nothing new is learned or used)</span>}
              </label>
            )}
          </section>
        )}

        {data?.available && data.enabled && <AddMemory onAdded={refresh} />}

        {data && active.length === 0 && <p className="text-sm text-muted-foreground">Nothing is remembered yet.</p>}
        {KINDS.map(({ kind, title, hint }) => {
          const items = active.filter((m) => m.kind === kind);
          if (!items.length) return null;
          return (
            <section key={kind} aria-labelledby={`memory-${kind}`}>
              <h2 id={`memory-${kind}`} className="text-sm font-semibold">{title}</h2>
              <p className="mb-2 text-xs text-muted-foreground">{hint}</p>
              <ul className="divide-y rounded-md border" data-testid={`memory-list-${kind}`}>
                {items.map((m) => (
                  <MemoryRow key={m.id} memory={m} earlier={earlier.filter((e) => e.id === m.previous_id)} onChange={refresh} />
                ))}
              </ul>
            </section>
          );
        })}

        {earlier.some((e) => !active.some((a) => a.previous_id === e.id)) && (
          <section aria-labelledby="memory-forgotten">
            <h2 id="memory-forgotten" className="text-sm font-semibold">Recently forgotten</h2>
            <p className="mb-2 text-xs text-muted-foreground">Not used any more; kept 30 days so you can bring them back.</p>
            <ul className="divide-y rounded-md border">
              {earlier
                .filter((e) => !active.some((a) => a.previous_id === e.id))
                .map((m) => (
                  <MemoryRow key={m.id} memory={m} earlier={[]} onChange={refresh} />
                ))}
            </ul>
          </section>
        )}

        {data && data.items.length > 0 && (
          <section className="flex flex-wrap items-center gap-2 border-t pt-4">
            <a href={memoryExportUrl} download className="inline-flex items-center gap-1 text-sm underline">
              <Download className="size-4" aria-hidden /> Download my memories (JSON)
            </a>
            <span className="flex-1" />
            {!confirmAll ? (
              <Button variant="outline" size="sm" onClick={() => setConfirmAll(true)}>
                Delete all memories
              </Button>
            ) : (
              <>
                <span className="text-sm">Delete everything the assistant remembers about you?</span>
                <Button variant="destructive" size="sm" onClick={() => removeAll.mutate()} disabled={removeAll.isPending}>
                  Yes, delete all
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmAll(false)}>
                  Keep them
                </Button>
              </>
            )}
          </section>
        )}
      </div>
    </div>
  );
}

function AddMemory({ onAdded }: { onAdded: () => void }) {
  const [kind, setKind] = useState<MemoryKind>("preference");
  const [text, setText] = useState("");
  const add = useMutation({
    mutationFn: () => customerApi.addMemory(kind, text.trim()),
    onSuccess: () => {
      setText("");
      onAdded();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (text.trim()) add.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-2 rounded-lg border p-4" aria-label="Add a memory">
      <h2 className="text-sm font-semibold">Add something to remember</h2>
      <div className="flex flex-wrap gap-2">
        <select aria-label="Kind" className="h-9 rounded-md border bg-background px-2 text-sm" value={kind} onChange={(e) => setKind(e.target.value as MemoryKind)}>
          {KINDS.map((k) => (
            <option key={k.kind} value={k.kind}>{k.title}</option>
          ))}
        </select>
        <Input aria-label="What to remember" className="min-w-0 flex-1" maxLength={200} value={text} onChange={(e) => setText(e.target.value)} placeholder="e.g. Prefers answers in Hindi." />
        <Button type="submit" size="sm" disabled={!text.trim() || add.isPending}>
          Remember
        </Button>
      </div>
      {add.error && <p role="alert" className="text-sm text-destructive">{add.error instanceof ApiError ? add.error.message : "Couldn't save it."}</p>}
    </form>
  );
}

function MemoryRow({ memory, earlier, onChange }: { memory: MemoryItem; earlier: MemoryItem[]; onChange: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(memory.text);
  const save = useMutation({
    mutationFn: () => customerApi.editMemory(memory.id, text.trim()),
    onSuccess: () => {
      setEditing(false);
      onChange();
    },
  });
  const remove = useMutation({ mutationFn: () => customerApi.deleteMemory(memory.id), onSuccess: onChange });
  const restore = useMutation({ mutationFn: () => customerApi.undoMemory(memory.id), onSuccess: onChange });
  const p = memory.provenance;
  const from =
    memory.source === "manual"
      ? "Added by you"
      : memory.source === "edited"
        ? "Edited by you"
        : p?.conversation_deleted
          ? "From a deleted chat"
          : p?.conversation_id
            ? null
            : "From a chat";
  return (
    <li className="space-y-1 p-3 text-sm" data-testid="memory-row" data-status={memory.status}>
      {editing ? (
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Input aria-label="Memory text" className="min-w-0 flex-1" maxLength={200} value={text} onChange={(e) => setText(e.target.value)} />
          <Button type="submit" size="sm" disabled={!text.trim() || save.isPending}>Save</Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
        </form>
      ) : (
        <div className="flex flex-wrap items-start gap-2">
          <p className={memory.status === "superseded" ? "min-w-0 flex-1 text-muted-foreground" : "min-w-0 flex-1"}>{memory.text}</p>
          {memory.status === "active" ? (
            <>
              <Button size="icon-sm" variant="ghost" aria-label={`Edit “${memory.text}”`} onClick={() => setEditing(true)}>
                <Pencil className="size-4" />
              </Button>
              <Button size="icon-sm" variant="ghost" aria-label={`Delete “${memory.text}”`} onClick={() => remove.mutate()} disabled={remove.isPending}>
                <Trash2 className="size-4" />
              </Button>
            </>
          ) : (
            <Button size="sm" variant="outline" onClick={() => restore.mutate()} disabled={restore.isPending}>
              <Undo2 className="size-4" /> Bring back
            </Button>
          )}
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        {from ?? (
          <>
            From your chat <Link to={`/c/${p!.conversation_id}`} className="underline">“{p!.conversation_title}”</Link>
          </>
        )}
        {" · "}
        {when(memory.created_at)}
        {memory.use_count > 0 && ` · used ${memory.use_count}×`}
        {memory.expires_at && ` · forgotten after ${when(memory.expires_at)}`}
        {p?.quote && <span className="block italic">You wrote: “{p.quote}”</span>}
      </p>
      {earlier.map((e) => (
        <p key={e.id} className="text-xs text-muted-foreground" data-testid="memory-earlier">
          Earlier: {e.text} ·{" "}
          <button type="button" className="underline" onClick={() => restore.mutate()} disabled={restore.isPending}>
            Go back to this
          </button>
        </p>
      ))}
      {(save.error ?? remove.error ?? restore.error) && (
        <p role="alert" className="text-xs text-destructive">{(save.error ?? remove.error ?? restore.error)!.message}</p>
      )}
    </li>
  );
}
