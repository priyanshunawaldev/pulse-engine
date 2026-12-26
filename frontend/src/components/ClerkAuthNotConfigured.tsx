import { Lock } from "lucide-react";
import { Link } from "react-router-dom";

/**
 * Shown on /sign-in, /sign-up, and /app/* when login keys are not set yet.
 */
export function ClerkAuthNotConfigured() {
  return (
    <div className="min-h-screen bg-canvas flex flex-col">
      <header className="border-b border-border bg-surface">
        <div className="max-w-5xl mx-auto px-6 h-16 flex items-center justify-between">
          <Link to="/" className="flex items-center gap-2.5">
            <span className="w-7 h-7 rounded-lg bg-ink text-surface flex items-center justify-center text-[13px] font-bold">
              P
            </span>
            <span className="text-[15px] font-semibold tracking-tight text-ink">
              PulseEngine
            </span>
          </Link>
        </div>
      </header>

      <main className="flex-1 flex items-center justify-center p-6">
        <div className="w-full max-w-md bg-surface border border-border rounded-2xl p-8 text-center space-y-5 shadow-sm">
          <div className="w-12 h-12 rounded-2xl bg-warning-bg text-warning-ink mx-auto flex items-center justify-center">
            <Lock className="w-5 h-5" aria-hidden="true" />
          </div>

          <div className="space-y-2">
            <h1 className="text-[20px] font-bold tracking-tight text-ink">
              Sign-in isn&apos;t set up yet
            </h1>
            <p className="text-[14px] text-ink-muted leading-relaxed">
              To protect your accounts, the dashboard stays locked until login keys are added to
              your environment settings.
            </p>
          </div>

          <div className="text-left bg-canvas border border-border rounded-xl p-4 space-y-2">
            <div className="text-[12px] font-semibold text-ink">For your developer</div>
            <ul className="space-y-1 font-mono text-[12px] text-ink-muted">
              <li>VITE_CLERK_PUBLISHABLE_KEY</li>
              <li>CLERK_JWKS_URL or CLERK_JWT_KEY</li>
              <li>CLERK_ISSUER</li>
            </ul>
          </div>

          <Link
            to="/"
            className="inline-flex items-center justify-center w-full px-4 py-2.5 bg-ink text-surface rounded-xl text-[14px] font-medium hover:bg-ink/90 transition-colors"
          >
            Back to home
          </Link>
        </div>
      </main>
    </div>
  );
}
