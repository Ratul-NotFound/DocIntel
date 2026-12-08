import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileCheck2,
  HelpCircle,
  Loader2,
  ShieldCheck,
  UploadCloud,
} from "lucide-react";
import type {
  CrossVerifyStatus,
  DocumentStatus,
  FieldStatus,
  ValidationSeverity,
} from "@/lib/api/client";

type BadgeTone = "success" | "warning" | "error" | "info" | "neutral";

const TONE_STYLES: Record<BadgeTone, string> = {
  success:
    "bg-[var(--status-success-bg)] border-[var(--status-success-border)] text-[var(--status-success-text)]",
  warning:
    "bg-[var(--status-warning-bg)] border-[var(--status-warning-border)] text-[var(--status-warning-text)]",
  error:
    "bg-[var(--status-error-bg)] border-[var(--status-error-border)] text-[var(--status-error-text)]",
  info: "bg-[var(--status-info-bg)] border-[var(--status-info-border)] text-[var(--status-info-text)]",
  neutral:
    "bg-[var(--status-neutral-bg)] border-[var(--status-neutral-border)] text-[var(--status-neutral-text)]",
};

interface StatusConfig {
  label: string;
  tone: BadgeTone;
  Icon: typeof CheckCircle2;
  spin?: boolean;
}

const DOC_STATUS_MAP: Record<DocumentStatus, StatusConfig> = {
  uploaded: { label: "Uploaded", tone: "neutral", Icon: UploadCloud },
  queued: { label: "Queued", tone: "info", Icon: Clock },
  processing: { label: "Processing", tone: "info", Icon: Loader2, spin: true },
  extracted: { label: "Extracted", tone: "info", Icon: FileCheck2 },
  validated: { label: "Validated", tone: "success", Icon: ShieldCheck },
  needs_review: { label: "Needs Review", tone: "warning", Icon: AlertTriangle },
  approved: { label: "Approved", tone: "success", Icon: CheckCircle2 },
  failed: { label: "Failed", tone: "error", Icon: AlertOctagon },
};

export function DocumentStatusBadge({ status }: { status: DocumentStatus }) {
  const cfg = DOC_STATUS_MAP[status];
  const Icon = cfg.Icon;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${TONE_STYLES[cfg.tone]}`}
    >
      <Icon
        className={`h-3.5 w-3.5 shrink-0 ${cfg.spin ? "animate-spin" : ""}`}
        aria-hidden="true"
      />
      <span>{cfg.label}</span>
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: ValidationSeverity }) {
  if (severity === "error") {
    return (
      <span
        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_STYLES.error}`}
      >
        <AlertOctagon className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span>Error</span>
      </span>
    );
  }
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_STYLES.warning}`}
    >
      <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>Warning</span>
    </span>
  );
}

export function FieldStatusBadge({ status }: { status: FieldStatus }) {
  if (status === "found") {
    return (
      <span
        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium ${TONE_STYLES.success}`}
      >
        <CheckCircle2 className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span>Found</span>
      </span>
    );
  }
  if (status === "uncertain") {
    return (
      <span
        className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium ${TONE_STYLES.warning}`}
      >
        <HelpCircle className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span>Uncertain</span>
      </span>
    );
  }
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] font-medium ${TONE_STYLES.neutral}`}
    >
      <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>Missing</span>
    </span>
  );
}

export function CrossVerifyStatusBadge({ status }: { status: CrossVerifyStatus }) {
  if (status === "matched") {
    return (
      <span
        className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_STYLES.success}`}
      >
        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span>Matched</span>
      </span>
    );
  }
  if (status === "mismatched") {
    return (
      <span
        className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_STYLES.error}`}
      >
        <AlertOctagon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span>Mismatched</span>
      </span>
    );
  }
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_STYLES.warning}`}
    >
      <HelpCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>Inconclusive</span>
    </span>
  );
}
