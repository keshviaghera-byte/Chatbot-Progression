import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain } from "lucide-react";
import { Link } from "react-router";
import { customerApi, memoryKey } from "../../api/customer";
import { Button } from "../../components/ui/button";

/** V5 consent (owner decision 3): asked once, in the chat, when the shop has switched memory on. */
export function MemoryOptIn() {
  const qc = useQueryClient();
  const memory = useQuery({ queryKey: memoryKey, queryFn: customerApi.memory });
  const decide = useMutation({
    mutationFn: customerApi.setMemoryConsent,
    onSuccess: (data) => qc.setQueryData(memoryKey, data),
  });
  if (!memory.data?.available || memory.data.enabled !== null) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 border-b bg-accent/50 px-4 py-2 text-sm md:px-6" role="region" aria-label="Memory" data-testid="memory-opt-in">
      <Brain className="size-4 shrink-0" aria-hidden />
      <p className="min-w-0 flex-1">
        Let the assistant remember useful things between chats, like your preferred language or your city? You can see,
        change and delete everything on the <Link to="/memory" className="underline">Memory</Link> page. Payment details,
        passwords, IDs and health are never stored.
      </p>
      <Button size="sm" onClick={() => decide.mutate(true)} disabled={decide.isPending}>
        Turn on
      </Button>
      <Button size="sm" variant="outline" onClick={() => decide.mutate(false)} disabled={decide.isPending}>
        Not now
      </Button>
    </div>
  );
}
