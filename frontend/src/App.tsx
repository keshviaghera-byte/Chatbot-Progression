import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Menu, X } from "lucide-react";
import { useState } from "react";
import { BrowserRouter, Navigate, Outlet, Route, Routes, useParams } from "react-router";
import { ApiError } from "./api/client";
import { Button } from "./components/ui/button";
import { AuthPage } from "./features/auth/AuthPage";
import { useSession } from "./features/auth/useSession";
import { ChatPage } from "./features/chat/ChatPage";
import { Sidebar } from "./features/conversations/Sidebar";
import { AdminMemoryPage } from "./features/admin/AdminMemoryPage";
import { AdminLayout } from "./features/admin/AdminLayout";
import { AuditLog } from "./features/admin/AuditLog";
import { DocumentDetail } from "./features/admin/DocumentDetail";
import { GapsPage } from "./features/admin/GapsPage";
import { KnowledgePage } from "./features/admin/KnowledgePage";
import { Playground } from "./features/admin/Playground";
import { RagPipelinePage } from "./features/admin/RagPipelinePage";
import { EvalComparePage } from "./features/admin/evals/EvalComparePage";
import { EvalDatasetPage } from "./features/admin/evals/EvalDatasetPage";
import { EvalDatasetsPage } from "./features/admin/evals/EvalDatasetsPage";
import { EvalRunPage } from "./features/admin/evals/EvalRunPage";
import { EvalsPage } from "./features/admin/evals/EvalsPage";
import { SettingsPage } from "./features/admin/SettingsPage";
import { TicketsPage } from "./features/admin/TicketsPage";
import { ToolsPage } from "./features/admin/ToolsPage";
import { UsageDashboard } from "./features/admin/UsageDashboard";
import { OperationsPage } from "./features/admin/OperationsPage";
import { UsersPage } from "./features/admin/UsersPage";
import { MemoryPage } from "./features/memory/MemoryPage";
import { MyFilesPage } from "./features/files/MyFilesPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      // Don't retry client errors (401/404/...); retry transient ones once.
      retry: (count, err) => !(err instanceof ApiError && err.status >= 400 && err.status < 500) && count < 1,
    },
  },
});

function RequireAuth() {
  const session = useSession();
  if (session.isLoading) return <FullPageMessage text="Loading…" />;
  if (session.error) return <FullPageMessage text="The server is unavailable. Please try again shortly." />;
  if (!session.data) return <Navigate to="/login" replace />;
  return <Outlet />;
}

/** Navigation guard only: every /api/admin endpoint checks the role itself (403 for customers). */
function RequireAdmin() {
  const session = useSession();
  if (session.data?.role !== "admin") return <Navigate to="/" replace />;
  return <Outlet />;
}

function AppLayout() {
  const [drawerOpen, setDrawerOpen] = useState(false);
  return (
    <div className="flex h-full">
      <aside className="hidden w-72 shrink-0 border-r md:block">
        <Sidebar />
      </aside>
      {drawerOpen && (
        <div className="fixed inset-0 z-40 md:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setDrawerOpen(false)} />
          <aside className="relative h-full w-72 max-w-[85%] border-r bg-background">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Close menu"
              className="absolute right-2 top-3 z-10"
              onClick={() => setDrawerOpen(false)}
            >
              <X className="size-4" />
            </Button>
            <Sidebar onNavigate={() => setDrawerOpen(false)} />
          </aside>
        </div>
      )}
      <main className="relative flex min-w-0 flex-1 flex-col">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Open menu"
          className="absolute left-2 top-2.5 z-10 md:hidden"
          onClick={() => setDrawerOpen(true)}
        >
          <Menu className="size-4" />
        </Button>
        <div className="min-h-0 flex-1 pl-8 md:pl-0">
          <Outlet />
        </div>
      </main>
    </div>
  );
}

function ConversationRoute() {
  const { conversationId } = useParams();
  // key: fresh chat state per conversation
  return <ChatPage key={conversationId} conversationId={conversationId} />;
}

function FullPageMessage({ text }: { text: string }) {
  return <div className="flex h-full items-center justify-center text-sm text-muted-foreground">{text}</div>;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" />} />
          <Route path="/register" element={<AuthPage mode="register" />} />
          <Route element={<RequireAuth />}>
            <Route element={<AppLayout />}>
              <Route index element={<ChatPage key="new" />} />
              <Route path="/c/:conversationId" element={<ConversationRoute />} />
              <Route path="/files" element={<MyFilesPage />} />
              <Route path="/memory" element={<MemoryPage />} />
              <Route element={<RequireAdmin />}>
                <Route path="/admin" element={<AdminLayout />}>
                  <Route index element={<Navigate to="knowledge" replace />} />
                  <Route path="knowledge" element={<KnowledgePage />} />
                  <Route path="knowledge/:documentId" element={<DocumentDetail />} />
                  <Route path="playground" element={<Playground />} />
                  <Route path="rag" element={<RagPipelinePage />} />
                  <Route path="evals" element={<EvalsPage />} />
                  <Route path="evals/compare" element={<EvalComparePage />} />
                  <Route path="evals/datasets" element={<EvalDatasetsPage />} />
                  <Route path="evals/datasets/:datasetId" element={<EvalDatasetPage />} />
                  <Route path="evals/:runId" element={<EvalRunPage />} />
                  <Route path="settings" element={<SettingsPage />} />
                  <Route path="users" element={<UsersPage />} />
                  <Route path="usage" element={<UsageDashboard />} />
                  <Route path="operations" element={<OperationsPage />} />
                  <Route path="gaps" element={<GapsPage />} />
                  <Route path="tickets" element={<TicketsPage />} />
                  <Route path="tools" element={<ToolsPage />} />
                  <Route path="memory" element={<AdminMemoryPage />} />
                  <Route path="audit" element={<AuditLog />} />
                </Route>
              </Route>
            </Route>
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
