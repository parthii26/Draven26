/**
 * Shared types mirroring the backend API contract.
 * Keep in step with backend/app/schemas.
 */

export type PermissionStatus = "unknown" | "granted" | "denied";
export type JobStatus = "draft" | "open" | "on_hold" | "closed";
export type EmploymentType = "full_time" | "part_time" | "contract" | "internship" | "temporary";
export type CandidateSource = "manual" | "excel_import" | "referral" | "job_portal" | "other";

export type RecruitmentStatus =
  | "new"
  | "call_scheduled"
  | "calling"
  | "no_answer"
  | "busy"
  | "call_failed"
  | "call_back_requested"
  | "screening_completed"
  | "hr_review_pending"
  | "shortlisted"
  | "rejected"
  | "not_interested"
  | "do_not_contact";

/**
 * The fifteen call states from the M2 lifecycle.
 *
 * Grouped here so the UI can reason about them without repeating string literals:
 * a call in an active state is still moving, and a call in a terminal state will
 * never change again.
 */
export type CallStatus =
  | "created"
  | "queued"
  | "initiating"
  | "ringing"
  | "answered"
  | "in_progress"
  | "completed"
  | "no_answer"
  | "busy"
  | "failed"
  | "cancelled"
  | "callback_requested"
  | "ai_processing_withdrawn"
  | "incomplete"
  | "not_interested"
  | "do_not_contact";

/** States in which a call is still going to change. */
export const ACTIVE_CALL_STATUSES: CallStatus[] = [
  "created",
  "queued",
  "initiating",
  "ringing",
  "answered",
  "in_progress",
];

/** States after which a call will never change again. */
export const TERMINAL_CALL_STATUSES: CallStatus[] = [
  "completed",
  "no_answer",
  "busy",
  "failed",
  "cancelled",
  "callback_requested",
  "ai_processing_withdrawn",
  "incomplete",
  "not_interested",
  "do_not_contact",
];

export const isCallActive = (status: CallStatus | string): boolean =>
  ACTIVE_CALL_STATUSES.includes(status as CallStatus);

export type RecordingStatus = "disabled" | "not_permitted" | "available" | "failed";

export type ReviewStatus = "pending" | "accepted" | "corrected" | "flagged";
export type ScreeningReviewState = "not_started" | "in_review" | "reviewed";

export interface EnumOption {
  value: string;
  label: string;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface ApiErrorDetail {
  code: string;
  message: string;
  details?: unknown;
}

export interface Candidate {
  id: number;
  full_name: string;
  phone_number: string;
  email: string | null;
  current_location: string | null;
  total_experience_years: number | null;
  relevant_experience_years: number | null;
  skills: string[];
  resume_file_name: string | null;
  resume_file_path: string | null;
  candidate_source: string;

  contact_permission: PermissionStatus;
  ai_processing_permission: PermissionStatus;
  recording_permission: PermissionStatus;
  permission_notes: string | null;
  permission_recorded_at: string | null;

  do_not_contact: boolean;
  do_not_contact_reason: string | null;
  do_not_contact_set_at: string | null;

  created_at: string;
  updated_at: string;
}

export interface CandidateListItem extends Candidate {
  application_count: number;
  active_screening_state: string | null;
  latest_call_status: string | null;
}

export interface ScreeningQuestion {
  id: number;
  job_id: number;
  question_text: string;
  field_key: string;
  display_order: number;
  is_required: boolean;
  is_active: boolean;
  help_text: string | null;
  created_at: string;
  updated_at: string;
}

export interface Job {
  id: number;
  title: string;
  department: string | null;
  description: string | null;
  required_skills: string[];
  required_experience_years: number | null;
  location: string | null;
  employment_type: string;
  status: JobStatus;
  created_at: string;
  updated_at: string;
  question_count: number;
  active_question_count: number;
  application_count: number;
}

export interface JobDetail extends Job {
  screening_questions: ScreeningQuestion[];
}

export interface Application {
  id: number;
  candidate_id: number;
  job_id: number;
  recruitment_status: RecruitmentStatus;
  hr_notes: string | null;
  screening_review_state: ScreeningReviewState;
  status_changed_at: string | null;
  created_at: string;
  updated_at: string;
  candidate_name: string | null;
  candidate_phone: string | null;
  job_title: string | null;
  call_count: number;
  last_call_id: number | null;
  last_call_status: string | null;
}

export interface CandidateDetail extends Candidate {
  applications: Application[];
  call_count: number;
  can_be_called: boolean;
  call_block_reasons: string[];
}

export interface TranscriptTurn {
  index: number;
  speaker: string;
  text: string;
  at_seconds: number;
}

export interface ScreeningAnswer {
  id: number;
  call_id: number;
  question_id: number | null;
  field_key: string;
  question_text: string;
  display_order: number;
  original_answer: string | null;
  hr_answer: string | null;
  effective_answer: string | null;
  is_corrected: boolean;
  confidence: number | null;
  evidence_reference: string | null;
  evidence_turn_index: number | null;
  review_status: ReviewStatus;
  hr_comment: string | null;
  corrected_at: string | null;
  updated_at: string;
}

export interface Call {
  id: number;
  candidate_id: number;
  application_id: number;
  call_provider: string;
  external_call_id: string | null;
  call_status: CallStatus;
  started_at: string | null;
  ended_at: string | null;
  duration_seconds: number | null;
  call_outcome: string | null;
  ai_disclosure_status: string;
  contact_permission_snapshot: PermissionStatus;
  ai_processing_permission_snapshot: PermissionStatus;
  recording_permission_snapshot: PermissionStatus;
  recording_status: RecordingStatus;
  recording_path: string | null;
  transcript: string | null;
  transcript_path: string | null;
  screening_review_state: ScreeningReviewState;
  reviewed_at: string | null;
  reviewed_by: string | null;
  is_simulated: boolean;
  hr_notes: string | null;

  /* ---- M2 async lifecycle (read-only) ---- */
  /** "pending" until the provider's canonical result has been applied. */
  reconciliation_state: string | null;
  reconciled_at: string | null;
  provider_disposition: string | null;
  failure_reason: string | null;
  termination_detail: string | null;
  /** Set when the candidate withdrew AI-processing permission mid-call. */
  ai_permission_withdrawn_at: string | null;
  blocked_reason: string | null;
  attempts: number;
  /** A dial may have reached the candidate; the call will be reconciled, not re-dialled. */
  dial_may_have_happened: boolean;

  created_at: string;
  updated_at: string;
  candidate_name: string | null;
  job_title: string | null;
  answer_count: number;
  corrected_answer_count: number;
}

export interface CallDetail extends Call {
  transcript_turns: TranscriptTurn[];
  answers: ScreeningAnswer[];
  can_start_another_call: boolean;
}

export interface RecordingStatusInfo {
  call_id: number;
  recording_status: string;
  recording_permission_snapshot: string;
  artifact_exists: boolean;
  message: string;
  status_options: string[];
}

export interface DashboardData {
  total_candidates: number;
  active_jobs: number;
  total_jobs: number;
  calls_completed: number;
  total_calls: number;
  screening_completed: number;
  hr_reviews_pending: number;
  needs_follow_up: number;
  do_not_contact_count: number;
  blocked_by_consent: number;
  total_applications: number;
  status_breakdown: { status: RecruitmentStatus; label: string; count: number }[];
  recent_calls: {
    call_id: number;
    candidate_id: number;
    candidate_name: string | null;
    job_title: string | null;
    call_status: string;
    call_outcome: string | null;
    duration_seconds: number | null;
    recording_status: string;
    screening_review_state: string;
    created_at: string | null;
  }[];
}

export interface ImportSummary {
  source_file: string | null;
  total_rows: number;
  imported: number;
  skipped_duplicates: number;
  failed: number;
  created_candidate_ids: number[];
  duplicate_rows: {
    row: number;
    existing_candidate_id: number;
    existing_candidate_name: string;
    phone_number: string;
    reason: string;
  }[];
  missing_required_columns: string[];
  detected_columns: Record<string, string | null>;
  errors: { row: number; field: string | null; message: string }[];
  errors_truncated: boolean;
  canonical_columns: Record<string, string[]>;
  required_columns: string[];
}

export interface AuditEvent {
  id: number;
  entity_type: string;
  entity_id: number;
  action: string;
  change_summary: Record<string, unknown>;
  entity_label: string | null;
  actor: string;
  timestamp: string;
}

export interface Metadata {
  recruitment_statuses: EnumOption[];
  job_statuses: EnumOption[];
  employment_types: EnumOption[];
  candidate_sources: EnumOption[];
  call_statuses: EnumOption[];
  call_outcomes: EnumOption[];
  permission_statuses: EnumOption[];
  review_statuses: EnumOption[];
  recording_statuses: EnumOption[];
  ai_disclosure_statuses: EnumOption[];
  screening_review_states: EnumOption[];
  default_screening_fields: EnumOption[];

  /* ---- M2 conversation facts, sourced from the backend script ---- */
  /** The exact disclosure the agent delivers; the UI shows this verbatim. */
  disclosure_text: string;
  script_version: string;
  recording_enabled: boolean;
  provider_recording_suppression_verified: boolean;
}

export interface Health {
  status: string;
  app_name: string;
  version: string;
  environment: string;
  database: string;
  schema_version: number;
  call_provider: string;
  simulated_calls_only: boolean;
  authentication: string;
  timestamp: string;
}
