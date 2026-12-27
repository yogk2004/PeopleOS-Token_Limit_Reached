import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";
import type { ReactNode } from "react";
import { AppShell } from "./components/AppShell";
import { ToastProvider } from "./components/Toast";
import { AuthProvider, useAuth } from "./lib/auth";
import { ThemeProvider } from "./lib/theme";
import { ChatPage } from "./pages/Chat";
import { DesignSystemPage } from "./pages/DesignSystem";
import { ExitPage } from "./pages/Exit";
import { HiringPage } from "./pages/Hiring";
import { InboxPage } from "./pages/Inbox";
import { LeavePage } from "./pages/Leave";
import { LoginPage } from "./pages/Login";
import { OnboardingPage } from "./pages/Onboarding";
import { PeoplePage } from "./pages/People";
import { AccessPage } from "./pages/Access";
import { ControlsPage } from "./pages/Controls";
import { ModelInputsPage } from "./pages/ModelInputs";
import { DashboardPage } from "./pages/Dashboard";
import { PoliciesPage } from "./pages/Policies";
import { RunDetailPage } from "./pages/RunDetail";
import { RunsPage } from "./pages/Runs";

function RequireAuth({ children }: { children: ReactNode }) {
  const { me, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="flex min-h-dvh items-center justify-center" aria-busy>
        <div className="skeleton h-10 w-64" />
      </div>
    );
  }
  if (!me) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}

export function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route element={<RequireAuth><AppShell /></RequireAuth>}>
                <Route index element={<InboxPage />} />
                <Route path="chat" element={<ChatPage />} />
                <Route path="leave" element={<LeavePage />} />
                <Route path="onboarding" element={<OnboardingPage />} />
                <Route path="exit" element={<ExitPage />} />
                <Route path="runs" element={<RunsPage />} />
                <Route path="people" element={<PeoplePage />} />
          <Route path="access" element={<AccessPage />} />
          <Route path="controls" element={<ControlsPage />} />
          <Route path="model-inputs" element={<ModelInputsPage />} />
          <Route path="dashboard" element={<DashboardPage />} />
          <Route path="policies" element={<PoliciesPage />} />
          <Route path="hiring" element={<HiringPage />} />
          <Route path="runs/:runId" element={<RunDetailPage />} />
                <Route path="design-system" element={<DesignSystemPage />} />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </ToastProvider>
    </ThemeProvider>
  );
}
