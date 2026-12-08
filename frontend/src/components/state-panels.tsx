import { AlertOctagon, CheckCircle2, Inbox, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError } from "@/lib/api/client";

export function ErrorBanner({
  error,
  title = "Request failed",
  onRetry,
}: {
  error: unknown;
  title?: string;
  onRetry?: () => void;
}) {
  const code = error instanceof ApiError ? error.code : null;
  const message =
    error instanceof Error ? error.message : "An unexpected error occurred.";

  return (
    <div
      role="alert"
      className="card flex flex-wrap items-start justify-between gap-3 border-[var(--status-error-border)] bg-[var(--status-error-bg)] p-4 text-[var(--status-error-text)]"
    >
      <div className="flex items-start gap-2.5">
        <AlertOctagon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <div className="space-y-1 text-sm">
          <div className="font-semibold">
            {title}
            {code ? (
              <span className="ml-2 font-mono text-xs font-medium opacity-90">
                [{code}]
              </span>
            ) : null}
          </div>
          <p className="text-xs opacity-90">{message}</p>
        </div>
      </div>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="btn-secondary border-[var(--status-error-border)] bg-[var(--bg-surface)] text-xs"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function SuccessBanner({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss?: () => void;
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="card flex items-center justify-between gap-3 border-[var(--status-success-border)] bg-[var(--status-success-bg)] px-4 py-3 text-sm text-[var(--status-success-text)]"
    >
      <div className="flex items-center gap-2">
        <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          className="text-xs font-medium underline underline-offset-2 hover:opacity-80"
        >
          Dismiss
        </button>
      ) : null}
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
    <div className="card flex flex-col items-center justify-center px-6 py-12 text-center">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full border border-line bg-surface-subtle text-ink-muted">
        <Inbox className="h-5 w-5" aria-hidden="true" />
      </div>
      <h2 className="text-sm font-semibold text-ink">{title}</h2>
      <p className="mt-1 max-w-md text-xs text-ink-muted">{description}</p>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function TableSkeleton({ rows = 6, columns = 6 }: { rows?: number; columns?: number }) {
  return (
    <div className="card overflow-hidden" aria-busy="true" aria-label="Loading data">
      <div className="border-b border-line bg-surface-subtle px-4 py-3">
        <div className="h-4 w-48 animate-pulse rounded bg-line-strong/60" />
      </div>
      <div className="divide-y divide-line">
        {Array.from({ length: rows }).map((_, rowIdx) => (
          <div
            key={rowIdx}
            className="grid gap-4 px-4 py-3.5"
            style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
          >
            {Array.from({ length: columns }).map((__, colIdx) => (
              <div
                key={colIdx}
                className="h-4 animate-pulse rounded bg-surface-subtle"
              />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

export function CardListSkeleton({ count = 4 }: { count?: number }) {
  return (
    <div className="space-y-3" aria-busy="true" aria-label="Loading results">
      {Array.from({ length: count }).map((_, idx) => (
        <div key={idx} className="card space-y-2.5 p-4">
          <div className="flex items-center justify-between gap-4">
            <div className="h-4 w-56 animate-pulse rounded bg-surface-subtle" />
            <div className="h-5 w-20 animate-pulse rounded-full bg-surface-subtle" />
          </div>
          <div className="h-3.5 w-full animate-pulse rounded bg-surface-subtle" />
          <div className="h-3.5 w-2/3 animate-pulse rounded bg-surface-subtle" />
        </div>
      ))}
    </div>
  );
}
