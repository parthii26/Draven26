"use client";

import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { CandidateForm } from "@/components/candidate-form";
import { ErrorState, LoadingState, PageBar, PageHead } from "@/components/ui";
import { ApiError, candidateApi } from "@/lib/api";
import type { CandidateDetail } from "@/lib/types";

export default function EditCandidatePage() {
  const params = useParams();
  const pathname = usePathname();
  const id = Number(params.id);
  const [candidate, setCandidate] = useState<CandidateDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    candidateApi
      .get(id)
      .then(setCandidate)
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the candidate."),
      )
      .finally(() => setLoading(false));
  }, [id]);

  return (
    <>
      <PageBar
        pathname={pathname}
        detailLabel={`Edit — ${candidate ? candidate.full_name : `candidate #${id}`}`}
        actions={
          <Link href={`/candidates/${id}`} className="btn btn-sm">
            Cancel
          </Link>
        }
      />

      <main className="content medium">
        <PageHead
          title="Edit candidate"
          subtitle="Update details, permissions or contact status."
        />

        {loading ? (
          <div className="card">
            <LoadingState label="Loading candidate…" />
          </div>
        ) : error ? (
          <div className="card">
            <ErrorState message={error} />
          </div>
        ) : candidate ? (
          <CandidateForm candidate={candidate} />
        ) : null}
      </main>
    </>
  );
}
