import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Button,
  CopyableId,
  Drawer,
  EmptyState,
  InlineAlert,
  StatusBadge,
  formatTimestamp,
} from "../components/ui";
import { useApiClient } from "../hooks/useApiClient";
import { ApiError, listAllAccounts } from "../lib/api";
import {
  formatDecimal4,
  normalizeDecimal4String,
  parseNonNegativeDecimal4,
  sumDecimal4,
} from "../lib/decimal";
import type {
  Account,
  EntryType,
  Transaction,
  TransactionCreateRequest,
} from "../types/ledger";

const LEDGER_KEYS = [["accounts"], ["account-ledger"], ["transactions"], ["webhooks"]];

function invalidateLedgerQueries(qc: ReturnType<typeof useQueryClient>) {
  for (const key of LEDGER_KEYS) {
    void qc.invalidateQueries({ queryKey: key });
  }
}

export function generateDraftKey(prefix = "tx"): string {
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "").slice(0, 16)
      : Math.random().toString(36).slice(2, 18);
  return `${prefix}_${rand}`;
}

export interface DraftLeg {
  id: string;
  account_id: string;
  entry_type: EntryType;
  magnitude: string;
}

export function TransactionComposer({
  accounts,
  onSubmitTransaction,
  isPending,
  onSuccess,
}: {
  accounts: Account[];
  onSubmitTransaction: (payload: TransactionCreateRequest) => Promise<Transaction>;
  isPending: boolean;
  onSuccess?: (tx: Transaction, replayed: boolean) => void;
}) {
  const [idempotencyKey, setIdempotencyKey] = useState(() => generateDraftKey("tx"));
  const [lastSubmittedKey, setLastSubmittedKey] = useState<string | null>(null);
  const [lastSubmittedTxId, setLastSubmittedTxId] = useState<string | null>(null);
  const [description, setDescription] = useState("");
  const [legs, setLegs] = useState<DraftLeg[]>([
    { id: "leg-1", account_id: "", entry_type: "DEBIT", magnitude: "" },
    { id: "leg-2", account_id: "", entry_type: "CREDIT", magnitude: "" },
  ]);
  const [feedback, setFeedback] = useState<{
    tone: "success" | "warning" | "danger";
    title: string;
    message: string;
  } | null>(null);

  const calculation = useMemo(() => {
    const signedValues: bigint[] = [];
    let debitSum = 0n;
    let creditSum = 0n;
    let allAmountsValid = true;
    let allAccountsSelected = true;

    for (const leg of legs) {
      if (!leg.account_id) allAccountsSelected = false;
      try {
        const mag = parseNonNegativeDecimal4(leg.magnitude);
        if (mag === 0n) {
          allAmountsValid = false;
          continue;
        }
        const signed = leg.entry_type === "DEBIT" ? -mag : mag;
        signedValues.push(signed);
        if (leg.entry_type === "DEBIT") debitSum += mag;
        else creditSum += mag;
      } catch {
        allAmountsValid = false;
      }
    }

    const netSum = sumDecimal4(signedValues);
    const distinctAccounts = new Set(legs.map((l) => l.account_id).filter(Boolean)).size;
    const isBalanced = allAmountsValid && legs.length >= 2 && netSum === 0n;
    const canSubmit =
      isBalanced && allAccountsSelected && distinctAccounts >= 2 && idempotencyKey.trim().length > 0;

    return {
      debitSum,
      creditSum,
      netSum,
      isBalanced,
      allAmountsValid,
      allAccountsSelected,
      distinctAccounts,
      canSubmit,
    };
  }, [legs, idempotencyKey]);

  const updateLeg = (id: string, patch: Partial<DraftLeg>) => {
    setLegs((prev) => prev.map((leg) => (leg.id === id ? { ...leg, ...patch } : leg)));
  };

  const addLeg = () => {
    setLegs((prev) => [
      ...prev,
      { id: generateDraftKey("leg"), account_id: "", entry_type: "CREDIT", magnitude: "" },
    ]);
  };

  const removeLeg = (id: string) => {
    if (legs.length <= 2) return;
    setLegs((prev) => prev.filter((leg) => leg.id !== id));
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!calculation.canSubmit) return;

    setFeedback(null);
    const keyToSend = idempotencyKey.trim();

    const payload: TransactionCreateRequest = {
      idempotency_key: keyToSend,
      description: description.trim() || null,
      entries: legs.map((leg) => {
        const mag = parseNonNegativeDecimal4(leg.magnitude);
        const signed = leg.entry_type === "DEBIT" ? -mag : mag;
        return {
          account_id: leg.account_id,
          entry_type: leg.entry_type,
          amount: formatDecimal4(signed),
        };
      }),
    };

    try {
      const tx = await onSubmitTransaction(payload);
      const isReplay = lastSubmittedKey === keyToSend && lastSubmittedTxId === tx.id;
      setLastSubmittedKey(keyToSend);
      setLastSubmittedTxId(tx.id);
      setFeedback({
        tone: isReplay ? "warning" : "success",
        title: isReplay ? "200 Cached Idempotent Replay" : "200 Transaction Committed",
        message: isReplay
          ? `Idempotency key "${keyToSend}" matched prior payload and returned cached transaction ${tx.id}.`
          : `Committed transaction ${tx.id} with ${tx.entries.length} balanced entries (Net 0.0000).`,
      });
      onSuccess?.(tx, isReplay);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 409) {
          setFeedback({
            tone: "danger",
            title: "409 Conflict",
            message: err.message,
          });
        } else if (err.status === 422) {
          setFeedback({
            tone: "danger",
            title: err.message.toLowerCase().includes("idempotency")
              ? "422 Idempotency Payload Mismatch"
              : "422 Unprocessable Content",
            message: err.message,
          });
        } else if (err.status === 404) {
          setFeedback({
            tone: "danger",
            title: "404 Not Found",
            message: err.message,
          });
        } else {
          setFeedback({
            tone: "danger",
            title: `HTTP ${err.status}`,
            message: err.message,
          });
        }
      } else {
        setFeedback({
          tone: "danger",
          title: "Submission Failed",
          message: (err as Error).message,
        });
      }
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      className="border border-border bg-surface p-5 space-y-4"
      data-testid="transaction-composer"
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-border pb-3">
        <div>
          <h2 className="text-[14px] font-semibold text-ink">Double-Entry Journal Composer</h2>
          <p className="text-[12px] text-ink-muted">
            Pure <code className="font-mono text-ink">BigInt</code> 4-decimal arithmetic. Submit
            stays disabled until Net Sum equals exactly{" "}
            <code className="font-mono text-ink">0.0000</code>.
          </p>
        </div>
        <div
          className={`px-2.5 py-1 border rounded-[2px] font-mono text-[12px] tabular-nums ${
            calculation.isBalanced
              ? "text-success-ink bg-success-bg border-success-ink/25"
              : "text-danger-ink bg-danger-bg border-danger-ink/25"
          }`}
          data-testid="net-sum-indicator"
        >
          Net Sum: {formatDecimal4(calculation.netSum)}
        </div>
      </div>

      {feedback && (
        <InlineAlert
          tone={feedback.tone}
          title={feedback.title}
          message={feedback.message}
          onDismiss={() => setFeedback(null)}
        />
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="space-y-1">
          <label
            htmlFor="composer-idem-key"
            className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted"
          >
            Pinned Idempotency-Key
          </label>
          <div className="flex items-center gap-2">
            <input
              id="composer-idem-key"
              type="text"
              required
              maxLength={128}
              value={idempotencyKey}
              onChange={(e) => setIdempotencyKey(e.target.value)}
              className="flex-1 min-w-0 px-3 py-1.5 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
            />
            <Button
              type="button"
              size="sm"
              onClick={() => setIdempotencyKey(generateDraftKey("tx"))}
              title="Generate a fresh idempotency key for a new draft"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Regenerate Key
            </Button>
            {lastSubmittedKey && (
              <Button
                type="button"
                size="sm"
                onClick={() => setIdempotencyKey(lastSubmittedKey)}
                title="Reuse the last submitted idempotency key to test replay or mismatch"
              >
                Replay Last Key
              </Button>
            )}
          </div>
        </div>

        <div className="space-y-1">
          <label
            htmlFor="composer-description"
            className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted"
          >
            Description (optional)
          </label>
          <input
            id="composer-description"
            type="text"
            maxLength={255}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Settlement transfer"
            className="w-full px-3 py-1.5 border border-border rounded-[2px] bg-surface text-[13px] text-ink focus:outline-none focus:border-border-strong"
          />
        </div>
      </div>

      <div className="border border-border overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              <th className="px-3 py-2 font-medium">Account</th>
              <th className="px-3 py-2 font-medium w-32">Side</th>
              <th className="px-3 py-2 font-medium w-44 text-right">Amount (4dp)</th>
              <th className="px-3 py-2 font-medium w-12" />
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {legs.map((leg, idx) => (
              <tr key={leg.id}>
                <td className="px-3 py-2">
                  <select
                    aria-label={`Leg ${idx + 1} account`}
                    value={leg.account_id}
                    onChange={(e) => updateLeg(leg.id, { account_id: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
                  >
                    <option value="">Select account...</option>
                    {accounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        {acc.owner_name} ({acc.account_number}) · {normalizeDecimal4String(acc.balance)} {acc.currency}
                        {acc.status !== "ACTIVE" ? ` [${acc.status}]` : ""}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="px-3 py-2">
                  <select
                    aria-label={`Leg ${idx + 1} side`}
                    value={leg.entry_type}
                    onChange={(e) =>
                      updateLeg(leg.id, { entry_type: e.target.value as EntryType })
                    }
                    className="w-full px-2.5 py-1.5 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
                  >
                    <option value="DEBIT">DEBIT (-)</option>
                    <option value="CREDIT">CREDIT (+)</option>
                  </select>
                </td>
                <td className="px-3 py-2">
                  <input
                    aria-label={`Leg ${idx + 1} amount`}
                    type="text"
                    inputMode="decimal"
                    placeholder="100.0000"
                    value={leg.magnitude}
                    onChange={(e) => updateLeg(leg.id, { magnitude: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-border rounded-[2px] bg-surface font-mono tabular-nums text-right text-[12px] text-ink focus:outline-none focus:border-border-strong"
                  />
                </td>
                <td className="px-3 py-2 text-right">
                  <button
                    type="button"
                    disabled={legs.length <= 2}
                    onClick={() => removeLeg(leg.id)}
                    aria-label={`Remove leg ${idx + 1}`}
                    className="p-1 text-ink-muted hover:text-danger-ink disabled:opacity-30"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pt-1">
        <div className="flex items-center gap-4">
          <Button type="button" size="sm" onClick={addLeg}>
            <Plus className="w-3.5 h-3.5" />
            Add Leg
          </Button>
          <div className="flex items-center gap-3 font-mono text-[11px] tabular-nums text-ink-muted">
            <span>
              DEBITS:{" "}
              <strong className="text-danger-ink">{formatDecimal4(calculation.debitSum)}</strong>
            </span>
            <span>
              CREDITS:{" "}
              <strong className="text-success-ink">{formatDecimal4(calculation.creditSum)}</strong>
            </span>
          </div>
        </div>

        <Button
          type="submit"
          variant="primary"
          disabled={!calculation.canSubmit || isPending}
          data-testid="submit-transaction"
        >
          {isPending ? "Posting..." : "Post Balanced Transaction"}
        </Button>
      </div>
    </form>
  );
}

export function TransactionDetailDrawer({
  transaction,
  onClose,
  onReverse,
  isReversing,
}: {
  transaction: Transaction | null;
  onClose: () => void;
  onReverse: (txId: string, idempotencyKey: string) => Promise<Transaction>;
  isReversing: boolean;
}) {
  const [reverseKey, setReverseKey] = useState(() => generateDraftKey("rev"));
  const [reverseAlert, setReverseAlert] = useState<{
    tone: "success" | "danger";
    title: string;
    message: string;
  } | null>(null);

  const activeTxIdRef = useRef<string | null>(transaction?.id ?? null);
  const reverseReqIdRef = useRef(0);

  useEffect(() => {
    activeTxIdRef.current = transaction?.id ?? null;
    reverseReqIdRef.current += 1;
    setReverseKey(generateDraftKey("rev"));
    setReverseAlert(null);
  }, [transaction?.id]);

  const handleReverse = async () => {
    if (!transaction) return;
    const txId = transaction.id;
    const reqId = ++reverseReqIdRef.current;
    setReverseAlert(null);
    try {
      const mirror = await onReverse(txId, reverseKey.trim());
      if (activeTxIdRef.current !== txId || reverseReqIdRef.current !== reqId) return;
      setReverseAlert({
        tone: "success",
        title: "200 Transaction Reversed",
        message: `Committed mirror reversal transaction ${mirror.id}.`,
      });
    } catch (err) {
      if (activeTxIdRef.current !== txId || reverseReqIdRef.current !== reqId) return;
      if (err instanceof ApiError) {
        const title =
          err.status === 422
            ? "422 Insufficient Funds"
            : err.status === 409
              ? "409 Already Reversed / Conflict"
              : `HTTP ${err.status}`;
        setReverseAlert({ tone: "danger", title, message: err.message });
      } else {
        setReverseAlert({
          tone: "danger",
          title: "Reversal Failed",
          message: (err as Error).message,
        });
      }
    }
  };

  return (
    <Drawer
      open={Boolean(transaction)}
      title="Transaction Detail"
      subtitle={transaction?.id}
      onClose={() => {
        setReverseAlert(null);
        onClose();
      }}
    >
      {transaction && (
        <div className="space-y-6">
          <div className="grid grid-cols-2 gap-4 border border-border bg-canvas p-4 text-[12px]">
            <div>
              <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                Status
              </div>
              <div className="mt-1">
                <StatusBadge label={transaction.status} />
              </div>
            </div>
            <div>
              <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                Created At
              </div>
              <div className="mt-1 font-mono text-ink">
                {formatTimestamp(transaction.created_at)}
              </div>
            </div>
            <div className="col-span-2">
              <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                Idempotency Key
              </div>
              <div className="mt-1">
                <CopyableId value={transaction.idempotency_key} truncate={false} />
              </div>
            </div>
            {transaction.description && (
              <div className="col-span-2">
                <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                  Description
                </div>
                <div className="mt-1 text-ink">{transaction.description}</div>
              </div>
            )}
          </div>

          <div className="space-y-2">
            <h3 className="font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              Ledger Entries ({transaction.entries.length})
            </h3>
            <div className="border border-border overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
                    <th className="px-3 py-2 font-medium">Account ID</th>
                    <th className="px-3 py-2 font-medium text-right">DEBIT</th>
                    <th className="px-3 py-2 font-medium text-right">CREDIT</th>
                    <th className="px-3 py-2 font-medium text-right">Running Bal</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border text-[12px]">
                  {transaction.entries.map((entry) => (
                    <tr key={entry.id}>
                      <td className="px-3 py-2">
                        <CopyableId value={entry.account_id} />
                      </td>
                      <td className="px-3 py-2 ledger-num text-danger-ink">
                        {entry.entry_type === "DEBIT"
                          ? normalizeDecimal4String(entry.amount)
                          : "—"}
                      </td>
                      <td className="px-3 py-2 ledger-num text-success-ink">
                        {entry.entry_type === "CREDIT"
                          ? normalizeDecimal4String(entry.amount)
                          : "—"}
                      </td>
                      <td className="px-3 py-2 ledger-num font-medium">
                        {normalizeDecimal4String(entry.running_balance)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="border border-border p-4 space-y-3 bg-canvas/50">
            <div className="flex items-center justify-between">
              <h3 className="font-mono text-[11px] uppercase tracking-wider text-ink font-semibold">
                1-Click Atomic Reversal
              </h3>
              <button
                type="button"
                onClick={() => setReverseKey(generateDraftKey("rev"))}
                className="font-mono text-[11px] text-ink-muted hover:text-ink underline underline-offset-2"
              >
                New Reversal Key
              </button>
            </div>
            <p className="text-[12px] text-ink-muted">
              Posts an equal-and-opposite mirror journal entry and transitions the original row to{" "}
              <code className="font-mono text-ink">REVERSED</code>.
            </p>
            {reverseAlert && (
              <InlineAlert
                tone={reverseAlert.tone}
                title={reverseAlert.title}
                message={reverseAlert.message}
              />
            )}
            <div className="flex items-center gap-2">
              <input
                type="text"
                aria-label="Reversal Idempotency-Key"
                value={reverseKey}
                onChange={(e) => setReverseKey(e.target.value)}
                className="flex-1 px-2.5 py-1.5 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
              />
              <Button
                variant="danger"
                disabled={isReversing}
                onClick={handleReverse}
                data-testid="reverse-transaction-btn"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                {isReversing ? "Reversing..." : "Reverse Transaction"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </Drawer>
  );
}

export function TransactionsPage() {
  const api = useApiClient();
  const qc = useQueryClient();

  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const currentCursor = cursorStack[cursorStack.length - 1];
  const [selectedTx, setSelectedTx] = useState<Transaction | null>(null);

  const accountsQuery = useQuery({
    queryKey: ["accounts", "composer"],
    queryFn: () => listAllAccounts(api),
  });

  const transactionsQuery = useQuery({
    queryKey: ["transactions", "list", currentCursor],
    queryFn: () => api.listTransactions({ limit: 20, cursor: currentCursor }),
  });

  const postMutation = useMutation({
    mutationFn: (payload: TransactionCreateRequest) => api.createTransaction(payload),
    onSuccess: () => invalidateLedgerQueries(qc),
  });

  const reverseMutation = useMutation({
    mutationFn: ({ txId, key }: { txId: string; key: string }) =>
      api.reverseTransaction(txId, key),
    onSuccess: (_mirror, vars) => {
      invalidateLedgerQueries(qc);
      setSelectedTx((prev) => (prev && prev.id === vars.txId ? { ...prev, status: "REVERSED" } : prev));
    },
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-[24px] font-bold tracking-tight text-ink">Transfers</h1>
        <p className="text-[14px] text-ink-muted mt-0.5">
          Move money between accounts or refund a past transfer.
        </p>
      </div>

      <TransactionComposer
        accounts={accountsQuery.data?.items ?? []}
        onSubmitTransaction={(payload) => postMutation.mutateAsync(payload)}
        isPending={postMutation.isPending}
      />

      {transactionsQuery.error && (
        <InlineAlert
          tone="danger"
          title="Failed to Load Transactions"
          message={(transactionsQuery.error as Error).message}
        />
      )}

      <div className="border border-border bg-surface overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              <th className="px-4 py-2.5 font-medium">Transaction ID</th>
              <th className="px-4 py-2.5 font-medium">Idempotency Key</th>
              <th className="px-4 py-2.5 font-medium">Description</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="px-4 py-2.5 font-medium text-right">Legs</th>
              <th className="px-4 py-2.5 font-medium text-right">Created</th>
              <th className="px-4 py-2.5 font-medium text-right">Inspect</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border text-[13px]">
            {transactionsQuery.isLoading && (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center font-mono text-[12px] text-ink-muted">
                  Loading transactions...
                </td>
              </tr>
            )}
            {!transactionsQuery.isLoading &&
              (transactionsQuery.data?.items.length ?? 0) === 0 && (
                <tr>
                  <td colSpan={7} className="p-4">
                    <EmptyState
                      title="No transactions posted"
                      description="Use the balanced double-entry composer above to post your first journal entry."
                    />
                  </td>
                </tr>
              )}
            {transactionsQuery.data?.items.map((tx) => (
              <tr key={tx.id} className="hover:bg-canvas/70">
                <td className="px-4 py-2.5">
                  <CopyableId value={tx.id} />
                </td>
                <td className="px-4 py-2.5">
                  <CopyableId value={tx.idempotency_key} />
                </td>
                <td className="px-4 py-2.5 text-ink max-w-[220px] truncate">
                  {tx.description || <span className="text-ink-muted">—</span>}
                </td>
                <td className="px-4 py-2.5">
                  <StatusBadge label={tx.status} />
                </td>
                <td className="px-4 py-2.5 ledger-num text-[12px]">{tx.entries.length}</td>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink-muted text-right whitespace-nowrap">
                  {formatTimestamp(tx.created_at)}
                </td>
                <td className="px-4 py-2.5 text-right">
                  <Button size="sm" onClick={() => setSelectedTx(tx)}>
                    Detail
                  </Button>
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
              disabled={!transactionsQuery.data?.has_more || !transactionsQuery.data?.next_cursor}
              onClick={() =>
                transactionsQuery.data?.next_cursor &&
                setCursorStack((s) => [...s, transactionsQuery.data!.next_cursor])
              }
            >
              Next
            </Button>
          </div>
        </div>
      </div>

      <TransactionDetailDrawer
        transaction={selectedTx}
        onClose={() => setSelectedTx(null)}
        onReverse={(txId, key) => reverseMutation.mutateAsync({ txId, key })}
        isReversing={reverseMutation.isPending}
      />
    </div>
  );
}
