import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import {
  Button,
  CopyableId,
  Drawer,
  EmptyState,
  InlineAlert,
  Modal,
  StatusBadge,
  formatTimestamp,
} from "../components/ui";
import { useApiClient } from "../hooks/useApiClient";
import { formatDecimal4, normalizeDecimal4String, parseNonNegativeDecimal4 } from "../lib/decimal";
import type { Account } from "../types/ledger";

const LEDGER_KEYS = [["accounts"], ["account-ledger"], ["transactions"], ["webhooks"]];

function invalidateLedgerQueries(qc: ReturnType<typeof useQueryClient>) {
  for (const key of LEDGER_KEYS) {
    void qc.invalidateQueries({ queryKey: key });
  }
}

export function AccountsPage() {
  const api = useApiClient();
  const qc = useQueryClient();

  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const currentCursor = cursorStack[cursorStack.length - 1];

  const [createOpen, setCreateOpen] = useState(false);
  const [ownerName, setOwnerName] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [initialBalance, setInitialBalance] = useState("0.0000");
  const [formError, setFormError] = useState<string | null>(null);

  const [closeTarget, setCloseTarget] = useState<Account | null>(null);
  const [closeError, setCloseError] = useState<string | null>(null);

  const [ledgerAccount, setLedgerAccount] = useState<Account | null>(null);
  const [ledgerCursorStack, setLedgerCursorStack] = useState<(string | null)[]>([null]);
  const currentLedgerCursor = ledgerCursorStack[ledgerCursorStack.length - 1];

  const accountsQuery = useQuery({
    queryKey: ["accounts", "list", currentCursor],
    queryFn: () => api.listAccounts({ limit: 20, cursor: currentCursor }),
  });

  const ledgerQuery = useQuery({
    queryKey: ["account-ledger", ledgerAccount?.id, currentLedgerCursor],
    queryFn: () =>
      api.getAccountLedger(ledgerAccount!.id, { limit: 50, cursor: currentLedgerCursor }),
    enabled: Boolean(ledgerAccount),
  });

  const createSessionRef = useRef(0);
  const closeSessionRef = useRef(0);

  const createMutation = useMutation({
    mutationFn: ({ payload }: { payload: { owner_name: string; currency: string; initial_balance: string }; sessionId: number }) =>
      api.createAccount(payload),
    onSuccess: (_created, vars) => {
      invalidateLedgerQueries(qc);
      if (vars.sessionId !== createSessionRef.current) return;
      setCreateOpen(false);
      setOwnerName("");
      setCurrency("USD");
      setInitialBalance("0.0000");
      setFormError(null);
      setCursorStack([null]);
    },
    onError: (err: Error, vars) => {
      if (vars.sessionId !== createSessionRef.current) return;
      setFormError(err.message);
    },
  });

  const closeMutation = useMutation({
    mutationFn: ({ accountId }: { accountId: string; sessionId: number }) =>
      api.closeAccount(accountId),
    onSuccess: (updated, vars) => {
      invalidateLedgerQueries(qc);
      if (ledgerAccount?.id === updated.id) {
        setLedgerAccount(updated);
      }
      if (vars.sessionId !== closeSessionRef.current) return;
      setCloseTarget(null);
      setCloseError(null);
    },
    onError: (err: Error, vars) => {
      if (vars.sessionId !== closeSessionRef.current) return;
      setCloseError(err.message);
    },
  });

  const handleCreateSubmit = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);

    const trimmedOwner = ownerName.trim();
    const trimmedCurrency = currency.trim().toUpperCase();
    if (!trimmedOwner) {
      setFormError("Owner name is required.");
      return;
    }
    if (!/^[A-Z]{3}$/.test(trimmedCurrency)) {
      setFormError("Currency must be a 3-letter ISO-4217 code (e.g. USD, EUR, INR).");
      return;
    }

    let formattedBalance: string;
    try {
      formattedBalance = formatDecimal4(parseNonNegativeDecimal4(initialBalance));
    } catch (err) {
      setFormError((err as Error).message);
      return;
    }

    createMutation.mutate({
      payload: {
        owner_name: trimmedOwner,
        currency: trimmedCurrency,
        initial_balance: formattedBalance,
      },
      sessionId: createSessionRef.current,
    });
  };

  const openLedgerDrawer = (acc: Account) => {
    setLedgerAccount(acc);
    setLedgerCursorStack([null]);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-[24px] font-bold tracking-tight text-ink">Accounts</h1>
          <p className="text-[14px] text-ink-muted mt-0.5">
            Create accounts, check balances, and view past activity.
          </p>
        </div>
        <Button
          variant="primary"
          onClick={() => {
            createSessionRef.current += 1;
            setFormError(null);
            setCreateOpen(true);
          }}
        >
          <Plus className="w-4 h-4" />
          New Account
        </Button>
      </div>

      {accountsQuery.error && (
        <InlineAlert
          tone="danger"
          title="Failed to Load Accounts"
          message={(accountsQuery.error as Error).message}
        />
      )}

      <div className="border border-border bg-surface overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              <th className="px-4 py-2.5 font-medium">Account Number</th>
              <th className="px-4 py-2.5 font-medium">Account UUID</th>
              <th className="px-4 py-2.5 font-medium">Owner</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="px-4 py-2.5 font-medium text-right">Balance</th>
              <th className="px-4 py-2.5 font-medium text-right">Ver</th>
              <th className="px-4 py-2.5 font-medium text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border text-[13px]">
            {accountsQuery.isLoading && (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center font-mono text-[12px] text-ink-muted">
                  Loading accounts...
                </td>
              </tr>
            )}
            {!accountsQuery.isLoading && (accountsQuery.data?.items.length ?? 0) === 0 && (
              <tr>
                <td colSpan={7} className="p-4">
                  <EmptyState
                    title="No accounts yet"
                    description="Create at least two accounts in the same currency to post balanced double-entry transactions."
                    action={
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() => {
                          createSessionRef.current += 1;
                          setFormError(null);
                          setCreateOpen(true);
                        }}
                      >
                        Create First Account
                      </Button>
                    }
                  />
                </td>
              </tr>
            )}
            {accountsQuery.data?.items.map((acc) => (
              <tr key={acc.id} className="hover:bg-canvas/70">
                <td className="px-4 py-2.5 font-mono text-[12px] text-ink whitespace-nowrap">
                  {acc.account_number}
                </td>
                <td className="px-4 py-2.5">
                  <CopyableId value={acc.id} />
                </td>
                <td className="px-4 py-2.5 font-medium text-ink">{acc.owner_name}</td>
                <td className="px-4 py-2.5">
                  <StatusBadge label={acc.status} />
                </td>
                <td className="px-4 py-2.5 ledger-num font-medium">
                  {normalizeDecimal4String(acc.balance)}{" "}
                  <span className="text-[11px] text-ink-muted">{acc.currency}</span>
                </td>
                <td className="px-4 py-2.5 ledger-num text-[12px] text-ink-muted">
                  v{acc.version}
                </td>
                <td className="px-4 py-2.5 text-right whitespace-nowrap">
                  <div className="inline-flex items-center gap-2">
                    <Button size="sm" variant="secondary" onClick={() => openLedgerDrawer(acc)}>
                      Audit Trail
                    </Button>
                    {acc.status === "ACTIVE" && (
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => {
                          closeSessionRef.current += 1;
                          setCloseError(null);
                          setCloseTarget(acc);
                        }}
                      >
                        Close
                      </Button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        <div className="px-4 py-3 border-t border-border bg-canvas flex items-center justify-between font-mono text-[11px]">
          <span className="text-ink-muted">PAGE {cursorStack.length}</span>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              disabled={cursorStack.length <= 1}
              onClick={() => setCursorStack((s) => s.slice(0, -1))}
            >
              Previous
            </Button>
            <Button
              size="sm"
              disabled={!accountsQuery.data?.has_more || !accountsQuery.data?.next_cursor}
              onClick={() =>
                accountsQuery.data?.next_cursor &&
                setCursorStack((s) => [...s, accountsQuery.data!.next_cursor])
              }
            >
              Next
            </Button>
          </div>
        </div>
      </div>

      {/* Create Account Modal */}
      <Modal
        open={createOpen}
        title="Create Ledger Account"
        subtitle="Account is auto-scoped to your authenticated Clerk identity."
        onClose={() => {
          createSessionRef.current += 1;
          setCreateOpen(false);
        }}
      >
        <form onSubmit={handleCreateSubmit} className="space-y-4">
          {formError && <InlineAlert tone="danger" title="Validation Error" message={formError} />}
          <div className="space-y-1">
            <label htmlFor="owner-name" className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              Owner Name
            </label>
            <input
              id="owner-name"
              type="text"
              required
              maxLength={128}
              value={ownerName}
              onChange={(e) => setOwnerName(e.target.value)}
              placeholder="Operating Checking"
              className="w-full px-3 py-2 border border-border rounded-[2px] bg-surface text-ink text-[13px] focus:outline-none focus:border-border-strong"
            />
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-1">
              <label htmlFor="currency" className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted">
                ISO Currency (3-char)
              </label>
              <input
                id="currency"
                type="text"
                required
                maxLength={3}
                value={currency}
                onChange={(e) => setCurrency(e.target.value.toUpperCase())}
                placeholder="USD"
                className="w-full px-3 py-2 border border-border rounded-[2px] bg-surface font-mono text-ink text-[13px] uppercase focus:outline-none focus:border-border-strong"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="initial-balance" className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted">
                Initial Balance (4dp)
              </label>
              <input
                id="initial-balance"
                type="text"
                inputMode="decimal"
                required
                value={initialBalance}
                onChange={(e) => setInitialBalance(e.target.value)}
                placeholder="100.0000"
                className="w-full px-3 py-2 border border-border rounded-[2px] bg-surface font-mono tabular-nums text-right text-ink text-[13px] focus:outline-none focus:border-border-strong"
              />
            </div>
          </div>

          <div className="pt-2 flex items-center justify-end gap-2 border-t border-border">
            <Button
              type="button"
              onClick={() => {
                createSessionRef.current += 1;
                setCreateOpen(false);
              }}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={createMutation.isPending}>
              {createMutation.isPending ? "Creating..." : "Create Account"}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Soft-Close Confirmation Modal */}
      <Modal
        open={Boolean(closeTarget)}
        title="Soft-Close Account"
        subtitle={closeTarget ? `${closeTarget.account_number} · ${closeTarget.owner_name}` : undefined}
        onClose={() => {
          closeSessionRef.current += 1;
          setCloseTarget(null);
        }}
      >
        <div className="space-y-4">
          {closeError && <InlineAlert tone="danger" title="Close Failed" message={closeError} />}
          <p className="text-[13px] text-ink-muted">
            Closing this account prevents all future debits, credits, and reversals referencing
            it. Historical ledger entries remain strictly immutable and auditable.
          </p>
          <div className="flex items-center justify-end gap-2 pt-2 border-t border-border">
            <Button
              onClick={() => {
                closeSessionRef.current += 1;
                setCloseTarget(null);
              }}
            >
              Cancel
            </Button>
            <Button
              variant="danger"
              disabled={closeMutation.isPending || !closeTarget}
              onClick={() =>
                closeTarget &&
                closeMutation.mutate({
                  accountId: closeTarget.id,
                  sessionId: closeSessionRef.current,
                })
              }
            >
              {closeMutation.isPending ? "Closing..." : "Confirm Soft-Close"}
            </Button>
          </div>
        </div>
      </Modal>

      {/* Audit Trail Drawer */}
      <Drawer
        open={Boolean(ledgerAccount)}
        title={ledgerAccount ? `Audit Trail — ${ledgerAccount.owner_name}` : "Audit Trail"}
        subtitle={
          ledgerAccount
            ? `${ledgerAccount.account_number} · Balance ${normalizeDecimal4String(ledgerAccount.balance)} ${ledgerAccount.currency}`
            : undefined
        }
        onClose={() => setLedgerAccount(null)}
      >
        <div className="space-y-4">
          {ledgerQuery.error && (
            <InlineAlert
              tone="danger"
              title="Ledger Load Failed"
              message={(ledgerQuery.error as Error).message}
            />
          )}

          <div className="border border-border bg-surface overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
                  <th className="px-3 py-2 font-medium">Timestamp</th>
                  <th className="px-3 py-2 font-medium">Tx ID</th>
                  <th className="px-3 py-2 font-medium text-right">DEBIT</th>
                  <th className="px-3 py-2 font-medium text-right">CREDIT</th>
                  <th className="px-3 py-2 font-medium text-right">Running Bal</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border text-[12px]">
                {ledgerQuery.isLoading && (
                  <tr>
                    <td colSpan={5} className="px-3 py-6 text-center font-mono text-ink-muted">
                      Loading audit trail...
                    </td>
                  </tr>
                )}
                {!ledgerQuery.isLoading && (ledgerQuery.data?.items.length ?? 0) === 0 && (
                  <tr>
                    <td colSpan={5} className="px-3 py-6 text-center text-ink-muted">
                      No ledger entries recorded for this account yet.
                    </td>
                  </tr>
                )}
                {ledgerQuery.data?.items.map((entry) => (
                  <tr key={entry.id} className="hover:bg-canvas/70">
                    <td className="px-3 py-2 font-mono text-[11px] text-ink-muted whitespace-nowrap">
                      {formatTimestamp(entry.created_at)}
                    </td>
                    <td className="px-3 py-2">
                      <CopyableId value={entry.transaction_id} />
                    </td>
                    <td className="px-3 py-2 ledger-num text-danger-ink">
                      {entry.entry_type === "DEBIT" ? normalizeDecimal4String(entry.amount) : "—"}
                    </td>
                    <td className="px-3 py-2 ledger-num text-success-ink">
                      {entry.entry_type === "CREDIT" ? normalizeDecimal4String(entry.amount) : "—"}
                    </td>
                    <td className="px-3 py-2 ledger-num font-medium text-ink">
                      {normalizeDecimal4String(entry.running_balance)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between font-mono text-[11px]">
            <span className="text-ink-muted">PAGE {ledgerCursorStack.length}</span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                disabled={ledgerCursorStack.length <= 1}
                onClick={() => setLedgerCursorStack((s) => s.slice(0, -1))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                disabled={!ledgerQuery.data?.has_more || !ledgerQuery.data?.next_cursor}
                onClick={() =>
                  ledgerQuery.data?.next_cursor &&
                  setLedgerCursorStack((s) => [...s, ledgerQuery.data!.next_cursor])
                }
              >
                Next
              </Button>
            </div>
          </div>
        </div>
      </Drawer>
    </div>
  );
}
