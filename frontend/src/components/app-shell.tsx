"use client";

/**
 * Application shell: collapsible sidebar navigation plus a backend status bar.
 *
 * The sidebar collapses to an icon rail on desktop and becomes a horizontal
 * scrolling bar on phones. Collapse state is remembered in localStorage but is
 * always ignored below 980px, where the CSS rail takes over.
 */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { systemApi } from "@/lib/api";
import type { Health } from "@/lib/types";
import {
  IconBriefcase,
  IconDashboard,
  IconHistory,
  IconPanelLeft,
  IconPhone,
  IconPipeline,
  IconUpload,
  IconUsers,
} from "./icons";

const NAV = [
  { href: "/", label: "Dashboard", icon: IconDashboard, exact: true },
  { href: "/candidates", label: "Candidates", icon: IconUsers },
  { href: "/jobs", label: "Jobs", icon: IconBriefcase },
  { href: "/applications", label: "Applications", icon: IconPipeline },
  { href: "/calls", label: "Calling console", icon: IconPhone },
  { href: "/import", label: "Import candidates", icon: IconUpload },
  { href: "/audit", label: "Audit & consent", icon: IconHistory },
];

const COLLAPSE_KEY = "draven.sidebar.collapsed";

function isActive(pathname: string, href: string, exact?: boolean): boolean {
  if (exact) return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);
  const [collapsed, setCollapsed] = useState(false);

  // Restore the remembered rail state after hydration.
  useEffect(() => {
    try {
      setCollapsed(window.localStorage.getItem(COLLAPSE_KEY) === "1");
    } catch {
      /* storage may be unavailable; the default expanded rail is fine */
    }
  }, []);

  function toggleCollapsed() {
    setCollapsed((current) => {
      const next = !current;
      try {
        window.localStorage.setItem(COLLAPSE_KEY, next ? "1" : "0");
      } catch {
        /* ignore */
      }
      return next;
    });
  }

  useEffect(() => {
    let cancelled = false;
    systemApi
      .health()
      .then((data) => {
        if (!cancelled) {
          setHealth(data);
          setOffline(false);
        }
      })
      .catch(() => {
        if (!cancelled) setOffline(true);
      });
    return () => {
      cancelled = true;
    };
  }, [pathname]);

  return (
    <div className="shell">
      <aside className={`sidebar${collapsed ? " collapsed" : ""}`}>
        <Link href="/" className="brand" aria-label="Draven home">
          <div className="brand-mark" aria-hidden>
            D
          </div>
          <div className="brand-text">
            <div className="brand-name">Draven</div>
            <div className="brand-sub">HR Recruitment</div>
          </div>
        </Link>

        <nav className="nav" aria-label="Main navigation">
          <div className="nav-section">Workspace</div>
          {NAV.map((item) => {
            const Icon = item.icon;
            const active = isActive(pathname, item.href, item.exact);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`nav-link${active ? " active" : ""}`}
                aria-current={active ? "page" : undefined}
                title={collapsed ? item.label : undefined}
              >
                <Icon className="nav-icon" />
                <span className="nav-label">{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <div style={{ marginBottom: "0.3rem" }}>
            <strong>{health && !health.simulated_calls_only ? "REAL CALLING" : "SIMULATION MODE"}</strong>
          </div>
          {/*
            Driven by the backend, not hardcoded. This text used to read "No real
            calls are placed in this build" unconditionally, which becomes a lie the
            moment CALL_PROVIDER is switched to a real provider — and a console that
            mislabels a real call as simulated is the one thing this product must
            never do.
          */}
          {health && !health.simulated_calls_only
            ? "Real calls are enabled. Recording stays disabled."
            : "No real calls are placed in this build."}
          {health ? (
            <div style={{ marginTop: "0.35rem" }}>
              v{health.version} · schema {health.schema_version}
              {health.call_provider ? ` · ${health.call_provider}` : ""}
            </div>
          ) : null}
        </div>

        <button
          type="button"
          className="sidebar-toggle"
          onClick={toggleCollapsed}
          aria-pressed={collapsed}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          <IconPanelLeft size={16} className="nav-icon" />
          <span className="toggle-label">Collapse</span>
        </button>
      </aside>

      <div className="main">
        {offline ? (
          <div
            className="alert alert-error"
            style={{ margin: "0.75rem 1.75rem 0" }}
            role="alert"
          >
            <span className="alert-icon" aria-hidden>
              !
            </span>
            <div className="alert-body">
              <div className="alert-title">Backend not reachable</div>
              Start it with <code className="mono">python run.py</code> inside the{" "}
              <code className="mono">backend</code> folder, then reload this page.
            </div>
          </div>
        ) : null}
        {children}
      </div>
    </div>
  );
}
