"use client";

/** Application shell: sidebar navigation plus a status banner. */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { systemApi } from "@/lib/api";
import type { Health } from "@/lib/types";
import {
  IconBriefcase,
  IconDashboard,
  IconHistory,
  IconPipeline,
  IconUpload,
  IconUsers,
} from "./icons";

const NAV = [
  { href: "/", label: "Dashboard", icon: IconDashboard, exact: true },
  { href: "/candidates", label: "Candidates", icon: IconUsers },
  { href: "/jobs", label: "Job vacancies", icon: IconBriefcase },
  { href: "/applications", label: "Applications", icon: IconPipeline },
  { href: "/import", label: "Excel import", icon: IconUpload },
  { href: "/audit", label: "Audit history", icon: IconHistory },
];

function isActive(pathname: string, href: string, exact?: boolean): boolean {
  if (exact) return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);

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
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">D</div>
          <div>
            <div className="brand-name">Draven</div>
            <div className="brand-sub">HR Recruitment</div>
          </div>
        </div>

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
              >
                <Icon className="nav-icon" />
                {item.label}
              </Link>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <div style={{ marginBottom: "0.35rem" }}>
            <strong>SIMULATION MODE</strong>
          </div>
          No real calls are placed in this build.
          {health ? (
            <div style={{ marginTop: "0.4rem" }}>
              v{health.version} · schema {health.schema_version}
            </div>
          ) : null}
        </div>
      </aside>

      <div className="main">
        {offline ? (
          <div
            className="alert alert-error"
            style={{ margin: "0.75rem 1.5rem 0", borderRadius: "var(--radius-sm)" }}
            role="alert"
          >
            <span className="alert-icon">!</span>
            <div className="alert-body">
              <div className="alert-title">Backend not reachable</div>
              Start it with{" "}
              <code className="mono">python run.py</code> inside the{" "}
              <code className="mono">backend</code> folder, then reload this page.
            </div>
          </div>
        ) : null}
        {children}
      </div>
    </div>
  );
}
