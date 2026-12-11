"use client";

/** Application detail: status machine, notes, call history and call console link. */

import Link from "next/link";
import { useParams, usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconPhone } from "@/components/icons";
import {
  Alert,
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  SimulatedBanner,
} from "@/components/ui";
import { ApiError, applicationApi, callApi, candidateApi, systemApi } from "@/lib/api";
import { formatDateTime, formatDuration, statusTone, titleCase } from "@/lib/format";
import type {
  Application,
  Call,
  CandidateDetail,
  Metadata,
} from "@/lib/types";

export default function ApplicationDetailPage() {
  const params = useParams();
  const pathname = usePathname();
  const router = useRouter();
  const id = Number(params.id);

  const [application, setApplication] = useState<Application | null>(null);
  const [candidate, setCandidate] = useState<CandidateDetail | null>(null);
  const [calls, setCalls] = useState<Call[]>([]);
  const [metadata, setMetadata] = useState<Metadata | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [notes, setNotes] = useState("");
  const [savingNotes, setSavingNotes] = useState(false);
  const [nextStatus, setNextStatus] = useState("");
  const [statusReason, setStatusReason] = useState("");
  const [changingStatus, setChangingStatus] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    applicationApi
      .get(id)
      .then(async (applicationData) => {
        setApplication(applicationData);
        setNotes(applicationData.hr_notes ?? "");
        const [candidateData, callPage] = await Promise.all([
          candidateApi.get(applicationData.candidate_id),
          callApi.list({ application_id: id, limit: 50 }),
        ]);
        setCandidate(candidateData);
        setCalls(callPage.items);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the application."),
      )
      .finally(() => setLoading(false));
  }, [id]);

  useEffect(load, [load]);
  useEffect(() => {
    systemApi.metadata().then(setMetadata).catch(() => undefined);
  }, []);

  async function saveNotes() {
    setSavingNotes(true);
    setActionError(null);
    try {
      const updated = await applicationApi.updateNotes(id, notes);
      setApplication(updated);
      setMessage("HR notes saved.");
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to save notes.");
    } finally {
      setSavingNotes(false);
    }
  }

  async function changeStatus() {
    if (!nextStatus) return;
    setChangingStatus(true);
    setActionError(null);
    setMessage(null);
    try {
      const updated = await applicationApi.changeStatus(id, nextStatus, {
        reason: statusReason || undefined,
        set_do_not_contact: nextStatus === "do_not_contact",
      });
      setApplication(updated);
      setNextStatus("");
      setStatusReason("");
      setMessage(`Status moved to "${titleCase(updated.recruitment_status)}".`);
      load();
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError) {
        setActionError(err.message);
      } else {
        setActionError("Failed to change the status.");
      }
    } finally {
      setChangingStatus(false);
    }
  }

  if (loading) {
    return (
      <>
        <PageBar pathname={pathname} />
        <main className="content">
          <div className="card">
            <LoadingState label="Loading application…" rows={5} />
          </div>
        </main>
      </>
    );
  }

  if (error || !application) {
    return (
      <>
        <PageBar pathname={pathname} />
        <main className="content">
          <div className="card">
            <ErrorState message={error ?? "Application not found."} onRetry={load} />
          </div>
        </main>
      </>
    );
  }

  return (
    <>
      <PageBar
        pathname={pathname}
        detailLabel={`${application.candidate_name} → ${application.job_title}`}
        subtitle={`Application #${application.id} · ${application.call_count} call${
          application.call_count === 1 ? "" : "s"
        }`}
      />

      <main className="content">
        {message ? (
          <div className="mb-2">
            <Alert tone="success">{message}</Alert>
          </div>
        ) : null}
        {actionError ? (
          <div className="mb-2">
            <Alert tone="error" title="Action failed">
              {actionError}
            </Alert>
          </div>
        ) : null}

        <div className="split">
          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Call history</h2>
                <span className="text-sm muted">Simulated calls only</span>
              </div>
              {calls.length === 0 ? (
                <EmptyState
                  icon={<IconPhone size={28} />}
                  title="No calls yet"
                  text="Run a simulated screening call to capture a transcript and structured answers."
                  action={
                    candidate?.can_be_called ? (
                      <Link href={`/calls/new?applicationId=${id}`} className="btn btn-primary">
                        Start simulated call
                      </Link>
                    ) : (
                      <span className="text-sm muted">
                        Calling is currently blocked — check the candidate's permissions.
                      </span>
                    )
                  }
                />
              ) : (
                <div className="table-wrap">
                  <table className="data table-cards">
                    <thead>
                      <tr>
                        <th>Call</th>
                        <th>Status</th>
                        <th>Outcome</th>
                        <th className="numeric">Duration</th>
                        <th>Recording</th>
                        <th>Review</th>
                        <th>When</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {calls.map((call) => (
                        <tr key={call.id}>
                          <td className="mono text-sm" data-label="Call">#{call.id}</td>
                          <td data-label="Status">
                            <Badge
                              tone={call.call_status === "completed" ? "badge-green" : "badge-amber"}
                            >
                              {titleCase(call.call_status)}
                            </Badge>
                          </td>
                          <td className="muted text-sm" data-label="Outcome">
                            {call.call_outcome ? titleCase(call.call_outcome) : "—"}
                          </td>
                          <td className="numeric text-sm" data-label="Duration">
                            {formatDuration(call.duration_seconds)}
                          </td>
                          <td className="muted text-sm" data-label="Recording">{titleCase(call.recording_status)}</td>
                          <td className="muted text-sm" data-label="Review">
                            {titleCase(call.screening_review_state)}
                          </td>
                          <td className="muted nowrap text-sm" data-label="When">
                            {formatDateTime(call.created_at)}
                          </td>
                          <td data-label="">
                            <Link href={`/calls/${call.id}`} className="btn btn-sm btn-ghost">
                              Review
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <div className="card-foot">
                <SimulatedBanner compact />
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>HR notes</h2>
              </div>
              <div className="card-body">
                <textarea
                  className="textarea"
                  rows={4}
                  value={notes}
                  onChange={(event) => setNotes(event.target.value)}
                  placeholder="Internal notes about this application."
                />
                <div className="row mt-1" style={{ justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={saveNotes}
                    disabled={savingNotes}
                  >
                    {savingNotes ? <span className="spinner" /> : null}
                    Save notes
                  </button>
                </div>
              </div>
            </section>
          </div>

          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Current status</h2>
              </div>
              <div className="card-body">
                <Badge tone={statusTone(application.recruitment_status)}>
                  {titleCase(application.recruitment_status)}
                </Badge>
                {application.status_changed_at ? (
                  <div className="hint mt-1">
                    Changed {formatDateTime(application.status_changed_at)}
                  </div>
                ) : null}

                <div className="divider mt-2" />

                <div className="field mt-2">
                  <label className="label" htmlFor="next-status">
                    Move to
                  </label>
                  <select
                    id="next-status"
                    className="select"
                    value={nextStatus}
                    onChange={(event) => setNextStatus(event.target.value)}
                  >
                    <option value="">Select a new status…</option>
                    {(metadata?.recruitment_statuses ?? []).map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <span className="hint">
                    Only legal transitions are accepted. Moving to “Do not contact”
                    also sets the candidate-level block.
                  </span>
                </div>

                {nextStatus ? (
                  <div className="field mt-1">
                    <label className="label" htmlFor="status-reason">
                      Reason (optional)
                    </label>
                    <input
                      id="status-reason"
                      className="input"
                      value={statusReason}
                      onChange={(event) => setStatusReason(event.target.value)}
                    />
                  </div>
                ) : null}

                <button
                  type="button"
                  className="btn btn-primary mt-2"
                  style={{ width: "100%" }}
                  onClick={changeStatus}
                  disabled={!nextStatus || changingStatus}
                >
                  {changingStatus ? <span className="spinner" /> : null}
                  Update status
                </button>
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Candidate</h2>
              </div>
              <div className="card-body">
                <dl className="kv">
                  <dt>Name</dt>
                  <dd>
                    <Link href={`/candidates/${application.candidate_id}`}>
                      {application.candidate_name}
                    </Link>
                  </dd>
                  <dt>Phone</dt>
                  <dd>{application.candidate_phone}</dd>
                  <dt>Can be called</dt>
                  <dd>
                    {candidate?.can_be_called ? (
                      <Badge tone="badge-green">Yes</Badge>
                    ) : (
                      <Badge tone="badge-red">No</Badge>
                    )}
                  </dd>
                </dl>

                {candidate && !candidate.can_be_called ? (
                  <div className="mt-2">
                    <Alert
                      tone="warning"
                      title="Blocked reasons"
                      items={candidate.call_block_reasons}
                    />
                  </div>
                ) : null}

                {candidate?.can_be_called ? (
                  <Link
                    href={`/calls/new?applicationId=${id}`}
                    className="btn btn-primary btn-lg mt-2"
                    style={{ width: "100%" }}
                  >
                    <IconPhone size={16} /> Start simulated call
                  </Link>
                ) : null}
              </div>
            </section>
          </div>
        </div>
      </main>
    </>
  );
}
