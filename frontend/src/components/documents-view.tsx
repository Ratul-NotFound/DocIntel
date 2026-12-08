"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  RotateCcw,
  Upload,
} from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import {
  EmptyState,
  ErrorBanner,
  SuccessBanner,
  TableSkeleton,
} from "@/components/state-panels";
import { DocumentStatusBadge } from "@/components/status-badge";
import {
  apiClient,
  type DocumentSortField,
  type DocumentStatus,
} from "@/lib/api/client";
import {
  formatDateTime,
  formatMoney,
  getShortMimeLabel,
} from "@/lib/format";

const STATUS_OPTIONS: Array<{ value: "" | DocumentStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "uploaded", label: "Uploaded" },
  { value: "queued", label: "Queued" },
  { value: "processing", label: "Processing" },
  { value: "extracted", label: "Extracted" },
  { value: "validated", label: "Validated" },
  { value: "needs_review", label: "Needs Review" },
  { value: "approved", label: "Approved" },
  { value: "failed", label: "Failed" },
];

const MIME_OPTIONS = [
  { value: "", label: "All types" },
  { value: "application/pdf", label: "PDF" },
  { value: "image/", label: "All Images" },
  { value: "image/jpeg", label: "JPEG" },
  { value: "image/png", label: "PNG" },
  { value: "image/tiff", label: "TIFF" },
  {
    value: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    label: "XLSX",
  },
  { value: "application/vnd.ms-excel", label: "XLS" },
  { value: "text/csv", label: "CSV" },
];

const ACTIVE_STATUSES = new Set<DocumentStatus>([
  "uploaded",
  "queued",
  "processing",
  "extracted",
]);

function SortHeaderButton({
  label,
  ascValue,
  descValue,
  currentSort,
  onToggle,
}: {
  label: string;
  ascValue: DocumentSortField;
  descValue: DocumentSortField;
  currentSort: DocumentSortField;
  onToggle: (next: DocumentSortField) => void;
}) {
  const isAsc = currentSort === ascValue;
  const isDesc = currentSort === descValue;
  const nextSort = isDesc ? ascValue : descValue;

  return (
    <button
      type="button"
      onClick={() => onToggle(nextSort)}
      className="inline-flex items-center gap-1 font-medium text-ink-secondary hover:text-ink"
    >
      <span>{label}</span>
      {isAsc ? (
        <ArrowUp className="h-3.5 w-3.5 text-indigo-600" aria-hidden="true" />
      ) : isDesc ? (
        <ArrowDown className="h-3.5 w-3.5 text-indigo-600" aria-hidden="true" />
      ) : (
        <ArrowUpDown className="h-3.5 w-3.5 opacity-50" aria-hidden="true" />
      )}
    </button>
  );
}

export function DocumentsView() {
  const queryClient = useQueryClient();

  const [statusFilter, setStatusFilter] = useState<"" | DocumentStatus>("");
  const [mimeFilter, setMimeFilter] = useState("");
  const [supplierFilter, setSupplierFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [needsReviewOnly, setNeedsReviewOnly] = useState(false);
  const [sort, setSort] = useState<DocumentSortField>("created_at:desc");
  const [limit, setLimit] = useState(20);
  const [offset, setOffset] = useState(0);
  const [bulkSuccess, setBulkSuccess] = useState<string | null>(null);

  const documentsQuery = useQuery({
    queryKey: [
      "documents",
      {
        statusFilter,
        mimeFilter,
        supplierFilter,
        dateFrom,
        dateTo,
        needsReviewOnly,
        sort,
        limit,
        offset,
      },
    ],
    queryFn: () =>
      apiClient.listDocuments({
        limit,
        offset,
        status: statusFilter || null,
        mime: mimeFilter || null,
        supplier: supplierFilter.trim() || null,
        date_from: dateFrom || null,
        date_to: dateTo || null,
        needs_review: needsReviewOnly ? true : null,
        sort,
      }),
    refetchInterval: (query) => {
      const items = query.state.data?.items;
      if (items?.some((doc) => ACTIVE_STATUSES.has(doc.status))) {
        return 3000;
      }
      return false;
    },
  });

  const reprocessFailedMutation = useMutation({
    mutationFn: () => apiClient.reprocessFailedDocuments(null),
    onSuccess: (res) => {
      setBulkSuccess(
        res.enqueued_count > 0
          ? `Re-enqueued ${res.enqueued_count} failed document(s) for processing.`
          : "No failed documents were queued for reprocessing.",
      );
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
  });

  const hasActiveFilters =
    statusFilter !== "" ||
    mimeFilter !== "" ||
    supplierFilter !== "" ||
    dateFrom !== "" ||
    dateTo !== "" ||
    needsReviewOnly;

  const resetFilters = () => {
    setStatusFilter("");
    setMimeFilter("");
    setSupplierFilter("");
    setDateFrom("");
    setDateTo("");
    setNeedsReviewOnly(false);
    setOffset(0);
  };

  const data = documentsQuery.data;
  const total = data?.total ?? 0;
  const items = data?.items ?? [];
  const startIdx = total === 0 ? 0 : offset + 1;
  const endIdx = Math.min(offset + items.length, total);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">
            Documents
          </h1>
          <p className="mt-1 text-sm text-ink-secondary">
            Monitor ingestion pipelines, inspect extracted invoice fields, and manage failed jobs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => reprocessFailedMutation.mutate()}
            disabled={reprocessFailedMutation.isPending}
            className="btn-secondary"
          >
            <RotateCcw
              className={`h-4 w-4 ${reprocessFailedMutation.isPending ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            {reprocessFailedMutation.isPending
              ? "Reprocessing…"
              : "Reprocess Failed"}
          </button>
          <Link href="/upload" className="btn-primary">
            <Upload className="h-4 w-4" aria-hidden="true" />
            Upload Documents
          </Link>
        </div>
      </div>

      {reprocessFailedMutation.isError ? (
        <ErrorBanner
          error={reprocessFailedMutation.error}
          title="Bulk reprocess failed"
        />
      ) : null}

      {bulkSuccess ? (
        <SuccessBanner
          message={bulkSuccess}
          onDismiss={() => setBulkSuccess(null)}
        />
      ) : null}

      {/* Filter Toolbar */}
      <section aria-label="Document filters" className="card p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-6">
          <div>
            <label
              htmlFor="filter-status"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              Status
            </label>
            <select
              id="filter-status"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value as "" | DocumentStatus);
                setOffset(0);
              }}
              className="input-base w-full px-2.5 py-1.5"
            >
              {STATUS_OPTIONS.map((opt) => (
                <option key={opt.value || "all"} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="filter-mime"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              Document Type
            </label>
            <select
              id="filter-mime"
              value={mimeFilter}
              onChange={(e) => {
                setMimeFilter(e.target.value);
                setOffset(0);
              }}
              className="input-base w-full px-2.5 py-1.5"
            >
              {MIME_OPTIONS.map((opt) => (
                <option key={opt.value || "all"} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="filter-supplier"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              Supplier
            </label>
            <input
              id="filter-supplier"
              type="text"
              value={supplierFilter}
              onChange={(e) => {
                setSupplierFilter(e.target.value);
                setOffset(0);
              }}
              placeholder="Filter by supplier…"
              className="input-base w-full px-2.5 py-1.5"
            />
          </div>

          <div>
            <label
              htmlFor="filter-date-from"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              From Date
            </label>
            <input
              id="filter-date-from"
              type="date"
              value={dateFrom}
              onChange={(e) => {
                setDateFrom(e.target.value);
                setOffset(0);
              }}
              className="input-base w-full px-2.5 py-1.5 font-mono text-xs"
            />
          </div>

          <div>
            <label
              htmlFor="filter-date-to"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              To Date
            </label>
            <input
              id="filter-date-to"
              type="date"
              value={dateTo}
              onChange={(e) => {
                setDateTo(e.target.value);
                setOffset(0);
              }}
              className="input-base w-full px-2.5 py-1.5 font-mono text-xs"
            />
          </div>

          <div className="flex flex-col justify-end gap-2">
            <label className="inline-flex cursor-pointer items-center gap-2 rounded-[6px] border border-line bg-surface-subtle px-2.5 py-1.5 text-xs font-medium text-ink">
              <input
                type="checkbox"
                checked={needsReviewOnly}
                onChange={(e) => {
                  setNeedsReviewOnly(e.target.checked);
                  setOffset(0);
                }}
                className="h-4 w-4 rounded border-line-strong text-indigo-600 focus:ring-indigo-600"
              />
              <span>Needs review only</span>
            </label>
          </div>
        </div>

        {hasActiveFilters ? (
          <div className="mt-3 flex items-center justify-end border-t border-line pt-2.5">
            <button
              type="button"
              onClick={resetFilters}
              className="text-xs font-medium text-indigo-600 hover:underline"
            >
              Reset all filters
            </button>
          </div>
        ) : null}
      </section>

      {/* Main Content States */}
      {documentsQuery.isLoading ? (
        <TableSkeleton rows={6} columns={7} />
      ) : documentsQuery.isError ? (
        <ErrorBanner
          error={documentsQuery.error}
          title="Could not load documents"
          onRetry={() => void documentsQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <EmptyState
          title={hasActiveFilters ? "No matching documents" : "No documents uploaded yet"}
          description={
            hasActiveFilters
              ? "Try loosening or clearing your current filters."
              : "Upload PDFs, images, or spreadsheets to begin automated extraction and validation."
          }
          action={
            hasActiveFilters ? (
              <button type="button" onClick={resetFilters} className="btn-secondary">
                Clear filters
              </button>
            ) : (
              <Link href="/upload" className="btn-primary">
                Upload First Document
              </Link>
            )
          }
        />
      ) : (
        <div className="card overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-line bg-surface-subtle text-xs">
                  <th className="px-4 py-3 font-medium">
                    <SortHeaderButton
                      label="Document"
                      ascValue="filename:asc"
                      descValue="filename:desc"
                      currentSort={sort}
                      onToggle={(next) => {
                        setSort(next);
                        setOffset(0);
                      }}
                    />
                  </th>
                  <th className="px-4 py-3 font-medium text-ink-secondary">
                    Status
                  </th>
                  <th className="px-4 py-3 font-medium text-ink-secondary">
                    Supplier / Invoice
                  </th>
                  <th className="px-4 py-3 font-medium">
                    <SortHeaderButton
                      label="Invoice Date"
                      ascValue="invoice_date:asc"
                      descValue="invoice_date:desc"
                      currentSort={sort}
                      onToggle={(next) => {
                        setSort(next);
                        setOffset(0);
                      }}
                    />
                  </th>
                  <th className="px-4 py-3 text-right font-medium">
                    <SortHeaderButton
                      label="Total"
                      ascValue="total:asc"
                      descValue="total:desc"
                      currentSort={sort}
                      onToggle={(next) => {
                        setSort(next);
                        setOffset(0);
                      }}
                    />
                  </th>
                  <th className="px-4 py-3 font-medium text-ink-secondary">
                    Issues
                  </th>
                  <th className="px-4 py-3 font-medium">
                    <SortHeaderButton
                      label="Uploaded"
                      ascValue="created_at:asc"
                      descValue="created_at:desc"
                      currentSort={sort}
                      onToggle={(next) => {
                        setSort(next);
                        setOffset(0);
                      }}
                    />
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {items.map((doc) => (
                  <tr
                    key={doc.id}
                    className="transition-colors hover:bg-surface-hover"
                  >
                    <td className="px-4 py-3">
                      <Link
                        href={`/documents/${doc.id}`}
                        className="font-medium text-ink hover:text-indigo-600 hover:underline"
                      >
                        {doc.filename}
                      </Link>
                      <div className="mt-0.5 flex items-center gap-2 text-xs text-ink-muted">
                        <span className="rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px]">
                          {getShortMimeLabel(doc.mime_type)}
                        </span>
                        <span className="font-mono tabular-nums">
                          {doc.pages_done}/{doc.pages_total} pages
                        </span>
                      </div>
                    </td>

                    <td className="px-4 py-3">
                      <DocumentStatusBadge status={doc.status} />
                    </td>

                    <td className="px-4 py-3">
                      <div className="text-sm text-ink">
                        {doc.supplier_name ?? (
                          <span className="text-ink-muted">—</span>
                        )}
                      </div>
                      {doc.invoice_number ? (
                        <div className="font-mono text-xs text-ink-muted">
                          {doc.invoice_number}
                        </div>
                      ) : null}
                    </td>

                    <td className="px-4 py-3 font-mono text-xs text-ink-secondary tabular-nums">
                      {doc.invoice_date ?? "—"}
                    </td>

                    <td className="px-4 py-3 text-right font-mono text-sm font-medium text-ink tabular-nums">
                      {formatMoney(doc.total, doc.currency)}
                    </td>

                    <td className="px-4 py-3">
                      {doc.error_issue_count === 0 &&
                      doc.warning_issue_count === 0 ? (
                        <span className="text-xs text-ink-muted">None</span>
                      ) : (
                        <div className="flex flex-wrap items-center gap-1.5 font-mono text-xs">
                          {doc.error_issue_count > 0 ? (
                            <span className="rounded border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-1.5 py-0.5 text-[var(--status-error-text)]">
                              {doc.error_issue_count} err
                            </span>
                          ) : null}
                          {doc.warning_issue_count > 0 ? (
                            <span className="rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-1.5 py-0.5 text-[var(--status-warning-text)]">
                              {doc.warning_issue_count} warn
                            </span>
                          ) : null}
                        </div>
                      )}
                    </td>

                    <td className="px-4 py-3 text-xs text-ink-muted whitespace-nowrap">
                      {formatDateTime(doc.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Pagination */}
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-surface-subtle px-4 py-3 text-xs text-ink-secondary">
            <div className="flex items-center gap-3">
              <span className="tabular-nums">
                Showing <strong className="text-ink">{startIdx}</strong>–
                <strong className="text-ink">{endIdx}</strong> of{" "}
                <strong className="text-ink">{total}</strong>
              </span>
              <div className="flex items-center gap-1.5">
                <label htmlFor="page-limit-select">Rows:</label>
                <select
                  id="page-limit-select"
                  value={limit}
                  onChange={(e) => {
                    setLimit(Number(e.target.value));
                    setOffset(0);
                  }}
                  className="input-base px-2 py-1 text-xs"
                >
                  <option value={10}>10</option>
                  <option value={20}>20</option>
                  <option value={50}>50</option>
                  <option value={100}>100</option>
                </select>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setOffset((prev) => Math.max(0, prev - limit))}
                disabled={offset === 0}
                className="btn-secondary px-2.5 py-1 text-xs"
              >
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                Previous
              </button>
              <button
                type="button"
                onClick={() => setOffset((prev) => prev + limit)}
                disabled={offset + limit >= total}
                className="btn-secondary px-2.5 py-1 text-xs"
              >
                Next
                <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
