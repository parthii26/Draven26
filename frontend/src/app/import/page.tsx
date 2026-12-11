"use client";

/** Excel candidate import with row-level error reporting. */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef, useState } from "react";

import { IconDownload, IconUpload } from "@/components/icons";
import { Alert, PageBar, PageHead } from "@/components/ui";
import { ApiError, candidateApi } from "@/lib/api";

import type { ImportSummary } from "@/lib/types";

export default function ImportPage() {
  const pathname = usePathname();
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [summary, setSummary] = useState<ImportSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  function selectFile(next: File | null) {
    setError(null);
    setSummary(null);
    if (!next) return;
    if (!/\.(xlsx|xlsm)$/i.test(next.name)) {
      setError("Please choose an .xlsx workbook. Legacy .xls files are not supported.");
      return;
    }
    setFile(next);
  }

  async function upload() {
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const result = await candidateApi.importExcel(file);
      setSummary(result);
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The import failed.");
    } finally {
      setUploading(false);
    }
  }

  return (
    <>
      <PageBar
        pathname={pathname}
        subtitle="Bulk candidate upload"
        actions={
          <a href={candidateApi.templateUrl} className="btn btn-sm" download>
            <IconDownload size={15} /> Template
          </a>
        }
      />

      <main className="content">
        <PageHead
          title="Import candidates"
          subtitle="Invalid rows are reported individually and are never silently discarded."
          actions={
            <a href={candidateApi.exportUrl} className="btn" download>
              <IconDownload size={15} /> Export all candidates
            </a>
          }
        />

        <div className="split wide-left">
          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Upload a workbook</h2>
              </div>
              <div className="card-body">
                {error ? (
                  <div className="mb-2">
                    <Alert tone="error">{error}</Alert>
                  </div>
                ) : null}

                <div className="import-spec">
                  <div>
                    <span className="import-spec-k">Format</span>
                    <span>.xlsx or .xlsm, first worksheet only, max 10 MB</span>
                  </div>
                  <div>
                    <span className="import-spec-k">Required columns</span>
                    <span>Full name, phone number</span>
                  </div>
                  <div>
                    <span className="import-spec-k">Optional columns</span>
                    <span>
                      Email, location, experience, skills, permission fields
                    </span>
                  </div>
                  <div>
                    <span className="import-spec-k">Guarantees</span>
                    <span>
                      Rows are validated individually; nothing is partially written
                      and no row is silently dropped
                    </span>
                  </div>
                </div>

                <div
                  className={`dropzone${dragging ? " dragging" : ""}`}
                  onClick={() => inputRef.current?.click()}
                  onDragOver={(event) => {
                    event.preventDefault();
                    setDragging(true);
                  }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={(event) => {
                    event.preventDefault();
                    setDragging(false);
                    selectFile(event.dataTransfer.files?.[0] ?? null);
                  }}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      inputRef.current?.click();
                    }
                  }}
                >
                  <div className="dropzone-icon">
                    <IconUpload size={30} />
                  </div>
                  <div style={{ fontWeight: 620 }}>
                    {file ? file.name : "Drop your .xlsx file here, or click to browse"}
                  </div>
                  <div className="hint mt-1">
                    Maximum 10 MB. The first worksheet is read.
                  </div>
                  <input
                    ref={inputRef}
                    type="file"
                    accept=".xlsx,.xlsm"
                    hidden
                    onChange={(event) => selectFile(event.target.files?.[0] ?? null)}
                  />
                </div>

                {file ? (
                  <div className="form-actions">
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        setFile(null);
                        if (inputRef.current) inputRef.current.value = "";
                      }}
                      disabled={uploading}
                    >
                      Clear
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={upload}
                      disabled={uploading}
                    >
                      {uploading ? <span className="spinner" /> : <IconUpload size={15} />}
                      Import {file.name}
                    </button>
                  </div>
                ) : null}
              </div>
            </section>

            {summary ? (
              <>
                <section className="card">
                  <div className="card-head">
                    <h2>Import summary</h2>
                    <span className="text-sm muted">{summary.source_file}</span>
                  </div>
                  <div className="card-body">
                    {summary.missing_required_columns.length > 0 ? (
                      <div className="mb-2">
                        <Alert tone="error" title="Required columns are missing">
                          The workbook does not contain a recognisable column for:{" "}
                          <strong>{summary.missing_required_columns.join(", ")}</strong>.
                          Nothing was imported.
                        </Alert>
                      </div>
                    ) : (
                      <div className="summary-grid mb-2">
                        <div className="summary-tile">
                          <div className="n">{summary.total_rows}</div>
                          <div className="l">Rows read</div>
                        </div>
                        <div className="summary-tile">
                          <div className="n" style={{ color: "var(--green-600)" }}>
                            {summary.imported}
                          </div>
                          <div className="l">Imported</div>
                        </div>
                        <div className="summary-tile">
                          <div className="n" style={{ color: "var(--amber-600)" }}>
                            {summary.skipped_duplicates}
                          </div>
                          <div className="l">Duplicates skipped</div>
                        </div>
                        <div className="summary-tile">
                          <div className="n" style={{ color: "var(--red-600)" }}>
                            {summary.failed}
                          </div>
                          <div className="l">Failed</div>
                        </div>
                      </div>
                    )}

                    {summary.imported > 0 ? (
                      <Alert tone="success">
                        {summary.imported} candidate
                        {summary.imported === 1 ? "" : "s"} created.{" "}
                        <Link href="/candidates">View candidates →</Link>
                      </Alert>
                    ) : null}
                  </div>
                </section>

                {summary.errors.length > 0 ? (
                  <section className="card">
                    <div className="card-head">
                      <h2>Row errors</h2>
                      <span className="text-sm muted">
                        {summary.errors.length}
                        {summary.errors_truncated ? "+ (truncated)" : ""}
                      </span>
                    </div>
                    <div className="table-wrap">
                      <table className="data table-cards">
                        <thead>
                          <tr>
                            <th className="numeric" style={{ width: "80px" }}>
                              Row
                            </th>
                            <th>Field</th>
                            <th>Problem</th>
                          </tr>
                        </thead>
                        <tbody>
                          {summary.errors.map((rowError, index) => (
                            <tr key={index}>
                              <td className="numeric mono" data-label="Row">{rowError.row}</td>
                              <td className="mono text-sm" data-label="Field">{rowError.field ?? "—"}</td>
                              <td className="text-sm" data-label="Problem">{rowError.message}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                ) : null}

                {summary.duplicate_rows.length > 0 ? (
                  <section className="card">
                    <div className="card-head">
                      <h2>Duplicates skipped</h2>
                    </div>
                    <div className="table-wrap">
                      <table className="data table-cards">
                        <thead>
                          <tr>
                            <th className="numeric" style={{ width: "80px" }}>
                              Row
                            </th>
                            <th>Existing candidate</th>
                            <th>Phone</th>
                            <th>Reason</th>
                          </tr>
                        </thead>
                        <tbody>
                          {summary.duplicate_rows.map((row, index) => (
                            <tr key={index}>
                              <td className="numeric mono" data-label="Row">{row.row}</td>
                              <td data-label="Existing candidate">
                                <Link href={`/candidates/${row.existing_candidate_id}`}>
                                  #{row.existing_candidate_id} {row.existing_candidate_name}
                                </Link>
                              </td>
                              <td className="mono text-sm" data-label="Phone">{row.phone_number}</td>
                              <td className="text-sm muted" data-label="Reason">{row.reason}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                ) : null}
              </>
            ) : null}
          </div>

          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Expected columns</h2>
              </div>
              <div className="card-body">
                <p className="text-sm muted">
                  Matching is case-insensitive. Download the template for a
                  ready-made sheet.
                </p>
                <div className="stack-sm">
                  <div>
                    <div className="label">Required</div>
                    <ul className="text-sm muted" style={{ margin: "0.3rem 0 0", paddingLeft: "1.1rem" }}>
                      <li>
                        <strong>Full Name</strong> — also “Name”, “Candidate Name”
                      </li>
                      <li>
                        <strong>Phone Number</strong> — also “Phone”, “Mobile”, “Contact Number”
                      </li>
                    </ul>
                  </div>
                  <div>
                    <div className="label">Optional</div>
                    <ul className="text-sm muted" style={{ margin: "0.3rem 0 0", paddingLeft: "1.1rem" }}>
                      <li>Email — also “Email Address”</li>
                      <li>Current Location — also “Location”, “City”</li>
                      <li>Total Experience (years) — also “Total Experience”</li>
                      <li>Relevant Experience (years)</li>
                      <li>Skills — comma separated</li>
                    </ul>
                  </div>
                </div>
                <div className="divider mt-2" />
                <p className="hint" style={{ marginBottom: 0 }}>
                  Imported candidates are created with <strong>no permissions
                  recorded</strong>. Consent must be captured separately before any
                  screening call can run.
                </p>
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Export</h2>
              </div>
              <div className="card-body">
                <p className="text-sm muted">
                  Exports a workbook with a <strong>Candidates</strong> sheet and a{" "}
                  <strong>Screening</strong> sheet containing every extracted answer
                  alongside its HR correction.
                </p>
                <a href={candidateApi.exportUrl} className="btn" download style={{ width: "100%" }}>
                  <IconDownload size={15} /> Download export
                </a>
              </div>
            </section>
          </div>
        </div>
      </main>
    </>
  );
}
