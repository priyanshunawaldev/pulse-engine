import { useAuth } from "@clerk/react";
import { Navigate, useLocation } from "react-router-dom";
import type { ReactNode } from "react";

/**
 * Waits for Clerk isLoaded === true before redirecting unauthenticated callers
 * to /sign-in, preventing premature redirects or /app flashes.
 */
export function ProtectedRoute({ children }: { children: ReactNode }) {
  const { isLoaded, isSignedIn } = useAuth();
  const location = useLocation();

  if (!isLoaded) {
    return (
      <div
        className="min-h-screen bg-canvas flex items-center justify-center p-6"
        data-testid="auth-loading"
      >
        <div className="border border-border bg-surface px-6 py-4 font-mono text-[12px] text-ink-muted">
          VERIFYING SESSION...
        </div>
      </div>
    );
  }

  if (!isSignedIn) {
    return <Navigate to="/sign-in" state={{ from: location.pathname }} replace />;
  }

  return <>{children}</>;
}
