import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { adminApi } from "../../api/admin";
import type { AdminUser } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { useSession } from "../auth/useSession";
import { ErrorText, PageTitle } from "./AdminLayout";

const SOURCE: Record<AdminUser["role_source"], string> = {
  env: "ADMIN_EMAILS (server config)",
  cli: "created with the CLI",
  admin: "set by an admin",
  signup: "signed up",
};

/** Users and roles (§11.5). Env-managed admins and the last active admin are protected by the backend. */
export function UsersPage() {
  const [query, setQuery] = useState("");
  const [applied, setApplied] = useState("");
  const me = useSession().data;
  const qc = useQueryClient();
  const users = useInfiniteQuery({
    queryKey: ["admin", "users", applied],
    queryFn: ({ pageParam }) => adminApi.users({ query: applied, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { role?: "admin" | "customer"; disabled?: boolean } }) =>
      adminApi.updateUser(id, body),
    onSettled: () => qc.invalidateQueries({ queryKey: ["admin", "users"] }),
  });
  const rows = users.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <div>
      <PageTitle title="Users" description="Admins can't read customers' chats or files; they manage roles and access only." />
      <form
        className="mb-4 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied(query.trim());
        }}
      >
        <Input aria-label="Search by email" placeholder="Search by email" value={query} onChange={(e) => setQuery(e.target.value)} />
        <Button type="submit" variant="outline">
          Search
        </Button>
      </form>
      <ErrorText error={users.error ?? update.error} />
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-sm" data-testid="users-table">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
            <tr>
              <th className="px-3 py-2 font-medium">Email</th>
              <th className="px-3 py-2 font-medium">Role</th>
              <th className="px-3 py-2 font-medium">Status</th>
              <th className="px-3 py-2 font-medium">Last active</th>
              <th className="px-3 py-2 font-medium">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((u) => {
              const self = u.id === me?.id;
              const envManaged = u.role_source === "env";
              return (
                <tr key={u.id} className="border-t" data-testid="user-row">
                  <td className="px-3 py-2">
                    {u.email}
                    {self && <span className="ml-1 text-xs text-muted-foreground">(you)</span>}
                  </td>
                  <td className="px-3 py-2">
                    <span className="font-medium">{u.role === "admin" ? "Admin" : "Customer"}</span>
                    <div className="text-xs text-muted-foreground">{SOURCE[u.role_source]}</div>
                  </td>
                  <td className="px-3 py-2">{u.disabled ? <span className="text-destructive">Disabled</span> : "Active"}</td>
                  <td className="px-3 py-2 text-muted-foreground">
                    {u.last_active_at ? new Date(u.last_active_at).toLocaleString() : "—"}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-right">
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={envManaged || update.isPending}
                      title={envManaged ? "Managed by ADMIN_EMAILS in the server config" : undefined}
                      onClick={() =>
                        update.mutate({ id: u.id, body: { role: u.role === "admin" ? "customer" : "admin" } })
                      }
                    >
                      {u.role === "admin" ? "Make customer" : "Make admin"}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={self || update.isPending}
                      title={self ? "You can't disable your own account" : undefined}
                      onClick={() => {
                        if (u.disabled || window.confirm(`Disable ${u.email}? They are signed out immediately.`))
                          update.mutate({ id: u.id, body: { disabled: !u.disabled } });
                      }}
                    >
                      {u.disabled ? "Enable" : "Disable"}
                    </Button>
                  </td>
                </tr>
              );
            })}
            {!users.isLoading && rows.length === 0 && (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-center text-muted-foreground">
                  No users found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {users.hasNextPage && (
        <Button className="mt-3" variant="outline" size="sm" disabled={users.isFetchingNextPage} onClick={() => users.fetchNextPage()}>
          Load more
        </Button>
      )}
    </div>
  );
}
