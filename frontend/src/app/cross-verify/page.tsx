"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import {
  AlertOctagon,
  CheckCircle2,
  GitCompareArrows,
} from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import {
  CardListSkeleton,
  EmptyState,
  ErrorBanner,
} from "@/components/state-panels";
import {
  CrossVerifyStatusBadge,
  SeverityBadge,
} from "@/components/status-badge";
import {
  apiClient,
  type CrossVerifyResponse,
} from "@/lib/api/client";
import { getShortMimeLabel } from "@/lib/format";

const MATCH_ON_FIELDS = [
  { value: "invoice_number", label: "Invoice Number" },
  { value: "supplier_name", label: "Supplier Name" },
  { value: "invoice_date", label: "Invoice Date" },
];

export default function CrossVerifyPage() {
  const [sourceId, setSourceId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [tolerance, setTolerance] = useState("0.01");
  const [matchOn, setMatchOn] = useState<string[]>(["invoice_number"]);
  const [result, setResult] = useState<CrossVerifyResponse | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents-for-cross-verify"],
    queryFn: () =>
      apiClient.listDocuments({
        limit: 100,
        offset: 0,
        sort: "created_at:desc",
      }),
  });

  const verifyMutation = useMutation({
    mutationFn: () =>
      apiClient.crossVerify({
        source_document_id: sourceId,
        target_document_id: targetId,
        tolerance: tolerance.trim() || "0.01",
        match_on: matchOn.length > 0 ? matchOn : ["invoice_number"],
      }),
    onSuccess: (res) => {
      setResult(res);
    },
  });

  const docs = docsQuery.data?.items ?? [];

  const handleToggleMatchField = (field: string) => {
    setMatchOn((prev) => {
      if (prev.includes(field)) {
        return prev.length > 1 ? prev.filter((f) => f !== field) : prev;
      }
      return [...prev, field];
    });
  };

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!sourceId || !targetId) {
      return;
    }
    verifyMutation.mutate();
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-ink">
          Cross-Document Verification
        </h1>
        <p className="mt-1 text-sm text-ink-secondary">
          Reconcile extracted PDF/image invoices against another invoice PDF or an uploaded XLSX/XLS/CSV ledger.
        </p>
      </div>

      {docsQuery.isLoading ? (
        <CardListSkeleton count={2} />
      ) : docsQuery.isError ? (
        <ErrorBanner
          error={docsQuery.error}
          title="Could not load document list"
          onRetry={() => void docsQuery.refetch()}
        />
      ) : docs.length < 2 ? (
        <EmptyState
          title="Need at least two documents"
          description="Upload an invoice (PDF/image) and a target document (PDF or XLSX/CSV ledger) to run cross-document verification."
          action={
            <Link href="/upload" className="btn-primary">
              Upload Documents
            </Link>
          }
        />
      ) : (
        <form onSubmit={handleSubmit} className="card space-y-4 p-4">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <div>
              <label
                htmlFor="source-doc-select"
                className="mb-1 block text-xs font-medium text-ink-secondary"
              >
                Source Document (Invoice)
              </label>
              <select
                id="source-doc-select"
                required
                value={sourceId}
                onChange={(e) => setSourceId(e.target.value)}
                className="input-base w-full px-2.5 py-2"
              >
                <option value="">Select source document…</option>
                {docs.map((doc) => (
                  <option key={doc.id} value={doc.id}>
                    {doc.filename} [{getShortMimeLabel(doc.mime_type)}] (
                    {doc.status})
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label
                htmlFor="target-doc-select"
                className="mb-1 block text-xs font-medium text-ink-secondary"
              >
                Target Document (PDF or Ledger)
              </label>
              <select
                id="target-doc-select"
                required
                value={targetId}
                onChange={(e) => setTargetId(e.target.value)}
                className="input-base w-full px-2.5 py-2"
              >
                <option value="">Select target document…</option>
                {docs.map((doc) => (
                  <option key={doc.id} value={doc.id}>
                    {doc.filename} [{getShortMimeLabel(doc.mime_type)}] (
                    {doc.status})
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label
                htmlFor="tolerance-input"
                className="mb-1 block text-xs font-medium text-ink-secondary"
              >
                Monetary Tolerance
              </label>
              <input
                id="tolerance-input"
                type="text"
                value={tolerance}
                onChange={(e) => setTolerance(e.target.value)}
                placeholder="0.01"
                className="input-base w-full px-2.5 py-2 font-mono tabular-nums"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-4 border-t border-line pt-3">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-xs font-medium text-ink-secondary">
                Match on:
              </span>
              {MATCH_ON_FIELDS.map((field) => (
                <label
                  key={field.value}
                  className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-ink"
                >
                  <input
                    type="checkbox"
                    checked={matchOn.includes(field.value)}
                    onChange={() => handleToggleMatchField(field.value)}
                    className="h-3.5 w-3.5 rounded border-line-strong text-indigo-600"
                  />
                  <span>{field.label}</span>
                </label>
              ))}
            </div>

            <button
              type="submit"
              disabled={
                !sourceId ||
                !targetId ||
                sourceId === targetId ||
                verifyMutation.isPending
              }
              className="btn-primary"
            >
              <GitCompareArrows className="h-4 w-4" aria-hidden="true" />
              {verifyMutation.isPending
                ? "Comparing…"
                : "Run Cross-Verification"}
            </button>
          </div>

          {sourceId && targetId && sourceId === targetId ? (
            <p className="text-xs text-[var(--status-warning-text)]">
              Select two distinct documents for comparison.
            </p>
          ) : null}
        </form>
      )}

      {verifyMutation.isError ? (
        <ErrorBanner
          error={verifyMutation.error}
          title="Cross-verification failed"
        />
      ) : null}

      {/* Verification Results */}
      {result ? (
        <section aria-label="Cross-verification results" className="space-y-4">
          <div className="card flex flex-wrap items-center justify-between gap-4 p-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2.5">
                <h2 className="text-sm font-semibold text-ink">
                  Comparison Summary
                </h2>
                <CrossVerifyStatusBadge status={result.status} />
                <span className="rounded border border-line bg-surface-subtle px-2 py-0.5 font-mono text-[11px] uppercase text-ink-secondary">
                  Target: {result.target_kind}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs text-ink-secondary">
                <Link
                  href={`/documents/${result.source_document_id}`}
                  className="font-mono hover:text-indigo-600 hover:underline"
                >
                  Source: {result.source_document_id.slice(0, 8)}…
                </Link>
                <Link
                  href={`/documents/${result.target_document_id}`}
                  className="font-mono hover:text-indigo-600 hover:underline"
                >
                  Target: {result.target_document_id.slice(0, 8)}…
                </Link>
              </div>
            </div>

            <div className="grid grid-cols-4 gap-3 text-center font-mono text-xs tabular-nums">
              <div className="rounded-[6px] border border-line bg-surface-subtle px-3 py-1.5">
                <div className="text-[11px] text-ink-muted">Checked</div>
                <div className="font-semibold text-ink">
                  {result.summary.total_checked}
                </div>
              </div>
              <div className="rounded-[6px] border border-[var(--status-success-border)] bg-[var(--status-success-bg)] px-3 py-1.5 text-[var(--status-success-text)]">
                <div className="text-[11px]">Matched</div>
                <div className="font-semibold">
                  {result.summary.matched_count}
                </div>
              </div>
              <div className="rounded-[6px] border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-3 py-1.5 text-[var(--status-error-text)]">
                <div className="text-[11px]">Mismatched</div>
                <div className="font-semibold">
                  {result.summary.mismatched_count}
                </div>
              </div>
              <div className="rounded-[6px] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-3 py-1.5 text-[var(--status-warning-text)]">
                <div className="text-[11px]">Missing</div>
                <div className="font-semibold">
                  {result.summary.missing_in_target_count}
                </div>
              </div>
            </div>
          </div>

          {result.comparisons.length === 0 ? (
            <EmptyState
              title="No invoice comparisons returned"
              description="Neither document had comparable invoice records."
            />
          ) : (
            <div className="card overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-line bg-surface-subtle text-ink-secondary">
                      <th className="px-4 py-3 font-medium">Invoice #</th>
                      <th className="px-4 py-3 font-medium">Target Location</th>
                      <th className="px-4 py-3 font-medium">Outcome</th>
                      <th className="px-4 py-3 font-medium">
                        Field Discrepancies
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {result.comparisons.map((pair, idx) => (
                      <tr key={idx} className="align-top">
                        <td className="px-4 py-3 font-mono font-medium text-ink">
                          {pair.invoice_number ?? (
                            <span className="text-ink-muted">
                              Invoice #{pair.source_invoice_index + 1}
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-3 font-mono text-ink-secondary">
                          {pair.target_location ?? (
                            <span className="text-ink-muted">Not found</span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {pair.matched ? (
                            <span className="inline-flex items-center gap-1 rounded-full border border-[var(--status-success-border)] bg-[var(--status-success-bg)] px-2 py-0.5 font-medium text-[var(--status-success-text)]">
                              <CheckCircle2
                                className="h-3.5 w-3.5"
                                aria-hidden="true"
                              />
                              Matched
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 rounded-full border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-2 py-0.5 font-medium text-[var(--status-error-text)]">
                              <AlertOctagon
                                className="h-3.5 w-3.5"
                                aria-hidden="true"
                              />
                              Discrepancy
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {(pair.discrepancies ?? []).length === 0 ? (
                            <span className="text-ink-muted">
                              All checked fields match within tolerance.
                            </span>
                          ) : (
                            <ul className="space-y-2">
                              {(pair.discrepancies ?? []).map((disc, dIdx) => (
                                <li
                                  key={dIdx}
                                  className="rounded-[6px] border border-line bg-surface-subtle p-2.5"
                                >
                                  <div className="flex flex-wrap items-center gap-2">
                                    <SeverityBadge severity={disc.severity} />
                                    <span className="font-mono font-semibold text-ink">
                                      {disc.field}
                                    </span>
                                    {disc.difference ? (
                                      <span className="font-mono text-[11px] text-[var(--status-error-text)]">
                                        Δ {disc.difference}
                                      </span>
                                    ) : null}
                                  </div>
                                  <div className="mt-1.5 grid grid-cols-1 gap-1 font-mono text-[11px] sm:grid-cols-2">
                                    <div>
                                      <span className="text-ink-muted">
                                        Source:{" "}
                                      </span>
                                      <span className="text-ink">
                                        {disc.source_value ?? "null"}
                                      </span>
                                    </div>
                                    <div>
                                      <span className="text-ink-muted">
                                        Target:{" "}
                                      </span>
                                      <span className="text-ink">
                                        {disc.target_value ?? "null"}
                                      </span>
                                    </div>
                                  </div>
                                  <p className="mt-1 text-ink-secondary">
                                    {disc.message}
                                  </p>
                                </li>
                              ))}
                            </ul>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      ) : null}
    </div>
  );
}
