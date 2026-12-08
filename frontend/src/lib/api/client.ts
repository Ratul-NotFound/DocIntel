import type { components, operations } from "./schema";

export type DocumentStatus = components["schemas"]["DocumentStatus"];
export type DocumentSortField = components["schemas"]["DocumentSortField"];
export type DocumentSummary = components["schemas"]["DocumentSummary"];
export type DocumentDetailResponse = components["schemas"]["DocumentDetailResponse"];
export type DocumentStatusResponse = components["schemas"]["DocumentStatusResponse"];
export type DocumentPageResponse = components["schemas"]["DocumentPageResponse"];
export type DocumentUploadItem = components["schemas"]["DocumentUploadItem"];
export type DocumentUploadResponse = components["schemas"]["DocumentUploadResponse"];
export type RejectedFileItem = components["schemas"]["RejectedFileItem"];
export type PaginatedDocumentsResponse = components["schemas"]["PaginatedDocumentsResponse"];
export type DocumentExtractionResponse = components["schemas"]["DocumentExtractionResponse"];
export type InvoiceExtractionSchema = components["schemas"]["InvoiceExtractionSchema"];
export type LineItemSchema = components["schemas"]["LineItemSchema"];
export type ExtractedFieldStr = components["schemas"]["ExtractedField_str_"];
export type ExtractedFieldDate = components["schemas"]["ExtractedField_date_"];
export type ExtractedFieldDecimal =
  components["schemas"]["ExtractedField_Annotated_Decimal__PlainSerializer__WithJsonSchema__"];
export type FieldSource = components["schemas"]["FieldSource"];
export type FieldStatus = components["schemas"]["FieldStatus"];
export type ValidationIssueSchema = components["schemas"]["ValidationIssueSchema"];
export type ValidationSeverity = components["schemas"]["ValidationSeverity"];
export type ProcessingEventSchema = components["schemas"]["ProcessingEventSchema"];
export type CorrectionSchema = components["schemas"]["CorrectionSchema"];
export type CorrectionRequest = components["schemas"]["CorrectionRequest"];
export type CorrectionResponse = components["schemas"]["CorrectionResponse"];
export type FieldCorrectionItem = components["schemas"]["FieldCorrectionItem"];
export type ApproveDocumentRequest = components["schemas"]["ApproveDocumentRequest"];
export type ApproveDocumentResponse = components["schemas"]["ApproveDocumentResponse"];
export type ReprocessResponse = components["schemas"]["ReprocessResponse"];
export type BulkReprocessRequest = components["schemas"]["BulkReprocessRequest"];
export type BulkReprocessResponse = components["schemas"]["BulkReprocessResponse"];
export type SearchMode = components["schemas"]["SearchMode"];
export type SearchResultItem = components["schemas"]["SearchResultItem"];
export type SearchResponse = components["schemas"]["SearchResponse"];
export type ReviewQueueItem = components["schemas"]["ReviewQueueItem"];
export type ReviewQueueResponse = components["schemas"]["ReviewQueueResponse"];
export type CrossVerifyRequest = components["schemas"]["CrossVerifyRequest"];
export type CrossVerifyResponse = components["schemas"]["CrossVerifyResponse"];
export type CrossVerifyStatus = components["schemas"]["CrossVerifyStatus"];
export type CrossVerifyPairResult = components["schemas"]["CrossVerifyPairResult"];
export type CrossVerifyDiscrepancy = components["schemas"]["CrossVerifyDiscrepancy"];
export type HealthResponse = components["schemas"]["HealthResponse"];
export type ExtractionMethod = components["schemas"]["ExtractionMethod"];
export type PageStatus = components["schemas"]["PageStatus"];

export type ListDocumentsParams = NonNullable<
  operations["list_documents_api_v1_documents_get"]["parameters"]["query"]
>;

export type SearchDocumentsParams = NonNullable<
  operations["search_documents_endpoint_api_v1_search_get"]["parameters"]["query"]
>;

export type ReviewQueueParams = NonNullable<
  operations["get_review_queue_api_v1_review_queue_get"]["parameters"]["query"]
>;

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown> | null;
  };
}

export class ApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly details: Record<string, unknown> | null;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

const PROXY_BASE = "/api/proxy";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  const status = response.status;
  let code = `HTTP_${status}`;
  let message = response.statusText || `Request failed with status ${status}`;
  let details: Record<string, unknown> | null = null;

  try {
    const contentType = response.headers.get("content-type") ?? "";
    if (contentType.includes("application/json")) {
      const payload: unknown = await response.json();
      if (isRecord(payload) && isRecord(payload.error)) {
        const errObj = payload.error;
        if (typeof errObj.code === "string") {
          code = errObj.code;
        }
        if (typeof errObj.message === "string") {
          message = errObj.message;
        }
        if (isRecord(errObj.details)) {
          details = errObj.details;
        }
      } else if (isRecord(payload) && Array.isArray(payload.detail)) {
        code = "UNPROCESSABLE_ENTITY";
        const first = payload.detail[0];
        if (isRecord(first) && typeof first.msg === "string") {
          message = first.msg;
        } else {
          message = "Validation error";
        }
        details = { detail: payload.detail };
      } else if (isRecord(payload) && typeof payload.detail === "string") {
        message = payload.detail;
      }
    } else {
      const text = await response.text();
      if (text.trim().length > 0) {
        message = text.slice(0, 300);
      }
    }
  } catch {
    // Preserve status-based fallback message
  }

  return new ApiError(status, code, message, details);
}

function buildQueryString(
  params?: Record<string, string | number | boolean | null | undefined>,
): string {
  if (!params) {
    return "";
  }
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      searchParams.set(key, String(value));
    }
  }
  const serialized = searchParams.toString();
  return serialized ? `?${serialized}` : "";
}

async function requestJson<TResponse>(
  path: string,
  init: RequestInit = {},
): Promise<TResponse> {
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${PROXY_BASE}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  return (await response.json()) as TResponse;
}

export function getPageImageUrl(documentId: string, pageNumber: number): string {
  return `${PROXY_BASE}/api/v1/documents/${encodeURIComponent(documentId)}/pages/${pageNumber}/image`;
}

export function toProxyUrl(apiPath: string): string {
  if (apiPath.startsWith(PROXY_BASE)) {
    return apiPath;
  }
  const normalized = apiPath.startsWith("/") ? apiPath : `/${apiPath}`;
  return `${PROXY_BASE}${normalized}`;
}

export const apiClient = {
  async getHealth(): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/health");
  },

  async uploadDocuments(
    files: File[],
    signal?: AbortSignal,
  ): Promise<DocumentUploadResponse> {
    const formData = new FormData();
    for (const file of files) {
      formData.append("files", file, file.name);
    }
    return requestJson<DocumentUploadResponse>("/api/v1/documents", {
      method: "POST",
      body: formData,
      signal,
    });
  },

  async listDocuments(
    params: ListDocumentsParams = {},
  ): Promise<PaginatedDocumentsResponse> {
    const query = buildQueryString(params);
    return requestJson<PaginatedDocumentsResponse>(`/api/v1/documents${query}`);
  },

  async getDocument(documentId: string): Promise<DocumentDetailResponse> {
    return requestJson<DocumentDetailResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}`,
    );
  },

  async getDocumentStatus(documentId: string): Promise<DocumentStatusResponse> {
    return requestJson<DocumentStatusResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/status`,
    );
  },

  async getDocumentPage(
    documentId: string,
    pageNumber: number,
  ): Promise<DocumentPageResponse> {
    return requestJson<DocumentPageResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/pages/${pageNumber}`,
    );
  },

  async getDocumentExtraction(
    documentId: string,
  ): Promise<DocumentExtractionResponse> {
    return requestJson<DocumentExtractionResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/extraction`,
    );
  },

  async patchDocumentExtraction(
    documentId: string,
    payload: CorrectionRequest,
  ): Promise<CorrectionResponse> {
    return requestJson<CorrectionResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/extraction`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    );
  },

  async approveDocument(
    documentId: string,
    payload: Partial<ApproveDocumentRequest> = {},
  ): Promise<ApproveDocumentResponse> {
    const body: ApproveDocumentRequest = {
      approved_by: payload.approved_by ?? "reviewer",
      force: payload.force ?? false,
      notes: payload.notes ?? null,
    };
    return requestJson<ApproveDocumentResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/approve`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  },

  async reprocessDocument(documentId: string): Promise<ReprocessResponse> {
    return requestJson<ReprocessResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/reprocess`,
      {
        method: "POST",
      },
    );
  },

  async reprocessFailedDocuments(
    documentIds: string[] | null = null,
  ): Promise<BulkReprocessResponse> {
    const payload: BulkReprocessRequest = { document_ids: documentIds };
    return requestJson<BulkReprocessResponse>("/api/v1/documents/reprocess-failed", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  async searchDocuments(params: SearchDocumentsParams): Promise<SearchResponse> {
    const query = buildQueryString(params);
    return requestJson<SearchResponse>(`/api/v1/search${query}`);
  },

  async getReviewQueue(
    params: ReviewQueueParams = {},
  ): Promise<ReviewQueueResponse> {
    const query = buildQueryString(params);
    return requestJson<ReviewQueueResponse>(`/api/v1/review-queue${query}`);
  },

  async crossVerify(payload: CrossVerifyRequest): Promise<CrossVerifyResponse> {
    return requestJson<CrossVerifyResponse>("/api/v1/cross-verify", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};

export function getErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return `${error.code}: ${error.message}`;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "An unexpected error occurred.";
}
