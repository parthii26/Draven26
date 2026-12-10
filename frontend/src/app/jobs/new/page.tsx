"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Alert, BackLink, FieldError, PageHead } from "@/components/ui";
import { ApiError, jobApi } from "@/lib/api";

export default function NewJobPage() {
  const router = useRouter();
  const [form, setForm] = useState({
    title: "",
    department: "",
    description: "",
    required_skills: "",
    required_experience_years: "",
    location: "",
    employment_type: "full_time",
    status: "open",
    seed_default_questions: true,
  });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setErrors({});
    setGlobalError(null);

    try {
      const job = await jobApi.create({
        title: form.title.trim(),
        department: form.department.trim() || null,
        description: form.description.trim() || null,
        required_skills: form.required_skills
          .split(",")
          .map((skill) => skill.trim())
          .filter(Boolean),
        required_experience_years: form.required_experience_years
          ? Number(form.required_experience_years)
          : null,
        location: form.location.trim() || null,
        employment_type: form.employment_type,
        status: form.status,
        seed_default_questions: form.seed_default_questions,
      });
      router.push(`/jobs/${job.id}`);
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.fieldErrors.length > 0) {
          const mapped: Record<string, string> = {};
          for (const fieldError of err.fieldErrors) mapped[fieldError.field] = fieldError.message;
          setErrors(mapped);
        }
        setGlobalError(err.message);
      } else {
        setGlobalError("An unexpected error occurred.");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Create job</div>
          <div className="topbar-sub">New vacancy</div>
        </div>
      </div>

      <main className="content" style={{ maxWidth: "820px" }}>
        <BackLink href="/jobs">Back to jobs</BackLink>
        <PageHead
          title="Create a job vacancy"
          subtitle="Screening questions are configured per vacancy and can be edited afterwards."
        />

        {globalError ? (
          <div className="mb-2">
            <Alert tone="error" title="Could not create the job">
              {globalError}
            </Alert>
          </div>
        ) : null}

        <form onSubmit={handleSubmit} noValidate>
          <div className="card">
            <div className="card-body">
              <div className="form-grid cols-2">
                <div className="field span-2">
                  <label className="label" htmlFor="title">
                    Job title <span className="req">*</span>
                  </label>
                  <input
                    id="title"
                    className="input"
                    value={form.title}
                    onChange={(event) => setForm({ ...form, title: event.target.value })}
                    aria-invalid={Boolean(errors.title)}
                    placeholder="Senior Backend Engineer"
                  />
                  <FieldError message={errors.title} />
                </div>

                <div className="field">
                  <label className="label" htmlFor="department">
                    Department
                  </label>
                  <input
                    id="department"
                    className="input"
                    value={form.department}
                    onChange={(event) => setForm({ ...form, department: event.target.value })}
                    placeholder="Engineering"
                  />
                </div>

                <div className="field">
                  <label className="label" htmlFor="location">
                    Job location
                  </label>
                  <input
                    id="location"
                    className="input"
                    value={form.location}
                    onChange={(event) => setForm({ ...form, location: event.target.value })}
                    placeholder="Bengaluru, Karnataka"
                  />
                </div>

                <div className="field">
                  <label className="label" htmlFor="employment_type">
                    Employment type
                  </label>
                  <select
                    id="employment_type"
                    className="select"
                    value={form.employment_type}
                    onChange={(event) =>
                      setForm({ ...form, employment_type: event.target.value })
                    }
                  >
                    <option value="full_time">Full time</option>
                    <option value="part_time">Part time</option>
                    <option value="contract">Contract</option>
                    <option value="internship">Internship</option>
                    <option value="temporary">Temporary</option>
                  </select>
                </div>

                <div className="field">
                  <label className="label" htmlFor="status">
                    Job status
                  </label>
                  <select
                    id="status"
                    className="select"
                    value={form.status}
                    onChange={(event) => setForm({ ...form, status: event.target.value })}
                  >
                    <option value="open">Open</option>
                    <option value="draft">Draft</option>
                    <option value="on_hold">On hold</option>
                    <option value="closed">Closed</option>
                  </select>
                </div>

                <div className="field">
                  <label className="label" htmlFor="required_experience_years">
                    Required experience (years)
                  </label>
                  <input
                    id="required_experience_years"
                    className="input"
                    type="number"
                    min={0}
                    max={80}
                    step="0.5"
                    value={form.required_experience_years}
                    onChange={(event) =>
                      setForm({ ...form, required_experience_years: event.target.value })
                    }
                  />
                </div>

                <div className="field">
                  <label className="label" htmlFor="required_skills">
                    Required skills
                  </label>
                  <input
                    id="required_skills"
                    className="input"
                    value={form.required_skills}
                    onChange={(event) =>
                      setForm({ ...form, required_skills: event.target.value })
                    }
                    placeholder="Python, FastAPI, PostgreSQL"
                  />
                  <span className="hint">Separate with commas.</span>
                </div>

                <div className="field span-2">
                  <label className="label" htmlFor="description">
                    Job description
                  </label>
                  <textarea
                    id="description"
                    className="textarea"
                    rows={6}
                    value={form.description}
                    onChange={(event) => setForm({ ...form, description: event.target.value })}
                    placeholder="Describe the role, responsibilities and requirements."
                  />
                </div>
              </div>

              <div className="divider mt-2" />

              <label className="checkbox-row mt-2">
                <input
                  type="checkbox"
                  checked={form.seed_default_questions}
                  onChange={(event) =>
                    setForm({ ...form, seed_default_questions: event.target.checked })
                  }
                />
                <span>
                  <strong>Start with the 12 standard screening questions</strong>
                  <div className="hint">
                    Creates this job's own editable copy of the standard HR
                    screening fields. Questions are never shared between
                    vacancies, so you can tailor them freely.
                  </div>
                </span>
              </label>
            </div>
          </div>

          <div className="row mt-2" style={{ justifyContent: "flex-end" }}>
            <Link href="/jobs" className="btn">
              Cancel
            </Link>
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? <span className="spinner" /> : null}
              Create job
            </button>
          </div>
        </form>
      </main>
    </>
  );
}
