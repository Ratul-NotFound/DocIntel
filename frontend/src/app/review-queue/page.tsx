"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  CheckCircle2,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import {
  CardListSkeleton,
  EmptyState,
  ErrorBanner,
  SuccessBanner,
} from "@/components/state-panels";
import {
  DocumentStatusBadge,
  SeverityBadge,
} from "@/components/status-badge";
import { apiClient, type ReviewQueueItem } from "@/lib/api/client";
import { formatDateTime, formatMoney } from "@/lib/format";

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  const tag = target.tagName;
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    target.isContentEditable
  );
}

export default function ReviewQueuePage() {
  const router = useRouter();
  const queryClient = useQueryClient();

  const [sort, setSort] = useState<"created_at:asc" | "created_at:desc">(
    "created_at:asc",
  );
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const queueQuery = useQuery({
    queryKey: ["review-queue", sort],
    queryFn: () =>
      apiClient.getReviewQueue({
        limit: 50,
        offset: 0,
        sort,
      }),
  });

  const approveMutation = useMutation({
    mutationFn: (item: ReviewQueueItem) =>
      apiClient.approveDocument(item.id, {
        approved_by: "reviewer",
        force: false,
      }),
    onSuccess: (_res, item) => {
      setSuccessMsg(`Approved "${item.filename}".`);
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue-count"] });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
  });

  const items = useMemo(
    () => queueQuery.data?.items ?? [],
    [queueQuery.data?.items],
  );

  useEffect(() => {
    if (selectedIndex >= items.length && items.length > 0) {
      setSelectedIndex(items.length - 1);
    }
  }, [items.length, selectedIndex]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isTypingTarget(e.target) || e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }

      if (e.key === "j" || e.key === "ArrowDown") {
        if (items.length > 0) {
          e.preventDefault();
          setSelectedIndex((prev) => Math.min(items.length - 1, prev + 1));
        }
      } else if (e.key === "k" || e.key === "ArrowUp") {
        if (items.length > 0) {
          e.preventDefault();
          setSelectedIndex((prev) => Math.max(0, prev - 1));
        }
      } else if (e.key === "Enter") {
        const selected = items[selectedIndex];
        if (selected) {
          e.preventDefault();
          router.push(`/documents/${selected.id}`);
        }
      } else if (e.key === "a") {
        const selected = items[selectedIndex];
        if (selected && !approveMutation.isPending) {
          e.preventDefault();
          approveMutation.mutate(selected);
        }
      } else if (e.key === "r") {
        e.preventDefault();
        void queueQuery.refetch();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [items, selectedIndex, router, approveMutation, queueQuery]);

  const selectedItem = items[selectedIndex] ?? null;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">
            Review Queue
          </h1>
          <p className="mt-1 text-sm text-ink-secondary">
            Keyboard-driven triage for documents in <code className="font-mono text-xs">needs_review</code> status.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="review-sort" className="text-xs text-ink-secondary">
            Order:
          </label>
          <select
            id="review-sort"
            value={sort}
            onChange={(e) =>
              setSort(e.target.value as "created_at:asc" | "created_at:desc")
            }
            className="input-base px-2.5 py-1.5 text-xs"
          >
            <option value="created_at:asc">Oldest first (FIFO)</option>
            <option value="created_at:desc">Newest first</option>
          </select>

          <button
            type="button"
            onClick={() => void queueQuery.refetch()}
            disabled={queueQuery.isFetching}
            className="btn-secondary text-xs"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${queueQuery.isFetching ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            Refresh
          </button>
        </div>
      </div>

      {/* Keyboard Shortcut Bar */}
      <div className="card flex flex-wrap items-center gap-x-5 gap-y-2 bg-surface-subtle px-4 py-2.5 text-xs text-ink-secondary">
        <span className="font-semibold text-ink">Keyboard shortcuts:</span>
        <span>
          <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 font-mono text-[11px]">
            j
          </kbd>{" "}
          /{" "}
          <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 font-mono text-[11px]">
            k
          </kbd>{" "}
          Next / Prev
        </span>
        <span>
          <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 font-mono text-[11px]">
            Enter
          </kbd>{" "}
          Inspect detail
        </span>
        <span>
          <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 font-mono text-[11px]">
            a
          </kbd>{" "}
          Approve selected
        </span>
        <span>
          <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 font-mono text-[11px]">
            r
          </kbd>{" "}
          Refresh
        </span>
      </div>

      {successMsg ? (
        <SuccessBanner
          message={successMsg}
          onDismiss={() => setSuccessMsg(null)}
        />
      ) : null}

      {approveMutation.isError ? (
        <ErrorBanner
          error={approveMutation.error}
          title="Could not approve document"
        />
      ) : null}

      {queueQuery.isLoading ? (
        <CardListSkeleton count={4} />
      ) : queueQuery.isError ? (
        <ErrorBanner
          error={queueQuery.error}
          title="Could not load review queue"
          onRetry={() => void queueQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <EmptyState
          title="Review queue is clear"
          description="All processed documents are either approved or validated without manual review flags."
          action={
            <div className="inline-flex items-center gap-1.5 text-xs text-[var(--status-success-text)]">
              <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
              <span>0 documents waiting for review</span>
            </div>
          }
        />
      ) : (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
          {/* Queue List */}
          <ul
            role="listbox"
            aria-label="Documents needing review"
            className="space-y-2.5 lg:col-span-7"
          >
            {items.map((item, idx) => {
              const isSelected = idx === selectedIndex;
              return (
                <li
                  key={item.id}
                  role="option"
                  aria-selected={isSelected}
                  tabIndex={0}
                  onClick={() => setSelectedIndex(idx)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      router.push(`/documents/${item.id}`);
                    }
                  }}
                  className={`card cursor-pointer p-4 transition-colors ${
                    isSelected
                      ? "border-indigo-600 ring-1 ring-indigo-600"
                      : "hover:border-line-strong"
                  }`}
                >
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-ink">
                            {item.filename}
                          </span>
                          <DocumentStatusBadge status="needs_review" />
                        </div>

                        <div className="flex flex-wrap items-center gap-3 text-xs text-ink-secondary">
                          <span>{item.supplier_name ?? "Unknown supplier"}</span>
                          {item.invoice_number ? (
                            <span className="font-mono">
                              {item.invoice_number}
                            </span>
                          ) : null}
                          {item.invoice_date ? (
                            <span className="font-mono">{item.invoice_date}</span>
                          ) : null}
                          {item.total ? (
                            <span className="font-mono font-medium text-ink">
                              {formatMoney(item.total, item.currency)}
                            </span>
                          ) : null}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 font-mono text-xs">
                        {item.error_issue_count > 0 ? (
                          <span className="rounded border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-2 py-0.5 text-[var(--status-error-text)]">
                            {item.error_issue_count} err
                          </span>
                        ) : null}
                        {item.warning_issue_count > 0 ? (
                          <span className="rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-2 py-0.5 text-[var(--status-warning-text)]">
                            {item.warning_issue_count} warn
                          </span>
                        ) : null}
                      </div>
                    </div>

                    <div className="mt-2.5 flex items-center justify-between text-xs text-ink-muted">
                      <span>Queued {formatDateTime(item.created_at)}</span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            approveMutation.mutate(item);
                          }}
                          disabled={approveMutation.isPending}
                          className="btn-secondary px-2.5 py-1 text-xs"
                        >
                          <ShieldCheck
                            className="h-3.5 w-3.5"
                            aria-hidden="true"
                          />
                          Approve
                        </button>
                        <Link
                          href={`/documents/${item.id}`}
                          onClick={(e) => e.stopPropagation()}
                          className="btn-primary px-2.5 py-1 text-xs"
                        >
                          Inspect
                          <ArrowRight
                            className="h-3.5 w-3.5"
                            aria-hidden="true"
                          />
                        </Link>
                      </div>
                    </div>
                </li>
              );
            })}
          </ul>

          {/* Inline Quick-Inspect Panel */}
          <aside
            aria-label="Selected document summary"
            className="card h-fit space-y-4 p-4 lg:sticky lg:top-6 lg:col-span-5"
          >
            {selectedItem ? (
              <>
                <div className="border-b border-line pb-3">
                  <div className="text-xs font-medium uppercase tracking-wider text-ink-muted">
                    Quick Inspect
                  </div>
                  <h2 className="mt-1 text-sm font-semibold text-ink">
                    {selectedItem.filename}
                  </h2>
                  <div className="mt-1 font-mono text-xs text-ink-muted">
                    {selectedItem.id}
                  </div>
                </div>

                <dl className="grid grid-cols-2 gap-3 text-xs">
                  <div>
                    <dt className="text-ink-muted">Supplier</dt>
                    <dd className="mt-0.5 font-medium text-ink">
                      {selectedItem.supplier_name ?? "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ink-muted">Invoice #</dt>
                    <dd className="mt-0.5 font-mono font-medium text-ink">
                      {selectedItem.invoice_number ?? "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ink-muted">Invoice Date</dt>
                    <dd className="mt-0.5 font-mono text-ink">
                      {selectedItem.invoice_date ?? "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-ink-muted">Total</dt>
                    <dd className="mt-0.5 font-mono font-semibold text-ink">
                      {formatMoney(selectedItem.total, selectedItem.currency)}
                    </dd>
                  </div>
                </dl>

                <div className="space-y-2 border-t border-line pt-3">
                  <h3 className="text-xs font-semibold text-ink">
                    Top Validation Issues (
                    {selectedItem.error_issue_count +
                      selectedItem.warning_issue_count}
                    )
                  </h3>
                  {(selectedItem.top_issues ?? []).length === 0 ? (
                    <p className="text-xs text-ink-muted">
                      No issue details returned; open detail view to inspect extraction confidence.
                    </p>
                  ) : (
                    <ul className="space-y-2">
                      {(selectedItem.top_issues ?? []).map((issue) => (
                        <li
                          key={issue.id}
                          className="rounded-[6px] border border-line bg-surface-subtle p-2.5 text-xs"
                        >
                          <div className="flex items-center gap-2">
                            <SeverityBadge severity={issue.severity} />
                            <span className="font-mono font-semibold text-ink">
                              {issue.code}
                            </span>
                          </div>
                          <p className="mt-1 text-ink-secondary">
                            {issue.message}
                          </p>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="flex items-center gap-2 border-t border-line pt-3">
                  <button
                    type="button"
                    onClick={() => approveMutation.mutate(selectedItem)}
                    disabled={approveMutation.isPending}
                    className="btn-secondary flex-1"
                  >
                    <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                    Approve (a)
                  </button>
                  <Link
                    href={`/documents/${selectedItem.id}`}
                    className="btn-primary flex-1"
                  >
                    Open Detail (Enter)
                  </Link>
                </div>
              </>
            ) : null}
          </aside>
        </div>
      )}
    </div>
  );
}
