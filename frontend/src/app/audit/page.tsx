"use client";

/** Append-only audit history. */

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconHistory } from "@/components/icons";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  PageBar,
  PageHead,
  Pagination,
} from "@/components/ui";
import { ApiError, auditApi } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { AuditEvent } from "@/lib/types";

const PAGE_SIZE = 50;

const ENTITY_TONES: Record<string, string> = {
  candidate: "badge-blue",
  job: "badge-teal",
  application: "badge-purple",
  call: "badge-amber",
  screening_answer: "badge-green",
  screening_question: "badge-neutral",
};

function renderChange(summary: Record<string, unknown>): string {
  const entries = Object.entries(summary ?? {});
  if (entries.length === 0) return "—";
  return entries
    .map(([field, value]) => {
      const change = value as { from?: unknown; to?: unknown } | null;
      if (change && typeof change === "object" && "to" in change) {
        const from = change.from === null || change.from === undefined ? "∅" : String(change.from);
        const to = change.to === null || change.to === undefined ? "∅" : String(change.to);
        return `${field}: ${from} → ${to}`;
      }
      return `${field}: ${String(value)}`;
    })
    .join(" · ");
}

export default function AuditPage() {
  const pathname = usePathname();
  const [items, setItems] = useState<AuditEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [entityFilter, setEntityFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    auditApi
      .list({
        entity_type: entityFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      })
      .then((page) => {
        setItems(page.items);
        setTotal(page.total);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the audit trail."),
      )
      .finally(() => setLoading(false));
  }, [entityFilter, offset]);

  useEffect(load, [load]);

  return (
    <>
      <PageBar pathname={pathname} subtitle={`${total} events recorded`} />

      <main className="content">
        <PageHead
          title="Audit & consent"
          subtitle="Append-only record of every material change, newest first."
        />

        <div className="card mb-2">
          <div className="card-body tight">
            <div className="row">
              <select
                className="select"
                style={{ maxWidth: "220px" }}
                value={entityFilter}
                onChange={(event) => {
                  setEntityFilter(event.target.value);
                  setOffset(0);
                }}
                aria-label="Filter by entity type"
              >
                <option value="">All entity types</option>
                <option value="candidate">Candidate</option>
                <option value="job">Job</option>
                <option value="screening_question">Screening question</option>
                <option value="application">Application</option>
                <option value="call">Call</option>
                <option value="screening_answer">Screening answer</option>
              </select>
              {entityFilter ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setEntityFilter("");
                    setOffset(0);
                  }}
                >
                  Clear
                </button>
              ) : null}
            </div>
          </div>
        </div>

        <div className="card">
          {loading ? (
            <LoadingState label="Loading audit events…" rows={6} />
          ) : error ? (
            <ErrorState message={error} onRetry={load} />
          ) : items.length === 0 ? (
            <EmptyState
              icon={<IconHistory size={28} />}
              title="No audit events"
              text="Events appear here as soon as you create candidates, jobs or run calls."
            />
          ) : (
            <>
              <div className="table-wrap">
                <table className="data table-cards">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Entity</th>
                      <th>Action</th>
                      <th>Change</th>
                      <th>Actor</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((event) => (
                      <tr key={event.id}>
                        <td className="muted nowrap text-sm" data-label="When">
                          {formatDateTime(event.timestamp)}
                        </td>
                        <td data-label="Entity">
                          <Badge tone={ENTITY_TONES[event.entity_type] ?? "badge-neutral"}>
                            {event.entity_type.replace(/_/g, " ")}
                          </Badge>
                          <div className="cell-sub">
                            {event.entity_label ?? `#${event.entity_id}`}
                          </div>
                        </td>
                        <td className="mono text-sm" data-label="Action">{event.action}</td>
                        <td className="text-sm muted" style={{ maxWidth: "460px" }} data-label="Change">
                          {renderChange(event.change_summary)}
                        </td>
                        <td className="text-sm muted" data-label="Actor">{event.actor}</td>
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
