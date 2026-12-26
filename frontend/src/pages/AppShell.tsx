import { UserButton } from "@clerk/react";
import { ArrowLeftRight, Bell, Home, Wallet } from "lucide-react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { ReadinessStrip } from "../components/ui";
import { useHealth } from "../hooks/useHealth";
import { warmPaperClerkAppearance } from "../lib/clerkTheme";

const NAV_ITEMS = [
  { to: "/app", label: "Overview", icon: Home, end: true },
  { to: "/app/accounts", label: "Accounts", icon: Wallet, end: false },
  { to: "/app/transactions", label: "Transfers", icon: ArrowLeftRight, end: false },
  { to: "/app/webhooks", label: "Alerts", icon: Bell, end: false },
];

export function AppShell() {
  const { data: health, isFetching } = useHealth();

  return (
    <div className="min-h-screen bg-canvas flex">
      <aside className="w-60 shrink-0 border-r border-border bg-surface flex flex-col fixed inset-y-0 left-0 z-20">
        <div className="h-16 px-5 border-b border-border flex items-center">
          <Link to="/" className="flex items-center gap-2.5">
            <span className="w-7 h-7 rounded-lg bg-ink text-surface flex items-center justify-center text-[13px] font-bold">
              P
            </span>
            <span className="text-[15px] font-semibold tracking-tight text-ink">
              PulseEngine
            </span>
          </Link>
        </div>

        <nav className="flex-1 p-3 space-y-1" aria-label="Console Navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  `flex items-center gap-3 px-3.5 py-2.5 text-[14px] rounded-xl transition-colors ${
                    isActive
                      ? "bg-surface-muted text-ink font-semibold"
                      : "text-ink-muted hover:text-ink hover:bg-canvas"
                  }`
                }
              >
                <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{item.label}</span>
              </NavLink>
            );
          })}
        </nav>

        <div className="p-4 border-t border-border">
          <Link
            to="/"
            className="block text-center px-3 py-2 text-[13px] font-medium text-ink-muted hover:text-ink rounded-lg hover:bg-canvas transition-colors"
          >
            Back to home
          </Link>
        </div>
      </aside>

      <div className="flex-1 pl-60 flex flex-col min-w-0">
        <header className="h-16 border-b border-border bg-surface px-8 flex items-center justify-between gap-4 sticky top-0 z-10">
          <ReadinessStrip snapshot={health} isFetching={isFetching} compact />
          <UserButton appearance={warmPaperClerkAppearance} />
        </header>

        <main className="flex-1 p-8 max-w-6xl w-full mx-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
