import { lazy, StrictMode, Suspense, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { AlertPage, AlertsPage } from "./alerts";
import { api, ApiError, messageOf, type User, whenSignedOut, workInWorkspace } from "./api";
import { SetupPage, SignInPage } from "./auth";
import { BackupsPage } from "./backups";
import { CatalogPage, SchemaPage, TablePage } from "./catalog";
import { ConnectedPage, ConnectedTablePage } from "./connected";
import { ConnectionPage, ConnectionsPage } from "./connections";
import { AiModelsPage } from "./ai-models";
import { CostsPage } from "./costs";
import { Home } from "./home";
import { JobPage, JobRunPage, JobsPage } from "./jobs";
import { MetricsPage } from "./metrics";
import { NewTablePage } from "./new-table";
import { NotebooksPage } from "./notebooks";
import { NotificationSettingsPage } from "./notification-settings";
import { NotificationsPage } from "./notify";
import { PackagesPage } from "./packages";
import { QueryLogPage } from "./query-log";
import { SamplesPage } from "./samples";
import { Shell } from "./shell";
import "./style.css";
import { SsoPage } from "./sso";
import { StatusPage } from "./status";
import { TokensPage } from "./tokens";
import { TrashPage } from "./trash";
import { UsersPage } from "./users";
import { WorkspacePage } from "./workspace";
import { WorkspacePage as OneWorkspacePage, WorkspacesPage } from "./workspaces";

// The code editor is large, so it loads when it is first needed.
const AppPage = lazy(() => import("./apps"));
const AppsPage = lazy(() => import("./apps").then((page) => ({ default: page.AppsPage })));
const EditAppPage = lazy(() => import("./edit-app"));
const DashboardPage = lazy(() => import("./dashboards"));
const DashboardsPage = lazy(() => import("./dashboards").then((page) => ({ default: page.DashboardsPage })));
const NotebookPage = lazy(() => import("./notebook"));
const ShifuPage = lazy(() => import("./shifu"));
const QualityPage = lazy(() => import("./shifu").then((page) => ({ default: page.QualityPage })));
const SkillsPage = lazy(() => import("./shifu").then((page) => ({ default: page.SkillsPage })));
const SqlPage = lazy(() => import("./sql"));

type State = { view: "loading" | "setup" | "sign-in" } | { view: "app"; user: User } | { view: "error"; text: string };

function App() {
  const [state, setState] = useState<State>({ view: "loading" });
  const enter = (user: User) => {
    // The server says where the person works when the tab doesn't know, or asked for a place that is gone.
    workInWorkspace(user.workspace);
    setState({ view: "app", user });
  };

  async function load() {
    try {
      const { setup_needed } = await api<{ setup_needed: boolean }>("/status");
      if (setup_needed) return setState({ view: "setup" });
      enter(await api<User>("/me"));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setState({ view: "sign-in" });
      else setState({ view: "error", text: messageOf(e) });
    }
  }

  useEffect(() => {
    whenSignedOut(() => setState({ view: "sign-in" }));
    load();
  }, []);

  if (state.view === "loading") return null;
  if (state.view === "error")
    return (
      <main className="center">
        <p role="alert">{state.text}</p>
        <button onClick={load}>Try again</button>
      </main>
    );
  if (state.view === "setup") return <SetupPage onDone={enter} onAlreadySetUp={load} />;
  if (state.view !== "app") return <SignInPage onDone={enter} />;

  const { user } = state;
  if (!user.workspace)
    return (
      <main className="center">
        <h1>No workspace yet</h1>
        <p>Hello {user.name}. You are not in a workspace yet. Ask an admin of LakeDojo to add you to one.</p>
        <button onClick={() => api("/logout", "POST").then(() => setState({ view: "sign-in" }), load)}>Sign out</button>
      </main>
    );
  return (
    <Routes>
      <Route
        path="/apps/:id/full"
        element={
          <Suspense>
            <AppPage user={user} full />
          </Suspense>
        }
      />
      <Route element={<Shell user={user} onSignedOut={() => setState({ view: "sign-in" })} />}>
        <Route index element={<Home user={user} />} />
        <Route path="/catalog" element={<CatalogPage user={user} />} />
        <Route path="/catalog/:schema" element={<SchemaPage />} />
        <Route path="/catalog/:schema/new-table" element={<NewTablePage />} />
        <Route path="/catalog/:schema/tables/:table" element={<TablePage />} />
        <Route path="/metrics" element={<MetricsPage user={user} />} />
        <Route path="/connected/:name" element={<ConnectedPage />} />
        <Route path="/connected/:name/tables/:schema/:table" element={<ConnectedTablePage />} />
        <Route path="/connections" element={<ConnectionsPage user={user} />} />
        <Route path="/connections/:name" element={<ConnectionPage user={user} />} />
        <Route path="/workspace" element={<WorkspacePage user={user} />} />
        <Route path="/trash" element={<TrashPage />} />
        <Route path="/sql" element={<SqlPage user={user} />} />
        <Route path="/sql/:id" element={<SqlPage user={user} />} />
        <Route path="/notebooks" element={<NotebooksPage />} />
        <Route path="/notebooks/:id" element={<NotebookPage user={user} />} />
        <Route path="/dashboards" element={<DashboardsPage />} />
        <Route path="/dashboards/:id" element={<DashboardPage user={user} />} />
        <Route path="/apps" element={<AppsPage />} />
        <Route path="/apps/:id" element={<AppPage user={user} />} />
        <Route path="/apps/:id/edit" element={<EditAppPage user={user} />} />
        <Route path="/jobs" element={<JobsPage user={user} />} />
        <Route path="/jobs/:id" element={<JobPage user={user} />} />
        <Route path="/jobs/:id/runs/:run" element={<JobRunPage />} />
        <Route path="/alerts" element={<AlertsPage user={user} />} />
        <Route path="/alerts/:id" element={<AlertPage user={user} />} />
        <Route path="/notices" element={<NotificationsPage />} />
        <Route path="/samples" element={<SamplesPage user={user} />} />
        <Route path="/tokens" element={<TokensPage />} />
        <Route path="/shifu" element={<ShifuPage user={user} />} />
        {user.role === "admin" && <Route path="/shifu/quality" element={<QualityPage />} />}
        <Route path="/shifu/skills" element={<SkillsPage user={user} />} />
        <Route path="/shifu/:id" element={<ShifuPage user={user} />} />
        {user.role === "admin" && <Route path="/users" element={<UsersPage me={user} onMeChanged={load} />} />}
        {user.role === "admin" && <Route path="/sso" element={<SsoPage myEmail={user.email} />} />}
        {user.admin && <Route path="/workspaces" element={<WorkspacesPage user={user} onChanged={load} />} />}
        {user.manages && <Route path="/workspaces/:id" element={<OneWorkspacePage user={user} onChanged={load} />} />}
        {user.role === "admin" && <Route path="/status" element={<StatusPage />} />}
        <Route path="/ai-models" element={<AiModelsPage user={user} />} />
        {user.role === "admin" && <Route path="/query-log" element={<QueryLogPage user={user} />} />}
        {user.role === "admin" && <Route path="/costs" element={<CostsPage />} />}
        {user.role === "admin" && <Route path="/packages" element={<PackagesPage />} />}
        {user.role === "admin" && <Route path="/backups" element={<BackupsPage />} />}
        {user.role === "admin" && <Route path="/notifications" element={<NotificationSettingsPage />} />}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
