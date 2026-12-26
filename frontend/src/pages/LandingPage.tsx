import { ArrowRight, RotateCcw, Scale, ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import { useHealth } from "../hooks/useHealth";
import { API_BASE_URL } from "../lib/api";

const FEATURES = [
  {
    icon: Scale,
    title: "Always balanced",
    description: "Every dollar leaving one account arrives in another — nothing ever goes missing.",
  },
  {
    icon: ShieldCheck,
    title: "No double-charges",
    description: "If a payment is sent twice by mistake, you get the same receipt instead of paying twice.",
  },
  {
    icon: RotateCcw,
    title: "Easy refunds",
    description: "Undo a transfer in one click with a clear, permanent record of what happened.",
  },
];

export function LandingPage({ clerkConfigured }: { clerkConfigured: boolean }) {
  const { data: health, isFetching, refetch } = useHealth();
  const isOnline =
    health?.reachable && health.readyHttpStatus === 200 && health.ready?.status === "ok";

  const statusText = !health
    ? "Checking connection…"
    : isOnline
      ? "System online"
      : "Server offline";

  const dotClass = !health
    ? "bg-slate-400"
    : isOnline
      ? "bg-emerald-500"
      : "bg-rose-500";

  return (
    <div className="min-h-screen bg-canvas flex flex-col">
      <header className="bg-surface/80 backdrop-blur-md border-b border-border sticky top-0 z-20">
        <div className="max-w-5xl mx-auto px-6 h-16 flex items-center justify-between gap-4">
          <Link to="/" className="flex items-center gap-2.5">
            <span className="w-7 h-7 rounded-lg bg-ink text-surface flex items-center justify-center text-[13px] font-bold">
              P
            </span>
            <span className="text-[15px] font-semibold tracking-tight text-ink">
              PulseEngine
            </span>
          </Link>

          <nav className="flex items-center gap-2 shrink-0">
            <Link
              to="/sign-in"
              className="px-3 py-1.5 text-[13px] font-medium text-ink-muted hover:text-ink rounded-lg hover:bg-surface-muted transition-colors whitespace-nowrap"
            >
              Sign in
            </Link>
            <Link
              to="/app"
              className="px-4 py-2 text-[13px] font-medium bg-ink text-surface rounded-lg hover:bg-ink/90 transition-colors whitespace-nowrap"
            >
              Open app
            </Link>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-5xl w-full mx-auto px-6 py-16 md:py-24 space-y-16">
        <section className="max-w-2xl mx-auto text-center space-y-6">
          <button
            type="button"
            onClick={() => refetch()}
            title="Click to refresh status"
            className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full bg-surface border border-border text-[12px] font-medium text-ink-muted hover:border-border-strong transition-colors"
          >
            <span className={`w-2 h-2 rounded-full ${dotClass}`} />
            <span>{statusText}</span>
            {isFetching && <span className="opacity-60">· refreshing</span>}
          </button>

          <h1 className="text-[38px] md:text-[52px] font-bold tracking-tight text-ink leading-[1.1]">
            Move money without mistakes.
          </h1>

          <p className="text-[16px] md:text-[18px] text-ink-muted leading-relaxed">
            Track accounts, send transfers, and refund errors — with balances that always add up.
          </p>

          <div className="pt-2 flex flex-col sm:flex-row items-center justify-center gap-3">
            <Link
              to="/app"
              className="w-full sm:w-auto inline-flex items-center justify-center gap-2 px-6 py-3 text-[14px] font-medium bg-ink text-surface rounded-xl hover:bg-ink/90 transition-colors shadow-sm"
            >
              <span>{clerkConfigured ? "Open dashboard" : "Get started"}</span>
              <ArrowRight className="w-4 h-4" aria-hidden="true" />
            </Link>
            <a
              href={`${API_BASE_URL}/docs`}
              target="_blank"
              rel="noreferrer"
              className="w-full sm:w-auto inline-flex items-center justify-center px-6 py-3 text-[14px] font-medium bg-surface text-ink border border-border rounded-xl hover:bg-surface-muted transition-colors"
            >
              Developer docs
            </a>
          </div>
        </section>

        <section className="grid grid-cols-1 md:grid-cols-3 gap-5">
          {FEATURES.map((feature) => {
            const Icon = feature.icon;
            return (
              <article
                key={feature.title}
                className="bg-surface border border-border rounded-2xl p-6 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.03)]"
              >
                <div className="w-10 h-10 rounded-xl bg-success-bg text-success-ink flex items-center justify-center">
                  <Icon className="w-5 h-5" aria-hidden="true" />
                </div>
                <h2 className="text-[16px] font-semibold text-ink tracking-tight">
                  {feature.title}
                </h2>
                <p className="text-[14px] text-ink-muted leading-relaxed">
                  {feature.description}
                </p>
              </article>
            );
          })}
        </section>
      </main>

      <footer className="border-t border-border bg-surface">
        <div className="max-w-5xl mx-auto px-6 h-14 flex items-center justify-between text-[12px] text-ink-muted">
          <span>PulseEngine</span>
          <span>Simple, reliable money tracking</span>
        </div>
      </footer>
    </div>
  );
}
