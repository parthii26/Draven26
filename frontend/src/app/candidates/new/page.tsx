"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { CandidateForm } from "@/components/candidate-form";
import { PageBar, PageHead } from "@/components/ui";

export default function NewCandidatePage() {
  const pathname = usePathname();

  return (
    <>
      <PageBar
        pathname={pathname}
        detailLabel="New candidate"
        actions={
          <Link href="/import" className="btn btn-sm">
            Import from Excel instead
          </Link>
        }
      />

      <main className="content medium">
        <PageHead
          title="Add a candidate"
          subtitle="Record the candidate and their explicit permissions before any screening."
        />
        <CandidateForm />
      </main>
    </>
  );
}
