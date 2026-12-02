import { Activity, BarChart3, BookOpen, Brain, FileSearch, FlaskConical, HelpCircle, LifeBuoy, ScrollText, Settings, Users, Workflow, Wrench } from "lucide-react";
import { NavLink, Outlet } from "react-router";
import { cn } from "../../lib/utils";

const SECTIONS = [
  { to: "/admin/knowledge", label: "Knowledge base", icon: BookOpen },
  { to: "/admin/playground", label: "Search playground", icon: FileSearch },
  { to: "/admin/rag", label: "RAG pipeline", icon: Workflow },
  { to: "/admin/evals", label: "Evaluations", icon: FlaskConical },
  { to: "/admin/tools", label: "Tools", icon: Wrench },
  { to: "/admin/memory", label: "Memory", icon: Brain },
  { to: "/admin/settings", label: "Settings", icon: Settings },
  { to: "/admin/users", label: "Users", icon: Users },
  { to: "/admin/usage", label: "Usage", icon: BarChart3 },
  { to: "/admin/operations", label: "Operations", icon: Activity },
  { to: "/admin/gaps", label: "Knowledge gaps", icon: HelpCircle },
  { to: "/admin/tickets", label: "Tickets", icon: LifeBuoy },
  { to: "/admin/audit", label: "Audit log", icon: ScrollText },
];

/** The admin area (docs/v2-architecture.md §11). The backend enforces the role; this is navigation only. */
export function AdminLayout() {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-12 shrink-0 items-center border-b px-4 md:px-6">
        <h1 className="text-sm font-medium">Admin</h1>
      </header>
      <nav aria-label="Admin sections" className="flex shrink-0 gap-1 overflow-x-auto border-b px-2 md:px-4">
        {SECTIONS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              cn(
                "flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm",
                isActive ? "border-primary font-medium" : "border-transparent text-muted-foreground hover:text-foreground",
              )
            }
          >
            <Icon className="size-4" /> {label}
          </NavLink>
        ))}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-6xl p-4 md:p-6">
          <Outlet />
        </div>
      </div>
    </div>
  );
}

export function PageTitle({ title, description }: { title: string; description?: string }) {
  return (
    <div className="mb-4">
      <h2 className="text-lg font-semibold">{title}</h2>
      {description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}
    </div>
  );
}

export function Banner({ tone = "info", children }: { tone?: "info" | "warning" | "error"; children: React.ReactNode }) {
  const styles = {
    info: "bg-accent text-foreground",
    warning: "bg-amber-100 text-amber-950 dark:bg-amber-950 dark:text-amber-100",
    error: "bg-destructive-muted text-destructive",
  }[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cn("mb-4 rounded-md px-3 py-2 text-sm", styles)}>
      {children}
    </div>
  );
}

export function ErrorText({ error }: { error: unknown }) {
  if (!error) return null;
  const message = error instanceof Error ? error.message : "Something went wrong.";
  return (
    <p role="alert" className="text-sm text-destructive">
      {message}
    </p>
  );
}
