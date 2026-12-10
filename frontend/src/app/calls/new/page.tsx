"use client";

/**
 * Individual call console.
 *
 * Workflow: review questions → verify permissions → acknowledge AI disclosure →
 * start simulated call → see progress → land on the transcript review page.
 *
 * The consent checks shown here are *informational*. The authoritative gate is
 * in the backend, which refuses the call with 403/422 regardless of this UI.
 */

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { IconAlert, IconPhone, IconShield } from "@/components/icons";
import {
  Alert,
  BackLink,
  Badge,
  ErrorState,
  LoadingState,
  PageHead,
  SimulatedBanner,
} from "@/components/ui";
import { ApiError, applicationApi, callApi, candidateApi, jobApi } from "@/lib/api";
import { permissionLabel, permissionTone, titleCase } from "@/lib/format";
import type { Application, CandidateDetail, JobDetail } from "@/lib/types";

const STAGES = ["review", "consent", "disclosure", "calling"] as const;
type Stage = (typeof STAGES)[number];

function CallConsole() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const applicationId = Number(searchParams.get("applicationId"));

  const [application, setApplication] = useState<Application | null>(null);
  const [candidate, setCandidate] = useState<CandidateDetail | null>(null);
  const [job, setJob] = useState<JobDetail | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [stage, setStage] = useState<Stage>("review");
  const [acknowledged, setAcknowledged] = useState(false);
  const [starting, setStarting] = useState(false);
  const [callError, setCallError] = useState<string | null>(null);
  const [blockReasons, setBlockReasons] = useState<string[]>([]);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    applicationApi
      .get(applicationId)
      .then(async (applicationData) => {
        setApplication(applicationData);
        const [candidateData, jobData] = await Promise.all([
          candidateApi.get(applicationData.candidate_id),
          jobApi.get(applicationData.job_id),
        ]);
        setCandidate(candidateData);
        setJob(jobData);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the call console."),
      )
      .finally(() => setLoading(false));
  }, [applicationId]);

  useEffect(() => {
    if (!Number.isFinite(applicationId) || applicationId <= 0) {
      setError("No application was specified. Open a call console from an application.");
      setLoading(false);
      return;
    }
    load();
  }, [applicationId, load]);

  async function startCall() {
    setStarting(true);
    setCallError(null);
    setBlockReasons([]);
    setStage("calling");

    try {
      const result = await callApi.start(applicationId, true);
      // Brief pause so the progress stage is perceptible, then go to review.
      setTimeout(() => {
        router.push(`/calls/${result.call.id}`);
        router.refresh();
      }, 900);
    } catch (err) {
      if (err instanceof ApiError) {
        setCallError(err.message);
        setBlockReasons(err.blockReasons);
      } else {
        setCallError("The simulated call could not be started.");
      }
      setStage("disclosure");
      setStarting(false);
    }
  }

  if (loading) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Call console</div>
        </div>
        <main className="content">
          <div className="card">
            <LoadingState label="Preparing the call console…" rows={5} />
          </div>
        </main>
      </>
    );
  }

  if (error || !application || !candidate || !job) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Call console</div>
        </div>
        <main className="content">
          <div className="card">
            <ErrorState message={error ?? "Could not load the call console."} onRetry={load} />
          </div>
        </main>
      </>
    );
  }

  const activeQuestions = job.screening_questions.filter((question) => question.is_active);
  const stageIndex = STAGES.indexOf(stage);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Call console</div>
          <div className="topbar-sub">
            {candidate.full_name} · {job.title}
          </div>
        </div>
        <div className="topbar-actions">
          <Link href={`/applications/${applicationId}`} className="btn btn-sm">
            Back to application
          </Link>
        </div>
      </div>

      <main className="content">
        <BackLink href={`/applications/${applicationId}`}>Back to application</BackLink>
        <PageHead
          title="Simulated screening call"
          subtitle="Review the questions, confirm permissions, then deliver the AI disclosure."
        />

        <div className="mb-2">
          <SimulatedBanner />
        </div>

        <div className="tabs">
          {["Review questions", "Verify permissions", "AI disclosure", "Call in progress"].map(
            (label, index) => (
              <span
                key={label}
                className={`tab${index === stageIndex ? " active" : ""}`}
                style={{ cursor: "default", opacity: index <= stageIndex ? 1 : 0.45 }}
              >
                {index + 1}. {label}
              </span>
            ),
          )}
        </div>

        {callError ? (
          <div className="mb-2">
            <Alert tone="error" title="Call not started">
              {callError}
              {blockReasons.length > 0 ? (
                <ul>
                  {blockReasons.map((reason, index) => (
                    <li key={index}>{reason}</li>
                  ))}
                </ul>
              ) : null}
              <div className="mt-1">
                <Link href={`/candidates/${candidate.id}`} className="btn btn-sm">
                  Update candidate permissions
                </Link>
              </div>
            </Alert>
          </div>
        ) : null}

        <div className="console">
          <section className="card">
            {stage === "review" ? (
              <>
                <div className="card-head">
                  <h2>Screening questions for this vacancy</h2>
                  <span className="text-sm muted">{activeQuestions.length} active</span>
                </div>
                {activeQuestions.length === 0 ? (
                  <div className="card-body">
                    <Alert tone="error" title="This vacancy has no active questions">
                      A screening call needs at least one active question. Configure
                      questions on the job page first.
                      <div className="mt-1">
                        <Link href={`/jobs/${job.id}`} className="btn btn-sm">
                          Configure questions
                        </Link>
                      </div>
                    </Alert>
                  </div>
                ) : (
                  <>
                    <div className="table-wrap">
                      <table className="data">
                        <thead>
                          <tr>
                            <th className="numeric" style={{ width: "46px" }}>
                              #
                            </th>
                            <th>Question</th>
                            <th>Field key</th>
                            <th>Required</th>
                          </tr>
                        </thead>
                        <tbody>
                          {activeQuestions.map((question) => (
                            <tr key={question.id}>
                              <td className="numeric muted text-sm">{question.display_order}</td>
                              <td>{question.question_text}</td>
                              <td>
                                <span className="mono muted">{question.field_key}</span>
                              </td>
                              <td>
                                <Badge
                                  tone={question.is_required ? "badge-blue" : "badge-neutral"}
                                >
                                  {question.is_required ? "Required" : "Optional"}
                                </Badge>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="card-foot">
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => setStage("consent")}
                      >
                        Continue to permissions
                      </button>
                    </div>
                  </>
                )}
              </>
            ) : stage === "consent" ? (
              <>
                <div className="card-head">
                  <h2>Verify permissions</h2>
                </div>
                <div className="card-body">
                  <p className="text-sm muted mb-2">
                    These are the candidate's recorded permissions. The backend
                    re-checks them when the call starts and refuses it if any
                    required permission is missing.
                  </p>

                  <div className="stack-sm">
                    <div className="row-between">
                      <span className="label">Permission to contact</span>
                      <Badge tone={permissionTone(candidate.contact_permission)}>
                        {permissionLabel(candidate.contact_permission)}
                      </Badge>
                    </div>
                    <div className="row-between">
                      <span className="label">Permission for AI processing</span>
                      <Badge tone={permissionTone(candidate.ai_processing_permission)}>
                        {permissionLabel(candidate.ai_processing_permission)}
                      </Badge>
                    </div>
                    <div className="row-between">
                      <span className="label">Permission to record</span>
                      <Badge tone={permissionTone(candidate.recording_permission)}>
                        {permissionLabel(candidate.recording_permission)}
                      </Badge>
                    </div>
                    <div className="row-between">
                      <span className="label">Do Not Contact</span>
                      <Badge tone={candidate.do_not_contact ? "badge-red" : "badge-green"}>
                        {candidate.do_not_contact ? "Active — calling blocked" : "Not set"}
                      </Badge>
                    </div>
                  </div>

                  <div className="divider mt-2" />

                  <div className="checklist mt-2">
                    <div className="checklist-item">
                      <span
                        className={`check-mark ${
                          candidate.contact_permission === "granted" ? "check-pass" : "check-fail"
                        }`}
                      >
                        {candidate.contact_permission === "granted" ? "✓" : "✕"}
                      </span>
                      <span>
                        Contact permission{" "}
                        {candidate.contact_permission === "granted"
                          ? "granted"
                          : "not granted — the call will be blocked"}
                      </span>
                    </div>
                    <div className="checklist-item">
                      <span
                        className={`check-mark ${
                          candidate.ai_processing_permission === "granted"
                            ? "check-pass"
                            : "check-fail"
                        }`}
                      >
                        {candidate.ai_processing_permission === "granted" ? "✓" : "✕"}
                      </span>
                      <span>
                        AI processing permission{" "}
                        {candidate.ai_processing_permission === "granted"
                          ? "granted"
                          : "not granted — the call will be blocked"}
                      </span>
                    </div>
                    <div className="checklist-item">
                      <span
                        className={`check-mark ${
                          candidate.recording_permission === "granted" ? "check-pass" : "check-warn"
                        }`}
                      >
                        {candidate.recording_permission === "granted" ? "✓" : "!"}
                      </span>
                      <span>
                        {candidate.recording_permission === "granted"
                          ? "Recording permission granted — a simulated recording placeholder will be created"
                          : "Recording not permitted — the call proceeds with no recording artifact"}
                      </span>
                    </div>
                    <div className="checklist-item">
                      <span
                        className={`check-mark ${
                          candidate.do_not_contact ? "check-fail" : "check-pass"
                        }`}
                      >
                        {candidate.do_not_contact ? "✕" : "✓"}
                      </span>
                      <span>
                        {candidate.do_not_contact
                          ? "Candidate is marked Do Not Contact — all calls blocked"
                          : "Candidate has not opted out"}
                      </span>
                    </div>
                  </div>

                  {!candidate.can_be_called && candidate.call_block_reasons.length > 0 ? (
                    <div className="mt-2">
                      <Alert
                        tone="error"
                        title="The backend will refuse this call"
                        items={candidate.call_block_reasons}
                      />
                    </div>
                  ) : null}

                  <div className="card-foot" style={{ margin: "1rem -1.15rem -1.15rem" }}>
                    <div className="row" style={{ justifyContent: "flex-end" }}>
                      <button type="button" className="btn" onClick={() => setStage("review")}>
                        Back
                      </button>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => setStage("disclosure")}
                      >
                        Continue to AI disclosure
                      </button>
                    </div>
                  </div>
                </div>
              </>
            ) : stage === "disclosure" ? (
              <>
                <div className="card-head">
                  <h2>AI disclosure</h2>
                </div>
                <div className="card-body">
                  <Alert tone="warning" title="Required step">
                    The candidate must be told they are speaking to an AI system
                    before the screening begins. Confirm that this disclosure will
                    be delivered at the start of the call.
                  </Alert>

                  <div
                    className="card mt-2"
                    style={{ background: "var(--ink-50)", boxShadow: "none" }}
                  >
                    <div className="card-body">
                      <div className="label mb-1">Disclosure the agent will deliver</div>
                      <p style={{ margin: 0, fontStyle: "italic" }}>
                        “This is an automated AI screening assistant calling on
                        behalf of the recruitment team. This conversation is
                        conducted by an AI system, not a human. You may ask to speak
                        to a person or end the call at any time.”
                      </p>
                    </div>
                  </div>

                  <label className="checkbox-row mt-2">
                    <input
                      type="checkbox"
                      checked={acknowledged}
                      onChange={(event) => setAcknowledged(event.target.checked)}
                    />
                    <span>
                      <strong>
                        I confirm this disclosure will be delivered to the candidate
                        at the start of the call.
                      </strong>
                      <div className="hint">
                        Without this acknowledgement the backend rejects the call
                        with a 422 error.
                      </div>
                    </span>
                  </label>

                  <div className="card-foot" style={{ margin: "1rem -1.15rem -1.15rem" }}>
                    <div className="row" style={{ justifyContent: "flex-end" }}>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setStage("consent")}
                        disabled={starting}
                      >
                        Back
                      </button>
                      <button
                        type="button"
                        className="btn btn-success btn-lg"
                        onClick={startCall}
                        disabled={!acknowledged || starting}
                      >
                        {starting ? <span className="spinner" /> : <IconPhone size={16} />}
                        Start simulated call
                      </button>
                    </div>
                  </div>
                </div>
              </>
            ) : (
              <div className="console-stage">
                <div className="console-orb pulsing">
                  <IconPhone size={30} />
                </div>
                <div>
                  <div style={{ fontWeight: 650, fontSize: "1.05rem" }}>
                    Simulated call in progress…
                  </div>
                  <p className="muted text-sm" style={{ marginTop: "0.35rem" }}>
                    Generating the synthetic transcript and extracting screening
                    answers. You will be taken to the review page automatically.
                  </p>
                </div>
                <div className="spinner" style={{ width: 20, height: 20 }} />
              </div>
            )}
          </section>

          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Call summary</h2>
              </div>
              <div className="card-body">
                <dl className="kv">
                  <dt>Candidate</dt>
                  <dd>{candidate.full_name}</dd>
                  <dt>Phone</dt>
                  <dd>{candidate.phone_number}</dd>
                  <dt>Job</dt>
                  <dd>{job.title}</dd>
                  <dt>Application</dt>
                  <dd>#{application.id}</dd>
                  <dt>Status</dt>
                  <dd>{titleCase(application.recruitment_status)}</dd>
                </dl>
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>
                  <span
                    style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem" }}
                  >
                    <IconShield size={15} /> Consent enforcement
                  </span>
                </h2>
              </div>
              <div className="card-body">
                <p className="text-sm muted" style={{ margin: 0 }}>
                  <IconAlert size={13} /> The checks on this screen are for your
                  information. The binding decision is made by the backend before any
                  call record is created — a UI state cannot override it.
                </p>
              </div>
            </section>
          </div>
        </div>
      </main>
    </>
  );
}

export default function NewCallPage() {
  return (
    <Suspense
      fallback={
        <main className="content">
          <div className="card">
            <LoadingState label="Loading…" />
          </div>
        </main>
      }
    >
      <CallConsole />
    </Suspense>
  );
}
