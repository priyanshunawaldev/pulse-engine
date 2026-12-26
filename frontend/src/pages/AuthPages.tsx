import { SignIn, SignUp } from "@clerk/react";
import { Link } from "react-router-dom";
import { warmPaperClerkAppearance } from "../lib/clerkTheme";

function AuthFrame({ children }: { children: React.ReactNode }) {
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
          <Link
            to="/"
            className="text-[13px] font-medium text-ink-muted hover:text-ink transition-colors"
          >
            &larr; Back to home
          </Link>
        </div>
      </header>
      <main className="flex-1 flex items-center justify-center p-6">{children}</main>
    </div>
  );
}

export function SignInPage() {
  return (
    <AuthFrame>
      <SignIn
        routing="path"
        path="/sign-in"
        signUpUrl="/sign-up"
        fallbackRedirectUrl="/app"
        appearance={warmPaperClerkAppearance}
      />
    </AuthFrame>
  );
}

export function SignUpPage() {
  return (
    <AuthFrame>
      <SignUp
        routing="path"
        path="/sign-up"
        signInUrl="/sign-in"
        fallbackRedirectUrl="/app"
        appearance={warmPaperClerkAppearance}
      />
    </AuthFrame>
  );
}
