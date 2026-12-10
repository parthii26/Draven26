"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { IconPipeline } from "@/components/icons";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  PageHead,
  Pagination,
} from "@/components/ui";
import { ApiError, applicationApi, jobApi } from "@/lib/api";
import { formatDate, statusTone, titleCase } from "@/lib/format";
import type { Application, Job, Metadata } from "@/lib/types";
import { systemApi } from "@/lib/api";

const PAGE_SIZE = 50;

function ApplicationsView() {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const [items, setItems] = useState<Application[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [metadata, setMetadata] = useState<Metadata | null>(null);
  const [jobFilter, setJobFilter] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<string>(searchParams.get("status") ?? "");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    jobApi.list({ limit: 200 }).then((page) => setJobs(page.items)).catch(() => undefined);
    systemApi.metadata().then(setMetadata).catch(() => undefined);
  }, []);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    applicationApi
      .list({
        job_id: jobFilter ? Number(jobFilter) : undefined,
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      })
      .then((page) => {
        setItems(page.items);
        setTotal(page.total);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load applications."),
      )
      .finally(() => setLoading(false));
  }, [jobFilter, statusFilter, offset]);

  useEffect(load, [load]);

  return (
    <>
      <PageBar pathname={pathname} subtitle={`${total} tracked`} />

      <main className="content">
        <PageHead
          title="Applications"
          subtitle="Every candidate–vacancy link and its recruitment status."
        />

        <div className="card mb-2">
          <div className="card-body tight">
            <div className="row">
              <select
                className="select"
                style={{ maxWidth: "260px" }}
                value={jobFilter}
                onChange={(event) => {
                  setJobFilter(event.target.value);
                  setOffset(0);
                }}
                aria-label="Filter by job"
              >
                <option value="">All jobs</option>
                {jobs.map((job) => (
                  <option key={job.id} value={job.id}>
                    {job.title}
                  </option>
                ))}
              </select>

              <select
                className="select"
                style={{ maxWidth: "220px" }}
                value={statusFilter}
                onChange={(event) => {
                  setStatusFilter(event.target.value);
                  setOffset(0);
                }}
                aria-label="Filter by status"
              >
                <option value="">All statuses</option>
                {(metadata?.recruitment_statuses ?? []).map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>

              {(jobFilter || statusFilter) && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setJobFilter("");
                    setStatusFilter("");
                    setOffset(0);
                  }}
                >
                  Clear filters
                </button>
              )}
            </div>
          </div>
        </div>

        <div className="card">
          {loading ? (
            <LoadingState label="Loading applications…" />
          ) : error ? (
            <ErrorState message={error} onRetry={load} />
          ) : items.length === 0 ? (
            <EmptyState
              icon={<IconPipeline size={28} />}
              title="No applications"
              text="Link a candidate to a job from the candidate detail page to start tracking."
              action={
                <Link href="/candidates" className="btn btn-primary">
                  Go to candidates
                </Link>
              }
            />
          ) : (
            <>
              <div className="table-wrap">
                <table className="data table-cards">
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Job</th>
                      <th>Status</th>
                      <th>Review state</th>
                      <th className="numeric">Calls</th>
                      <th>Last call</th>
                      <th>Updated</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((application) => (
                      <tr key={application.id}>
                        <td data-label="Candidate">
                          <Link
                            href={`/candidates/${application.candidate_id}`}
                            className="cell-primary row-link"
                          >
                            {application.candidate_name}
                          </Link>
                          <div className="cell-sub">{application.candidate_phone}</div>
                        </td>
                        <td className="muted text-sm" data-label="Job">{application.job_title}</td>
                        <td data-label="Status">
                          <Badge tone={statusTone(application.recruitment_status)}>
                            {titleCase(application.recruitment_status)}
                          </Badge>
                        </td>
                        <td className="muted text-sm" data-label="Review state">
                          {titleCase(application.screening_review_state)}
                        </td>
                        <td className="numeric text-sm" data-label="Calls">{application.call_count}</td>
                        <td className="muted text-sm" data-label="Last call">
                          {application.last_call_status ? (
                            titleCase(application.last_call_status)
                          ) : (
                            <span className="muted">No calls</span>
                          )}
                        </td>
                        <td className="muted nowrap text-sm" data-label="Updated">
                          {formatDate(application.updated_at)}
                        </td>
                        <td data-label="">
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
              <Pagination total={total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
            </>
          )}
        </div>
      </main>
    </>
  );
}

/**
 * `useSearchParams()` requires a Suspense boundary during static prerendering.
 * The view reads `?status=` from the URL, so it is isolated behind one here and
 * the whole route can still be statically generated.
 */
export default function ApplicationsPage() {
  return (
    <Suspense
      fallback={
        <main className="content">
          <div className="card">
            <LoadingState label="Loading applications…" />
          </div>
        </main>
      }
    >
      <ApplicationsView />
    </Suspense>
  );
}
