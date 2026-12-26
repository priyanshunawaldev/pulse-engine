import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { ClerkAuthNotConfigured } from "./components/ClerkAuthNotConfigured";
import { ProtectedRoute } from "./components/ProtectedRoute";
import { AccountsPage } from "./pages/AccountsPage";
import { AppShell } from "./pages/AppShell";
import { SignInPage, SignUpPage } from "./pages/AuthPages";
import { LandingPage } from "./pages/LandingPage";
import { OverviewPage } from "./pages/OverviewPage";
import { TransactionsPage } from "./pages/TransactionsPage";
import { WebhooksPage } from "./pages/WebhooksPage";

export function App({ clerkConfigured }: { clerkConfigured: boolean }) {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<LandingPage clerkConfigured={clerkConfigured} />} />

        {clerkConfigured ? (
          <>
            <Route path="/sign-in/*" element={<SignInPage />} />
            <Route path="/sign-up/*" element={<SignUpPage />} />
            <Route
              path="/app"
              element={
                <ProtectedRoute>
                  <AppShell />
                </ProtectedRoute>
              }
            >
              <Route index element={<OverviewPage />} />
              <Route path="accounts" element={<AccountsPage />} />
              <Route path="transactions" element={<TransactionsPage />} />
              <Route path="webhooks" element={<WebhooksPage />} />
            </Route>
          </>
        ) : (
          <>
            <Route path="/sign-in/*" element={<ClerkAuthNotConfigured />} />
            <Route path="/sign-up/*" element={<ClerkAuthNotConfigured />} />
            <Route path="/app/*" element={<ClerkAuthNotConfigured />} />
          </>
        )}

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
