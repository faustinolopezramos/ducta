import { useEffect, useState, useMemo, lazy, Suspense } from "react";
import {
  createBrowserRouter,
  RouterProvider,
  Outlet,
  Navigate,
  useParams,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
const ReactQueryDevtools = lazy(() => import("@tanstack/react-query-devtools").then(m => ({ default: m.ReactQueryDevtools })));
import { colors } from "./theme/tokens";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ToastContainer } from "./components/Toast";
import { PerfMonitor } from "./components/ui/PerfMonitor";
import { useToastStack } from "./hooks/useModalStack";
import { useWorkspaceSelection } from "./hooks/useWorkspaceSelection";
import { initializeErrorHandling } from "./utils/errorHandler";
import { LoginPage } from "./pages/LoginPage";
import { ProtectedRoute } from "./components/Auth/ProtectedRoute";
import { RequireWorkspace } from "./components/Auth/RequireWorkspace";
import { ProjectsList } from "./components/ProjectsList";
import { ProjectPage } from "./pages/ProjectPage";
import { RunsTabs } from "./components/App/SectionTabs";
import { PipelinePage } from "./pages/PipelinePage";
import { useExecutionNotifications } from "./hooks/useExecutionNotifications";
import { useProjectList } from "./hooks/useProjects";

// ── Extracted sub-components ──────────────────────────────────────────────────
import { UnauthorizedRedirect } from "./components/App/UnauthorizedRedirect";
import { GitSetupGate } from "./components/App/GitSetupGate";
import { PageLoader, RootRedirect } from "./components/App/PageRedirects";
import { ConnectWorkspaceForm } from "./components/Workspace/ConnectWorkspaceForm";

// ── Lazy-loaded pages ────────────────────────────────────────────────────────
const ExecutionHistoryPage = lazy(() => import("./pages/ExecutionHistoryPage").then(m => ({ default: m.ExecutionHistoryPage })));
const GitPage              = lazy(() => import("./pages/GitPage")             .then(m => ({ default: m.GitPage })));
const MLOpsPage            = lazy(() => import("./pages/MLOpsPage")          .then(m => ({ default: m.MLOpsPage })));
const QualityPage          = lazy(() => import("./pages/QualityPage"));
const IngestionPage        = lazy(() => import("./pages/IngestionPage"));
const SchedulesPage        = lazy(() => import("./pages/SchedulesPage"));
const CertificatesPage       = lazy(() => import("./pages/CertificatesPage")                          .then(m => ({ default: m.CertificatesPage })));
const CertificateDetailPage  = lazy(() => import("./pages/CertificatesPage/CertificateDetailPage")    .then(m => ({ default: m.CertificateDetailPage })));
const VerifyCertificatePage  = lazy(() => import("./pages/VerifyCertificatePage")                     .then(m => ({ default: m.VerifyCertificatePage })));
const SentinelPage           = lazy(() => import("./pages/SentinelPage")                              .then(m => ({ default: m.SentinelPage })));
const IntentsPage            = lazy(() => import("./pages/IntentsPage")                               .then(m => ({ default: m.IntentsPage })));

const DatasetPage            = lazy(() => import("./pages/DatasetPage")                                .then(m => ({ default: m.DatasetPage })));
const CodePage               = lazy(() => import("./pages/CodePage")                                   .then(m => ({ default: m.CodePage })));
const StreamPage             = lazy(() => import("./pages/StreamPage")                                 .then(m => ({ default: m.StreamPage })));
const RunPage                = lazy(() => import("./pages/RunPage")                                    .then(m => ({ default: m.RunPage })));
const ProjectSettingsPage    = lazy(() => import("./pages/ProjectSettingsPage")                        .then(m => ({ default: m.ProjectSettingsPage })));

import { useUIStore } from "./store/uiStore";
import { routes } from "./utils/routes";
import { LegacyRedirect, ProjectScope, ToLastProject, WithProjectParam } from "./components/App/ProjectScope";

// ── Route helpers ─────────────────────────────────────────────────────────────

function WorkspaceShellWrapper() {
  const { selectedSource } = useWorkspaceSelection();
  if (!selectedSource) return null;
  return <Outlet />;
}

// Reads the projects itself so the router stays static: subscribing in App and
// closing `projects` into the route element would recreate the router (and
// re-render the whole tree) on every project change.
function ProjectsListRoute() {
  const { projects, isLoading, error, refetch } = useProjectList();
  // The dashboard names the workspace it is showing; it was never passed, so
  // the header always fell back to a generic line.
  const { selectedSource } = useWorkspaceSelection();
  return (
    <ProjectsList
      workspacePath={selectedSource ?? undefined}
      projects={projects}
      loading={isLoading}
      error={error}
      onRetry={refetch}
    />
  );
}

// Runs and Schedules are one rail section: one header, two tabs.
function ProjectRunsRoute() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  return (
    <ExecutionHistoryPage
      projectId={projectId}
      header={{
        title: "Runs",
        // Every Runs tab has a line here, so switching tabs never moves the tabs.
        description: "Every run of this project. Click a row for its logs; a CLI run opens its certificate.",
        tabs: <RunsTabs projectId={projectId} current="history" />,
      }}
    />
  );
}

function ProjectSchedulesRoute() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  return (
    <SchedulesPage
      projectId={projectId}
      header={{
        title: "Runs",
        description: "Pipelines that run on their own. Times are UTC.",
        tabs: <RunsTabs projectId={projectId} current="schedules" />,
      }}
    />
  );
}

function ProjectReliabilityRoute() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  return (
    <SentinelPage
      projectId={projectId}
      header={{
        title: "Runs",
        description: "Ducta Sentinel watches every run of this project.",
        tabs: <RunsTabs projectId={projectId} current="reliability" />,
      }}
    />
  );
}

function ProjectCertificatesRoute() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  return <CertificatesPage projectId={projectId} />;
}

// ── Main content shell ────────────────────────────────────────────────────────

export function AppContent() {
  const { isLoading: workspaceLoading } = useWorkspaceSelection();
  const theme = useUIStore(s => s.theme);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  const { toasts, dismiss } = useToastStack();

  useExecutionNotifications();

  useEffect(() => { initializeErrorHandling(); }, []);


  if (workspaceLoading) {
    return (
      <div style={{ backgroundColor: colors.bg, height: "100vh", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <div style={{ color: colors.textMuted, fontSize: "var(--text-base)", fontFamily: "var(--font-sans)" }}>
          Initializing…
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="ducta-app-root">
        <UnauthorizedRedirect />
        <GitSetupGate>
          <Suspense fallback={<PageLoader />}>
            <Outlet />
          </Suspense>
        </GitSetupGate>
      </div>
      <ToastContainer toasts={toasts} onDismiss={dismiss} />
    </>
  );
}

// ── Error fallback for React Router ──────────────────────────────────────────
function ErrorFallback() {
  return (
    <div style={{ padding: 40, fontFamily: "var(--font-sans)", background: "var(--bg)", minHeight: "100vh", display: "grid", placeItems: "center" }}>
      <div style={{ maxWidth: 600, textAlign: "center" }}>
        <h1 style={{ fontSize: "var(--text-xl)", fontWeight: 600, color: "var(--text)", marginBottom: 8 }}>Unexpected Application Error</h1>
        <p style={{ fontSize: "var(--text-base)", color: "var(--text-muted)", marginBottom: 16 }}>Check the browser console for detailed error information.</p>
        <button onClick={() => globalThis.location.reload()} style={{ marginTop: 16, padding: "8px 24px", border: "none", borderRadius: 6, background: "var(--primary)", color: "var(--primary-foreground)", cursor: "pointer", fontWeight: 600 }}>Reload</button>
      </div>
    </div>
  );
}

// ── App (QueryClient + Router) ────────────────────────────────────────────────

export default function App() {
  const [queryClient] = useState(() =>
    new QueryClient({ defaultOptions: { queries: { retry: 1, staleTime: 2 * 60 * 1000 } } })
  );

  const router = useMemo(() => createBrowserRouter([
    {
      path: "/",
      element: <AppContent />,
      errorElement: <ErrorFallback />,
      children: [
        { index: true, element: <RootRedirect /> },
        { path: "login", element: <LoginPage /> },
        {
          element: <ProtectedRoute><Outlet /></ProtectedRoute>,
          children: [
            { path: "setup", element: <ConnectWorkspaceForm />, handle: { breadcrumb: () => "Setup" } },
            // No workspace/project required — someone verifying a certificate
            // handed to them directly may not have one selected yet.
            { path: "verify-certificate", element: <VerifyCertificatePage />, handle: { breadcrumb: () => "Verify a Certificate" } },
            {
              element: <RequireWorkspace />,
              children: [
                {
                  path: "projects",
                  handle: { breadcrumb: () => "Projects" },
                  element: <ProjectsListRoute />,
                },
                {
                  path: "p/:projectId",
                  element: <ProjectScope />,
                  children: [
                    // One address per view: the project's home is its pipelines.
                    { index: true, element: <Navigate to="pipelines" replace /> },
                    { path: "pipelines", handle: { breadcrumb: () => "Pipelines" }, element: <ProjectPage /> },
                    { path: "pipelines/:pipelineId", handle: { breadcrumb: (d: any) => d?.params?.pipelineId ?? "Pipeline", hideTrail: true }, element: <PipelinePage /> },
                    { path: "datasets/:dataset", handle: { breadcrumb: (d: any) => `Dataset: ${d?.params?.dataset}` }, element: <DatasetPage /> },
                    { path: "code/*", handle: { breadcrumb: () => "Code", hideTrail: true }, element: <CodePage /> },
                    { path: "runs", handle: { breadcrumb: () => "Runs" }, element: <ProjectRunsRoute /> },
                    { path: "streams/:runId", handle: { breadcrumb: (d: any) => `Stream ${d?.params?.runId?.slice(0, 8)}`, hideTrail: true }, element: <StreamPage /> },
                    { path: "runs/:runId", handle: { breadcrumb: (d: any) => `Run ${d?.params?.runId?.slice(0, 8)}`, hideTrail: true }, element: <RunPage /> },
                    { path: "intents", handle: { breadcrumb: () => "Intents" }, element: <IntentsPage /> },
                    { path: "certificates", handle: { breadcrumb: () => "Certificates" }, element: <ProjectCertificatesRoute /> },
                    { path: "quality", handle: { breadcrumb: () => "Quality" }, element: <WithProjectParam><QualityPage /></WithProjectParam> },
                    { path: "models", handle: { breadcrumb: () => "Models" }, element: <WithProjectParam><MLOpsPage /></WithProjectParam> },
                    { path: "schedules", handle: { breadcrumb: () => "Runs · Schedules" }, element: <ProjectSchedulesRoute /> },
                    { path: "reliability", handle: { breadcrumb: () => "Runs · Reliability" }, element: <ProjectReliabilityRoute /> },
                    // Connections moved into Settings.
                    { path: "connections", element: <LegacyRedirect to={(p) => routes.section(p.projectId!, "settings", "connections")} /> },
                    { path: "settings", handle: { breadcrumb: () => "Settings" }, element: <ProjectSettingsPage /> },
                    { path: "settings/:tab", handle: { breadcrumb: () => "Settings" }, element: <ProjectSettingsPage /> },
                  ],
                },
                // Links written before project-scoped URLs keep working.
                { path: "project/:projectId", element: <LegacyRedirect to={(p) => routes.project(p.projectId!)} /> },
                { path: "project/:projectId/pipeline/:pipelineId", element: <LegacyRedirect to={(p) => routes.pipeline(p.projectId!, p.pipelineId!)} /> },
                {
                  path: "workspace",
                  element: <WorkspaceShellWrapper />,
                  children: [
                    // The node-code page became the project's Code view: land there, not on the overview.
                    { path: "nodes/:name/code", element: <ToLastProject to={(id) => routes.code(id)} fallback={<Navigate to="/projects" replace />} /> },
                    { path: "executions", element: <ExecutionHistoryPage />, handle: { breadcrumb: () => "All runs" } },
                    { path: "certificates", element: <CertificatesPage />, handle: { breadcrumb: () => "Certificates" } },
                    { path: "certificates/:projectId/:runId", element: <CertificateDetailPage />, handle: { breadcrumb: (d: any) => `Certificate ${d?.params?.runId?.slice(0, 8)}` } },
                    // Workspace-wide copies of project sections: old links land in the last project's.
                    { path: "quality", element: <ToLastProject to={(id) => routes.section(id, "quality")} fallback={<QualityPage />} />, handle: { breadcrumb: () => "Quality" } },
                    { path: "ingestion", element: <ToLastProject to={(id) => routes.section(id, "settings", "connections")} fallback={<IngestionPage />} />, handle: { breadcrumb: () => "Connections" } },
                    { path: "git", element: <GitPage />, handle: { breadcrumb: () => "Git" } },
                    { path: "mlops", element: <ToLastProject to={(id) => routes.section(id, "models")} fallback={<MLOpsPage />} />, handle: { breadcrumb: () => "Models" } },
                    { path: "schedules", element: <ToLastProject to={(id) => routes.section(id, "schedules")} fallback={<SchedulesPage />} />, handle: { breadcrumb: () => "Schedules" } },
                    { path: "reliability", element: <ToLastProject to={(id) => routes.section(id, "reliability")} fallback={<SentinelPage />} />, handle: { breadcrumb: () => "Reliability" } },
                  ],
                },
                { path: "*", element: <Navigate to="/" replace /> },
              ],
            },
          ],
        },
      ],
    },
  ]), []);

  return (
    <QueryClientProvider client={queryClient}>
      <ErrorBoundary>
        <RouterProvider router={router} />
      </ErrorBoundary>
      {import.meta.env.DEV && <ReactQueryDevtools initialIsOpen={false} />}
      <PerfMonitor />
    </QueryClientProvider>
  );
}
