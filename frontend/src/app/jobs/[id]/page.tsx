"use client";

/** Job detail with the screening-question configurator and job editing. */

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { IconCheck, IconPlus, IconX } from "@/components/icons";
import {
  Alert,
  BackLink,
  Badge,
  EmptyState,
  ErrorState,
  FieldError,
  LoadingState,
} from "@/components/ui";
import { ApiError, applicationApi, jobApi } from "@/lib/api";
import { formatDate, statusTone } from "@/lib/format";
import type { Application, JobDetail, ScreeningQuestion } from "@/lib/types";

const JOB_STATUS_TONES: Record<string, string> = {
  draft: "badge-neutral",
  open: "badge-green",
  on_hold: "badge-amber",
  closed: "badge-neutral",
};

export default function JobDetailPage() {
  const params = useParams();
  const router = useRouter();
  const id = Number(params.id);

  const [job, setJob] = useState<JobDetail | null>(null);
  const [applications, setApplications] = useState<Application[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [tab, setTab] = useState<"questions" | "applicants" | "settings">("questions");

  const [newQuestion, setNewQuestion] = useState("");
  const [newRequired, setNewRequired] = useState(true);
  const [adding, setAdding] = useState(false);
  const [questionError, setQuestionError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [editText, setEditText] = useState("");

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    Promise.all([jobApi.get(id), applicationApi.list({ job_id: id, limit: 200 })])
      .then(([jobData, applicationPage]) => {
        setJob(jobData);
        setApplications(applicationPage.items);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Failed to load the job."),
      )
      .finally(() => setLoading(false));
  }, [id]);

  useEffect(load, [load]);

  async function addQuestion(event: React.FormEvent) {
    event.preventDefault();
    if (!newQuestion.trim()) return;
    setAdding(true);
    setQuestionError(null);
    try {
      await jobApi.addQuestion(id, {
        question_text: newQuestion.trim(),
        is_required: newRequired,
      });
      setNewQuestion("");
      setMessage("Question added.");
      load();
      router.refresh();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to add the question.");
    } finally {
      setAdding(false);
    }
  }

  async function saveQuestion(question: ScreeningQuestion) {
    try {
      await jobApi.updateQuestion(id, question.id, { question_text: editText.trim() });
      setEditingId(null);
      setMessage("Question updated.");
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to update the question.");
    }
  }

  async function toggleActive(question: ScreeningQuestion) {
    try {
      await jobApi.updateQuestion(id, question.id, { is_active: !question.is_active });
      setMessage(question.is_active ? "Question deactivated." : "Question reactivated.");
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to update the question.");
    }
  }

  async function toggleRequired(question: ScreeningQuestion) {
    try {
      await jobApi.updateQuestion(id, question.id, { is_required: !question.is_required });
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to update the question.");
    }
  }

  async function removeQuestion(question: ScreeningQuestion) {
    if (!window.confirm(`Delete the question "${question.question_text}"?`)) return;
    try {
      await jobApi.deleteQuestion(id, question.id);
      setMessage("Question deleted.");
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to delete the question.");
    }
  }

  async function moveQuestion(index: number, direction: -1 | 1) {
    if (!job) return;
    const questions = [...job.screening_questions];
    const target = index + direction;
    if (target < 0 || target >= questions.length) return;
    [questions[index], questions[target]] = [questions[target], questions[index]];
    try {
      await jobApi.reorder(
        id,
        questions.map((question) => question.id),
      );
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to reorder.");
    }
  }

  async function seedDefaults() {
    try {
      const result = await jobApi.seedDefaults(id);
      setMessage(result.message);
      load();
    } catch (err) {
      setQuestionError(err instanceof ApiError ? err.message : "Failed to add defaults.");
    }
  }

  async function deleteJob() {
    if (!job) return;
    if (!window.confirm(`Delete "${job.title}"? This cannot be undone.`)) return;
    try {
      await jobApi.remove(id);
      router.push("/jobs");
      router.refresh();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete the job.");
    }
  }

  if (loading) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Job</div>
        </div>
        <main className="content">
          <div className="card">
            <LoadingState label="Loading job…" rows={5} />
          </div>
        </main>
      </>
    );
  }

  if (error || !job) {
    return (
      <>
        <div className="topbar">
          <div className="topbar-title">Job</div>
        </div>
        <main className="content">
          <div className="card">
            <ErrorState message={error ?? "Job not found."} onRetry={load} />
          </div>
        </main>
      </>
    );
  }

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">{job.title}</div>
          <div className="topbar-sub">
            {job.department ?? "No department"} · {job.location ?? "No location"}
          </div>
        </div>
        <div className="topbar-actions">
          <Link href="/jobs" className="btn btn-sm">
            All jobs
          </Link>
        </div>
      </div>

      <main className="content">
        <BackLink href="/jobs">Back to jobs</BackLink>

        {message ? (
          <div className="mb-2">
            <Alert tone="success">{message}</Alert>
          </div>
        ) : null}

        <div className="page-head">
          <div>
            <h1 style={{ display: "flex", alignItems: "center", gap: "0.6rem" }}>
              {job.title}
              <Badge tone={JOB_STATUS_TONES[job.status] ?? "badge-neutral"}>{job.status}</Badge>
            </h1>
            <p>
              {job.active_question_count} active screening question
              {job.active_question_count === 1 ? "" : "s"} · {applications.length} applicant
              {applications.length === 1 ? "" : "s"}
            </p>
          </div>
        </div>

        <div className="tabs">
          <button
            type="button"
            className={`tab${tab === "questions" ? " active" : ""}`}
            onClick={() => setTab("questions")}
          >
            Screening questions ({job.screening_questions.length})
          </button>
          <button
            type="button"
            className={`tab${tab === "applicants" ? " active" : ""}`}
            onClick={() => setTab("applicants")}
          >
            Applicants ({applications.length})
          </button>
          <button
            type="button"
            className={`tab${tab === "settings" ? " active" : ""}`}
            onClick={() => setTab("settings")}
          >
            Job details
          </button>
        </div>

        {tab === "questions" ? (
          <div className="stack">
            <section className="card">
              <div className="card-head">
                <h2>Add a screening question</h2>
              </div>
              <div className="card-body">
                {questionError ? (
                  <div className="mb-2">
                    <Alert tone="error">{questionError}</Alert>
                  </div>
                ) : null}
                <form onSubmit={addQuestion}>
                  <div className="field">
                    <label className="label" htmlFor="new-question">
                      Question text
                    </label>
                    <textarea
                      id="new-question"
                      className="textarea"
                      value={newQuestion}
                      onChange={(event) => setNewQuestion(event.target.value)}
                      placeholder="What is your notice period with your current employer?"
                    />
                  </div>
                  <div className="row-between mt-1">
                    <label className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={newRequired}
                        onChange={(event) => setNewRequired(event.target.checked)}
                      />
                      <span>Required question</span>
                    </label>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={adding || !newQuestion.trim()}
                    >
                      {adding ? <span className="spinner" /> : <IconPlus size={15} />}
                      Add question
                    </button>
                  </div>
                </form>
              </div>
            </section>

            <section className="card">
              <div className="card-head">
                <h2>Questions for this vacancy</h2>
                <button type="button" className="btn btn-sm" onClick={seedDefaults}>
                  Add missing standard questions
                </button>
              </div>
              {job.screening_questions.length === 0 ? (
                <EmptyState
                  title="No screening questions"
                  text="A candidate cannot be screened until this vacancy has at least one active question."
                  action={
                    <button type="button" className="btn btn-primary" onClick={seedDefaults}>
                      Add the 12 standard questions
                    </button>
                  }
                />
              ) : (
                <div className="table-wrap">
                  <table className="data">
                    <thead>
                      <tr>
                        <th style={{ width: "46px" }} className="numeric">
                          #
                        </th>
                        <th>Question</th>
                        <th>Field key</th>
                        <th>Required</th>
                        <th>Active</th>
                        <th style={{ width: "190px" }}>Order</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {job.screening_questions.map((question, index) => (
                        <tr key={question.id} style={{ opacity: question.is_active ? 1 : 0.55 }}>
                          <td className="numeric muted text-sm">{question.display_order}</td>
                          <td>
                            {editingId === question.id ? (
                              <div className="row" style={{ gap: "0.4rem" }}>
                                <input
                                  className="input"
                                  value={editText}
                                  onChange={(event) => setEditText(event.target.value)}
                                  autoFocus
                                />
                                <button
                                  type="button"
                                  className="btn btn-sm btn-success"
                                  onClick={() => saveQuestion(question)}
                                >
                                  <IconCheck size={14} />
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() => setEditingId(null)}
                                >
                                  <IconX size={14} />
                                </button>
                              </div>
                            ) : (
                              <>
                                <div style={{ fontWeight: 550 }}>{question.question_text}</div>
                                {question.help_text ? (
                                  <div className="cell-sub">{question.help_text}</div>
                                ) : null}
                              </>
                            )}
                          </td>
                          <td>
                            <span className="mono muted">{question.field_key}</span>
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost"
                              onClick={() => toggleRequired(question)}
                              title="Toggle required"
                            >
                              {question.is_required ? (
                                <Badge tone="badge-blue">Required</Badge>
                              ) : (
                                <Badge tone="badge-neutral">Optional</Badge>
                              )}
                            </button>
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost"
                              onClick={() => toggleActive(question)}
                              title="Toggle active"
                            >
                              {question.is_active ? (
                                <Badge tone="badge-green">Active</Badge>
                              ) : (
                                <Badge tone="badge-neutral">Inactive</Badge>
                              )}
                            </button>
                          </td>
                          <td>
                            <div className="row" style={{ gap: "0.25rem" }}>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => moveQuestion(index, -1)}
                                disabled={index === 0}
                                aria-label="Move up"
                              >
                                ↑
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => moveQuestion(index, 1)}
                                disabled={index === job.screening_questions.length - 1}
                                aria-label="Move down"
                              >
                                ↓
                              </button>
                            </div>
                          </td>
                          <td>
                            <div className="row" style={{ gap: "0.25rem", justifyContent: "flex-end" }}>
                              <button
                                type="button"
                                className="btn btn-sm btn-ghost"
                                onClick={() => {
                                  setEditingId(question.id);
                                  setEditText(question.question_text);
                                }}
                              >
                                Edit
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-ghost"
                                onClick={() => removeQuestion(question)}
                                style={{ color: "var(--red-600)" }}
                              >
                                Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        ) : tab === "applicants" ? (
          <section className="card">
            <div className="card-head">
              <h2>Applicants</h2>
            </div>
            {applications.length === 0 ? (
              <EmptyState
                title="No applicants yet"
                text="Link a candidate to this vacancy from the candidate detail page."
                action={
                  <Link href="/candidates" className="btn btn-primary">
                    Go to candidates
                  </Link>
                }
              />
            ) : (
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Phone</th>
                      <th>Status</th>
                      <th className="numeric">Calls</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {applications.map((application) => (
                      <tr key={application.id}>
                        <td>
                          <Link
                            href={`/candidates/${application.candidate_id}`}
                            className="cell-primary row-link"
                          >
                            {application.candidate_name}
                          </Link>
                        </td>
                        <td className="text-sm muted">{application.candidate_phone}</td>
                        <td>
                          <Badge tone={statusTone(application.recruitment_status)}>
                            {application.recruitment_status.replace(/_/g, " ")}
                          </Badge>
                        </td>
                        <td className="numeric text-sm">{application.call_count}</td>
                        <td>
                          <Link
                            href={`/applications/${application.id}`}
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
            )}
          </section>
        ) : (
          <section className="card">
            <div className="card-head">
              <h2>Job details</h2>
            </div>
            <div className="card-body">
              <dl className="kv">
                <dt>Title</dt>
                <dd>{job.title}</dd>
                <dt>Department</dt>
                <dd>{job.department ?? "—"}</dd>
                <dt>Location</dt>
                <dd>{job.location ?? "—"}</dd>
                <dt>Employment type</dt>
                <dd>{job.employment_type.replace(/_/g, " ")}</dd>
                <dt>Required experience</dt>
                <dd>{job.required_experience_years ?? "—"} years</dd>
                <dt>Required skills</dt>
                <dd>
                  {job.required_skills.length === 0 ? (
                    "—"
                  ) : (
                    <span className="chip-list">
                      {job.required_skills.map((skill) => (
                        <span className="chip" key={skill}>
                          {skill}
                        </span>
                      ))}
                    </span>
                  )}
                </dd>
                <dt>Created</dt>
                <dd className="muted">{formatDate(job.created_at)}</dd>
                <dt>Description</dt>
                <dd>
                  {job.description ? (
                    <div style={{ whiteSpace: "pre-wrap" }}>{job.description}</div>
                  ) : (
                    "—"
                  )}
                </dd>
              </dl>

              <div className="divider mt-2" />
              <div className="mt-2">
                <button type="button" className="btn btn-danger" onClick={deleteJob}>
                  Delete this job
                </button>
                <p className="hint mt-1">
                  Jobs with existing applications cannot be deleted — close them
                  instead so candidate records are preserved.
                </p>
              </div>
            </div>
          </section>
        )}
      </main>
    </>
  );
}
