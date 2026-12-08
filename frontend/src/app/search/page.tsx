"use client";

import { useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Search as SearchIcon,
} from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";
import {
  CardListSkeleton,
  EmptyState,
  ErrorBanner,
} from "@/components/state-panels";
import { DocumentStatusBadge } from "@/components/status-badge";
import {
  apiClient,
  type DocumentStatus,
  type SearchMode,
} from "@/lib/api/client";
import { formatMoney } from "@/lib/format";

const SEARCH_MODES: Array<{ value: SearchMode; label: string; hint: string }> = [
  { value: "hybrid", label: "Hybrid", hint: "Keyword + Semantic RRF" },
  { value: "keyword", label: "Keyword", hint: "PostgreSQL FTS" },
  { value: "semantic", label: "Semantic", hint: "pgvector cosine" },
];

const STATUS_OPTIONS: Array<{ value: "" | DocumentStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "approved", label: "Approved" },
  { value: "validated", label: "Validated" },
  { value: "needs_review", label: "Needs Review" },
  { value: "extracted", label: "Extracted" },
];

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function HighlightedSnippet({
  snippet,
  query,
}: {
  snippet: string;
  query: string;
}): ReactNode {
  const tokens = Array.from(
    new Set(
      query
        .trim()
        .split(/\s+/)
        .filter((t) => t.length >= 2),
    ),
  );
  if (tokens.length === 0) {
    return snippet;
  }

  const pattern = new RegExp(`(${tokens.map(escapeRegExp).join("|")})`, "gi");
  const parts = snippet.split(pattern);

  return parts.map((part, idx) => {
    const isMatch = tokens.some(
      (token) => part.toLowerCase() === token.toLowerCase(),
    );
    if (isMatch) {
      return (
        <mark
          key={idx}
          className="rounded bg-[var(--status-warning-bg)] px-0.5 font-semibold text-ink"
        >
          {part}
        </mark>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

export default function SearchPage() {
  const [draftQuery, setDraftQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [statusFilter, setStatusFilter] = useState<"" | DocumentStatus>("");
  const [supplierFilter, setSupplierFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [limit] = useState(20);
  const [offset, setOffset] = useState(0);

  const searchQuery = useQuery({
    queryKey: [
      "search",
      {
        q: submittedQuery,
        mode,
        statusFilter,
        supplierFilter,
        dateFrom,
        dateTo,
        limit,
        offset,
      },
    ],
    queryFn: () =>
      apiClient.searchDocuments({
        q: submittedQuery,
        mode,
        status: statusFilter || null,
        supplier: supplierFilter.trim() || null,
        date_from: dateFrom || null,
        date_to: dateTo || null,
        limit,
        offset,
      }),
    enabled: submittedQuery.trim().length > 0,
  });

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const cleaned = draftQuery.trim();
    if (!cleaned) {
      return;
    }
    setOffset(0);
    setSubmittedQuery(cleaned);
  };

  const data = searchQuery.data;
  const items = data?.items ?? [];
  const total = data?.total ?? 0;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-ink">
          Search Documents
        </h1>
        <p className="mt-1 text-sm text-ink-secondary">
          Query indexed invoice chunks across PostgreSQL full-text search, pgvector embeddings, or hybrid RRF fusion.
        </p>
      </div>

      {/* Search Controls */}
      <form onSubmit={handleSubmit} className="card space-y-4 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-[260px] flex-1">
            <label htmlFor="search-query-input" className="sr-only">
              Search query
            </label>
            <SearchIcon
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted"
              aria-hidden="true"
            />
            <input
              id="search-query-input"
              type="search"
              value={draftQuery}
              onChange={(e) => setDraftQuery(e.target.value)}
              placeholder="Search invoice numbers, suppliers, line items, or concepts…"
              className="input-base w-full py-2 pl-9 pr-3"
            />
          </div>

          {/* Mode Toggle */}
          <div
            role="group"
            aria-label="Search mode"
            className="inline-flex rounded-[6px] border border-line bg-surface-subtle p-0.5"
          >
            {SEARCH_MODES.map((m) => (
              <button
                key={m.value}
                type="button"
                title={m.hint}
                onClick={() => {
                  setMode(m.value);
                  setOffset(0);
                }}
                className={`rounded-[5px] px-3 py-1.5 text-xs font-medium transition-colors ${
                  mode === m.value
                    ? "bg-indigo-600 text-white"
                    : "text-ink-secondary hover:text-ink"
                }`}
              >
                {m.label}
              </button>
            ))}
          </div>

          <button
            type="submit"
            disabled={draftQuery.trim().length === 0 || searchQuery.isFetching}
            className="btn-primary"
          >
            Search
          </button>
        </div>

        {/* Optional Filters */}
        <div className="grid grid-cols-1 gap-3 border-t border-line pt-3 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <label
              htmlFor="search-status"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              Status
            </label>
            <select
              id="search-status"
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
              htmlFor="search-supplier"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              Supplier
            </label>
            <input
              id="search-supplier"
              type="text"
              value={supplierFilter}
              onChange={(e) => {
                setSupplierFilter(e.target.value);
                setOffset(0);
              }}
              placeholder="Any supplier"
              className="input-base w-full px-2.5 py-1.5"
            />
          </div>

          <div>
            <label
              htmlFor="search-date-from"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              From Date
            </label>
            <input
              id="search-date-from"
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
              htmlFor="search-date-to"
              className="mb-1 block text-xs font-medium text-ink-secondary"
            >
              To Date
            </label>
            <input
              id="search-date-to"
              type="date"
              value={dateTo}
              onChange={(e) => {
                setDateTo(e.target.value);
                setOffset(0);
              }}
              className="input-base w-full px-2.5 py-1.5 font-mono text-xs"
            />
          </div>
        </div>
      </form>

      {/* Results Area */}
      {submittedQuery === "" ? (
        <EmptyState
          title="Enter a search query"
          description="Use Keyword for exact invoice IDs or terms, Semantic for meaning-based matching, or Hybrid for combined ranking."
        />
      ) : searchQuery.isLoading ? (
        <CardListSkeleton count={4} />
      ) : searchQuery.isError ? (
        <ErrorBanner
          error={searchQuery.error}
          title="Search failed"
          onRetry={() => void searchQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <EmptyState
          title={`No matches for "${submittedQuery}"`}
          description="Try switching between Hybrid, Keyword, and Semantic modes or clearing filters."
        />
      ) : (
        <div className="space-y-3">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>
              Found <strong className="text-ink">{total}</strong> chunk(s) in{" "}
              <span className="font-mono uppercase">{data?.mode ?? mode}</span>{" "}
              mode
            </span>
          </div>

          <ul className="space-y-3">
            {items.map((item) => {
              const targetHref = item.page_number
                ? `/documents/${item.document_id}?page=${item.page_number}`
                : `/documents/${item.document_id}`;

              return (
                <li
                  key={`${item.document_id}-${item.chunk_index}`}
                  className="card p-4 transition-colors hover:border-line-strong"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={targetHref}
                          className="text-sm font-semibold text-ink hover:text-indigo-600 hover:underline"
                        >
                          {item.filename}
                        </Link>
                        <DocumentStatusBadge status={item.status} />
                        {item.page_number ? (
                          <span className="rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-secondary">
                            Page {item.page_number}
                          </span>
                        ) : null}
                      </div>

                      <div className="flex flex-wrap items-center gap-3 text-xs text-ink-muted">
                        {item.supplier_name ? (
                          <span>Supplier: {item.supplier_name}</span>
                        ) : null}
                        {item.invoice_number ? (
                          <span className="font-mono">
                            Invoice: {item.invoice_number}
                          </span>
                        ) : null}
                        {item.total ? (
                          <span className="font-mono font-medium text-ink">
                            {formatMoney(item.total, item.currency)}
                          </span>
                        ) : null}
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <div className="rounded-[6px] border border-line bg-surface-subtle px-2.5 py-1 text-right font-mono text-[11px] tabular-nums">
                        <div className="font-semibold text-ink">
                          Score {item.score.toFixed(4)}
                        </div>
                        <div className="text-[10px] text-ink-muted">
                          {item.keyword_score !== null &&
                          item.keyword_score !== undefined
                            ? `KW ${item.keyword_score.toFixed(2)}`
                            : "KW —"}{" "}
                          ·{" "}
                          {item.semantic_score !== null &&
                          item.semantic_score !== undefined
                            ? `SEM ${item.semantic_score.toFixed(2)}`
                            : "SEM —"}
                        </div>
                      </div>

                      <Link href={targetHref} className="btn-secondary text-xs">
                        Open
                        <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                      </Link>
                    </div>
                  </div>

                  <p className="mt-3 rounded-[6px] border border-line bg-surface-subtle p-3 font-mono text-xs leading-relaxed text-ink-secondary">
                    <HighlightedSnippet
                      snippet={item.snippet}
                      query={submittedQuery}
                    />
                  </p>
                </li>
              );
            })}
          </ul>

          {/* Pagination */}
          {total > limit ? (
            <div className="flex items-center justify-between pt-2 text-xs text-ink-secondary">
              <span className="tabular-nums">
                Showing {offset + 1}–{Math.min(offset + items.length, total)} of{" "}
                {total}
              </span>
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
          ) : null}
        </div>
      )}
    </div>
  );
}
