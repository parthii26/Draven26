/**
 * Typed API client.
 *
 * All calls are relative (`/api/...`) and are proxied to the backend by the
 * Next.js dev server, so the browser never contacts a different origin.
 */

import type {
  ApiErrorDetail,
  Application,
  AuditEvent,
  Call,
  CallDetail,
  Candidate,
  CandidateDetail,
  CandidateListItem,
  DashboardData,
  Health,
  ImportSummary,
  Job,
  JobDetail,
  Metadata,
  Page,
  RecordingStatusInfo,
  ScreeningAnswer,
  ScreeningQuestion,
} from "./types";

const BASE = "/api";

/** Error carrying the backend's structured error envelope. */
export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: unknown;

  constructor(status: number, detail: ApiErrorDetail) {
    super(detail.message || "Request failed");
    this.name = "ApiError";
    this.status = status;
    this.code = detail.code ?? "unknown_error";
    this.details = detail.details;
  }

  /** Field-level validation errors, when present. */
  get fieldErrors(): { field: string; message: string }[] {
    const details = this.details as
      | { fields?: { field: string; message: string }[] }
      | null
      | undefined;
    return details?.fields ?? [];
  }

  /** Consent block reasons, when present. */
  get blockReasons(): string[] {
    const details = this.details as { block_reasons?: string[] } | null | undefined;
    return details?.block_reasons ?? [];
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      ...options,
      headers: {
        Accept: "application/json",
        ...(options.body && !(options.body instanceof FormData)
          ? { "Content-Type": "application/json" }
          : {}),
        ...options.headers,
      },
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, {
      code: "network_error",
      message:
        "Could not reach the Draven backend. Is it running on port 8000?",
    });
  }

  if (!response.ok) {
    let detail: ApiErrorDetail = {
      code: `http_${response.status}`,
      message: response.statusText || "Request failed",
    };
    try {
      const body = await response.json();
      if (body?.error) detail = body.error;
    } catch {
      /* keep the fallback */
    }
    throw new ApiError(response.status, detail);
  }

  if (response.status === 204) return undefined as T;
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/**
 * Build a query string from a params object.
 *
 * Typed as `object` rather than `Record<string, unknown>` so interfaces such as
 * `CandidateListParams` pass without an index signature — interfaces have no
 * implicit index signature, so the stricter annotation wrongly rejected them.
 * Entries are only ever read, never written, so this stays type-safe.
 */
function qs(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const rendered = search.toString();
  return rendered ? `?${rendered}` : "";
}

/* ------------------------------------------------------------------ */
/* System                                                              */
/* ------------------------------------------------------------------ */
export const systemApi = {
  health: () => request<Health>("/health"),
  metadata: () => request<Metadata>("/metadata"),
  dashboard: () => request<DashboardData>("/dashboard"),
};

/* ------------------------------------------------------------------ */
/* Candidates                                                          */
/* ------------------------------------------------------------------ */
export interface CandidateListParams {
  search?: string;
  do_not_contact?: boolean;
  contact_permission?: string;
  limit?: number;
  offset?: number;
}

export const candidateApi = {
  list: (params: CandidateListParams = {}) =>
    request<Page<CandidateListItem>>(`/candidates${qs(params)}`),

  get: (id: number) => request<CandidateDetail>(`/candidates/${id}`),

  create: (payload: Record<string, unknown>) =>
    request<Candidate>("/candidates", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  update: (id: number, payload: Record<string, unknown>) =>
    request<Candidate>(`/candidates/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  remove: (id: number) =>
    request<{ message: string }>(`/candidates/${id}`, { method: "DELETE" }),

  updateConsent: (
    id: number,
    payload: {
      contact_permission?: string;
      ai_processing_permission?: string;
      recording_permission?: string;
      permission_notes?: string | null;
    },
  ) =>
    request<Candidate>(`/candidates/${id}/consent`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  setDoNotContact: (id: number, do_not_contact: boolean, reason?: string) =>
    request<Candidate>(`/candidates/${id}/do-not-contact`, {
      method: "PUT",
      body: JSON.stringify({ do_not_contact, reason }),
    }),

  importExcel: (file: File, columnMapping?: Record<string, string>) => {
    const form = new FormData();
    form.append("file", file);
    if (columnMapping && Object.keys(columnMapping).length > 0) {
      form.append("column_mapping", JSON.stringify(columnMapping));
    }
    return request<ImportSummary>("/candidates/import", {
      method: "POST",
      body: form,
    });
  },

  templateUrl: "/api/candidates/import/template",
  exportUrl: "/api/candidates/export/workbook",
};

/* ------------------------------------------------------------------ */
/* Jobs & questions                                                    */
/* ------------------------------------------------------------------ */
export const jobApi = {
  list: (params: { search?: string; status?: string; limit?: number; offset?: number } = {}) =>
    request<Page<Job>>(`/jobs${qs(params)}`),

  get: (id: number) => request<JobDetail>(`/jobs/${id}`),

  create: (payload: Record<string, unknown>) =>
    request<Job>("/jobs", { method: "POST", body: JSON.stringify(payload) }),

  update: (id: number, payload: Record<string, unknown>) =>
    request<Job>(`/jobs/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),

  remove: (id: number) =>
    request<{ message: string }>(`/jobs/${id}`, { method: "DELETE" }),

  questions: (jobId: number, includeInactive = false) =>
    request<ScreeningQuestion[]>(
      `/jobs/${jobId}/questions${qs({ include_inactive: includeInactive || undefined })}`,
    ),

  addQuestion: (jobId: number, payload: Record<string, unknown>) =>
    request<ScreeningQuestion>(`/jobs/${jobId}/questions`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateQuestion: (jobId: number, questionId: number, payload: Record<string, unknown>) =>
    request<ScreeningQuestion>(`/jobs/${jobId}/questions/${questionId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteQuestion: (jobId: number, questionId: number) =>
    request<{ message: string }>(`/jobs/${jobId}/questions/${questionId}`, {
      method: "DELETE",
    }),

  seedDefaults: (jobId: number) =>
    request<{ message: string; details: { created: number } }>(
      `/jobs/${jobId}/questions/seed-defaults`,
      { method: "POST" },
    ),

  reorder: (jobId: number, questionIds: number[]) =>
    request<ScreeningQuestion[]>(`/jobs/${jobId}/questions/reorder`, {
      method: "POST",
      body: JSON.stringify({ question_ids: questionIds }),
    }),
};

/* ------------------------------------------------------------------ */
/* Applications                                                        */
/* ------------------------------------------------------------------ */
export const applicationApi = {
  list: (params: { job_id?: number; candidate_id?: number; status?: string; limit?: number; offset?: number } = {}) =>
    request<Page<Application>>(`/applications${qs(params)}`),

  get: (id: number) => request<Application>(`/applications/${id}`),

  create: (candidate_id: number, job_id: number, hr_notes?: string) =>
    request<Application>("/applications", {
      method: "POST",
      body: JSON.stringify({ candidate_id, job_id, hr_notes }),
    }),

  updateNotes: (id: number, hr_notes: string) =>
    request<Application>(`/applications/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ hr_notes }),
    }),

  changeStatus: (
    id: number,
    status: string,
    options: { reason?: string; set_do_not_contact?: boolean } = {},
  ) =>
    request<Application>(`/applications/${id}/status`, {
      method: "POST",
      body: JSON.stringify({ status, ...options }),
    }),
};

/* ------------------------------------------------------------------ */
/* Calls                                                               */
/* ------------------------------------------------------------------ */
export const callApi = {
  list: (params: { candidate_id?: number; application_id?: number; limit?: number } = {}) =>
    request<Page<Call>>(`/calls${qs(params)}`),

  get: (id: number) => request<CallDetail>(`/calls/${id}`),

  /**
   * Queue a screening call.
   *
   * Returns **202 Accepted** with a call in status `queued` and no transcript.
   * M1 ran the whole simulated conversation inside this request; M2 does not,
   * because a real call lasts minutes. Callers must poll `callApi.get(id)` rather
   * than rendering a result from this response.
   */
  start: (applicationId: number, acknowledged = true) =>
    request<{
      call: Call;
      disclosure_message: string;
      simulated_notice: string;
      queued: boolean;
      poll_url: string;
    }>("/calls/start", {
      method: "POST",
      body: JSON.stringify({
        application_id: applicationId,
        ai_disclosure_acknowledged: acknowledged,
      }),
    }),

  /** Cancel an active call. Refused with 409 once the call has finished. */
  cancel: (id: number, reason = "Cancelled by the recruitment team.") =>
    request<CallDetail>(`/calls/${id}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason, actor: "local-hr-user" }),
    }),

  /** Fetch the canonical provider result now, instead of waiting for the worker. */
  reconcile: (id: number) =>
    request<{
      call_id: number;
      applied: boolean;
      reason: string;
      retryable: boolean;
      simulated_notice: string;
    }>(`/calls/${id}/reconcile`, { method: "POST" }),

  /** Replay stored notifications; proves replay protection is idempotent. */
  replayWebhooks: (id: number) =>
    request<{
      call_id: number;
      events_seen: number;
      events_queued: number;
      duplicates_skipped: number;
      simulated_notice: string;
    }>(`/calls/${id}/replay-webhooks`, { method: "POST" }),


  transcript: (id: number) =>
    request<{
      call_id: number;
      is_simulated: boolean;
      simulated_notice: string;
      call_status: string;
      call_outcome: string | null;
      duration_seconds: number | null;
      transcript: string | null;
      turns: {
        index: number;
        turn_index?: number | null;
        speaker: string;
        text: string;
        at_seconds: number;
      }[];
      transcript_path: string | null;
    }>(`/calls/${id}/transcript`),

  answers: (id: number) => request<ScreeningAnswer[]>(`/calls/${id}/answers`),

  recordingStatus: (id: number) =>
    request<RecordingStatusInfo>(`/calls/${id}/recording-status`),

  correctAnswer: (
    answerId: number,
    payload: { hr_answer?: string | null; review_status?: string; hr_comment?: string | null },
  ) =>
    request<ScreeningAnswer>(`/calls/answers/${answerId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  completeReview: (
    callId: number,
    payload: { reviewed_by?: string; hr_notes?: string | null; set_application_status?: string },
  ) =>
    request<Call>(`/calls/${callId}/review`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

/* ------------------------------------------------------------------ */
/* Audit                                                               */
/* ------------------------------------------------------------------ */
export const auditApi = {
  list: (params: { entity_type?: string; entity_id?: number; limit?: number; offset?: number } = {}) =>
    request<Page<AuditEvent>>(`/audit${qs(params)}`),
};
