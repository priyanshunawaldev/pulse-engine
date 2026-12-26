import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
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
import { listAllAccounts } from "../lib/api";
import type { DeliveryStatus, WebhookSubscription } from "../types/ledger";

const LEDGER_KEYS = [["accounts"], ["account-ledger"], ["transactions"], ["webhooks"]];

function invalidateLedgerQueries(qc: ReturnType<typeof useQueryClient>) {
  for (const key of LEDGER_KEYS) {
    void qc.invalidateQueries({ queryKey: key });
  }
}

const DELIVERY_STATUSES: (DeliveryStatus | "ALL")[] = [
  "ALL",
  "PENDING",
  "PROCESSING",
  "DELIVERED",
  "FAILED",
  "DLQ",
];

const AVAILABLE_EVENTS = ["transaction.completed", "transaction.reversed"];

export function OneTimeSecretBanner({
  secret,
  targetUrl,
  onDismiss,
}: {
  secret: string;
  targetUrl: string;
  onDismiss: () => void;
}) {
  return (
    <div data-testid="one-time-secret-banner">
      <InlineAlert
        tone="warning"
        title="One-Time HMAC Signing Secret — Copy Now"
        message={`Subscription created for ${targetUrl}. This secret will never be shown again after you dismiss this banner.`}
        onDismiss={onDismiss}
        actions={
          <div className="flex items-center gap-2 border border-warning-ink/30 bg-surface px-2.5 py-1 rounded-[2px]">
            <CopyableId value={secret} truncate={false} />
          </div>
        }
      />
    </div>
  );
}

export function WebhooksPage() {
  const api = useApiClient();
  const qc = useQueryClient();

  const [accountFilter, setAccountFilter] = useState<string>("");
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const currentCursor = cursorStack[cursorStack.length - 1];

  const [createOpen, setCreateOpen] = useState(false);
  const [targetAccountId, setTargetAccountId] = useState("");
  const [targetUrl, setTargetUrl] = useState("");
  const [selectedEvents, setSelectedEvents] = useState<string[]>([
    "transaction.completed",
    "transaction.reversed",
  ]);
  const [createError, setCreateError] = useState<string | null>(null);

  const [revealedSecret, setRevealedSecret] = useState<{
    secret: string;
    targetUrl: string;
  } | null>(null);

  const [inspectSub, setInspectSub] = useState<WebhookSubscription | null>(null);
  const [deliveryStatusFilter, setDeliveryStatusFilter] = useState<DeliveryStatus | "ALL">("ALL");
  const [deliveryCursorStack, setDeliveryCursorStack] = useState<(string | null)[]>([null]);
  const currentDeliveryCursor = deliveryCursorStack[deliveryCursorStack.length - 1];

  const accountsQuery = useQuery({
    queryKey: ["accounts", "webhooks-filter"],
    queryFn: () => listAllAccounts(api),
  });

  const webhooksQuery = useQuery({
    queryKey: ["webhooks", "list", accountFilter, currentCursor],
    queryFn: () =>
      api.listWebhooks({
        accountId: accountFilter || null,
        limit: 20,
        cursor: currentCursor,
      }),
  });

  const deliveriesQuery = useQuery({
    queryKey: ["webhooks", "deliveries", inspectSub?.id, deliveryStatusFilter, currentDeliveryCursor],
    queryFn: () =>
      api.getWebhookDeliveries(inspectSub!.id, {
        status: deliveryStatusFilter === "ALL" ? null : deliveryStatusFilter,
        limit: 20,
        cursor: currentDeliveryCursor,
      }),
    enabled: Boolean(inspectSub),
  });

  const createMutation = useMutation({
    mutationFn: api.createWebhook,
    onSuccess: (created) => {
      invalidateLedgerQueries(qc);
      setCreateOpen(false);
      setCreateError(null);
      setTargetUrl("");
      setRevealedSecret({ secret: created.secret, targetUrl: created.target_url });
      setCursorStack([null]);
    },
    onError: (err: Error) => setCreateError(err.message),
  });

  const deactivateMutation = useMutation({
    mutationFn: (subId: string) => api.deactivateWebhook(subId),
    onSuccess: () => invalidateLedgerQueries(qc),
  });

  const toggleEvent = (eventType: string) => {
    setSelectedEvents((prev) =>
      prev.includes(eventType) ? prev.filter((e) => e !== eventType) : [...prev, eventType],
    );
  };

  const handleCreateSubmit = (e: FormEvent) => {
    e.preventDefault();
    setCreateError(null);

    if (!targetAccountId) {
      setCreateError("Select an account to scope this webhook subscription.");
      return;
    }
    if (selectedEvents.length === 0) {
      setCreateError("Select at least one event type.");
      return;
    }

    createMutation.mutate({
      account_id: targetAccountId,
      target_url: targetUrl.trim(),
      event_types: selectedEvents,
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-[24px] font-bold tracking-tight text-ink">Alerts</h1>
          <p className="text-[14px] text-ink-muted mt-0.5">
            Send automatic updates to your other apps when money moves.
          </p>
        </div>
        <Button
          variant="primary"
          onClick={() => {
            setCreateError(null);
            setCreateOpen(true);
          }}
        >
          <Plus className="w-4 h-4" />
          New Subscription
        </Button>
      </div>

      {revealedSecret && (
        <OneTimeSecretBanner
          secret={revealedSecret.secret}
          targetUrl={revealedSecret.targetUrl}
          onDismiss={() => setRevealedSecret(null)}
        />
      )}

      <div className="flex items-center gap-3">
        <label
          htmlFor="webhook-account-filter"
          className="font-mono text-[11px] uppercase tracking-wider text-ink-muted"
        >
          Account Filter
        </label>
        <select
          id="webhook-account-filter"
          value={accountFilter}
          onChange={(e) => {
            setAccountFilter(e.target.value);
            setCursorStack([null]);
          }}
          className="px-3 py-1.5 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
        >
          <option value="">All Tenant Accounts</option>
          {accountsQuery.data?.items.map((acc) => (
            <option key={acc.id} value={acc.id}>
              {acc.owner_name} ({acc.account_number})
            </option>
          ))}
        </select>
      </div>

      {(webhooksQuery.error || deactivateMutation.error) && (
        <InlineAlert
          tone="danger"
          title="Webhook Error"
          message={
            (webhooksQuery.error as Error)?.message ||
            (deactivateMutation.error as Error)?.message ||
            "Webhook operation failed."
          }
        />
      )}

      <div className="border border-border bg-surface overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              <th className="px-4 py-2.5 font-medium">Target URL</th>
              <th className="px-4 py-2.5 font-medium">Account</th>
              <th className="px-4 py-2.5 font-medium">Events</th>
              <th className="px-4 py-2.5 font-medium">Secret</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="px-4 py-2.5 font-medium text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border text-[13px]">
            {webhooksQuery.isLoading && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center font-mono text-[12px] text-ink-muted">
                  Loading subscriptions...
                </td>
              </tr>
            )}
            {!webhooksQuery.isLoading && (webhooksQuery.data?.items.length ?? 0) === 0 && (
              <tr>
                <td colSpan={6} className="p-4">
                  <EmptyState
                    title="No webhook subscriptions"
                    description="Register an HTTPS endpoint to receive HMAC-signed transaction events from the transactional outbox."
                    action={
                      <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
                        Create Subscription
                      </Button>
                    }
                  />
                </td>
              </tr>
            )}
            {webhooksQuery.data?.items.map((sub) => (
              <tr key={sub.id} className="hover:bg-canvas/70">
                <td className="px-4 py-2.5 font-mono text-[12px] text-ink max-w-[260px] truncate">
                  {sub.target_url}
                </td>
                <td className="px-4 py-2.5">
                  <CopyableId value={sub.account_id} />
                </td>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink-muted">
                  {sub.event_types.join(", ")}
                </td>
                <td className="px-4 py-2.5 font-mono text-[12px] text-ink-muted">
                  {sub.secret}
                </td>
                <td className="px-4 py-2.5">
                  <StatusBadge label={sub.is_active ? "ACTIVE" : "INACTIVE"} />
                </td>
                <td className="px-4 py-2.5 text-right whitespace-nowrap">
                  <div className="inline-flex items-center gap-2">
                    <Button
                      size="sm"
                      onClick={() => {
                        setInspectSub(sub);
                        setDeliveryStatusFilter("ALL");
                        setDeliveryCursorStack([null]);
                      }}
                    >
                      Deliveries / DLQ
                    </Button>
                    {sub.is_active && (
                      <Button
                        size="sm"
                        variant="danger"
                        disabled={deactivateMutation.isPending}
                        onClick={() => deactivateMutation.mutate(sub.id)}
                      >
                        Deactivate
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
              disabled={!webhooksQuery.data?.has_more || !webhooksQuery.data?.next_cursor}
              onClick={() =>
                webhooksQuery.data?.next_cursor &&
                setCursorStack((s) => [...s, webhooksQuery.data!.next_cursor])
              }
            >
              Next
            </Button>
          </div>
        </div>
      </div>

      {/* Create Webhook Modal */}
      <Modal
        open={createOpen}
        title="Create Webhook Subscription"
        subtitle="Backend SSRF guard rejects loopback, RFC1918, and cloud metadata endpoints."
        onClose={() => setCreateOpen(false)}
      >
        <form onSubmit={handleCreateSubmit} className="space-y-4">
          {createError && (
            <InlineAlert tone="danger" title="Subscription Rejected" message={createError} />
          )}

          <div className="space-y-1">
            <label
              htmlFor="webhook-account-id"
              className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted"
            >
              Scoped Account
            </label>
            <select
              id="webhook-account-id"
              required
              value={targetAccountId}
              onChange={(e) => setTargetAccountId(e.target.value)}
              className="w-full px-3 py-2 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
            >
              <option value="">Select account...</option>
              {accountsQuery.data?.items.map((acc) => (
                <option key={acc.id} value={acc.id}>
                  {acc.owner_name} ({acc.account_number})
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label
              htmlFor="webhook-target-url"
              className="block font-mono text-[11px] uppercase tracking-wider text-ink-muted"
            >
              Target URL
            </label>
            <input
              id="webhook-target-url"
              type="url"
              required
              maxLength={512}
              value={targetUrl}
              onChange={(e) => setTargetUrl(e.target.value)}
              placeholder="https://api.example.com/webhooks/pulseengine"
              className="w-full px-3 py-2 border border-border rounded-[2px] bg-surface font-mono text-[12px] text-ink focus:outline-none focus:border-border-strong"
            />
          </div>

          <div className="space-y-1.5">
            <div className="font-mono text-[11px] uppercase tracking-wider text-ink-muted">
              Event Types
            </div>
            <div className="flex flex-wrap gap-2">
              {AVAILABLE_EVENTS.map((ev) => {
                const checked = selectedEvents.includes(ev);
                return (
                  <label
                    key={ev}
                    className={`inline-flex items-center gap-2 px-3 py-1.5 border rounded-[2px] font-mono text-[12px] cursor-pointer ${
                      checked
                        ? "border-border-strong bg-surface-muted text-ink"
                        : "border-border bg-surface text-ink-muted"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleEvent(ev)}
                      className="accent-ink"
                    />
                    {ev}
                  </label>
                );
              })}
            </div>
          </div>

          <div className="pt-2 flex items-center justify-end gap-2 border-t border-border">
            <Button type="button" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={createMutation.isPending}>
              {createMutation.isPending ? "Registering..." : "Create Subscription"}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Delivery & DLQ Inspector Drawer */}
      <Drawer
        open={Boolean(inspectSub)}
        title="Delivery History & DLQ Inspector"
        subtitle={inspectSub?.target_url}
        onClose={() => setInspectSub(null)}
        widthClass="max-w-3xl"
      >
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-1.5">
            {DELIVERY_STATUSES.map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => {
                  setDeliveryStatusFilter(st);
                  setDeliveryCursorStack([null]);
                }}
                className={`px-2.5 py-1 border rounded-[2px] font-mono text-[11px] uppercase tracking-wider ${
                  deliveryStatusFilter === st
                    ? "bg-ink text-surface border-ink"
                    : "bg-surface text-ink-muted border-border hover:border-border-strong"
                }`}
              >
                {st}
              </button>
            ))}
          </div>

          {deliveriesQuery.error && (
            <InlineAlert
              tone="danger"
              title="Delivery Load Failed"
              message={(deliveriesQuery.error as Error).message}
            />
          )}

          <div className="border border-border bg-surface overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-border bg-canvas font-mono text-[11px] uppercase tracking-wider text-ink-muted">
                  <th className="px-3 py-2 font-medium">Event / Tx</th>
                  <th className="px-3 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium text-right">Attempts</th>
                  <th className="px-3 py-2 font-medium text-right">HTTP</th>
                  <th className="px-3 py-2 font-medium">Response / Error Detail</th>
                  <th className="px-3 py-2 font-medium text-right">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border text-[12px]">
                {deliveriesQuery.isLoading && (
                  <tr>
                    <td colSpan={6} className="px-3 py-6 text-center font-mono text-ink-muted">
                      Loading delivery log...
                    </td>
                  </tr>
                )}
                {!deliveriesQuery.isLoading && (deliveriesQuery.data?.items.length ?? 0) === 0 && (
                  <tr>
                    <td colSpan={6} className="px-3 py-6 text-center text-ink-muted">
                      No delivery records match this filter.
                    </td>
                  </tr>
                )}
                {deliveriesQuery.data?.items.map((del) => (
                  <tr key={del.id} className="hover:bg-canvas/70 align-top">
                    <td className="px-3 py-2">
                      <div className="font-mono text-[11px] text-ink">{del.event_type}</div>
                      <CopyableId value={del.transaction_id} />
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge label={del.status} />
                    </td>
                    <td className="px-3 py-2 ledger-num">{del.attempt_count}</td>
                    <td className="px-3 py-2 ledger-num">
                      {del.response_status_code ?? "—"}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] text-ink-muted max-w-[220px] break-words">
                      {del.error_detail || "—"}
                    </td>
                    <td className="px-3 py-2 font-mono text-[11px] text-ink-muted text-right whitespace-nowrap">
                      {formatTimestamp(del.last_attempt_at || del.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between font-mono text-[11px]">
            <span className="text-ink-muted">PAGE {deliveryCursorStack.length}</span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                disabled={deliveryCursorStack.length <= 1}
                onClick={() => setDeliveryCursorStack((s) => s.slice(0, -1))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                disabled={!deliveriesQuery.data?.has_more || !deliveriesQuery.data?.next_cursor}
                onClick={() =>
                  deliveriesQuery.data?.next_cursor &&
                  setDeliveryCursorStack((s) => [...s, deliveriesQuery.data!.next_cursor])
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
