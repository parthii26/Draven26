"use client";

import Link from "next/link";

import { CandidateForm } from "@/components/candidate-form";
import { BackLink, PageHead } from "@/components/ui";

export default function NewCandidatePage() {
  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Add candidate</div>
          <div className="topbar-sub">Manual entry</div>
        </div>
        <div className="topbar-actions">
          <Link href="/import" className="btn btn-sm">
            Import from Excel instead
          </Link>
        </div>
      </div>

      <main className="content" style={{ maxWidth: "880px" }}>
        <BackLink href="/candidates">Back to candidates</BackLink>
        <PageHead
          title="Add a candidate"
          subtitle="Record the candidate and their explicit permissions before any screening."
        />
        <CandidateForm />
      </main>
    </>
  );
}
