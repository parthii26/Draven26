"use client";

/**
 * Call transcript and answer review.
 *
 * Shows the simulated transcript, the extracted screening answers with inline HR
 * correction (original always preserved), the recording status, and the review
 * completion control.
 */

import Link from "next/link";
import { useParams, usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconCheck, IconDownload } from "@/components/icons";
import {
  Alert,
  Badge,
  ConfidenceMeter,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  SimulatedBanner,
} from "@/components/ui";
import { ApiError, callApi, systemApi } from "@/lib/api";
import {
  formatDateTime,
  formatDuration,
  speakerInitials,
  speakerLabel,
  titleCase,
  turnClass,
} from "@/lib/format";
import type {
  CallDetail,
  Metadata,
  RecordingStatusInfo,
  ScreeningAnswer,
} from "@/lib/types";
import { isCallActive, type CallStatus } from "@/lib/types";

const REVIEW_TONES: Record<string, string> = {
  pending: "badge-amber",
  accepted: "badge-green",
  corrected: "badge-blue",
  flagged: "badge-purple",
};

/**
 * Tone per call status.
 *
 * Written out rather than derived from `=== "completed"` because M2 has fifteen
 * states and a single green/amber split would colour a withdrawal the same as a
 * successful screening.
 */
const CALL_STATUS_TONES: Record<string, string> = {
  created: "badge-neutral",
  queued: "badge-blue",
  initiating: "badge-blue",
  ringing: "badge-blue",
  answered: "badge-blue",
  in_progress: "badge-blue",
  completed: "badge-green",
  no_answer: "badge-neutral",
  busy: "badge-neutral",
  failed: "badge-red",
  cancelled: "badge-neutral",
  callback_requested: "badge-purple",
  ai_processing_withdrawn: "badge-amber",
  incomplete: "badge-amber",
  not_interested: "badge-neutral",
  do_not_contact: "badge-red",
};

const callStatusTone = (status: string): string =>
  CALL_STATUS_TONES[status] ?? "badge-neutral";

/**
 * Disclosure is not decoration.
 *
 * The backend refuses to complete a screening review when the provider never
 * proved the candidate was told they were speaking to an AI. Showing "Unknown"
 * with no explanation would leave HR staring at a button that returns 409.
 * These strings must stay in step with `PROVEN_DISCLOSURE_STATUSES` on the
 * backend: only `disclosed` and `acknowledged` may unblock review.
 */
const DISCLOSURE_COPY: Record<string, { tone: string; detail: string }> = {
  disclosed: {
    tone: "badge-green",
    detail: "The AI disclosure was verified in the provider's result.",
  },
  acknowledged: {
    tone: "badge-green",
    detail: "The candidate acknowledged the AI disclosure.",
  },
  declined: {
    tone: "badge-red",
    detail: "The candidate declined to continue after the AI disclosure.",
  },
  pending: {
    tone: "badge-amber",
    detail:
      "The call has not reached a point where disclosure could be verified.",
  },
  unknown: {
    tone: "badge-red",
    detail:
      "The provider did not report whether the AI disclosure happened. This " +
      "screening cannot be marked reviewed until it does.",
  },
};

const disclosureCopy = (status: string) =>
  DISCLOSURE_COPY[status] ?? {
    tone: "badge-red",
    detail: `Unrecognised disclosure status "${status}" — treated as unverified.`,
  };

/** True only for statuses that unblock the review button. */
const disclosureIsProven = (status: string): boolean =>
  status === "disclosed" || status === "acknowledged";

export default function CallReviewPage() {
  const params = useParams();
  const router = useRouter();
  const pathname = usePathname();
  const id = Number(params.id);

  const [call, setCall] = useState<CallDetail | null>(null);
  const [recording, setRecording] = useState<RecordingStatusInfo | null>(null);
  const [metadata, setMetadata] = useState<Metadata | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const [tab, setTab] = useState<"answers" | "transcript" | "raw">("answers");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  const [draftComment, setDraftComment] = useState("");
  const [savingId, setSavingId] = useState<number | null>(null);
  const [answerError, setAnswerError] = useState<string | null>(null);

  const [reviewing, setReviewing] = useState(false);
  const [reviewNotes, setReviewNotes] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    callApi
      .get(id)
      .then(async (callData) => {
        setCall(callData);
        setReviewNotes(callData.hr_notes ?? "");
        const info = await callApi.recordingStatus(id).catch(() => null);
        setRecording(info);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the call."),
      )
      .finally(() => setLoading(false));
  }, [id]);

  useEffect(load, [load]);
  useEffect(() => {
    systemApi.metadata().then(setMetadata).catch(() => undefined);
  }, []);

  /**
   * Poll while the call is still moving.
   *
   * A queued call has no transcript and no answers, so a page that loaded once
   * would sit on an empty state forever. Polling stops as soon as the call
   * reaches a terminal state, so a finished call costs nothing.
   */
  useEffect(() => {
    if (!call || !isCallActive(call.call_status as CallStatus)) return;
    const timer = setInterval(() => {
      callApi
        .get(id)
        .then((fresh) => setCall(fresh))
        .catch(() => undefined);
    }, 2000);
    return () => clearInterval(timer);
  }, [call, id]);

  async function fetchProviderResult() {
    setBusy(true);
    setMessage(null);
    try {
      const result = await callApi.reconcile(id);
      setMessage(
        result.applied
          ? "The provider result was applied."
          : `Nothing was applied: ${result.reason}`,
      );
      load();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Could not reconcile the call.");
    } finally {
      setBusy(false);
    }
  }

  async function cancelCall() {
    setBusy(true);
    setMessage(null);
    try {
      await callApi.cancel(id, "Cancelled from the call review screen.");
      setMessage("The call was cancelled.");
      load();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Could not cancel the call.");
    } finally {
      setBusy(false);
    }
  }

  async function saveCorrection(answer: ScreeningAnswer, reviewStatus?: string) {
    setSavingId(answer.id);
    setAnswerError(null);
    try {
      const updated = await callApi.correctAnswer(answer.id, {
        hr_answer: draft.trim() === "" ? null : draft.trim(),
        hr_comment: draftComment.trim() || null,
        review_status: reviewStatus,
      });
      setCall((previous) =>
        previous
          ? {
              ...previous,
              answers: previous.answers.map((item) => (item.id === updated.id ? updated : item)),
            }
          : previous,
      );
      setEditingId(null);
      setDraft("");
      setDraftComment("");
      setMessage("Answer updated. The original AI extraction was preserved.");
      router.refresh();
    } catch (err) {
      setAnswerError(
        err instanceof ApiError ? err.message : "Failed to save the correction.",
      );
    } finally {
      setSavingId(null);
    }
  }

  async function markReviewStatus(answer: ScreeningAnswer, status: string) {
    setSavingId(answer.id);
    setAnswerError(null);
    try {
      const updated = await callApi.correctAnswer(answer.id, { review_status: status });
      setCall((previous) =>
        previous
          ? {
              ...previous,
              answers: previous.answers.map((item) => (item.id === updated.id ? updated : item)),
            }
          : previous,
      );
    } catch (err) {
      setAnswerError(err instanceof ApiError ? err.message : "Failed to update the review status.");
    } finally {
      setSavingId(null);
    }
  }

  async function completeReview() {
    setReviewing(true);
    setAnswerError(null);
    try {
      await callApi.completeReview(id, {
        reviewed_by: "local-hr-user",
        hr_notes: reviewNotes || null,
      });
      setMessage("Screening marked as reviewed.");
      load();
      router.refresh();
    } catch (err) {
      setAnswerError(err instanceof ApiError ? err.message : "Failed to mark the review complete.");
    } finally {
      setReviewing(false);
    }
  }

  if (loading) {
    return (
      <>
        <PageBar pathname={pathname} />
        <main className="content">
          <div className="card">
            <LoadingState label="Loading call…" rows={6} />
          </div>
        </main>
      </>
    );
  }

  if (error || !call) {
    return (
      <>
        <PageBar pathname={pathname} />
        <main className="content">
          <div className="card">
            <ErrorState message={error ?? "Call not found."} onRetry={load} />
          </div>
        </main>
      </>
    );
  }

  const pendingCount = call.answers.filter((answer) => answer.review_status === "pending").length;
  const correctedCount = call.answers.filter((answer) => answer.hr_answer !== null).length;

  return (
    <>
      <PageBar
        pathname={pathname}
        detailLabel={`Call #${call.id} — ${call.candidate_name}`}
        subtitle={`${call.job_title} · ${formatDateTime(call.created_at)}`}
        actions={
          <Link
            href={`/applications/${call.application_id}`}
            className="btn btn-sm"
          >
            Application
          </Link>
        }
      />

      <main className="content">
        {/*
          Driven by the call's own provider, not the global build flag. A page that
          stamps "SIMULATION" on a real call is worse than one that says nothing:
          it is exactly the mislabelling this product must never do.
        */}
        {call && call.call_provider !== "mock" ? (
          <Alert tone="warning" title="Real call">
            This was a real telephone call placed through the configured telephony
            provider. Recording was disabled. The transcript below is what was
            spoken.
          </Alert>
        ) : (
          <SimulatedBanner />
        )}

        <div className="spacer-md" />

        {message ? (
          <div className="mb-2">
            <Alert tone="success">{message}</Alert>
          </div>
        ) : null}
        {answerError ? (
          <div className="mb-2">
            <Alert tone="error">{answerError}</Alert>
          </div>
        ) : null}

        {/* ---- M2 lifecycle banners ---------------------------------- */}

        {isCallActive(call.call_status as CallStatus) ? (
          <div className="mb-2">
            <Alert tone="info" title={`This call is ${titleCase(call.call_status)}`}>
              The call is being handled in the background. This page refreshes
              automatically; you can also fetch the provider result now or cancel
              the call.
              <div className="row mt-2" style={{ gap: "0.5rem" }}>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={fetchProviderResult}
                  disabled={busy}
                >
                  Fetch provider result
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={cancelCall}
                  disabled={busy}
                >
                  Cancel call
                </button>
              </div>
            </Alert>
          </div>
        ) : null}

        {call.call_status === "ai_processing_withdrawn" ? (
          <div className="mb-2">
            <Alert
              tone="warning"
              title="The candidate withdrew AI-processing permission"
            >
              This call stopped when the candidate asked to end it. No screening
              answers and no transcript are retained for a withdrawn call, and no
              AI call can be made until the candidate explicitly grants permission
              again. The candidate is <strong>not</strong> marked Do Not Contact
              by this event.
              {call.ai_permission_withdrawn_at ? (
                <div className="stat-hint mt-1">
                  Withdrawn at {formatDateTime(call.ai_permission_withdrawn_at)}
                </div>
              ) : null}
            </Alert>
          </div>
        ) : null}

        {call.call_status === "failed" ? (
          <div className="mb-2">
            <Alert tone="error" title="This call failed">
              {call.failure_reason ?? call.termination_detail ?? "No reason was recorded."}
            </Alert>
          </div>
        ) : null}

        {call.call_status === "cancelled" ? (
          <div className="mb-2">
            <Alert tone="warning" title="This call was cancelled">
              {call.termination_detail ?? "It was cancelled before it finished."}
            </Alert>
          </div>
        ) : null}

        <div className="stat-grid">
          <div className="stat">
            <div className="stat-label">Call status</div>
            <div className="stat-value" style={{ fontSize: "1.25rem", marginTop: "0.45rem" }}>
              <Badge tone={callStatusTone(call.call_status)}>
                {titleCase(call.call_status)}
              </Badge>
            </div>
            <div className="stat-hint">
              {call.call_outcome ? titleCase(call.call_outcome) : "No outcome"}
            </div>
          </div>

          <div className="stat">
            <div className="stat-label">AI disclosure</div>
            <div className="stat-value" style={{ fontSize: "1.25rem", marginTop: "0.45rem" }}>
              <Badge tone={disclosureCopy(call.ai_disclosure_status).tone}>
                {titleCase(call.ai_disclosure_status)}
              </Badge>
            </div>
            <div className="stat-hint">
              {disclosureIsProven(call.ai_disclosure_status)
                ? "Verified"
                : "Unverified — review blocked"}
            </div>
          </div>

          <div className="stat tone-teal">
            <div className="stat-label">Duration</div>
            <div className="stat-value">{formatDuration(call.duration_seconds)}</div>
            <div className="stat-hint">Simulated conversation</div>
          </div>

          <div className="stat tone-purple">
            <div className="stat-label">Answers</div>
            <div className="stat-value">{call.answers.length}</div>
            <div className="stat-hint">
              {correctedCount} corrected · {pendingCount} pending
            </div>
          </div>

          <div className="stat tone-amber">
            <div className="stat-label">Recording</div>
            <div className="stat-value" style={{ fontSize: "1.1rem", marginTop: "0.5rem" }}>
              <Badge
                tone={call.recording_status === "available" ? "badge-blue" : "badge-neutral"}
              >
                {titleCase(call.recording_status)}
              </Badge>
            </div>
            <div className="stat-hint">Permission: {call.recording_permission_snapshot}</div>
          </div>
        </div>

        {recording ? (
          <div className="mb-2">
            <Alert
              tone={recording.artifact_exists ? "info" : "warning"}
              title={
                recording.artifact_exists
                  ? "Recording artifact present"
                  : "No recording artifact exists"
              }
            >
              {recording.message}
            </Alert>
          </div>
        ) : null}

        <div className="tabs">
          <button
            type="button"
            className={`tab${tab === "answers" ? " active" : ""}`}
            onClick={() => setTab("answers")}
          >
            Screening answers ({call.answers.length})
          </button>
          <button
            type="button"
            className={`tab${tab === "transcript" ? " active" : ""}`}
            onClick={() => setTab("transcript")}
          >
            Transcript ({call.transcript_turns.length} turns)
          </button>
          <button
            type="button"
            className={`tab${tab === "raw" ? " active" : ""}`}
            onClick={() => setTab("raw")}
          >
            Raw transcript
          </button>
        </div>

        {tab === "answers" ? (
          <div className="stack">
            {call.answers.length === 0 ? (
              <div className="card">
                <EmptyState
                  title="No answers were extracted"
                  text="This call did not produce structured answers — it may have ended before screening began."
                />
              </div>
            ) : (
              call.answers.map((answer) => (
                <div
                  key={answer.id}
                  className={`card answer-card${
                    answer.hr_answer !== null
                      ? " corrected"
                      : answer.review_status === "flagged"
                        ? " flagged"
                        : ""
                  }`}
                >
                  <div className="answer-head">
                    <div>
                      <div className="answer-q">{answer.question_text}</div>
                      <div className="answer-key">{answer.field_key}</div>
                    </div>
                    <div className="row" style={{ gap: "0.4rem" }}>
                      <ConfidenceMeter value={answer.confidence} />
                      <Badge tone={REVIEW_TONES[answer.review_status] ?? "badge-neutral"}>
                        {titleCase(answer.review_status)}
                      </Badge>
                    </div>
                  </div>

                  <div className="answer-row">
                    <span className="k">AI extracted</span>
                    <span className="answer-original">
                      {answer.original_answer ?? <span className="muted">No answer</span>}
                    </span>
                  </div>

                  {answer.hr_answer !== null ? (
                    <div className="answer-row">
                      <span className="k">HR corrected</span>
                      <span className="answer-effective">{answer.hr_answer}</span>
                    </div>
                  ) : null}

                  {answer.hr_comment ? (
                    <div className="answer-row">
                      <span className="k">Comment</span>
                      <span className="muted">{answer.hr_comment}</span>
                    </div>
                  ) : null}

                  {answer.evidence_reference ? (
                    <div className="answer-row">
                      <span className="k">Evidence</span>
                      <span className="muted text-sm">{answer.evidence_reference}</span>
                    </div>
                  ) : null}

                  {editingId === answer.id ? (
                    <div className="mt-1">
                      <div className="field">
                        <label className="label" htmlFor={`hr-answer-${answer.id}`}>
                          Corrected answer
                        </label>
                        <textarea
                          id={`hr-answer-${answer.id}`}
                          className="textarea"
                          value={draft}
                          onChange={(event) => setDraft(event.target.value)}
                          placeholder="Leave empty to clear the correction and fall back to the AI extraction."
                          autoFocus
                        />
                      </div>
                      <div className="field mt-1">
                        <label className="label" htmlFor={`hr-comment-${answer.id}`}>
                          Comment (optional)
                        </label>
                        <input
                          id={`hr-comment-${answer.id}`}
                          className="input"
                          value={draftComment}
                          onChange={(event) => setDraftComment(event.target.value)}
                          placeholder="Why was this corrected?"
                        />
                      </div>
                      <div className="row mt-1" style={{ justifyContent: "flex-end" }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            setEditingId(null);
                            setDraft("");
                            setDraftComment("");
                          }}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() => saveCorrection(answer)}
                          disabled={savingId === answer.id}
                        >
                          {savingId === answer.id ? <span className="spinner" /> : null}
                          Save correction
                        </button>
                      </div>
                      <p className="hint mt-1">
                        The original AI extraction is never overwritten. Your
                        correction is stored alongside it and recorded in the audit
                        trail.
                      </p>
                    </div>
                  ) : (
                    <div className="row mt-1" style={{ gap: "0.3rem" }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setEditingId(answer.id);
                          setDraft(answer.hr_answer ?? "");
                          setDraftComment(answer.hr_comment ?? "");
                          setAnswerError(null);
                        }}
                      >
                        {answer.hr_answer !== null ? "Edit correction" : "Correct answer"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => markReviewStatus(answer, "accepted")}
                        disabled={savingId === answer.id}
                      >
                        <IconCheck size={14} /> Accept as extracted
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => markReviewStatus(answer, "flagged")}
                        disabled={savingId === answer.id}
                      >
                        Flag for follow-up
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}

            <div className="card">
              <div className="card-head">
                <h2>Complete the review</h2>
                <Badge tone={call.screening_review_state === "reviewed" ? "badge-green" : "badge-amber"}>
                  {titleCase(call.screening_review_state)}
                </Badge>
              </div>
              <div className="card-body">
                {call.screening_review_state === "reviewed" ? (
                  <Alert tone="success" title="Screening reviewed">
                    Reviewed by {call.reviewed_by} on {formatDateTime(call.reviewed_at)}.
                  </Alert>
                ) : (
                  <>
                    {!disclosureIsProven(call.ai_disclosure_status) ? (
                      <Alert tone="error" title="AI disclosure not verified">
                        {disclosureCopy(call.ai_disclosure_status).detail}
                      </Alert>
                    ) : null}
                    <div className="field">
                      <label className="label" htmlFor="review-notes">
                        Review notes (optional)
                      </label>
                      <textarea
                        id="review-notes"
                        className="textarea"
                        value={reviewNotes}
                        onChange={(event) => setReviewNotes(event.target.value)}
                        placeholder="Overall assessment of this screening."
                      />
                    </div>
                    <div className="row mt-1" style={{ justifyContent: "flex-end" }}>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={completeReview}
                        disabled={reviewing || !disclosureIsProven(call.ai_disclosure_status)}
                      >
                        {reviewing ? <span className="spinner" /> : <IconCheck size={15} />}
                        Mark screening as reviewed
                      </button>
                    </div>
                    {pendingCount > 0 ? (
                      <p className="hint mt-1">
                        {pendingCount} answer{pendingCount === 1 ? "" : "s"} still
                        pending review. You can complete the review anyway.
                      </p>
                    ) : null}
                  </>
                )}
              </div>
            </div>
          </div>
        ) : tab === "transcript" ? (
          <div className="card">
            <div className="card-head">
              <h2>Simulated conversation</h2>
              <a
                href={`/api/calls/${call.id}/transcript`}
                target="_blank"
                rel="noreferrer"
                className="btn btn-sm"
              >
                <IconDownload size={14} /> JSON
              </a>
            </div>
            <div className="card-body">
              {call.transcript_turns.length === 0 ? (
                <EmptyState title="No transcript turns recorded" />
              ) : (
                <div className="transcript">
                  {call.transcript_turns.map((turn) => (
                    <div key={turn.index} className={turnClass(turn.speaker)}>
                      <div className="turn-avatar">{speakerInitials(turn.speaker)}</div>
                      <div className="turn-bubble">
                        <div className="turn-meta">
                          {speakerLabel(turn.speaker)} · {turn.at_seconds.toFixed(1)}s
                        </div>
                        <div className="turn-text">{turn.text}</div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="card">
            <div className="card-head">
              <h2>Raw transcript</h2>
              {call.transcript_path ? (
                <span className="text-sm muted mono">{call.transcript_path}</span>
              ) : null}
            </div>
            <div className="card-body">
              {call.transcript ? (
                <pre className="transcript-raw">{call.transcript}</pre>
              ) : (
                <EmptyState title="No transcript stored" />
              )}
            </div>
          </div>
        )}
      </main>
    </>
  );
}
