import { Check, Copy, X } from "lucide-react";
import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import type { HealthCheckSnapshot } from "../types/ledger";

type BadgeTone = "success" | "warning" | "danger" | "neutral";

const TONE_CLASSES: Record<BadgeTone, string> = {
  success: "text-success-ink bg-success-bg border-success-ink/15",
  warning: "text-warning-ink bg-warning-bg border-warning-ink/20",
  danger: "text-danger-ink bg-danger-bg border-danger-ink/15",
  neutral: "text-ink-muted bg-surface-muted border-border",
};

export function statusToTone(status: string | undefined | null): BadgeTone {
  const s = (status ?? "").toUpperCase();
  if (s === "COMPLETED" || s === "ACTIVE" || s === "DELIVERED" || s === "OK" || s === "ONLINE") {
    return "success";
  }
  if (s === "PENDING" || s === "PROCESSING" || s === "RETRYING" || s === "REVERSED") {
    return "warning";
  }
  if (
    s === "DLQ" ||
    s === "FAILED" ||
    s === "CLOSED" ||
    s === "FROZEN" ||
    s === "DEGRADED" ||
    s === "UNAVAILABLE" ||
    s === "UNREACHABLE" ||
    s === "OFFLINE" ||
    s === "INACTIVE"
  ) {
    return "danger";
  }
  return "neutral";
}

export function StatusBadge({
  label,
  tone,
}: {
  label: string;
  tone?: BadgeTone;
}) {
  const resolved = tone ?? statusToTone(label);
  return (
    <span
      className={`inline-flex items-center px-2.5 py-0.5 border rounded-full text-[11px] font-medium leading-tight whitespace-nowrap ${TONE_CLASSES[resolved]}`}
    >
      {label}
    </span>
  );
}

type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

const BUTTON_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-ink text-surface border border-ink hover:bg-ink/90 disabled:bg-surface-muted disabled:text-ink-muted disabled:border-border shadow-xs",
  secondary:
    "bg-surface text-ink border border-border hover:bg-surface-muted hover:border-border-strong disabled:text-ink-muted disabled:bg-surface-muted",
  danger:
    "bg-surface text-danger-ink border border-danger-ink/30 hover:bg-danger-bg hover:border-danger-ink/60 disabled:text-ink-muted disabled:border-border",
  ghost:
    "bg-transparent text-ink-muted border border-transparent hover:text-ink hover:bg-surface-muted disabled:opacity-50",
};

export function Button({
  variant = "secondary",
  size = "md",
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  size?: "sm" | "md";
}) {
  const sizeClass =
    size === "sm" ? "px-3 py-1.5 text-[12px]" : "px-4 py-2 text-[13px]";
  return (
    <button
      {...props}
      className={`inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition-colors whitespace-nowrap ${sizeClass} ${BUTTON_CLASSES[variant]} ${className}`}
    />
  );
}

export function CopyableId({
  value,
  truncate = true,
  label,
}: {
  value: string;
  truncate?: boolean;
  label?: string;
}) {
  const [copied, setCopied] = useState(false);
  const display =
    label ?? (truncate && value.length > 14 ? `${value.slice(0, 8)}…${value.slice(-4)}` : value);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard API may be unavailable in restricted contexts
    }
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      title={`Copy ${value}`}
      className="inline-flex items-center gap-1.5 font-mono text-[12px] text-ink hover:text-accent transition-colors"
    >
      <span>{display}</span>
      {copied ? (
        <Check className="w-3.5 h-3.5 text-success-ink" aria-hidden="true" />
      ) : (
        <Copy className="w-3 h-3 text-ink-muted" aria-hidden="true" />
      )}
    </button>
  );
}

export function InlineAlert({
  tone,
  title,
  message,
  onDismiss,
  actions,
}: {
  tone: "success" | "warning" | "danger" | "neutral";
  title?: string;
  message: string;
  onDismiss?: () => void;
  actions?: ReactNode;
}) {
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={`border rounded-xl px-4 py-3 flex items-start justify-between gap-3 ${TONE_CLASSES[tone]}`}
    >
      <div className="min-w-0 flex-1 space-y-1">
        {title && <div className="text-[12px] font-semibold">{title}</div>}
        <div className="text-[13px] break-words">{message}</div>
        {actions && <div className="pt-1 flex items-center gap-2">{actions}</div>}
      </div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss message"
          className="p-1 rounded-md hover:bg-black/5"
        >
          <X className="w-4 h-4" />
        </button>
      )}
    </div>
  );
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function useDialogFocus(open: boolean, onClose: () => void) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const container = containerRef.current;

    if (container) {
      const firstFocusable = container.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
      (firstFocusable ?? container).focus();
    }

    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onCloseRef.current();
        return;
      }
      if (e.key !== "Tab" || !container) return;
      const focusables = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
      if (focusables.length === 0) {
        e.preventDefault();
        container.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey) {
        if (document.activeElement === first || !container.contains(document.activeElement)) {
          e.preventDefault();
          last.focus();
        }
      } else if (document.activeElement === last || !container.contains(document.activeElement)) {
        e.preventDefault();
        first.focus();
      }
    };

    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (opener && opener.isConnected) {
        opener.focus();
      }
    };
  }, [open]);

  return containerRef;
}

export function Modal({
  open,
  title,
  subtitle,
  onClose,
  children,
  widthClass = "max-w-lg",
}: {
  open: boolean;
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: ReactNode;
  widthClass?: string;
}) {
  const containerRef = useDialogFocus(open, onClose);

  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 backdrop-blur-[2px] p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div
        ref={containerRef}
        tabIndex={-1}
        className={`w-full ${widthClass} bg-surface border border-border rounded-2xl shadow-xl max-h-[90vh] flex flex-col overflow-hidden focus:outline-none`}
      >
        <div className="flex items-start justify-between gap-4 px-6 py-5 border-b border-border">
          <div>
            <h2 className="text-[16px] font-semibold tracking-tight text-ink">{title}</h2>
            {subtitle && <p className="text-[13px] text-ink-muted mt-0.5">{subtitle}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-ink-muted hover:text-ink hover:bg-surface-muted"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="p-6 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
}

export function Drawer({
  open,
  title,
  subtitle,
  onClose,
  children,
  widthClass = "max-w-2xl",
}: {
  open: boolean;
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: ReactNode;
  widthClass?: string;
}) {
  const containerRef = useDialogFocus(open, onClose);

  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-slate-900/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div className="flex-1" onClick={onClose} aria-hidden="true" />
      <aside
        ref={containerRef}
        tabIndex={-1}
        className={`w-full ${widthClass} bg-surface border-l border-border shadow-2xl h-full flex flex-col focus:outline-none`}
      >
        <div className="flex items-start justify-between gap-4 px-6 py-5 border-b border-border">
          <div className="min-w-0">
            <h2 className="text-[16px] font-semibold tracking-tight text-ink truncate">
              {title}
            </h2>
            {subtitle && (
              <p className="text-[12px] font-mono text-ink-muted mt-0.5 truncate">{subtitle}</p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close drawer"
            className="p-1.5 rounded-lg text-ink-muted hover:text-ink hover:bg-surface-muted border border-border"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-6">{children}</div>
      </aside>
    </div>
  );
}

export function ReadinessStrip({
  snapshot,
  isFetching,
  compact = false,
}: {
  snapshot?: HealthCheckSnapshot;
  isFetching?: boolean;
  compact?: boolean;
}) {
  const ready = snapshot?.ready;
  const reachable = snapshot?.reachable ?? false;
  const isHealthy = reachable && snapshot?.readyHttpStatus === 200 && ready?.status === "ok";

  const overallLabel = !snapshot
    ? "Checking…"
    : isHealthy
      ? "All systems online"
      : "Server offline";
  const overallTone: BadgeTone = !snapshot ? "neutral" : isHealthy ? "success" : "danger";

  if (compact) {
    return (
      <div className="inline-flex items-center gap-2 text-[12px] text-ink-muted">
        <span
          className={`w-2 h-2 rounded-full ${
            !snapshot ? "bg-slate-400" : isHealthy ? "bg-emerald-500" : "bg-rose-500"
          }`}
        />
        <span className="font-medium text-ink">{overallLabel}</span>
        {isFetching && <span className="text-ink-muted">· updating</span>}
      </div>
    );
  }

  const checkedText = snapshot
    ? new Date(snapshot.checkedAt).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";

  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
      <div className="bg-surface border border-border rounded-xl p-4">
        <div className="text-[12px] text-ink-muted">Service</div>
        <div className="mt-2">
          <StatusBadge label={overallLabel} tone={overallTone} />
        </div>
      </div>
      <div className="bg-surface border border-border rounded-xl p-4">
        <div className="text-[12px] text-ink-muted">Database</div>
        <div className="mt-2">
          <StatusBadge
            label={ready?.postgres === "ok" ? "Connected" : snapshot ? "Offline" : "Checking"}
            tone={ready?.postgres === "ok" ? "success" : snapshot ? "danger" : "neutral"}
          />
        </div>
      </div>
      <div className="bg-surface border border-border rounded-xl p-4">
        <div className="text-[12px] text-ink-muted">Cache</div>
        <div className="mt-2">
          <StatusBadge
            label={ready?.redis === "ok" ? "Connected" : snapshot ? "Offline" : "Checking"}
            tone={ready?.redis === "ok" ? "success" : snapshot ? "danger" : "neutral"}
          />
        </div>
      </div>
      <div className="bg-surface border border-border rounded-xl p-4">
        <div className="text-[12px] text-ink-muted">Last check{isFetching ? " · …" : ""}</div>
        <div className="mt-1.5 text-[14px] font-medium tabular-nums text-ink">{checkedText}</div>
      </div>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="border border-dashed border-border-strong bg-surface rounded-2xl p-10 text-center space-y-2">
      <div className="text-[15px] font-semibold text-ink">{title}</div>
      <p className="text-[13px] text-ink-muted max-w-sm mx-auto">{description}</p>
      {action && <div className="pt-3">{action}</div>}
    </div>
  );
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}
