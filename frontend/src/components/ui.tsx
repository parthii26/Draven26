"use client";

/**
 * Shared presentational components: shell chrome, states, alerts, badges,
 * dialogs, toasts and pagination.
 *
 * These are deliberately dependency-free: no component library, no icon
 * package, no CSS framework. Behaviour that needs state (modal, toast) lives
 * in its own client component so server components can still render the rest.
 */

import Link from "next/link";
import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";

import { IconAlert, IconCheck, IconInfo, IconSearch, IconX } from "./icons";

/* ------------------------------------------------------------------ */
/* Breadcrumbs                                                         */
/* ------------------------------------------------------------------ */
export interface Crumb {
  label: string;
  href?: string;
}

export function Breadcrumbs({ items }: { items: Crumb[] }) {
  if (items.length === 0) return null;
  return (
    <nav aria-label="Breadcrumb">
      <ol className="crumbs">
        {items.map((item, index) => {
          const last = index === items.length - 1;
          return (
            <li key={`${item.label}-${index}`} className="crumb">
              {index > 0 ? (
                <span className="crumb-sep" aria-hidden>
                  /
                </span>
              ) : null}
              {item.href && !last ? (
                <Link href={item.href} className="crumb-link">
                  {item.label}
                </Link>
              ) : (
                <span
                  className="crumb-current"
                  aria-current={last ? "page" : undefined}
                >
                  {item.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/* ------------------------------------------------------------------ */
/* States                                                              */
/* ------------------------------------------------------------------ */
export function LoadingState({
  label = "Loading…",
  rows = 4,
}: {
  label?: string;
  rows?: number;
}) {
  return (
    <div className="card-body" role="status" aria-live="polite" aria-label={label}>
      <div className="skeleton skeleton-row" style={{ width: "38%", height: 18 }} />
      {Array.from({ length: rows }).map((_, index) => (
        <div
          key={index}
          className="skeleton skeleton-row"
          style={{ width: `${100 - index * 9}%` }}
        />
      ))}
      <span className="sr-only">{label}</span>
    </div>
  );
}

/** Skeleton shaped like a table, so the layout does not jump on load. */
export function TableSkeleton({
  rows = 6,
  columns = 5,
  label = "Loading…",
}: {
  rows?: number;
  columns?: number;
  label?: string;
}) {
  return (
    <div className="card-body" role="status" aria-live="polite" aria-label={label}>
      <div className="skeleton" style={{ height: 30, marginBottom: "0.5rem" }} />
      {Array.from({ length: rows }).map((_, rowIndex) => (
        <div
          key={rowIndex}
          style={{
            display: "grid",
            gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
            gap: "1rem",
            marginBottom: "0.55rem",
          }}
        >
          {Array.from({ length: columns }).map((__, columnIndex) => (
            <div
              key={columnIndex}
              className="skeleton"
              style={{ height: 14, width: columnIndex === 0 ? "80%" : "60%" }}
            />
          ))}
        </div>
      ))}
      <span className="sr-only">{label}</span>
    </div>
  );
}

export function EmptyState({
  title,
  text,
  action,
  icon = <IconSearch size={22} />,
}: {
  title: string;
  text?: string;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="state">
      <div className="state-icon" aria-hidden>
        {icon}
      </div>
      <div className="state-title">{title}</div>
      {text ? <p className="state-text">{text}</p> : null}
      {action}
    </div>
  );
}

export function ErrorState({
  title = "Something went wrong",
  message,
  onRetry,
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="state" role="alert">
      <div
        className="state-icon"
        aria-hidden
        style={{ color: "var(--red-700)", background: "var(--red-100)", borderColor: "var(--red-200)" }}
      >
        <IconAlert size={22} />
      </div>
      <div className="state-title">{title}</div>
      <p className="state-text">{message}</p>
      {onRetry ? (
        <button type="button" className="btn" onClick={onRetry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Alerts                                                              */
/* ------------------------------------------------------------------ */
type AlertTone = "info" | "success" | "warning" | "error";

const ALERT_ICONS: Record<AlertTone, ReactNode> = {
  info: <IconInfo size={16} />,
  success: <IconCheck size={16} />,
  warning: <IconAlert size={16} />,
  error: <IconX size={16} />,
};

export function Alert({
  tone = "info",
  title,
  children,
  items,
}: {
  tone?: AlertTone;
  title?: string;
  children?: ReactNode;
  items?: string[];
}) {
  return (
    <div className={`alert alert-${tone}`} role={tone === "error" ? "alert" : "status"}>
      <span className="alert-icon" aria-hidden>
        {ALERT_ICONS[tone]}
      </span>
      <div className="alert-body">
        {title ? <div className="alert-title">{title}</div> : null}
        {children}
        {items && items.length > 0 ? (
          <ul>
            {items.map((item, index) => (
              <li key={index}>{item}</li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

/** Permanent, unmissable marker for anything produced by the mock engine. */
export function SimulatedBanner({ compact = false }: { compact?: boolean }) {
  return (
    <div className="sim-banner" role="note">
      <IconAlert size={16} />
      <span>
        <strong>SIMULATION MODE</strong>
        {compact
          ? " — no real telephone call occurred."
          : " — this screening call was generated by Draven's local mock engine. No telephone call was placed and no audio was captured."}
      </span>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Badges                                                              */
/* ------------------------------------------------------------------ */
export function Badge({
  tone = "badge-neutral",
  children,
  dot = false,
}: {
  tone?: string;
  children: ReactNode;
  dot?: boolean;
}) {
  return (
    <span className={`badge ${tone}`}>
      {dot ? <span className="badge-dot" aria-hidden /> : null}
      {children}
    </span>
  );
}

/* ------------------------------------------------------------------ */
/* Pagination                                                          */
/* ------------------------------------------------------------------ */
export function Pagination({
  total,
  limit,
  offset,
  onChange,
}: {
  total: number;
  limit: number;
  offset: number;
  onChange: (nextOffset: number) => void;
}) {
  if (total === 0) return null;
  const from = offset + 1;
  const to = Math.min(offset + limit, total);
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));

  return (
    <div className="pagination">
      <span>
        Showing <strong>{from}</strong>–<strong>{to}</strong> of{" "}
        <strong>{total}</strong>
        <span className="muted">
          {" "}
          · page {page} of {pages}
        </span>
      </span>
      <div className="row">
        <button
          type="button"
          className="btn btn-sm"
          disabled={offset === 0}
          onClick={() => onChange(Math.max(0, offset - limit))}
        >
          Previous
        </button>
        <button
          type="button"
          className="btn btn-sm"
          disabled={to >= total}
          onClick={() => onChange(offset + limit)}
        >
          Next
        </button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Page header                                                         */
/* ------------------------------------------------------------------ */
export function PageHead({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle ? <p>{subtitle}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </div>
  );
}

export function BackLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link
      href={href}
      className="text-sm"
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "0.3rem",
        marginBottom: "0.6rem",
        color: "var(--text-secondary)",
      }}
    >
      ← {children}
    </Link>
  );
}

export function FieldError({ message }: { message?: string }) {
  if (!message) return null;
  return (
    <span className="error-text" role="alert">
      {message}
    </span>
  );
}

export function ConfidenceMeter({ value }: { value: number | null }) {
  if (value === null) return <span className="confidence">—</span>;
  const percent = Math.round(value * 100);
  return (
    <span className="confidence" title={`Extraction confidence: ${percent}%`}>
      <span className="confidence-bar" aria-hidden>
        <span className="confidence-fill" style={{ width: `${percent}%` }} />
      </span>
      {percent}%
    </span>
  );
}

/* ------------------------------------------------------------------ */
/* Modal / confirmation dialog                                         */
/* ------------------------------------------------------------------ */
export function Modal({
  open,
  title,
  children,
  onClose,
  footer,
  tone = "default",
  labelledBy,
}: {
  open: boolean;
  title: string;
  children?: ReactNode;
  onClose: () => void;
  footer?: ReactNode;
  tone?: "default" | "danger";
  labelledBy?: string;
}) {
  const generatedId = useId();
  const titleId = labelledBy ?? generatedId;
  const dialogRef = useRef<HTMLDivElement>(null);
  const previouslyFocused = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) return;
    previouslyFocused.current = document.activeElement as HTMLElement | null;
    const node = dialogRef.current;
    // Move focus into the dialog so keyboard users are not left behind.
    const focusable = node?.querySelector<HTMLElement>(
      "button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])",
    );
    focusable?.focus();

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !node) return;
      const items = Array.from(
        node.querySelectorAll<HTMLElement>(
          "button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex='-1'])",
        ),
      );
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    document.addEventListener("keydown", onKeyDown);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      previouslyFocused.current?.focus();
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        ref={dialogRef}
      >
        <div className="modal-head">
          <span className={`modal-icon${tone === "danger" ? " danger" : ""}`} aria-hidden>
            <IconAlert size={17} />
          </span>
          <div>
            <div className="modal-title" id={titleId}>
              {title}
            </div>
          </div>
        </div>
        {children ? <div className="modal-body">{children}</div> : null}
        <div className="modal-foot">{footer}</div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Toast                                                               */
/* ------------------------------------------------------------------ */
export type ToastTone = "success" | "error" | "info";

export interface ToastMessage {
  id: number;
  tone: ToastTone;
  text: string;
}

const TOAST_ICONS: Record<ToastTone, ReactNode> = {
  success: <IconCheck size={16} />,
  error: <IconX size={16} />,
  info: <IconInfo size={16} />,
};

/** Renders a stack of transient messages. Auto-dismiss is the caller's job. */
export function ToastRegion({
  toasts,
  onDismiss,
}: {
  toasts: ToastMessage[];
  onDismiss: (id: number) => void;
}) {
  if (toasts.length === 0) return null;
  return (
    <div className="toast-region" aria-live="polite" aria-atomic="false">
      {toasts.map((toast) => (
        <div key={toast.id} className={`toast toast-${toast.tone}`} role="status">
          <span className="toast-icon" aria-hidden>
            {TOAST_ICONS[toast.tone]}
          </span>
          <span className="toast-body">{toast.text}</span>
          <button
            type="button"
            className="toast-close"
            onClick={() => onDismiss(toast.id)}
            aria-label="Dismiss notification"
          >
            <IconX size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Page bar — persistent chrome above page content                     */
/* ------------------------------------------------------------------ */
const SECTIONS: { prefix: string; label: string; href: string }[] = [
  { prefix: "/candidates", label: "Candidates", href: "/candidates" },
  { prefix: "/jobs", label: "Jobs", href: "/jobs" },
  { prefix: "/applications", label: "Applications", href: "/applications" },
  { prefix: "/calls", label: "Calling console", href: "/calls" },
  { prefix: "/import", label: "Import candidates", href: "/import" },
  { prefix: "/audit", label: "Audit & consent", href: "/audit" },
];

/**
 * The trail always keeps the dashboard as its root, so the bar reads as
 * navigation (parent → current) rather than a second copy of the page title.
 */
function crumbsFor(pathname: string, detailLabel?: string): Crumb[] {
  if (pathname === "/") return [];
  const section = SECTIONS.find(
    (item) => pathname === item.prefix || pathname.startsWith(`${item.prefix}/`),
  );
  if (!section) return [{ label: "Dashboard", href: "/" }];
  const root: Crumb = { label: "Dashboard", href: "/" };
  if (detailLabel && pathname !== section.href) {
    return [root, { label: section.label, href: section.href }, { label: detailLabel }];
  }
  return [root, { label: section.label }];
}

/**
 * The bar above page content: breadcrumb trail, a one-line context note, the
 * permanent simulation-mode indicator and the page's primary actions.
 */
export function PageBar({
  pathname,
  detailLabel,
  subtitle,
  actions,
}: {
  pathname: string;
  detailLabel?: string;
  subtitle?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="topbar">
      <div className="topbar-lead">
        <Breadcrumbs items={crumbsFor(pathname, detailLabel)} />
        {subtitle ? <span className="topbar-sub">· {subtitle}</span> : null}
      </div>
      <div className="topbar-actions">
        <span className="mode-pill" title="Every call in this build is simulated">
          <span className="mode-pill-dot" aria-hidden />
          Simulation
        </span>
        {actions}
      </div>
    </div>
  );
}
