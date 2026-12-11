/** Display formatting helpers. */

import type { RecruitmentStatus } from "./types";

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return remainder ? `${minutes}m ${remainder}s` : `${minutes}m`;
}

export function formatYears(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${value % 1 === 0 ? value.toFixed(0) : value.toFixed(1)} yrs`;
}

export function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${Math.round(value * 100)}%`;
}

export function titleCase(value: string): string {
  return value
    .replace(/_/g, " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

/** Map a recruitment status to a badge colour token. */
export function statusTone(status: RecruitmentStatus | string): string {
  switch (status) {
    case "new":
      return "badge-neutral";
    case "call_scheduled":
    case "calling":
      return "badge-blue";
    case "no_answer":
    case "busy":
    case "call_back_requested":
      return "badge-amber";
    case "call_failed":
      return "badge-red";
    case "screening_completed":
      return "badge-teal";
    case "hr_review_pending":
      return "badge-purple";
    case "shortlisted":
      return "badge-green";
    case "rejected":
      return "badge-red";
    case "not_interested":
      return "badge-amber";
    case "do_not_contact":
      return "badge-red";
    default:
      return "badge-neutral";
  }
}

export function permissionTone(permission: string): string {
  switch (permission) {
    case "granted":
      return "badge-green";
    case "denied":
      return "badge-red";
    default:
      return "badge-amber";
  }
}

export function permissionLabel(permission: string): string {
  switch (permission) {
    case "granted":
      return "Granted";
    case "denied":
      return "Denied";
    default:
      return "Not recorded";
  }
}

export function speakerLabel(speaker: string): string {
  switch (speaker) {
    case "ai_agent":
      return "AI agent";
    case "candidate":
      return "Candidate";
    default:
      return "System";
  }
}

export function speakerInitials(speaker: string): string {
  switch (speaker) {
    case "ai_agent":
      return "AI";
    case "candidate":
      return "C";
    default:
      return "S";
  }
}

export function turnClass(speaker: string): string {
  if (speaker === "ai_agent") return "turn turn-ai";
  if (speaker === "candidate") return "turn turn-candidate";
  return "turn turn-system";
}
