import { useMutation } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState, type FormEvent } from "react";
import { adminApi } from "../../api/admin";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

/** What the bot would retrieve for a question (§11.3). No AI call, so no quota is used. */
export function Playground() {
  const [query, setQuery] = useState("");
  const search = useMutation({ mutationFn: adminApi.search });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (query.trim()) search.mutate(query.trim());
  };
  const result = search.data;

  return (
    <div>
      <PageTitle
        title="Search playground"
        description="See which company passages the assistant would use for a question, with their scores. No AI call is made."
      />
      <form onSubmit={submit} className="flex gap-2">
        <Input aria-label="Question" placeholder="e.g. Can I return a damaged lamp?" value={query} onChange={(e) => setQuery(e.target.value)} />
        <Button type="submit" disabled={search.isPending}>
          <Search className="size-4" /> Search
        </Button>
      </form>
      <ErrorText error={search.error} />
      {result && (
        <div className="mt-4">
          <p className="mb-2 text-xs text-muted-foreground">
            Minimum score {result.min_score} · evidence budget {result.evidence_budget_tokens} tokens · {result.hits.length} candidates
          </p>
          {result.hits.length === 0 && <p className="text-sm text-muted-foreground">No company documents are indexed yet.</p>}
          <ol className="space-y-2" data-testid="playground-results">
            {result.hits.map((h) => (
              <li key={`${h.rank}-${h.title}`} className={cn("rounded-md border p-3", !h.included && "opacity-70")}>
                <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-medium">#{h.rank}</span>
                  {h.label && <span className="rounded bg-primary px-1.5 py-0.5 font-medium text-primary-foreground">{h.label}</span>}
                  <span className="font-medium">{h.title}</span>
                  {h.page_start && <span className="text-muted-foreground">p. {h.page_start}</span>}
                  <span className="tabular-nums text-muted-foreground">score {h.score.toFixed(3)}</span>
                  <span className={h.included ? "text-emerald-700 dark:text-emerald-300" : "text-muted-foreground"}>
                    {h.included ? "Would be used" : h.passes_threshold ? "Relevant, but doesn't fit the budget" : "Below the minimum score"}
                  </span>
                </div>
                {h.heading && <div className="text-xs text-muted-foreground">{h.heading}</div>}
                <p className="whitespace-pre-wrap text-sm">{h.text}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}
