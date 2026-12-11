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
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { IconAlert, IconPhone, IconShield } from "@/components/icons";
import {
  Alert,
  Badge,
  ErrorState,
  LoadingState,
  PageBar,
  PageHead,
  SimulatedBanner,
} from "@/components/ui";
import {
  ApiError,
  applicationApi,
  callApi,
  candidateApi,
  jobApi,
  systemApi,
} from "@/lib/api";
import { permissionLabel, permissionTone, titleCase } from "@/lib/format";
import type { Application, CandidateDetail, JobDetail, Metadata } from "@/lib/types";

const STAGES = ["review", "consent", "disclosure", "calling"] as const;
type Stage = (typeof STAGES)[number];

function CallConsole() {
  const pathname = usePathname();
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
  // Real vs simulated is a backend fact, not a UI assumption. Everything this
  // console says about what will happen to the candidate is derived from it.
  const [simulated, setSimulated] = useState<boolean>(true);
  const [blockReasons, setBlockReasons] = useState<string[]>([]);
  const [metadata, setMetadata] = useState<Metadata | null>(null);

  // The disclosure preview must be the real script text, not a paraphrase.
  useEffect(() => {
    systemApi.metadata().then(setMetadata).catch(() => undefined);
  }, []);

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
    // Best-effort: if health cannot be read, keep the conservative "simulated"
    // reading. Understating a real call would be the wrong direction; overstating
    // one would be worse, so the fallback is the label that promises nothing.
    let cancelled = false;
    systemApi
      .health()
      .then((h) => {
        if (!cancelled) setSimulated(h.simulated_calls_only);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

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
      // M2 returns 202 with a *queued* call. The conversation has not happened
      // yet; it runs in the background worker. Go straight to the call page, which
      // polls until the call finishes rather than pretending a result exists.
      const result = await callApi.start(applicationId, true);
      router.push(`/calls/${result.call.id}`);
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError) {
        setCallError(err.message);
        setBlockReasons(err.blockReasons);
      } else {
        setCallError("The screening call could not be queued.");
      }
      setStage("disclosure");
      setStarting(false);
    }
  }

  if (loading) {
    return (
      <>
        <PageBar pathname={pathname} />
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
        <PageBar pathname={pathname} />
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
      <PageBar
        pathname={pathname}
        detailLabel={simulated ? "New simulated call" : "New screening call"}
        subtitle={`${candidate.full_name} · ${job.title}`}
        actions={
          <Link href={`/applications/${applicationId}`} className="btn btn-sm">
            Back to application
          </Link>
        }
      />

      <main className="content">
        <PageHead
          title={simulated ? "Simulated screening call" : "Screening call"}
          subtitle="Review the questions, confirm permissions, then deliver the AI disclosure."
        />

        <div className="mb-2">
          <SimulatedBanner />
        </div>

        <ol className="stepper" aria-label="Call stages">
          {["Review questions", "Verify permissions", "AI disclosure", "Call in progress"].map(
            (label, index) => {
              const state =
                index === stageIndex ? "current" : index < stageIndex ? "done" : "todo";
              return (
                <li
                  key={label}
                  className={`step step-${state}`}
                  aria-current={state === "current" ? "step" : undefined}
                >
                  <span className="step-num" aria-hidden>
                    {state === "done" ? "✓" : index + 1}
                  </span>
                  <span className="step-label">{label}</span>
                </li>
              );
            },
          )}
        </ol>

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
                      <table className="data table-cards">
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
                              <td className="numeric muted text-sm" data-label="#">{question.display_order}</td>
                              <td data-label="Question">{question.question_text}</td>
                              <td data-label="Field key">
                                <span className="mono muted">{question.field_key}</span>
                              </td>
                              <td data-label="Required">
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

                  <div className="consent-actions">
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
                        “{metadata?.disclosure_text ||
                          "The exact disclosure will be loaded from the call script."}”
                      </p>
                      {metadata?.script_version ? (
                        <div className="stat-hint mt-1">
                          Script version {metadata.script_version}. This is the
                          verbatim text the agent delivers, not a summary.
                        </div>
                      ) : null}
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

                  <div className="consent-actions">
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
                      {simulated ? "Start simulated call" : "Start call"}
                    </button>
                  </div>
                  <p className="hint" style={{ marginBottom: 0 }}>
                    {simulated
                      ? "Starts the local mock engine only. No telephone call is placed and no audio is captured."
                      : "Places a real telephone call. The candidate hears a fixed AI disclosure and must press 1 to permit AI processing before any audio reaches the speech model. Recording stays disabled."}
                  </p>
                </div>
              </>
            ) : (
              <div className="console-stage">
                <div className="console-orb pulsing">
                  <IconPhone size={30} />
                </div>
                <div>
                  <div style={{ fontWeight: 650, fontSize: "1.05rem" }}>
                    {simulated ? "Simulated call in progress…" : "Call in progress…"}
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
