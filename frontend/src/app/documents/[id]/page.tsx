"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertOctagon,
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Eye,
  FileText,
  History,
  Info,
  RotateCcw,
  Save,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import {
  CardListSkeleton,
  EmptyState,
  ErrorBanner,
  SuccessBanner,
} from "@/components/state-panels";
import {
  DocumentStatusBadge,
  FieldStatusBadge,
  SeverityBadge,
} from "@/components/status-badge";
import {
  apiClient,
  type DocumentStatus,
  type ExtractedFieldDate,
  type ExtractedFieldDecimal,
  type ExtractedFieldStr,
  type FieldCorrectionItem,
  type FieldSource,
  type InvoiceExtractionSchema,
  type ValidationIssueSchema,
  getPageImageUrl,
} from "@/lib/api/client";
import {
  formatBytes,
  formatConfidence,
  formatDateTime,
  getShortMimeLabel,
} from "@/lib/format";

const ACTIVE_STATUSES = new Set<DocumentStatus>([
  "uploaded",
  "queued",
  "processing",
  "extracted",
]);

type HeaderFieldKey =
  | "invoice_number"
  | "invoice_date"
  | "supplier_name"
  | "customer_name"
  | "subtotal"
  | "tax"
  | "total"
  | "currency";

interface HeaderFieldMeta {
  key: HeaderFieldKey;
  label: string;
  mono: boolean;
  inputType: "text" | "date";
  placeholder: string;
}

const HEADER_FIELDS: HeaderFieldMeta[] = [
  {
    key: "invoice_number",
    label: "Invoice Number",
    mono: true,
    inputType: "text",
    placeholder: "INV-2026-0001",
  },
  {
    key: "invoice_date",
    label: "Invoice Date",
    mono: true,
    inputType: "date",
    placeholder: "YYYY-MM-DD",
  },
  {
    key: "supplier_name",
    label: "Supplier Name",
    mono: false,
    inputType: "text",
    placeholder: "Supplier name",
  },
  {
    key: "customer_name",
    label: "Customer Name",
    mono: false,
    inputType: "text",
    placeholder: "Customer name",
  },
  {
    key: "subtotal",
    label: "Subtotal",
    mono: true,
    inputType: "text",
    placeholder: "0.00",
  },
  {
    key: "tax",
    label: "Tax",
    mono: true,
    inputType: "text",
    placeholder: "0.00",
  },
  {
    key: "total",
    label: "Total",
    mono: true,
    inputType: "text",
    placeholder: "0.00",
  },
  {
    key: "currency",
    label: "Currency",
    mono: true,
    inputType: "text",
    placeholder: "USD",
  },
];

type LineItemEditableKey = "description" | "quantity" | "unit_price" | "line_total";

interface LineItemDraft {
  line_index: number;
  description: string;
  quantity: string;
  unit_price: string;
  line_total: string;
}

interface ExtractionDraft {
  headers: Record<HeaderFieldKey, string>;
  lineItems: LineItemDraft[];
}

type AnyExtractedField =
  | ExtractedFieldStr
  | ExtractedFieldDate
  | ExtractedFieldDecimal
  | undefined;

function getHeaderField(
  extraction: InvoiceExtractionSchema,
  key: HeaderFieldKey,
): AnyExtractedField {
  return extraction[key];
}

function buildDraft(extraction: InvoiceExtractionSchema): ExtractionDraft {
  return {
    headers: {
      invoice_number: extraction.invoice_number?.value ?? "",
      invoice_date: extraction.invoice_date?.value ?? "",
      supplier_name: extraction.supplier_name?.value ?? "",
      customer_name: extraction.customer_name?.value ?? "",
      subtotal: extraction.subtotal?.value ?? "",
      tax: extraction.tax?.value ?? "",
      total: extraction.total?.value ?? "",
      currency: extraction.currency?.value ?? "",
    },
    lineItems: (extraction.line_items ?? []).map((item) => ({
      line_index: item.line_index,
      description: item.description?.value ?? "",
      quantity: item.quantity?.value ?? "",
      unit_price: item.unit_price?.value ?? "",
      line_total: item.line_total?.value ?? "",
    })),
  };
}

function computeCorrections(
  original: InvoiceExtractionSchema,
  draft: ExtractionDraft,
): FieldCorrectionItem[] {
  const items: FieldCorrectionItem[] = [];

  for (const meta of HEADER_FIELDS) {
    const prevVal = getHeaderField(original, meta.key)?.value ?? "";
    const nextVal = draft.headers[meta.key].trim();
    if (prevVal !== nextVal) {
      items.push({
        field_path: meta.key,
        value: nextVal === "" ? null : nextVal,
      });
    }
  }

  const origLines = original.line_items ?? [];
  for (let i = 0; i < draft.lineItems.length; i += 1) {
    const draftRow = draft.lineItems[i];
    const origRow = origLines[i];
    if (!draftRow || !origRow) {
      continue;
    }
    const keys: LineItemEditableKey[] = [
      "description",
      "quantity",
      "unit_price",
      "line_total",
    ];
    for (const k of keys) {
      const prevVal = origRow[k]?.value ?? "";
      const nextVal = draftRow[k].trim();
      if (prevVal !== nextVal) {
        items.push({
          field_path: `line_items[${draftRow.line_index}].${k}`,
          value: nextVal === "" ? null : nextVal,
        });
      }
    }
  }

  return items;
}

function ConfidencePill({ confidence }: { confidence: number | undefined }) {
  if (confidence === undefined) {
    return null;
  }
  const pct = Math.round(confidence * 100);
  const tone =
    pct >= 85
      ? "border-[var(--status-success-border)] bg-[var(--status-success-bg)] text-[var(--status-success-text)]"
      : pct >= 65
        ? "border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] text-[var(--status-warning-text)]"
        : "border-[var(--status-error-border)] bg-[var(--status-error-bg)] text-[var(--status-error-text)]";

  return (
    <span
      className={`inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[11px] font-medium tabular-nums ${tone}`}
      title={`Extraction confidence: ${pct}%`}
    >
      {pct}%
    </span>
  );
}

function SourceSnippetButton({
  source,
  fieldLabel,
  onJumpToPage,
}: {
  source: FieldSource | null | undefined;
  fieldLabel: string;
  onJumpToPage: (page: number) => void;
}) {
  const [open, setOpen] = useState(false);

  if (!source) {
    return null;
  }

  return (
    <div className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => setOpen(false)}
        aria-label={`View source snippet for ${fieldLabel}`}
        className="inline-flex items-center gap-1 rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-secondary hover:border-indigo-600 hover:text-indigo-600"
      >
        <Info className="h-3 w-3" aria-hidden="true" />
        <span>p.{source.page}</span>
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label={`Source snippet for ${fieldLabel}`}
          className="card absolute right-0 z-20 mt-1 w-72 p-3 shadow-md"
        >
          <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium text-ink-secondary">
            <span>
              Page {source.page}
              {source.sheet_name ? ` · ${source.sheet_name}` : ""}
              {source.row_index ? ` · Row ${source.row_index}` : ""}
            </span>
            <button
              type="button"
              onClick={() => {
                onJumpToPage(source.page);
                setOpen(false);
              }}
              className="text-indigo-600 hover:underline"
            >
              Jump to page
            </button>
          </div>
          <p className="rounded bg-surface-subtle p-2 font-mono text-[11px] leading-relaxed text-ink break-words">
            {source.snippet}
          </p>
        </div>
      ) : null}
    </div>
  );
}

function IssueGroup({
  title,
  issues,
}: {
  title: string;
  issues: ValidationIssueSchema[];
}) {
  if (issues.length === 0) {
    return null;
  }

  return (
    <div className="space-y-2">
      <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
        {title} ({issues.length})
      </h3>
      <ul className="space-y-2">
        {issues.map((issue) => (
          <li
            key={issue.id}
            className={`rounded-[6px] border p-3 text-xs ${
              issue.severity === "error"
                ? "border-[var(--status-error-border)] bg-[var(--status-error-bg)] text-[var(--status-error-text)]"
                : "border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] text-[var(--status-warning-text)]"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <SeverityBadge severity={issue.severity} />
                <span className="font-mono font-semibold">{issue.code}</span>
                {issue.field ? (
                  <span className="rounded bg-surface/60 px-1.5 py-0.5 font-mono text-[11px]">
                    {issue.field}
                  </span>
                ) : null}
              </div>
              {issue.resolved ? (
                <span className="inline-flex items-center gap-1 font-medium text-[var(--status-success-text)]">
                  <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                  Resolved
                </span>
              ) : null}
            </div>
            <p className="mt-1.5 leading-relaxed">{issue.message}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function DocumentDetailPage() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();

  const documentId = params.id;
  const initialPageParam = Number(searchParams.get("page") ?? "1");

  const [currentPage, setCurrentPage] = useState(
    Number.isFinite(initialPageParam) && initialPageParam >= 1
      ? initialPageParam
      : 1,
  );
  const [pageJumpInput, setPageJumpInput] = useState(String(currentPage));
  const [viewerMode, setViewerMode] = useState<"image" | "text">("image");
  const [imageLoadFailed, setImageLoadFailed] = useState(false);

  const [selectedInvoiceIdx, setSelectedInvoiceIdx] = useState(0);
  const [rightTab, setRightTab] = useState<"fields" | "history">("fields");
  const [draft, setDraft] = useState<ExtractionDraft | null>(null);
  const [correctedBy, setCorrectedBy] = useState("reviewer");
  const [correctionReason, setCorrectionReason] = useState("");
  const [forceApprove, setForceApprove] = useState(false);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  const docQuery = useQuery({
    queryKey: ["document", documentId],
    queryFn: () => apiClient.getDocument(documentId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ACTIVE_STATUSES.has(status) ? 2000 : false;
    },
  });

  const extractionQuery = useQuery({
    queryKey: ["document-extraction", documentId],
    queryFn: () => apiClient.getDocumentExtraction(documentId),
    enabled: Boolean(documentId),
    refetchInterval: () => {
      const status = docQuery.data?.status;
      return status && ACTIVE_STATUSES.has(status) ? 2500 : false;
    },
  });

  const totalPages = Math.max(1, docQuery.data?.pages_total ?? 1);

  const pageQuery = useQuery({
    queryKey: ["document-page", documentId, currentPage],
    queryFn: () => apiClient.getDocumentPage(documentId, currentPage),
    enabled: Boolean(documentId) && (docQuery.data?.pages_total ?? 0) > 0,
    retry: 0,
  });

  useEffect(() => {
    setImageLoadFailed(false);
    setPageJumpInput(String(currentPage));
  }, [currentPage]);

  const extractions = extractionQuery.data?.extractions ?? [];
  const activeExtraction = extractions[selectedInvoiceIdx] ?? extractions[0] ?? null;

  useEffect(() => {
    if (activeExtraction) {
      setDraft(buildDraft(activeExtraction));
    } else {
      setDraft(null);
    }
  }, [activeExtraction]);

  const pendingCorrections = useMemo(() => {
    if (!activeExtraction || !draft) {
      return [];
    }
    return computeCorrections(activeExtraction, draft);
  }, [activeExtraction, draft]);

  const saveCorrectionsMutation = useMutation({
    mutationFn: async () => {
      if (!activeExtraction || pendingCorrections.length === 0) {
        throw new Error("No changes to save.");
      }
      return apiClient.patchDocumentExtraction(documentId, {
        extraction_id: activeExtraction.id ?? null,
        invoice_index: activeExtraction.invoice_index,
        corrected_by: correctedBy.trim() || "reviewer",
        reason: correctionReason.trim() || null,
        corrections: pendingCorrections,
      });
    },
    onSuccess: (res) => {
      setCorrectionReason("");
      setActionSuccess(
        `Saved ${res.applied_corrections.length} correction(s) and re-validated extraction.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
      void queryClient.invalidateQueries({
        queryKey: ["document-extraction", documentId],
      });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue-count"] });
    },
  });

  const approveMutation = useMutation({
    mutationFn: () =>
      apiClient.approveDocument(documentId, {
        approved_by: correctedBy.trim() || "reviewer",
        force: forceApprove,
        notes: correctionReason.trim() || null,
      }),
    onSuccess: (res) => {
      setActionSuccess(`Document approved by ${res.approved_by}.`);
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
      void queryClient.invalidateQueries({
        queryKey: ["document-extraction", documentId],
      });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue-count"] });
    },
  });

  const reprocessMutation = useMutation({
    mutationFn: () => apiClient.reprocessDocument(documentId),
    onSuccess: (res) => {
      setActionSuccess(`Document re-queued for processing (task ${res.task_id}).`);
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
  });

  if (docQuery.isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-8 w-64 animate-pulse rounded bg-surface-subtle" />
        <CardListSkeleton count={3} />
      </div>
    );
  }

  if (docQuery.isError) {
    return (
      <div className="space-y-4">
        <Link href="/documents" className="btn-secondary">
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to Documents
        </Link>
        <ErrorBanner
          error={docQuery.error}
          title="Could not load document"
          onRetry={() => void docQuery.refetch()}
        />
      </div>
    );
  }

  const doc = docQuery.data;
  if (!doc) {
    return null;
  }

  const allIssues = extractionQuery.data?.validation_issues ?? [];
  const unresolvedIssues = allIssues.filter((issue) => !issue.resolved);
  const errorIssues = allIssues.filter((issue) => issue.severity === "error");
  const warningIssues = allIssues.filter((issue) => issue.severity === "warning");
  const unresolvedErrorCount = unresolvedIssues.filter(
    (issue) => issue.severity === "error",
  ).length;

  const events = extractionQuery.data?.events ?? [];
  const corrections = extractionQuery.data?.corrections ?? [];

  const canApprove =
    doc.status === "validated" || doc.status === "needs_review";
  const pageData = pageQuery.data;
  const hasImage =
    pageData?.method !== "spreadsheet" &&
    pageData?.image_url !== null &&
    !imageLoadFailed;

  const pageWindowStart = Math.max(1, currentPage - 2);
  const pageWindowEnd = Math.min(totalPages, pageWindowStart + 4);
  const pageButtons: number[] = [];
  for (let p = pageWindowStart; p <= pageWindowEnd; p += 1) {
    pageButtons.push(p);
  }

  return (
    <div className="space-y-5">
      {/* Top Header */}
      <div className="card p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 text-xs text-ink-muted">
              <Link
                href="/documents"
                className="inline-flex items-center gap-1 hover:text-ink"
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                Documents
              </Link>
              <span>/</span>
              <span className="font-mono">{doc.id}</span>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-lg font-semibold tracking-tight text-ink">
                {doc.filename}
              </h1>
              <DocumentStatusBadge status={doc.status} />
            </div>

            <div className="flex flex-wrap items-center gap-3 text-xs text-ink-secondary">
              <span className="rounded border border-line bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px]">
                {getShortMimeLabel(doc.mime_type)}
              </span>
              <span className="font-mono tabular-nums">
                {formatBytes(doc.file_size_bytes)}
              </span>
              <span className="font-mono tabular-nums">
                {doc.pages_done}/{doc.pages_total} pages
              </span>
              <span className="font-mono" title={doc.sha256}>
                SHA256: {doc.sha256.slice(0, 12)}…
              </span>
              {doc.approved_by ? (
                <span className="text-[var(--status-success-text)]">
                  Approved by {doc.approved_by} ({formatDateTime(doc.approved_at)})
                </span>
              ) : null}
            </div>
          </div>

          {/* Primary Document Actions */}
          <div className="flex flex-wrap items-center gap-2">
            {doc.status === "failed" ? (
              <button
                type="button"
                onClick={() => reprocessMutation.mutate()}
                disabled={reprocessMutation.isPending}
                className="btn-primary"
              >
                <RotateCcw
                  className={`h-4 w-4 ${reprocessMutation.isPending ? "animate-spin" : ""}`}
                  aria-hidden="true"
                />
                {reprocessMutation.isPending ? "Re-queuing…" : "Reprocess"}
              </button>
            ) : null}

            {canApprove ? (
              <div className="flex flex-wrap items-center gap-2">
                {unresolvedErrorCount > 0 ? (
                  <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-[6px] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-2.5 py-1.5 text-xs font-medium text-[var(--status-warning-text)]">
                    <input
                      type="checkbox"
                      checked={forceApprove}
                      onChange={(e) => setForceApprove(e.target.checked)}
                      className="h-3.5 w-3.5 rounded"
                    />
                    <span>Force approve ({unresolvedErrorCount} err)</span>
                  </label>
                ) : null}
                <button
                  type="button"
                  onClick={() => approveMutation.mutate()}
                  disabled={approveMutation.isPending}
                  className="btn-primary"
                >
                  <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                  {approveMutation.isPending ? "Approving…" : "Approve Document"}
                </button>
              </div>
            ) : null}
          </div>
        </div>

        {doc.status === "failed" && doc.error_message ? (
          <div className="mt-3 rounded-[6px] border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-3 py-2 text-xs text-[var(--status-error-text)]">
            <strong>{doc.error_code ?? "FAILED"}:</strong> {doc.error_message}
          </div>
        ) : null}
      </div>

      {actionSuccess ? (
        <SuccessBanner
          message={actionSuccess}
          onDismiss={() => setActionSuccess(null)}
        />
      ) : null}

      {saveCorrectionsMutation.isError ? (
        <ErrorBanner
          error={saveCorrectionsMutation.error}
          title="Could not save corrections"
        />
      ) : null}

      {approveMutation.isError ? (
        <ErrorBanner
          error={approveMutation.error}
          title="Could not approve document"
        />
      ) : null}

      {reprocessMutation.isError ? (
        <ErrorBanner
          error={reprocessMutation.error}
          title="Could not reprocess document"
        />
      ) : null}

      {/* Split View: Left Page Viewer / Right Structured Form & Audit */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* LEFT PANE: Page / Sheet Viewer */}
        <section
          aria-label="Document page viewer"
          className="card flex flex-col overflow-hidden lg:col-span-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-subtle px-4 py-3">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-ink">
                Page {currentPage} of {totalPages}
              </span>
              {pageData?.method ? (
                <span className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[11px] uppercase text-ink-secondary">
                  {pageData.method}
                </span>
              ) : null}
              {pageData?.ocr_confidence !== null &&
              pageData?.ocr_confidence !== undefined ? (
                <span className="font-mono text-[11px] text-ink-muted tabular-nums">
                  OCR {formatConfidence(pageData.ocr_confidence)}
                </span>
              ) : null}
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setViewerMode("image")}
                disabled={!hasImage}
                className={`rounded px-2 py-1 text-xs font-medium ${
                  viewerMode === "image" && hasImage
                    ? "bg-indigo-600 text-white"
                    : "border border-line bg-surface text-ink-secondary disabled:opacity-40"
                }`}
              >
                <Eye className="mr-1 inline h-3 w-3" aria-hidden="true" />
                Render
              </button>
              <button
                type="button"
                onClick={() => setViewerMode("text")}
                className={`rounded px-2 py-1 text-xs font-medium ${
                  viewerMode === "text" || !hasImage
                    ? "bg-indigo-600 text-white"
                    : "border border-line bg-surface text-ink-secondary"
                }`}
              >
                <FileText className="mr-1 inline h-3 w-3" aria-hidden="true" />
                Text
              </button>
            </div>
          </div>

          {pageData?.low_quality ? (
            <div className="flex items-center gap-2 border-b border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-4 py-2 text-xs text-[var(--status-warning-text)]">
              <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                Low OCR quality detected on this page. Verify extracted numbers carefully.
              </span>
            </div>
          ) : null}

          {pageData?.sheet_name ? (
            <div className="border-b border-line bg-surface px-4 py-1.5 font-mono text-xs text-ink-secondary">
              Sheet: {pageData.sheet_name}
            </div>
          ) : null}

          <div className="min-h-[420px] flex-1 overflow-auto bg-surface-subtle p-4">
            {doc.pages_total === 0 ? (
              <EmptyState
                title="Pages not yet rendered"
                description="Page units will appear here once ingestion completes."
              />
            ) : pageQuery.isLoading ? (
              <div className="h-96 animate-pulse rounded-[6px] bg-surface" />
            ) : pageQuery.isError ? (
              <ErrorBanner
                error={pageQuery.error}
                title="Could not load page"
                onRetry={() => void pageQuery.refetch()}
              />
            ) : viewerMode === "image" && hasImage ? (
              <div className="flex justify-center">
                <img
                  src={getPageImageUrl(documentId, currentPage)}
                  alt={`${doc.filename} page ${currentPage}`}
                  onError={() => setImageLoadFailed(true)}
                  className="max-h-[720px] w-auto rounded border border-line bg-white object-contain"
                />
              </div>
            ) : (
              <pre className="whitespace-pre-wrap break-words rounded-[6px] border border-line bg-surface p-4 font-mono text-xs leading-relaxed text-ink">
                {pageData?.text_content ?? "No text extracted for this page."}
              </pre>
            )}
          </div>

          {/* Page Paginator / Selectable Pages */}
          {totalPages > 0 ? (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface px-4 py-2.5">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                  disabled={currentPage <= 1}
                  aria-label="Previous page"
                  className="btn-secondary px-2 py-1 text-xs"
                >
                  <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                </button>

                {pageButtons.map((pageNum) => (
                  <button
                    key={pageNum}
                    type="button"
                    onClick={() => setCurrentPage(pageNum)}
                    className={`rounded-[6px] px-2.5 py-1 font-mono text-xs font-medium ${
                      pageNum === currentPage
                        ? "bg-indigo-600 text-white"
                        : "border border-line bg-surface text-ink-secondary hover:bg-surface-hover"
                    }`}
                  >
                    {pageNum}
                  </button>
                ))}

                <button
                  type="button"
                  onClick={() =>
                    setCurrentPage((p) => Math.min(totalPages, p + 1))
                  }
                  disabled={currentPage >= totalPages}
                  aria-label="Next page"
                  className="btn-secondary px-2 py-1 text-xs"
                >
                  <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>

              {totalPages > 5 ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const parsed = Number(pageJumpInput);
                    if (
                      Number.isInteger(parsed) &&
                      parsed >= 1 &&
                      parsed <= totalPages
                    ) {
                      setCurrentPage(parsed);
                    }
                  }}
                  className="flex items-center gap-1.5 text-xs"
                >
                  <label htmlFor="jump-page-input" className="text-ink-muted">
                    Go to:
                  </label>
                  <input
                    id="jump-page-input"
                    type="number"
                    min={1}
                    max={totalPages}
                    value={pageJumpInput}
                    onChange={(e) => setPageJumpInput(e.target.value)}
                    className="input-base w-16 px-2 py-1 font-mono text-xs"
                  />
                </form>
              ) : null}
            </div>
          ) : null}
        </section>

        {/* RIGHT PANE: Extraction Editor, Validation Issues & History */}
        <section
          aria-label="Extracted invoice data and audit trail"
          className="space-y-4 lg:col-span-7"
        >
          {/* Tabs */}
          <div className="card flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
            <div className="flex items-center gap-1" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "fields"}
                onClick={() => setRightTab("fields")}
                className={`rounded-[6px] px-3 py-1.5 text-xs font-medium ${
                  rightTab === "fields"
                    ? "bg-[var(--accent-subtle)] text-[var(--accent-text)]"
                    : "text-ink-secondary hover:bg-surface-hover"
                }`}
              >
                Extracted Fields
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === "history"}
                onClick={() => setRightTab("history")}
                className={`inline-flex items-center gap-1.5 rounded-[6px] px-3 py-1.5 text-xs font-medium ${
                  rightTab === "history"
                    ? "bg-[var(--accent-subtle)] text-[var(--accent-text)]"
                    : "text-ink-secondary hover:bg-surface-hover"
                }`}
              >
                <History className="h-3.5 w-3.5" aria-hidden="true" />
                <span>
                  History ({events.length + corrections.length})
                </span>
              </button>
            </div>

            {extractions.length > 1 ? (
              <div className="flex items-center gap-1.5">
                <label
                  htmlFor="invoice-index-select"
                  className="text-xs text-ink-secondary"
                >
                  Invoice:
                </label>
                <select
                  id="invoice-index-select"
                  value={selectedInvoiceIdx}
                  onChange={(e) => setSelectedInvoiceIdx(Number(e.target.value))}
                  className="input-base px-2 py-1 text-xs"
                >
                  {extractions.map((ext, idx) => (
                    <option key={ext.id ?? idx} value={idx}>
                      #{ext.invoice_index + 1} ·{" "}
                      {ext.invoice_number?.value ?? "Untitled"}
                    </option>
                  ))}
                </select>
              </div>
            ) : null}
          </div>

          {extractionQuery.isLoading ? (
            <CardListSkeleton count={3} />
          ) : extractionQuery.isError ? (
            <ErrorBanner
              error={extractionQuery.error}
              title="Could not load extraction"
              onRetry={() => void extractionQuery.refetch()}
            />
          ) : rightTab === "fields" ? (
            <>
              {/* Validation Issues Panel */}
              <div className="card space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-sm font-semibold text-ink">
                    Validation Issues
                  </h2>
                  {allIssues.length === 0 ? (
                    <span className="inline-flex items-center gap-1 text-xs font-medium text-[var(--status-success-text)]">
                      <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                      All validation checks passed
                    </span>
                  ) : (
                    <span className="font-mono text-xs text-ink-muted">
                      {errorIssues.length} errors · {warningIssues.length} warnings
                    </span>
                  )}
                </div>

                {allIssues.length > 0 ? (
                  <div className="space-y-3">
                    <IssueGroup title="Errors" issues={errorIssues} />
                    <IssueGroup title="Warnings" issues={warningIssues} />
                  </div>
                ) : null}
              </div>

              {/* Editable Extraction Form */}
              {!activeExtraction || !draft ? (
                <EmptyState
                  title="No structured extraction yet"
                  description={
                    ACTIVE_STATUSES.has(doc.status)
                      ? "Extraction is currently running in the background worker."
                      : "No invoice extraction record is available for this document."
                  }
                />
              ) : (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    saveCorrectionsMutation.mutate();
                  }}
                  className="card space-y-5 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
                    <div>
                      <h2 className="text-sm font-semibold text-ink">
                        Invoice Extraction #{activeExtraction.invoice_index + 1}
                      </h2>
                      <p className="text-xs text-ink-muted">
                        Provider:{" "}
                        <span className="font-mono">
                          {activeExtraction.provider}
                        </span>
                        {activeExtraction.model_name
                          ? ` (${activeExtraction.model_name})`
                          : ""}
                        {activeExtraction.overall_confidence !== null &&
                        activeExtraction.overall_confidence !== undefined
                          ? ` · Overall ${formatConfidence(activeExtraction.overall_confidence)}`
                          : ""}
                      </p>
                    </div>
                  </div>

                  {/* Header Fields Grid */}
                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    {HEADER_FIELDS.map((meta) => {
                      const fieldObj = getHeaderField(activeExtraction, meta.key);
                      const inputId = `field-${meta.key}`;
                      return (
                        <div key={meta.key} className="space-y-1.5">
                          <div className="flex items-center justify-between gap-2">
                            <label
                              htmlFor={inputId}
                              className="text-xs font-medium text-ink-secondary"
                            >
                              {meta.label}
                            </label>
                            <div className="flex items-center gap-1">
                              {fieldObj ? (
                                <FieldStatusBadge status={fieldObj.status} />
                              ) : null}
                              <ConfidencePill confidence={fieldObj?.confidence} />
                              <SourceSnippetButton
                                source={fieldObj?.source}
                                fieldLabel={meta.label}
                                onJumpToPage={(page) => setCurrentPage(page)}
                              />
                            </div>
                          </div>

                          <input
                            id={inputId}
                            type={meta.inputType}
                            value={draft.headers[meta.key]}
                            placeholder={meta.placeholder}
                            onChange={(e) =>
                              setDraft((prev) =>
                                prev
                                  ? {
                                      ...prev,
                                      headers: {
                                        ...prev.headers,
                                        [meta.key]: e.target.value,
                                      },
                                    }
                                  : prev,
                              )
                            }
                            className={`input-base w-full px-3 py-1.5 ${
                              meta.mono ? "font-mono tabular-nums" : ""
                            }`}
                          />
                        </div>
                      );
                    })}
                  </div>

                  {/* Line Items Table */}
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                        Line Items ({draft.lineItems.length})
                      </h3>
                    </div>

                    {draft.lineItems.length === 0 ? (
                      <div className="rounded-[6px] border border-line bg-surface-subtle px-4 py-4 text-center text-xs text-ink-muted">
                        No line items extracted for this invoice.
                      </div>
                    ) : (
                      <div className="overflow-x-auto rounded-[6px] border border-line">
                        <table className="w-full border-collapse text-left text-xs">
                          <thead>
                            <tr className="border-b border-line bg-surface-subtle text-ink-secondary">
                              <th className="px-2.5 py-2 font-medium">#</th>
                              <th className="px-2.5 py-2 font-medium">
                                Description
                              </th>
                              <th className="px-2.5 py-2 font-medium">Qty</th>
                              <th className="px-2.5 py-2 font-medium">
                                Unit Price
                              </th>
                              <th className="px-2.5 py-2 font-medium">
                                Line Total
                              </th>
                              <th className="px-2.5 py-2 font-medium">
                                Source
                              </th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-line">
                            {draft.lineItems.map((row, rowIdx) => {
                              const origRow =
                                activeExtraction.line_items?.[rowIdx];
                              const source =
                                origRow?.line_total?.source ??
                                origRow?.description?.source;
                              return (
                                <tr key={row.line_index}>
                                  <td className="px-2.5 py-2 font-mono text-ink-muted">
                                    {row.line_index + 1}
                                  </td>
                                  <td className="px-2 py-1.5">
                                    <input
                                      aria-label={`Line ${row.line_index + 1} description`}
                                      type="text"
                                      value={row.description}
                                      onChange={(e) => {
                                        const val = e.target.value;
                                        setDraft((prev) =>
                                          prev
                                            ? {
                                                ...prev,
                                                lineItems: prev.lineItems.map(
                                                  (li, i) =>
                                                    i === rowIdx
                                                      ? { ...li, description: val }
                                                      : li,
                                                ),
                                              }
                                            : prev,
                                        );
                                      }}
                                      className="input-base w-full min-w-[160px] px-2 py-1 text-xs"
                                    />
                                  </td>
                                  <td className="px-2 py-1.5">
                                    <input
                                      aria-label={`Line ${row.line_index + 1} quantity`}
                                      type="text"
                                      value={row.quantity}
                                      onChange={(e) => {
                                        const val = e.target.value;
                                        setDraft((prev) =>
                                          prev
                                            ? {
                                                ...prev,
                                                lineItems: prev.lineItems.map(
                                                  (li, i) =>
                                                    i === rowIdx
                                                      ? { ...li, quantity: val }
                                                      : li,
                                                ),
                                              }
                                            : prev,
                                        );
                                      }}
                                      className="input-base w-20 px-2 py-1 font-mono text-xs tabular-nums"
                                    />
                                  </td>
                                  <td className="px-2 py-1.5">
                                    <input
                                      aria-label={`Line ${row.line_index + 1} unit price`}
                                      type="text"
                                      value={row.unit_price}
                                      onChange={(e) => {
                                        const val = e.target.value;
                                        setDraft((prev) =>
                                          prev
                                            ? {
                                                ...prev,
                                                lineItems: prev.lineItems.map(
                                                  (li, i) =>
                                                    i === rowIdx
                                                      ? { ...li, unit_price: val }
                                                      : li,
                                                ),
                                              }
                                            : prev,
                                        );
                                      }}
                                      className="input-base w-24 px-2 py-1 font-mono text-xs tabular-nums"
                                    />
                                  </td>
                                  <td className="px-2 py-1.5">
                                    <input
                                      aria-label={`Line ${row.line_index + 1} line total`}
                                      type="text"
                                      value={row.line_total}
                                      onChange={(e) => {
                                        const val = e.target.value;
                                        setDraft((prev) =>
                                          prev
                                            ? {
                                                ...prev,
                                                lineItems: prev.lineItems.map(
                                                  (li, i) =>
                                                    i === rowIdx
                                                      ? { ...li, line_total: val }
                                                      : li,
                                                ),
                                              }
                                            : prev,
                                        );
                                      }}
                                      className="input-base w-24 px-2 py-1 font-mono text-xs tabular-nums"
                                    />
                                  </td>
                                  <td className="px-2 py-1.5">
                                    <div className="flex items-center gap-1">
                                      <ConfidencePill
                                        confidence={origRow?.line_total?.confidence}
                                      />
                                      <SourceSnippetButton
                                        source={source}
                                        fieldLabel={`Line ${row.line_index + 1}`}
                                        onJumpToPage={(page) =>
                                          setCurrentPage(page)
                                        }
                                      />
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>

                  {/* Save Corrections Footer */}
                  <div className="rounded-[6px] border border-line bg-surface-subtle p-3">
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <div>
                        <label
                          htmlFor="corrected-by-input"
                          className="mb-1 block text-xs font-medium text-ink-secondary"
                        >
                          Reviewer Identity
                        </label>
                        <input
                          id="corrected-by-input"
                          type="text"
                          required
                          value={correctedBy}
                          onChange={(e) => setCorrectedBy(e.target.value)}
                          placeholder="reviewer@example.com"
                          className="input-base w-full px-2.5 py-1.5 text-xs"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="correction-reason-input"
                          className="mb-1 block text-xs font-medium text-ink-secondary"
                        >
                          Correction Reason (optional)
                        </label>
                        <input
                          id="correction-reason-input"
                          type="text"
                          value={correctionReason}
                          onChange={(e) => setCorrectionReason(e.target.value)}
                          placeholder="e.g., Fixed OCR digit misread on page 1"
                          className="input-base w-full px-2.5 py-1.5 text-xs"
                        />
                      </div>
                    </div>

                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs text-ink-muted">
                        {pendingCorrections.length === 0
                          ? "No unsaved field edits"
                          : `${pendingCorrections.length} field(s) modified`}
                      </span>
                      <button
                        type="submit"
                        disabled={
                          pendingCorrections.length === 0 ||
                          saveCorrectionsMutation.isPending
                        }
                        className="btn-primary"
                      >
                        <Save className="h-4 w-4" aria-hidden="true" />
                        {saveCorrectionsMutation.isPending
                          ? "Saving & Re-validating…"
                          : "Save Corrections"}
                      </button>
                    </div>
                  </div>
                </form>
              )}
            </>
          ) : (
            /* HISTORY TAB: Corrections Audit Log + Processing Events */
            <div className="space-y-4">
              <div className="card space-y-3 p-4">
                <h2 className="text-sm font-semibold text-ink">
                  Corrections Audit Log ({corrections.length})
                </h2>
                {corrections.length === 0 ? (
                  <p className="text-xs text-ink-muted">
                    No manual corrections have been recorded for this document.
                  </p>
                ) : (
                  <div className="overflow-x-auto rounded-[6px] border border-line">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-b border-line bg-surface-subtle text-ink-secondary">
                          <th className="px-3 py-2 font-medium">Field</th>
                          <th className="px-3 py-2 font-medium">Old → New</th>
                          <th className="px-3 py-2 font-medium">By</th>
                          <th className="px-3 py-2 font-medium">Reason</th>
                          <th className="px-3 py-2 font-medium">Time</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line">
                        {corrections.map((corr) => (
                          <tr key={corr.id}>
                            <td className="px-3 py-2 font-mono font-medium text-ink">
                              {corr.field_path}
                            </td>
                            <td className="px-3 py-2 font-mono">
                              <span className="text-ink-muted line-through">
                                {corr.old_value !== undefined &&
                                corr.old_value !== null
                                  ? String(corr.old_value)
                                  : "null"}
                              </span>{" "}
                              <span className="text-ink-muted">→</span>{" "}
                              <span className="font-semibold text-ink">
                                {corr.new_value !== undefined &&
                                corr.new_value !== null
                                  ? String(corr.new_value)
                                  : "null"}
                              </span>
                            </td>
                            <td className="px-3 py-2 text-ink-secondary">
                              {corr.corrected_by}
                            </td>
                            <td className="px-3 py-2 text-ink-secondary">
                              {corr.reason ?? "—"}
                            </td>
                            <td className="px-3 py-2 text-ink-muted whitespace-nowrap">
                              {formatDateTime(corr.created_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="card space-y-3 p-4">
                <h2 className="text-sm font-semibold text-ink">
                  Processing Events Timeline ({events.length})
                </h2>
                {events.length === 0 ? (
                  <p className="text-xs text-ink-muted">
                    No pipeline events recorded yet.
                  </p>
                ) : (
                  <ol className="space-y-2.5">
                    {events.map((ev, idx) => (
                      <li
                        key={String(ev.id ?? idx)}
                        className="flex flex-wrap items-start justify-between gap-2 rounded-[6px] border border-line bg-surface-subtle px-3 py-2.5 text-xs"
                      >
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="inline-flex items-center gap-1 font-mono font-semibold text-ink">
                              <Clock
                                className="h-3.5 w-3.5 text-indigo-600"
                                aria-hidden="true"
                              />
                              {ev.stage}
                            </span>
                            {ev.from_status || ev.to_status ? (
                              <span className="font-mono text-[11px] text-ink-secondary">
                                {ev.from_status ?? "—"} → {ev.to_status ?? "—"}
                              </span>
                            ) : null}
                            {ev.page_number !== null &&
                            ev.page_number !== undefined ? (
                              <span className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[11px]">
                                p.{ev.page_number}
                              </span>
                            ) : null}
                          </div>
                          {ev.details ? (
                            <pre className="font-mono text-[11px] text-ink-muted">
                              {JSON.stringify(ev.details)}
                            </pre>
                          ) : null}
                        </div>
                        <div className="text-right font-mono text-[11px] text-ink-muted">
                          {ev.duration_ms !== null &&
                          ev.duration_ms !== undefined ? (
                            <div>{ev.duration_ms} ms</div>
                          ) : null}
                          <div>{formatDateTime(ev.created_at)}</div>
                        </div>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            </div>
          )}

          {doc.error_issue_count > 0 && doc.status === "needs_review" ? (
            <div className="flex items-center gap-2 rounded-[6px] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-3 py-2 text-xs text-[var(--status-warning-text)]">
              <AlertOctagon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                Resolve error-level validation issues via manual edits before approving, or enable Force Approve.
              </span>
            </div>
          ) : null}
        </section>
      </div>
    </div>
  );
}
