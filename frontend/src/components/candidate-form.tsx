"use client";

/** Shared create/edit candidate form with consent and Do Not Contact controls. */

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Alert, FieldError } from "@/components/ui";
import { ApiError, candidateApi } from "@/lib/api";
import type { Candidate, PermissionStatus } from "@/lib/types";

const PERMISSION_OPTIONS: { value: PermissionStatus; label: string }[] = [
  { value: "unknown", label: "Not recorded" },
  { value: "granted", label: "Granted" },
  { value: "denied", label: "Denied" },
];

/** Human wording for the current select state, shown next to each control. */
const FORMATION_LABEL: Record<PermissionStatus, string> = {
  unknown: "Not recorded",
  granted: "Granted",
  denied: "Denied",
};

interface FormState {
  full_name: string;
  phone_number: string;
  email: string;
  current_location: string;
  total_experience_years: string;
  relevant_experience_years: string;
  skills: string;
  contact_permission: PermissionStatus;
  ai_processing_permission: PermissionStatus;
  recording_permission: PermissionStatus;
  permission_notes: string;
  do_not_contact: boolean;
  do_not_contact_reason: string;
}

function initialState(candidate?: Candidate): FormState {
  return {
    full_name: candidate?.full_name ?? "",
    phone_number: candidate?.phone_number ?? "",
    email: candidate?.email ?? "",
    current_location: candidate?.current_location ?? "",
    total_experience_years:
      candidate?.total_experience_years !== null && candidate?.total_experience_years !== undefined
        ? String(candidate.total_experience_years)
        : "",
    relevant_experience_years:
      candidate?.relevant_experience_years !== null &&
      candidate?.relevant_experience_years !== undefined
        ? String(candidate.relevant_experience_years)
        : "",
    skills: (candidate?.skills ?? []).join(", "),
    contact_permission: candidate?.contact_permission ?? "unknown",
    ai_processing_permission: candidate?.ai_processing_permission ?? "unknown",
    recording_permission: candidate?.recording_permission ?? "unknown",
    permission_notes: candidate?.permission_notes ?? "",
    do_not_contact: candidate?.do_not_contact ?? false,
    do_not_contact_reason: candidate?.do_not_contact_reason ?? "",
  };
}

export function CandidateForm({ candidate }: { candidate?: Candidate }) {
  const router = useRouter();
  const isEdit = Boolean(candidate);
  const [form, setForm] = useState<FormState>(initialState(candidate));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<{ id: number; name: string } | null>(null);
  const [saving, setSaving] = useState(false);

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((previous) => ({ ...previous, [key]: value }));
    setErrors((previous) => {
      const next = { ...previous };
      delete next[key as string];
      return next;
    });
  }

  function buildPayload(): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      full_name: form.full_name.trim(),
      phone_number: form.phone_number.trim(),
      email: form.email.trim() || null,
      current_location: form.current_location.trim() || null,
      total_experience_years: form.total_experience_years ? Number(form.total_experience_years) : null,
      relevant_experience_years: form.relevant_experience_years
        ? Number(form.relevant_experience_years)
        : null,
      skills: form.skills
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
    };
    if (!isEdit) {
      payload.contact_permission = form.contact_permission;
      payload.ai_processing_permission = form.ai_processing_permission;
      payload.recording_permission = form.recording_permission;
      payload.permission_notes = form.permission_notes.trim() || null;
      payload.do_not_contact = form.do_not_contact;
      payload.do_not_contact_reason = form.do_not_contact_reason.trim() || null;
    }
    return payload;
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    setErrors({});
    setGlobalError(null);
    setDuplicate(null);

    try {
      if (isEdit && candidate) {
        await candidateApi.update(candidate.id, buildPayload());
        // Consent and DNC are separate endpoints on update.
        await candidateApi.updateConsent(candidate.id, {
          contact_permission: form.contact_permission,
          ai_processing_permission: form.ai_processing_permission,
          recording_permission: form.recording_permission,
          permission_notes: form.permission_notes.trim() || null,
        });
        if (form.do_not_contact !== candidate.do_not_contact) {
          await candidateApi.setDoNotContact(
            candidate.id,
            form.do_not_contact,
            form.do_not_contact_reason.trim() || undefined,
          );
        }
        router.push(`/candidates/${candidate.id}`);
        router.refresh();
      } else {
        const created = await candidateApi.create(buildPayload());
        router.push(`/candidates/${created.id}`);
        router.refresh();
      }
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === "duplicate_candidate") {
          const details = err.details as {
            existing_candidate?: { id: number; full_name: string };
          };
          if (details?.existing_candidate) {
            setDuplicate({
              id: details.existing_candidate.id,
              name: details.existing_candidate.full_name,
            });
          }
          setGlobalError(err.message);
        } else if (err.fieldErrors.length > 0) {
          const mapped: Record<string, string> = {};
          for (const fieldError of err.fieldErrors) {
            mapped[fieldError.field] = fieldError.message;
          }
          setErrors(mapped);
          setGlobalError("Some fields need attention.");
        } else {
          setGlobalError(err.message);
        }
      } else {
        setGlobalError("An unexpected error occurred.");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} noValidate>
      {globalError ? (
        <div className="mb-2">
          <Alert tone="error" title="Could not save candidate">
            {globalError}
            {duplicate ? (
              <div className="mt-1">
                <a
                  href={`/candidates/${duplicate.id}`}
                  className="btn btn-sm"
                  style={{ marginTop: "0.4rem" }}
                >
                  Open existing candidate #{duplicate.id} — {duplicate.name}
                </a>
              </div>
            ) : null}
          </Alert>
        </div>
      ) : null}

      <div className="card mb-2">
        <div className="card-head">
          <h2>Candidate details</h2>
        </div>
        <div className="card-body">
          <div className="form-grid cols-2">
            <div className="field">
              <label className="label" htmlFor="full_name">
                Full name <span className="req">*</span>
              </label>
              <input
                id="full_name"
                className="input"
                value={form.full_name}
                onChange={(event) => set("full_name", event.target.value)}
                aria-invalid={Boolean(errors.full_name)}
                autoComplete="off"
              />
              <FieldError message={errors.full_name} />
            </div>

            <div className="field">
              <label className="label" htmlFor="phone_number">
                Phone number <span className="req">*</span>
              </label>
              <input
                id="phone_number"
                className="input"
                value={form.phone_number}
                onChange={(event) => set("phone_number", event.target.value)}
                aria-invalid={Boolean(errors.phone_number)}
                placeholder="+91 90000 00000"
                autoComplete="off"
              />
              <span className="hint">
                Duplicates are detected by phone number or email, ignoring formatting.
              </span>
              <FieldError message={errors.phone_number} />
            </div>

            <div className="field">
              <label className="label" htmlFor="email">
                Email
              </label>
              <input
                id="email"
                className="input"
                type="email"
                value={form.email}
                onChange={(event) => set("email", event.target.value)}
                aria-invalid={Boolean(errors.email)}
                autoComplete="off"
              />
              <FieldError message={errors.email} />
            </div>

            <div className="field">
              <label className="label" htmlFor="current_location">
                Current location
              </label>
              <input
                id="current_location"
                className="input"
                value={form.current_location}
                onChange={(event) => set("current_location", event.target.value)}
              />
            </div>

            <div className="field">
              <label className="label" htmlFor="total_experience_years">
                Total experience (years)
              </label>
              <input
                id="total_experience_years"
                className="input"
                type="number"
                min={0}
                max={80}
                step="0.5"
                value={form.total_experience_years}
                onChange={(event) => set("total_experience_years", event.target.value)}
              />
              <FieldError message={errors.total_experience_years} />
            </div>

            <div className="field">
              <label className="label" htmlFor="relevant_experience_years">
                Relevant experience (years)
              </label>
              <input
                id="relevant_experience_years"
                className="input"
                type="number"
                min={0}
                max={80}
                step="0.5"
                value={form.relevant_experience_years}
                onChange={(event) => set("relevant_experience_years", event.target.value)}
              />
            </div>

            <div className="field span-2">
              <label className="label" htmlFor="skills">
                Skills
              </label>
              <input
                id="skills"
                className="input"
                value={form.skills}
                onChange={(event) => set("skills", event.target.value)}
                placeholder="Python, SQL, Excel"
              />
              <span className="hint">Separate with commas.</span>
            </div>
          </div>
        </div>
      </div>

      <div className="card mb-2">
        <div className="card-head">
          <h2>Permissions &amp; consent</h2>
        </div>
        <div className="card-body">
          <Alert tone="info" title="Each permission is a separate decision">
            Permission to call is <strong>not</strong> permission to record, and
            neither is permission for AI processing. Leave a permission as
            <strong> Not recorded</strong> until the candidate has explicitly given
            it — “not recorded” is never treated as consent by the backend.
          </Alert>

          <div className="permission-grid mt-2">
            <div className="permission-panel">
              <div className="permission-head">
                <label className="label" htmlFor="contact_permission">
                  Permission to contact
                </label>
                <span className={`permission-state state-${form.contact_permission}`}>
                  {FORMATION_LABEL[form.contact_permission]}
                </span>
              </div>
              <select
                id="contact_permission"
                className="select"
                value={form.contact_permission}
                onChange={(event) =>
                  set("contact_permission", event.target.value as PermissionStatus)
                }
              >
                {PERMISSION_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <span className="hint">
                Required before any screening call can start. Without it the backend
                refuses the call.
              </span>
            </div>

            <div className="permission-panel">
              <div className="permission-head">
                <label className="label" htmlFor="ai_processing_permission">
                  Permission for AI processing
                </label>
                <span className={`permission-state state-${form.ai_processing_permission}`}>
                  {FORMATION_LABEL[form.ai_processing_permission]}
                </span>
              </div>
              <select
                id="ai_processing_permission"
                className="select"
                value={form.ai_processing_permission}
                onChange={(event) =>
                  set("ai_processing_permission", event.target.value as PermissionStatus)
                }
              >
                {PERMISSION_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <span className="hint">
                Covers AI analysis of the candidate&apos;s answers. Independently
                recorded — never implied by contact permission.
              </span>
            </div>

            <div className="permission-panel">
              <div className="permission-head">
                <label className="label" htmlFor="recording_permission">
                  Permission to record
                </label>
                <span className={`permission-state state-${form.recording_permission}`}>
                  {FORMATION_LABEL[form.recording_permission]}
                </span>
              </div>
              <select
                id="recording_permission"
                className="select"
                value={form.recording_permission}
                onChange={(event) =>
                  set("recording_permission", event.target.value as PermissionStatus)
                }
              >
                {PERMISSION_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <span className="hint">
                Without this, no recording artifact is created — the call still
                proceeds.
              </span>
            </div>

            <div className="permission-panel">
              <div className="permission-head">
                <label className="label" htmlFor="permission_notes">
                  Permission notes
                </label>
              </div>
              <input
                id="permission_notes"
                className="input"
                value={form.permission_notes}
                onChange={(event) => set("permission_notes", event.target.value)}
                placeholder="How and when permission was obtained"
              />
              <span className="hint">Stored with the consent record and audit trail.</span>
            </div>
          </div>

          <div className="divider mt-2" />

          <div className="mt-2">
            <label className="checkbox-row">
              <input
                type="checkbox"
                checked={form.do_not_contact}
                onChange={(event) => set("do_not_contact", event.target.checked)}
              />
              <span>
                <strong>Do Not Contact</strong>
                <div className="hint">
                  An absolute block. While set, the backend refuses every screening
                  call for this candidate regardless of other permissions.
                </div>
              </span>
            </label>

            {form.do_not_contact ? (
              <div className="field mt-1" style={{ maxWidth: "520px" }}>
                <label className="label" htmlFor="do_not_contact_reason">
                  Reason
                </label>
                <textarea
                  id="do_not_contact_reason"
                  className="textarea"
                  value={form.do_not_contact_reason}
                  onChange={(event) => set("do_not_contact_reason", event.target.value)}
                  placeholder="Why has this candidate opted out?"
                />
              </div>
            ) : null}
          </div>
        </div>
      </div>

      <div className="form-actions">
        <button type="button" className="btn" onClick={() => router.back()} disabled={saving}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary" disabled={saving}>
          {saving ? <span className="spinner" /> : null}
          {isEdit ? "Save changes" : "Create candidate"}
        </button>
      </div>
    </form>
  );
}
