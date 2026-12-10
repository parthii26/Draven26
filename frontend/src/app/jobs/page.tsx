"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconBriefcase, IconSearch } from "@/components/icons";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  PageHead,
  Pagination,
} from "@/components/ui";
import { ApiError, jobApi } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Job } from "@/lib/types";

const JOB_STATUS_TONES: Record<string, string> = {
  draft: "badge-neutral",
  open: "badge-green",
  on_hold: "badge-amber",
  closed: "badge-neutral",
};

const PAGE_SIZE = 25;

export default function JobsPage() {
  const pathname = usePathname();
  const [items, setItems] = useState<Job[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    jobApi
      .list({
        search: appliedSearch || undefined,
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      })
      .then((page) => {
        setItems(page.items);
        setTotal(page.total);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load jobs."),
      )
      .finally(() => setLoading(false));
  }, [appliedSearch, statusFilter, offset]);

  useEffect(load, [load]);

  return (
    <>
      <PageBar pathname={pathname} subtitle={`${total} vacancies`} />

      <main className="content">
        <PageHead
          title="Jobs"
          subtitle="Each vacancy has its own configurable screening questions."
          actions={
            <Link href="/jobs/new" className="btn btn-primary">
              Create job
            </Link>
          }
        />

        <div className="card mb-2">
          <div className="card-body tight">
            <form
              className="row"
              onSubmit={(event) => {
                event.preventDefault();
                setOffset(0);
                setAppliedSearch(search.trim());
              }}
            >
              <div className="grow" style={{ position: "relative", minWidth: "220px" }}>
                <span
                  style={{
                    position: "absolute",
                    left: "0.6rem",
                    top: "50%",
                    transform: "translateY(-50%)",
                    color: "var(--text-muted)",
                    display: "flex",
                  }}
                >
                  <IconSearch size={15} />
                </span>
                <input
                  className="input"
                  style={{ paddingLeft: "2rem" }}
                  placeholder="Search by title, department or location"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  aria-label="Search jobs"
                />
              </div>
              <select
                className="select"
                style={{ maxWidth: "180px" }}
                value={statusFilter}
                onChange={(event) => {
                  setStatusFilter(event.target.value);
                  setOffset(0);
                }}
                aria-label="Filter by status"
              >
                <option value="">All statuses</option>
                <option value="draft">Draft</option>
                <option value="open">Open</option>
                <option value="on_hold">On hold</option>
                <option value="closed">Closed</option>
              </select>
              <button type="submit" className="btn btn-primary">
                Search
              </button>
            </form>
          </div>
        </div>

        <div className="card">
          {loading ? (
            <LoadingState label="Loading jobs…" />
          ) : error ? (
            <ErrorState message={error} onRetry={load} />
          ) : items.length === 0 ? (
            <EmptyState
              icon={<IconBriefcase size={28} />}
              title={appliedSearch || statusFilter ? "No jobs match" : "No job vacancies yet"}
              text={
                appliedSearch || statusFilter
                  ? "Try a different search or clear the filter."
                  : "Create a vacancy to define its screening questions."
              }
              action={
                <Link href="/jobs/new" className="btn btn-primary">
                  Create job
                </Link>
              }
            />
          ) : (
            <>
              <div className="table-wrap">
                <table className="data table-cards">
                  <thead>
                    <tr>
                      <th>Job title</th>
                      <th>Department</th>
                      <th>Location</th>
                      <th>Type</th>
                      <th className="numeric">Experience</th>
                      <th className="numeric">Questions</th>
                      <th className="numeric">Applicants</th>
                      <th>Status</th>
                      <th>Created</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((job) => (
                      <tr key={job.id}>
                        <td data-label="Job title">
                          <Link href={`/jobs/${job.id}`} className="row-link">
                            <div className="cell-primary">{job.title}</div>
                            <div className="cell-sub">#{job.id}</div>
                          </Link>
                        </td>
                        <td className="muted text-sm" data-label="Department">{job.department ?? "—"}</td>
                        <td className="muted text-sm" data-label="Location">{job.location ?? "—"}</td>
                        <td className="muted text-sm" data-label="Type">
                          {job.employment_type.replace(/_/g, " ")}
                        </td>
                        <td className="numeric text-sm" data-label="Experience">
                          {job.required_experience_years ?? "—"}
                        </td>
                        <td className="numeric text-sm" data-label="Questions">
                          {job.active_question_count}/{job.question_count}
                        </td>
                        <td className="numeric text-sm" data-label="Applicants">{job.application_count}</td>
                        <td data-label="Status">
                          <Badge tone={JOB_STATUS_TONES[job.status] ?? "badge-neutral"}>
                            {job.status.replace(/_/g, " ")}
                          </Badge>
                        </td>
                        <td className="muted nowrap text-sm" data-label="Created">{formatDate(job.created_at)}</td>
                        <td data-label="">
                          <Link href={`/jobs/${job.id}`} className="btn btn-sm btn-ghost">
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
