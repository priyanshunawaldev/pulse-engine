import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  CopyableId,
  InlineAlert,
  ReadinessStrip,
  StatusBadge,
  formatTimestamp,
} from "../components/ui";
import { useApiClient } from "../hooks/useApiClient";
import { useHealth } from "../hooks/useHealth";
import { normalizeDecimal4String } from "../lib/decimal";

export function OverviewPage() {
  const api = useApiClient();
  const { data: health, isFetching: healthFetching } = useHealth();

  const accountsQuery = useQuery({
    queryKey: ["accounts", "overview"],
    queryFn: () => api.listAccounts({ limit: 5 }),
  });

  const transactionsQuery = useQuery({
    queryKey: ["transactions", "overview"],
    queryFn: () => api.listTransactions({ limit: 5 }),
  });

  return (
    <div className="space-y-8">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-[24px] font-bold tracking-tight text-ink">Overview</h1>
          <p className="text-[14px] text-ink-muted mt-0.5">
            Your latest accounts, transfers, and system status.
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <Link
            to="/app/accounts"
            className="px-4 py-2 text-[13px] font-medium border border-border bg-surface hover:bg-surface-muted rounded-lg transition-colors"
          >
            Accounts
          </Link>
          <Link
            to="/app/transactions"
            className="px-4 py-2 text-[13px] font-medium bg-ink text-surface hover:bg-ink/90 rounded-lg transition-colors"
          >
            New transfer
          </Link>
        </div>
      </div>

      <ReadinessStrip snapshot={health} isFetching={healthFetching} />

      {(accountsQuery.error || transactionsQuery.error) && (
        <InlineAlert
          tone="danger"
          title="Could not load data"
          message={
            (accountsQuery.error as Error)?.message ||
            (transactionsQuery.error as Error)?.message ||
            "Please check that the server is running and try again."
          }
        />
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="border border-border bg-surface rounded-2xl overflow-hidden">
          <div className="px-5 py-4 border-b border-border flex items-center justify-between">
            <h2 className="text-[15px] font-semibold text-ink">Recent accounts</h2>
            <Link
              to="/app/accounts"
              className="text-[13px] font-medium text-accent hover:underline underline-offset-2"
            >
              View all
            </Link>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-border bg-canvas text-[12px] text-ink-muted">
                  <th className="px-5 py-2.5 font-medium">Account</th>
                  <th className="px-5 py-2.5 font-medium">Status</th>
                  <th className="px-5 py-2.5 font-medium text-right">Balance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border text-[13px]">
                {accountsQuery.isLoading && (
                  <tr>
                    <td colSpan={3} className="px-5 py-8 text-ink-muted text-center">
                      Loading accounts…
                    </td>
                  </tr>
                )}
                {!accountsQuery.isLoading && (accountsQuery.data?.items.length ?? 0) === 0 && (
                  <tr>
                    <td colSpan={3} className="px-5 py-8 text-ink-muted text-center">
                      No accounts yet. Create your first one to get started.
                    </td>
                  </tr>
                )}
                {accountsQuery.data?.items.map((acc) => (
                  <tr key={acc.id} className="hover:bg-canvas/70">
                    <td className="px-5 py-3">
                      <div className="font-medium text-ink">{acc.owner_name}</div>
                      <div className="font-mono text-[11px] text-ink-muted">
                        {acc.account_number}
                      </div>
                    </td>
                    <td className="px-5 py-3">
                      <StatusBadge label={acc.status} />
                    </td>
                    <td className="px-5 py-3 ledger-num text-[13px] font-semibold">
                      {normalizeDecimal4String(acc.balance)}{" "}
                      <span className="text-ink-muted font-normal text-[11px]">{acc.currency}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="border border-border bg-surface rounded-2xl overflow-hidden">
          <div className="px-5 py-4 border-b border-border flex items-center justify-between">
            <h2 className="text-[15px] font-semibold text-ink">Recent transfers</h2>
            <Link
              to="/app/transactions"
              className="text-[13px] font-medium text-accent hover:underline underline-offset-2"
            >
              View all
            </Link>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-border bg-canvas text-[12px] text-ink-muted">
                  <th className="px-5 py-2.5 font-medium">Transfer</th>
                  <th className="px-5 py-2.5 font-medium">Status</th>
                  <th className="px-5 py-2.5 font-medium text-right">Date</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border text-[13px]">
                {transactionsQuery.isLoading && (
                  <tr>
                    <td colSpan={3} className="px-5 py-8 text-ink-muted text-center">
                      Loading transfers…
                    </td>
                  </tr>
                )}
                {!transactionsQuery.isLoading &&
                  (transactionsQuery.data?.items.length ?? 0) === 0 && (
                    <tr>
                      <td colSpan={3} className="px-5 py-8 text-ink-muted text-center">
                        No transfers yet.
                      </td>
                    </tr>
                  )}
                {transactionsQuery.data?.items.map((tx) => (
                  <tr key={tx.id} className="hover:bg-canvas/70">
                    <td className="px-5 py-3">
                      <CopyableId value={tx.id} />
                      {tx.description && (
                        <div className="text-[12px] text-ink-muted truncate max-w-[200px]">
                          {tx.description}
                        </div>
                      )}
                    </td>
                    <td className="px-5 py-3">
                      <StatusBadge label={tx.status} />
                    </td>
                    <td className="px-5 py-3 text-[12px] text-ink-muted text-right whitespace-nowrap tabular-nums">
                      {formatTimestamp(tx.created_at).slice(0, 16)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}
