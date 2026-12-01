import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { adminApi } from "../../api/admin";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import { ErrorText, PageTitle } from "./AdminLayout";

/** V4 step 5: support tickets customers confirmed in chat. Closing and reopening are audited. */
export function TicketsPage() {
  const [status, setStatus] = useState<"open" | "closed">("open");
  const qc = useQueryClient();
  const tickets = useQuery({ queryKey: ["admin", "tickets", status], queryFn: () => adminApi.tickets(status) });
  const update = useMutation({
    mutationFn: ({ id, s }: { id: string; s: "open" | "closed" }) => adminApi.updateTicket(id, s),
    onSettled: () => qc.invalidateQueries({ queryKey: ["admin", "tickets"] }),
  });

  return (
    <div>
      <PageTitle
        title="Support tickets"
        description="Created by the assistant only after the customer confirmed them in the chat."
      />
      <div role="tablist" className="mb-4 flex gap-1 border-b">
        {(["open", "closed"] as const).map((s) => (
          <button
            key={s}
            role="tab"
            aria-selected={status === s}
            onClick={() => setStatus(s)}
            className={cn(
              "cursor-pointer border-b-2 px-3 py-2 text-sm capitalize",
              status === s ? "border-primary font-medium" : "border-transparent text-muted-foreground",
            )}
          >
            {s}
          </button>
        ))}
      </div>
      <ErrorText error={tickets.error ?? update.error} />
      {tickets.data?.length === 0 && (
        <p className="text-sm text-muted-foreground">{status === "open" ? "No open tickets." : "No closed tickets."}</p>
      )}
      <ul className="space-y-2" data-testid="tickets-list">
        {tickets.data?.map((t) => (
          <li key={t.id} className="flex flex-wrap items-start gap-3 rounded-md border p-3" data-testid="ticket">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">
                {t.reference} · {t.topic_label}
                {t.order_number && <span className="font-normal text-muted-foreground"> · order {t.order_number}</span>}
              </p>
              <p className="mt-1 whitespace-pre-wrap break-words text-sm">{t.description}</p>
              <p className="mt-1 text-xs text-muted-foreground">
                {t.user_email ?? "Deleted account"} · {new Date(t.created_at).toLocaleString()}
              </p>
            </div>
            <Button
              size="sm"
              variant="outline"
              disabled={update.isPending}
              onClick={() => update.mutate({ id: t.id, s: t.status === "open" ? "closed" : "open" })}
            >
              {t.status === "open" ? "Close" : "Reopen"}
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
