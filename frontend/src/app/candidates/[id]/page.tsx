"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconPhone, IconPlus, IconShield } from "@/components/icons";
import {
  Alert,
  BackLink,
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  SimulatedBanner,
} from "@/components/ui";
import { ApiError, applicationApi, candidateApi, jobApi } from "@/lib/api";
import {
  formatDate,
  formatDateTime,
  formatYears,
  permissionLabel,
  permissionTone,
  statusTone,
} from "@/lib/format";
import type { CandidateDetail, Job, PermissionStatus } from "@/lib/types";

const PERMISSIONS: {
  key: "contact_permission" | "ai_processing_permission" | "recording_permission";
  label: string;
  note: string;
}[] = [
  {
    key: "contact_permission",
    label: "Permission to contact",
    note: "Required before any screening call can start.",
  },
  {
    key: "ai_processing_permission",
    label: "Permission for AI processing",
    note: "Required for AI analysis of the candidate's answers.",
  },
  {
    key: "recording_permission",
    label: "Permission to record",
    note: "Without this, no recording artifact is ever created.",
  },
];

export default function CandidateDetailPage() {
  const params = useParams();
  const router = useRouter();
  const id = Number(params.id);

  const [candidate, setCandidate] = useState<CandidateDetail | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedJobId, setSelectedJobId] = useState<string>("");
  const [linking, setLinking] = useState(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);

  const [dncReason, setDncReason] = useState("");
  const [showDncForm, setShowDncForm] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    Promise.all([candidateApi.get(id), jobApi.list({ status: "open", limit: 100 })])
      .then(([candidateData, jobPage]) => {
        setCandidate(candidateData);
        setJobs(jobPage.items);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the candidate."),
      )
      .finally(() => setLoading(false));
  }, [id]);

  useEffect(load, [load]);

  async function changePermission(
    key: "contact_permission" | "ai_processing_permission" | "recording_permission",
    value: PermissionStatus,
  ) {
    setActionMessage(null);
    try {
      const updated = await candidateApi.updateConsent(id, { [key]: value });
      setCandidate((previous) =>
        previous ? { ...previous, ...updated, applications: previous.applications } : previous,
      );
      setActionMessage("Permission updated and recorded in the audit trail.");
      router.refresh();
    } catch (err) {
      setActionMessage(
        err instanceof ApiError ? err.message : "Failed to update the permission.",
      );
    }
  }

  async function toggleDnc(next: boolean) {
    setActionMessage(null);
    try {
      const updated = await candidateApi.setDoNotContact(id, next, dncReason || undefined);
      setCandidate((previous) =>
        previous ? { ...previous, ...updated, applications: previous.applications } : previous,
      );
      setShowDncForm(false);
      setDncReason("");
      setActionMessage(
        next
          ? "Do Not Contact set. The backend now refuses every call for this candidate."
          : "Do Not Contact cleared.",
      );
      router.refresh();
    } catch (err) {
      setActionMessage(err instanceof ApiError ? err.message : "Failed to update Do Not Contact.");
    }
  }

  async function linkJob() {
    if (!selectedJobId) return;
    setLinking(true);
    setLinkError(null);
    try {
      await applicationApi.create(id, Number(selectedJobId));
      setSelectedJobId("");
      load();
      router.refresh();
    } catch (err) {
      setLinkError(err instanceof ApiError ? err.message : "Failed to link the job.");
    } finally {
      setLinking(false);
    }
  }

  if (loading) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Candidate</div>
        </div>
        <main className="content">
          <div className="card">
            <LoadingState label="Loading candidate…" rows={5} />
          </div>
        </main>
      </>
    );
  }

  if (error || !candidate) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Candidate</div>
        </div>
        <main className="content">
          <div className="card">
            <ErrorState message={error ?? "Candidate not found."} onRetry={load} />
          </div>
        </main>
      </>
    );
  }

  const linkedJobIds = new Set(candidate.applications.map((application) => application.job_id));
  const availableJobs = jobs.filter((job) => !linkedJobIds.has(job.id));

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">{candidate.full_name}</div>
          <div className="topbar-sub">
            Candidate #{candidate.id} · {candidate.call_count} call
            {candidate.call_count === 1 ? "" : "s"}
          </div>
        </div>
        <div className="topbar-actions">
          <Link href={`/candidates/${candidate.id}/edit`} className="btn btn-sm">
            Edit
          </Link>
        </div>
      </div>

      <main className="content">
        <BackLink href="/candidates">Back to candidates</BackLink>

        {actionMessage ? (
          <div className="mb-2">
            <Alert tone="success">{actionMessage}</Alert>
          </div>
        ) : null}

        {candidate.do_not_contact ? (
          <div className="mb-2">
            <Alert tone="error" title="Do Not Contact is active">
              This candidate cannot be called. The backend refuses every screening
              call while this flag is set, regardless of other permissions.
              {candidate.do_not_contact_reason ? (
                <div className="mt-1">
                  <strong>Reason:</strong> {candidate.do_not_contact_reason}
                </div>
              ) : null}
            </Alert>
          </div>
        ) : null}

        <div className="split">
          <div className="stack">
            {/* ---------------- Applications ---------------- */}
            <section className="card">
              <div className="card-head">
                <h2>Applications</h2>
                <span className="text-sm muted">{candidate.applications.length}</span>
              </div>
              {candidate.applications.length === 0 ? (
                <EmptyState
                  icon={<IconPlus size={28} />}
                  title="Not linked to any job"
                  text="Link this candidate to a vacancy to configure and run a screening call."
                />
              ) : (
                <div className="table-wrap">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Job</th>
                        <th>Status</th>
                        <th>Review</th>
                        <th className="numeric">Calls</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {candidate.applications.map((application) => (
                        <tr key={application.id}>
                          <td>
                            <div className="cell-primary">{application.job_title ?? "—"}</div>
                            <div className="cell-sub">Application #{application.id}</div>
                          </td>
                          <td>
                            <Badge tone={statusTone(application.recruitment_status)}>
                              {application.recruitment_status.replace(/_/g, " ")}
                            </Badge>
                          </td>
                          <td className="muted text-sm">
                            {application.screening_review_state.replace(/_/g, " ")}
                          </td>
                          <td className="numeric text-sm">{application.call_count}</td>
                          <td>
                            <Link
                              href={`/applications/${application.id}`}
                              className="btn btn-sm btn-ghost"
                            >
                              Open
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <div className="card-foot">
                {availableJobs.length === 0 ? (
                  <span className="text-sm muted">
                    {jobs.length === 0
                      ? "No open jobs yet. "
                      : "This candidate is already linked to every open job. "}
                    <Link href="/jobs/new">Create a job</Link>
                  </span>
                ) : (
                  <div className="row">
                    <select
                      className="select"
                      style={{ maxWidth: "320px" }}
                      value={selectedJobId}
                      onChange={(event) => setSelectedJobId(event.target.value)}
                      aria-label="Select a job to link"
                    >
                      <option value="">Select an open vacancy…</option>
                      {availableJobs.map((job) => (
                        <option key={job.id} value={job.id}>
                          {job.title}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={linkJob}
                      disabled={!selectedJobId || linking}
                    >
                      {linking ? <span className="spinner" /> : null}
                      Link to job
                    </button>
                  </div>
                )}
                {linkError ? <p className="error-text mt-1">{linkError}</p> : null}
              </div>
            </section>

            {/* ---------------- Details ---------------- */}
            <section className="card">
              <div className="card-head">
                <h2>Candidate details</h2>
              </div>
              <div className="card-body">
                <dl className="kv">
                  <dt>Phone</dt>
                  <dd>{candidate.phone_number}</dd>
                  <dt>Email</dt>
                  <dd>{candidate.email ?? "—"}</dd>
                  <dt>Location</dt>
                  <dd>{candidate.current_location ?? "—"}</dd>
                  <dt>Total experience</dt>
                  <dd>{formatYears(candidate.total_experience_years)}</dd>
                  <dt>Relevant experience</dt>
                  <dd>{formatYears(candidate.relevant_experience_years)}</dd>
                  <dt>Skills</dt>
                  <dd>
                    {candidate.skills.length === 0 ? (
                      "—"
                    ) : (
                      <span className="chip-list">
                        {candidate.skills.map((skill) => (
                          <span className="chip" key={skill}>
                            {skill}
                          </span>
                        ))}
                      </span>
                    )}
                  </dd>
                  <dt>Source</dt>
                  <dd className="muted">{candidate.candidate_source.replace(/_/g, " ")}</dd>
                  <dt>Created</dt>
                  <dd className="muted">{formatDate(candidate.created_at)}</dd>
                  <dt>Last updated</dt>
                  <dd className="muted">{formatDateTime(candidate.updated_at)}</dd>
                </dl>
              </div>
            </section>
          </div>

          {/* ---------------- Sidebar: consent ---------------- */}
          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem" }}>
                    <IconShield size={16} /> Permissions
                  </span>
                </h2>
              </div>
              <div className="card-body">
                <div className="stack-sm">
                  {PERMISSIONS.map((permission) => {
                    const value = candidate[permission.key];
                    return (
                      <div key={permission.key}>
                        <div className="row-between" style={{ marginBottom: "0.25rem" }}>
                          <span className="label">{permission.label}</span>
                          <Badge tone={permissionTone(value)}>{permissionLabel(value)}</Badge>
                        </div>
                        <select
                          className="select"
                          value={value}
                          onChange={(event) =>
                            changePermission(permission.key, event.target.value as PermissionStatus)
                          }
                          aria-label={permission.label}
                        >
                          <option value="unknown">Not recorded</option>
                          <option value="granted">Granted</option>
                          <option value="denied">Denied</option>
                        </select>
                        <div className="hint" style={{ marginTop: "0.2rem" }}>
                          {permission.note}
                        </div>
                      </div>
                    );
                  })}
                </div>

                {candidate.permission_notes ? (
                  <>
                    <div className="divider mt-2" />
                    <div className="text-sm muted mt-1">
                      <strong>Notes:</strong> {candidate.permission_notes}
                    </div>
                  </>
                ) : null}

                {candidate.permission_recorded_at ? (
                  <div className="hint mt-1">
                    Last recorded {formatDateTime(candidate.permission_recorded_at)}
                  </div>
                ) : (
                  <div className="hint mt-1">
                    No permission has been recorded yet. Calls are blocked until the
                    required permissions are explicitly granted.
                  </div>
                )}
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Call eligibility</h2>
              </div>
              <div className="card-body">
                {candidate.can_be_called ? (
                  <Alert tone="success" title="Eligible to be called">
                    All required permissions are granted and the candidate is not
                    marked Do Not Contact.
                  </Alert>
                ) : (
                  <Alert
                    tone="warning"
                    title="Cannot be called right now"
                    items={
                      candidate.call_block_reasons.length > 0
                        ? candidate.call_block_reasons
                        : ["Blocked by the backend consent checks."]
                    }
                  />
                )}
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Do Not Contact</h2>
              </div>
              <div className="card-body">
                {candidate.do_not_contact ? (
                  <>
                    <Alert tone="error">
                      Set on {formatDateTime(candidate.do_not_contact_set_at)}. All
                      calls are blocked.
                    </Alert>
                    <button
                      type="button"
                      className="btn mt-2"
                      onClick={() => toggleDnc(false)}
                      style={{ width: "100%" }}
                    >
                      Clear Do Not Contact
                    </button>
                  </>
                ) : showDncForm ? (
                  <>
                    <div className="field">
                      <label className="label" htmlFor="dnc-reason">
                        Reason
                      </label>
                      <textarea
                        id="dnc-reason"
                        className="textarea"
                        value={dncReason}
                        onChange={(event) => setDncReason(event.target.value)}
                        placeholder="Why is this candidate opting out?"
                      />
                    </div>
                    <div className="row mt-1">
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => toggleDnc(true)}
                      >
                        Confirm Do Not Contact
                      </button>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setShowDncForm(false)}
                      >
                        Cancel
                      </button>
                    </div>
                  </>
                ) : (
                  <>
                    <p className="text-sm muted">
                      Mark this candidate as opted out. Every screening call is then
                      refused by the backend.
                    </p>
                    <button
                      type="button"
                      className="btn btn-danger"
                      onClick={() => setShowDncForm(true)}
                      style={{ width: "100%" }}
                    >
                      Mark Do Not Contact
                    </button>
                  </>
                )}
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Start screening</h2>
              </div>
              <div className="card-body">
                <div className="mb-2">
                  <SimulatedBanner compact />
                </div>
                {candidate.applications.length === 0 ? (
                  <p className="text-sm muted">
                    Link this candidate to a job first — screening questions are
                    configured per vacancy.
                  </p>
                ) : candidate.can_be_called ? (
                  <Link
                    href={`/calls/new?applicationId=${candidate.applications[0].id}`}
                    className="btn btn-primary btn-lg"
                    style={{ width: "100%" }}
                  >
                    <IconPhone size={16} /> Open call console
                  </Link>
                ) : (
                  <button type="button" className="btn btn-lg" style={{ width: "100%" }} disabled>
                    Calling blocked
                  </button>
                )}
              </div>
            </section>
          </div>
        </div>
      </main>
    </>
  );
}
