"use client";

/** Dashboard overview. Every figure comes from the backend aggregate endpoint. */

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { IconUsers } from "@/components/icons";
import {
  Alert,
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageHead,
  SimulatedBanner,
} from "@/components/ui";
import { ApiError, systemApi } from "@/lib/api";
import { formatDateTime, formatDuration, statusTone, titleCase } from "@/lib/format";
import type { DashboardData } from "@/lib/types";

export default function DashboardPage() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    systemApi
      .dashboard()
      .then(setData)
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the dashboard."),
      )
      .finally(() => setLoading(false));
  }, []);

  useEffect(load, [load]);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Dashboard</div>
          <div className="topbar-sub">Recruitment overview</div>
        </div>
        <div className="topbar-actions">
          <button type="button" className="btn btn-sm" onClick={load} disabled={loading}>
            Refresh
          </button>
        </div>
      </div>

      <main className="content">
        <PageHead
          title="Recruitment overview"
          subtitle="Live figures calculated from the Draven database."
          actions={
            <>
              <Link href="/candidates/new" className="btn btn-primary">
                Add candidate
              </Link>
              <Link href="/jobs/new" className="btn">
                Create job
              </Link>
            </>
          }
        />

        <SimulatedBanner />

        <div style={{ height: "1.25rem" }} />

        {loading && !data ? (
          <div className="card">
            <LoadingState label="Loading dashboard…" rows={6} />
          </div>
        ) : error ? (
          <div className="card">
            <ErrorState message={error} onRetry={load} />
          </div>
        ) : data ? (
          <>
            <div className="stat-grid">
              <Link href="/candidates" className="stat-link">
                <div className="stat">
                  <div className="stat-label">Total candidates</div>
                  <div className="stat-value">{data.total_candidates}</div>
                  <div className="stat-hint">{data.total_applications} applications</div>
                </div>
              </Link>

              <Link href="/jobs" className="stat-link">
                <div className="stat tone-teal">
                  <div className="stat-label">Active jobs</div>
                  <div className="stat-value">{data.active_jobs}</div>
                  <div className="stat-hint">{data.total_jobs} total vacancies</div>
                </div>
              </Link>

              <div className="stat tone-purple">
                <div className="stat-label">Calls completed</div>
                <div className="stat-value">{data.calls_completed}</div>
                <div className="stat-hint">Simulated only · {data.total_calls} total</div>
              </div>

              <div className="stat tone-green">
                <div className="stat-label">Screening completed</div>
                <div className="stat-value">{data.screening_completed}</div>
                <div className="stat-hint">Candidates screened</div>
              </div>

              <Link href="/applications?status=hr_review_pending" className="stat-link">
                <div className="stat tone-amber">
                  <div className="stat-label">HR reviews pending</div>
                  <div className="stat-value">{data.hr_reviews_pending}</div>
                  <div className="stat-hint">Awaiting your review</div>
                </div>
              </Link>

              <Link href="/applications" className="stat-link">
                <div className="stat">
                  <div className="stat-label">Needs follow-up</div>
                  <div className="stat-value">{data.needs_follow_up}</div>
                  <div className="stat-hint">New, scheduled, or unanswered</div>
                </div>
              </Link>
            </div>

            {(data.blocked_by_consent > 0 || data.do_not_contact_count > 0) && (
              <div className="mb-2">
                <Alert tone="warning" title="Candidates who cannot be called">
                  <div>
                    <strong>{data.blocked_by_consent}</strong> have no contact
                    permission recorded or have declined, and{" "}
                    <strong>{data.do_not_contact_count}</strong> are marked Do Not
                    Contact. Both groups are blocked by the backend before any call
                    can start.
                  </div>
                </Alert>
              </div>
            )}

            <div className="stack">
              <section className="card">
                <div className="card-head">
                  <h2>Status breakdown</h2>
                  <span className="text-sm muted">Across all applications</span>
                </div>
                <div className="card-body">
                  {data.total_applications === 0 ? (
                    <div className="muted text-sm">
                      No applications yet. Link a candidate to a job from the
                      candidate detail page.
                    </div>
                  ) : (
                    <div className="stack-sm">
                      {data.status_breakdown.map((row) => {
                        const percent =
                          data.total_applications > 0
                            ? (row.count / data.total_applications) * 100
                            : 0;
                        return (
                          <div key={row.status} className="row" style={{ gap: "0.75rem" }}>
                            <div style={{ flex: "0 0 158px" }}>
                              <Badge tone={statusTone(row.status)}>{row.label}</Badge>
                            </div>
                            <div className="progress grow">
                              <div className="progress-bar" style={{ width: `${percent}%` }} />
                            </div>
                            <div
                              className="text-sm mono text-right"
                              style={{ flex: "0 0 34px" }}
                            >
                              {row.count}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </section>

              <section className="card">
                <div className="card-head">
                  <h2>Recent simulated calls</h2>
                  <Link href="/applications" className="btn btn-sm btn-ghost">
                    View applications →
                  </Link>
                </div>
                {data.recent_calls.length === 0 ? (
                  <EmptyState
                    icon={<IconUsers size={28} />}
                    title="No calls yet"
                    text="Open a candidate with an application to start a simulated screening call."
                    action={
                      <Link href="/candidates" className="btn btn-primary">
                        Go to candidates
                      </Link>
                    }
                  />
                ) : (
                  <div className="table-wrap">
                    <table className="data">
                      <thead>
                        <tr>
                          <th>Candidate</th>
                          <th>Job</th>
                          <th>Status</th>
                          <th>Outcome</th>
                          <th className="numeric">Duration</th>
                          <th>Recording</th>
                          <th>When</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {data.recent_calls.map((call) => (
                          <tr key={call.call_id}>
                            <td>
                              <div className="cell-primary">{call.candidate_name ?? "—"}</div>
                            </td>
                            <td className="muted">{call.job_title ?? "—"}</td>
                            <td>
                              <Badge
                                tone={
                                  call.call_status === "completed"
                                    ? "badge-green"
                                    : "badge-amber"
                                }
                              >
                                {titleCase(call.call_status)}
                              </Badge>
                            </td>
                            <td className="muted">
                              {call.call_outcome ? titleCase(call.call_outcome) : "—"}
                            </td>
                            <td className="numeric">{formatDuration(call.duration_seconds)}</td>
                            <td>
                              <Badge
                                tone={
                                  call.recording_status === "available"
                                    ? "badge-blue"
                                    : "badge-neutral"
                                }
                              >
                                {titleCase(call.recording_status)}
                              </Badge>
                            </td>
                            <td className="muted nowrap text-sm">
                              {formatDateTime(call.created_at)}
                            </td>
                            <td>
                              <Link href={`/calls/${call.call_id}`} className="btn btn-sm btn-ghost">
                                Review
                              </Link>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>

            {data.total_candidates === 0 ? (
              <div className="card mt-2">
                <EmptyState
                  title="Start by adding a candidate"
                  text="Add a candidate manually, import a list from Excel, then create a job and its screening questions."
                  action={
                    <div className="row" style={{ justifyContent: "center" }}>
                      <Link href="/candidates/new" className="btn btn-primary">
                        Add candidate
                      </Link>
                      <Link href="/import" className="btn">
                        Import from Excel
                      </Link>
                    </div>
                  }
                />
              </div>
            ) : null}
          </>
        ) : null}
      </main>
    </>
  );
}
