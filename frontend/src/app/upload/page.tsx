"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertOctagon,
  ArrowRight,
  CheckCircle2,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
  RotateCcw,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import Link from "next/link";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from "react";
import { EmptyState, ErrorBanner, SuccessBanner } from "@/components/state-panels";
import { DocumentStatusBadge } from "@/components/status-badge";
import {
  apiClient,
  type DocumentStatus,
  getErrorMessage,
} from "@/lib/api/client";
import { formatBytes } from "@/lib/format";

const MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024;
const ALLOWED_EXTENSIONS = new Set([
  ".pdf",
  ".jpg",
  ".jpeg",
  ".png",
  ".tif",
  ".tiff",
  ".xlsx",
  ".xls",
  ".csv",
]);
const ALLOWED_MIME_TYPES = new Set([
  "application/pdf",
  "image/jpeg",
  "image/png",
  "image/tiff",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "application/vnd.ms-excel",
  "text/csv",
  "application/csv",
]);

const TERMINAL_STATUSES = new Set<DocumentStatus>([
  "validated",
  "needs_review",
  "approved",
  "failed",
]);

type QueueItemState =
  | "validating_error"
  | "uploading"
  | "canceled"
  | "upload_failed"
  | "tracking";

interface UploadQueueItem {
  localId: string;
  file: File;
  state: QueueItemState;
  errorMessage: string | null;
  documentId: string | null;
}

function validateFileClientSide(file: File): string | null {
  if (file.size === 0) {
    return "EMPTY_FILE: File is empty (0 bytes).";
  }
  if (file.size > MAX_FILE_SIZE_BYTES) {
    return `FILE_TOO_LARGE: ${formatBytes(file.size)} exceeds the 50 MB limit.`;
  }
  const lowerName = file.name.toLowerCase();
  const dotIdx = lowerName.lastIndexOf(".");
  const ext = dotIdx >= 0 ? lowerName.slice(dotIdx) : "";
  const hasAllowedExt = ALLOWED_EXTENSIONS.has(ext);
  const hasAllowedMime = file.type === "" || ALLOWED_MIME_TYPES.has(file.type);

  if (!hasAllowedExt || (!hasAllowedMime && file.type !== "application/octet-stream")) {
    return `UNSUPPORTED_TYPE: "${file.name}" is not a supported PDF, JPG, PNG, TIFF, XLSX, XLS, or CSV file.`;
  }
  return null;
}

function FileTypeIcon({ filename }: { filename: string }) {
  const lower = filename.toLowerCase();
  if (lower.endsWith(".xlsx") || lower.endsWith(".xls") || lower.endsWith(".csv")) {
    return <FileSpreadsheet className="h-4 w-4 text-ink-secondary" aria-hidden="true" />;
  }
  if (
    lower.endsWith(".jpg") ||
    lower.endsWith(".jpeg") ||
    lower.endsWith(".png") ||
    lower.endsWith(".tif") ||
    lower.endsWith(".tiff")
  ) {
    return <ImageIcon className="h-4 w-4 text-ink-secondary" aria-hidden="true" />;
  }
  return <FileText className="h-4 w-4 text-ink-secondary" aria-hidden="true" />;
}

function UploadQueueRow({
  item,
  onCancel,
  onRetry,
  onRemove,
}: {
  item: UploadQueueItem;
  onCancel: (localId: string) => void;
  onRetry: (item: UploadQueueItem) => void;
  onRemove: (localId: string) => void;
}) {
  const queryClient = useQueryClient();

  const statusQuery = useQuery({
    queryKey: ["document-status", item.documentId],
    queryFn: () => {
      if (!item.documentId) {
        throw new Error("Missing document ID");
      }
      return apiClient.getDocumentStatus(item.documentId);
    },
    enabled: item.state === "tracking" && item.documentId !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (status && TERMINAL_STATUSES.has(status)) {
        return false;
      }
      return 1500;
    },
  });

  const liveStatus = statusQuery.data;

  useEffect(() => {
    if (liveStatus && TERMINAL_STATUSES.has(liveStatus.status)) {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["review-queue-count"] });
    }
  }, [liveStatus, queryClient]);

  const progressPct =
    item.state === "uploading"
      ? 15
      : liveStatus
        ? liveStatus.status === "validated" ||
          liveStatus.status === "needs_review" ||
          liveStatus.status === "approved"
          ? 100
          : liveStatus.progress_pct
        : 0;

  return (
    <li className="card p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[6px] border border-line bg-surface-subtle">
            <FileTypeIcon filename={item.file.name} />
          </div>
          <div className="min-w-0">
            <div className="truncate text-sm font-medium text-ink">
              {item.file.name}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
              <span className="font-mono tabular-nums">
                {formatBytes(item.file.size)}
              </span>
              {item.documentId ? (
                <span className="font-mono text-[11px]">
                  ID: {item.documentId.slice(0, 8)}…
                </span>
              ) : null}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {item.state === "uploading" ? (
            <>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-[var(--status-info-border)] bg-[var(--status-info-bg)] px-2.5 py-0.5 text-xs font-medium text-[var(--status-info-text)]">
                Uploading…
              </span>
              <button
                type="button"
                onClick={() => onCancel(item.localId)}
                className="btn-secondary px-2.5 py-1 text-xs"
                aria-label={`Cancel upload for ${item.file.name}`}
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                Cancel
              </button>
            </>
          ) : null}

          {item.state === "tracking" && liveStatus ? (
            <DocumentStatusBadge status={liveStatus.status} />
          ) : item.state === "tracking" ? (
            <DocumentStatusBadge status="queued" />
          ) : null}

          {(item.state === "upload_failed" ||
            item.state === "canceled" ||
            item.state === "validating_error") ? (
            <>
              <span className="inline-flex items-center gap-1 rounded-full border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-2.5 py-0.5 text-xs font-medium text-[var(--status-error-text)]">
                <AlertOctagon className="h-3.5 w-3.5" aria-hidden="true" />
                {item.state === "canceled" ? "Canceled" : "Error"}
              </span>
              {item.state !== "validating_error" ? (
                <button
                  type="button"
                  onClick={() => onRetry(item)}
                  className="btn-secondary px-2.5 py-1 text-xs"
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  Retry
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => onRemove(item.localId)}
                className="btn-secondary px-2 py-1 text-xs"
                aria-label={`Remove ${item.file.name} from queue`}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </>
          ) : null}

          {item.documentId ? (
            <Link
              href={`/documents/${item.documentId}`}
              className="btn-secondary px-2.5 py-1 text-xs"
            >
              Inspect
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          ) : null}
        </div>
      </div>

      {/* Live Progress / Error Bar */}
      {item.errorMessage ? (
        <p className="mt-2.5 text-xs text-[var(--status-error-text)]">
          {item.errorMessage}
        </p>
      ) : null}

      {statusQuery.isError ? (
        <p className="mt-2.5 text-xs text-[var(--status-error-text)]">
          Status poll error: {getErrorMessage(statusQuery.error)}
        </p>
      ) : null}

      {liveStatus?.status === "failed" ? (
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-[var(--status-error-border)] bg-[var(--status-error-bg)] px-3 py-2 text-xs text-[var(--status-error-text)]">
          <span>
            {liveStatus.error_code ? `[${liveStatus.error_code}] ` : ""}
            {liveStatus.error_message ?? "Document processing failed."}
          </span>
          <button
            type="button"
            onClick={() => onRetry(item)}
            className="btn-secondary border-[var(--status-error-border)] px-2.5 py-1 text-xs"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            Reprocess
          </button>
        </div>
      ) : null}

      {(item.state === "uploading" || item.state === "tracking") &&
      liveStatus?.status !== "failed" ? (
        <div className="mt-3 space-y-1.5" aria-live="polite">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>
              {item.state === "uploading"
                ? "Uploading to server…"
                : liveStatus && liveStatus.pages_total > 0
                  ? `Pages processed: ${liveStatus.pages_done} / ${liveStatus.pages_total}`
                  : "Queued for worker extraction…"}
            </span>
            <span className="font-mono tabular-nums">
              {Math.round(progressPct)}%
            </span>
          </div>
          <div
            role="progressbar"
            aria-valuenow={Math.round(progressPct)}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label={`Processing progress for ${item.file.name}`}
            className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle"
          >
            <div
              className={`h-full transition-all duration-200 ${
                liveStatus?.status === "approved" ||
                liveStatus?.status === "validated"
                  ? "bg-green-600"
                  : liveStatus?.status === "needs_review"
                    ? "bg-amber-500"
                    : "bg-indigo-600"
              }`}
              style={{ width: `${Math.min(100, Math.max(4, progressPct))}%` }}
            />
          </div>
        </div>
      ) : null}
    </li>
  );
}

export default function UploadPage() {
  const queryClient = useQueryClient();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const controllersRef = useRef<Map<string, AbortController>>(new Map());

  const [queue, setQueue] = useState<UploadQueueItem[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [bannerError, setBannerError] = useState<unknown>(null);
  const [bannerSuccess, setBannerSuccess] = useState<string | null>(null);

  const startUpload = useCallback(
    async (localId: string, file: File) => {
      const controller = new AbortController();
      controllersRef.current.set(localId, controller);
      setBannerError(null);

      try {
        const result = await apiClient.uploadDocuments([file], controller.signal);
        controllersRef.current.delete(localId);

        const accepted = result.documents[0];
        const rejected = result.rejected?.[0];

        if (accepted) {
          setQueue((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    state: "tracking",
                    documentId: accepted.id,
                    errorMessage: null,
                  }
                : item,
            ),
          );
          setBannerSuccess(`Uploaded "${accepted.filename}" and queued for processing.`);
          void queryClient.invalidateQueries({ queryKey: ["documents"] });
        } else if (rejected) {
          setQueue((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    state: "upload_failed",
                    errorMessage: `${rejected.code}: ${rejected.message}`,
                  }
                : item,
            ),
          );
        }
      } catch (err) {
        controllersRef.current.delete(localId);
        if (err instanceof DOMException && err.name === "AbortError") {
          setQueue((prev) =>
            prev.map((item) =>
              item.localId === localId
                ? {
                    ...item,
                    state: "canceled",
                    errorMessage: "Upload canceled by user.",
                  }
                : item,
            ),
          );
          return;
        }
        setBannerError(err);
        setQueue((prev) =>
          prev.map((item) =>
            item.localId === localId
              ? {
                  ...item,
                  state: "upload_failed",
                  errorMessage: getErrorMessage(err),
                }
              : item,
          ),
        );
      }
    },
    [queryClient],
  );

  const enqueueFiles = useCallback(
    (files: FileList | File[]) => {
      const list = Array.from(files);
      if (list.length === 0) {
        return;
      }
      setBannerSuccess(null);

      const newItems: UploadQueueItem[] = list.map((file) => {
        const validationError = validateFileClientSide(file);
        const localId = `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
        return {
          localId,
          file,
          state: validationError ? "validating_error" : "uploading",
          errorMessage: validationError,
          documentId: null,
        };
      });

      setQueue((prev) => [...newItems, ...prev]);

      for (const item of newItems) {
        if (item.state === "uploading") {
          void startUpload(item.localId, item.file);
        }
      }
    },
    [startUpload],
  );

  const handleFileInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    if (e.target.files) {
      enqueueFiles(e.target.files);
      e.target.value = "";
    }
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
    if (e.dataTransfer.files) {
      enqueueFiles(e.dataTransfer.files);
    }
  };

  const handleCancel = (localId: string) => {
    const controller = controllersRef.current.get(localId);
    if (controller) {
      controller.abort();
    }
  };

  const handleRetry = async (item: UploadQueueItem) => {
    if (item.documentId) {
      try {
        setBannerError(null);
        await apiClient.reprocessDocument(item.documentId);
        void queryClient.invalidateQueries({
          queryKey: ["document-status", item.documentId],
        });
        setBannerSuccess(`Re-queued "${item.file.name}" for processing.`);
      } catch (err) {
        setBannerError(err);
      }
      return;
    }

    setQueue((prev) =>
      prev.map((q) =>
        q.localId === item.localId
          ? { ...q, state: "uploading", errorMessage: null }
          : q,
      ),
    );
    void startUpload(item.localId, item.file);
  };

  const handleRemove = (localId: string) => {
    setQueue((prev) => prev.filter((item) => item.localId !== localId));
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">
            Upload Documents
          </h1>
          <p className="mt-1 text-sm text-ink-secondary">
            Ingest invoices and financial ledgers (PDF, JPG, PNG, TIFF, XLSX, XLS, CSV) up to 50 MB per file.
          </p>
        </div>
        <Link href="/documents" className="btn-secondary">
          View All Documents
        </Link>
      </div>

      {bannerError ? (
        <ErrorBanner error={bannerError} title="Upload error" />
      ) : null}

      {bannerSuccess ? (
        <SuccessBanner
          message={bannerSuccess}
          onDismiss={() => setBannerSuccess(null)}
        />
      ) : null}

      {/* Drag and Drop Zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          setIsDragging(false);
        }}
        onDrop={handleDrop}
        className={`card flex flex-col items-center justify-center border-2 border-dashed px-6 py-10 text-center transition-colors ${
          isDragging
            ? "border-indigo-600 bg-[var(--accent-subtle)]"
            : "border-line-strong bg-surface"
        }`}
      >
        <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-full border border-line bg-surface-subtle text-indigo-600">
          <UploadCloud className="h-5 w-5" aria-hidden="true" />
        </div>
        <p className="text-sm font-medium text-ink">
          Drag and drop business documents here
        </p>
        <p className="mt-1 text-xs text-ink-muted">
          Supported: PDF, JPG, PNG, TIFF, XLSX, XLS, CSV · Max 50 MB per file
        </p>

        <div className="mt-4">
          <label
            htmlFor="document-file-input"
            className="btn-primary cursor-pointer"
          >
            Select Files
          </label>
          <input
            ref={inputRef}
            id="document-file-input"
            type="file"
            multiple
            accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv"
            onChange={handleFileInputChange}
            className="sr-only"
          />
        </div>
      </div>

      {/* Upload & Processing Queue */}
      <section aria-labelledby="upload-queue-heading" className="space-y-3">
        <div className="flex items-center justify-between">
          <h2
            id="upload-queue-heading"
            className="text-sm font-semibold text-ink"
          >
            Upload Queue ({queue.length})
          </h2>
          {queue.length > 0 ? (
            <button
              type="button"
              onClick={() => setQueue([])}
              className="text-xs font-medium text-ink-secondary hover:text-ink"
            >
              Clear completed list
            </button>
          ) : null}
        </div>

        {queue.length === 0 ? (
          <EmptyState
            title="No files in queue"
            description="Drop files into the zone above or click Select Files to start document ingestion and live progress tracking."
            action={
              <div className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
                <CheckCircle2 className="h-3.5 w-3.5 text-green-600" aria-hidden="true" />
                <span>Client-side MIME, extension, and 50 MB size checks active</span>
              </div>
            }
          />
        ) : (
          <ul className="space-y-3" aria-live="polite">
            {queue.map((item) => (
              <UploadQueueRow
                key={item.localId}
                item={item}
                onCancel={handleCancel}
                onRetry={handleRetry}
                onRemove={handleRemove}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
