"use client";

/** Candidate list with search, consent filters and export. */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconDownload, IconSearch, IconUpload, IconUsers } from "@/components/icons";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  PageHead,
  Pagination,
} from "@/components/ui";
import { ApiError, candidateApi } from "@/lib/api";
import { formatDate, formatYears, permissionLabel, permissionTone } from "@/lib/format";
import type { CandidateListItem } from "@/lib/types";

const PAGE_SIZE = 25;

export default function CandidatesPage() {
  const pathname = usePathname();
  const [items, setItems] = useState<CandidateListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [dncOnly, setDncOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    candidateApi
      .list({
        search: appliedSearch || undefined,
        do_not_contact: dncOnly || undefined,
        limit: PAGE_SIZE,
        offset,
      })
      .then((page) => {
        setItems(page.items);
        setTotal(page.total);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load candidates."),
      )
      .finally(() => setLoading(false));
  }, [appliedSearch, dncOnly, offset]);

  useEffect(load, [load]);

  function submitSearch(event: React.FormEvent) {
    event.preventDefault();
    setOffset(0);
    setAppliedSearch(search.trim());
  }

  return (
    <>
      <PageBar
        pathname={pathname}
        subtitle={`${total} in the database`}
        actions={
          <a href={candidateApi.exportUrl} className="btn btn-sm" download>
            <IconDownload size={15} /> Export
          </a>
        }
      />

      <main className="content">
        <PageHead
          title="Candidates"
          subtitle="Every candidate, their consent status and call eligibility."
          actions={
            <>
              <Link href="/import" className="btn">
                <IconUpload size={15} /> Import
              </Link>
              <Link href="/candidates/new" className="btn btn-primary">
                Add candidate
              </Link>
            </>
          }
        />

        <div className="card mb-2">
          <div className="card-body tight">
            <form onSubmit={submitSearch} className="row" style={{ gap: "0.6rem" }}>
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
                  placeholder="Search by name, phone, email or location"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  aria-label="Search candidates"
                />
              </div>
              <label className="checkbox-row" style={{ alignItems: "center", whiteSpace: "nowrap" }}>
                <input
                  type="checkbox"
                  checked={dncOnly}
                  onChange={(event) => {
                    setDncOnly(event.target.checked);
                    setOffset(0);
                  }}
                />
                <span>Do Not Contact only</span>
              </label>
              <button type="submit" className="btn btn-primary">
                Search
              </button>
              {(appliedSearch || dncOnly) && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setSearch("");
                    setAppliedSearch("");
                    setDncOnly(false);
                    setOffset(0);
                  }}
                >
                  Clear
                </button>
              )}
            </form>
          </div>
        </div>

        <div className="card">
          {loading ? (
            <LoadingState label="Loading candidates…" />
          ) : error ? (
            <ErrorState message={error} onRetry={load} />
          ) : items.length === 0 ? (
            <EmptyState
              icon={<IconUsers size={28} />}
              title={appliedSearch || dncOnly ? "No candidates match" : "No candidates yet"}
              text={
                appliedSearch || dncOnly
                  ? "Try a different search term or clear the filters."
                  : "Add your first candidate manually, or import a list from Excel."
              }
              action={
                appliedSearch || dncOnly ? (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setSearch("");
                      setAppliedSearch("");
                      setDncOnly(false);
                    }}
                  >
                    Clear filters
                  </button>
                ) : (
                  <Link href="/candidates/new" className="btn btn-primary">
                    Add candidate
                  </Link>
                )
              }
            />
          ) : (
            <>
              <div className="table-wrap">
                <table className="data table-cards">
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Contact</th>
                      <th>Location</th>
                      <th className="numeric">Experience</th>
                      <th>Contact permission</th>
                      <th>Recording</th>
                      <th>Applications</th>
                      <th>Added</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((candidate) => (
                      <tr key={candidate.id}>
                        <td data-label="Candidate">
                          <Link href={`/candidates/${candidate.id}`} className="row-link">
                            <div className="cell-primary">{candidate.full_name}</div>
                            <div className="cell-sub">
                              #{candidate.id}
                              {candidate.do_not_contact ? (
                                <>
                                  {" · "}
                                  <span style={{ color: "var(--red-600)", fontWeight: 600 }}>
                                    Do Not Contact
                                  </span>
                                </>
                              ) : null}
                            </div>
                          </Link>
                        </td>
                        <td data-label="Contact">
                          <div className="text-sm">{candidate.phone_number}</div>
                          <div className="cell-sub">{candidate.email ?? "No email"}</div>
                        </td>
                        <td className="muted text-sm" data-label="Location">{candidate.current_location ?? "—"}</td>
                        <td className="numeric text-sm" data-label="Experience">
                          {formatYears(candidate.total_experience_years)}
                        </td>
                        <td data-label="Contact permission">
                          <Badge tone={permissionTone(candidate.contact_permission)}>
                            {permissionLabel(candidate.contact_permission)}
                          </Badge>
                        </td>
                        <td data-label="Recording">
                          <Badge tone={permissionTone(candidate.recording_permission)}>
                            {permissionLabel(candidate.recording_permission)}
                          </Badge>
                        </td>
                        <td className="numeric text-sm" data-label="Applications">{candidate.application_count}</td>
                        <td className="muted nowrap text-sm" data-label="Added">{formatDate(candidate.created_at)}</td>
                        <td data-label="">
                          <Link
                            href={`/candidates/${candidate.id}`}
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
              <Pagination
                total={total}
                limit={PAGE_SIZE}
                offset={offset}
                onChange={setOffset}
              />
            </>
          )}
        </div>
      </main>
    </>
  );
}
