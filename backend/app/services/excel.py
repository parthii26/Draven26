"""Excel import and export.

Import guarantees
-----------------
* **Column mapping is explicit.** Headers are matched case-insensitively
  against a documented alias table, with optional ``column_mapping`` overrides.
* **Row-level error reporting.** Invalid rows are never silently dropped: each
  failure is returned with its row number, the offending field and a message.
* **Duplicate detection.** Rows colliding with an existing candidate (by
  normalised phone or email) are reported as duplicates, not imported twice.
* **No partial silent writes.** Valid rows are created; invalid rows are
  reported. The summary states exactly what happened.

Export
------
Produces two sheets: ``Candidates`` and ``Screening`` (one row per extracted
answer with its HR correction and review state).
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, BinaryIO, Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain_enums import CandidateSource
from app.errors import ImportError_
from app.models import Application, Call, Candidate, Job, ScreeningAnswer
from app.schemas.candidates import CandidateCreate
from app.services import candidates as candidate_service
from app.services.audit import record_audit
from app.utils.normalization import normalise_email, normalise_phone, split_skills

logger = logging.getLogger("draven.excel")

MAX_ROW_ERRORS = 500


# --------------------------------------------------------------------- #
# Column definitions
# --------------------------------------------------------------------- #
#: canonical field -> accepted header aliases (compared case-insensitively)
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "full_name": ("full name", "name", "candidate name", "candidate"),
    "phone_number": ("phone", "phone number", "mobile", "mobile number", "contact number"),
    "email": ("email", "email address", "e-mail"),
    "current_location": ("location", "current location", "city", "based in"),
    "total_experience_years": ("total experience", "total exp", "experience", "total experience years"),
    "relevant_experience_years": ("relevant experience", "relevant exp", "relevant experience years"),
    "skills": ("skills", "key skills", "skill set"),
}

REQUIRED_COLUMNS: tuple[str, ...] = ("full_name", "phone_number")

#: Header used in the export/template workbook for each canonical field.
EXPORT_HEADERS: dict[str, str] = {
    "full_name": "Full Name",
    "phone_number": "Phone Number",
    "email": "Email",
    "current_location": "Current Location",
    "total_experience_years": "Total Experience (years)",
    "relevant_experience_years": "Relevant Experience (years)",
    "skills": "Skills",
}


@dataclass
class RowError:
    row: int
    field: Optional[str]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"row": self.row, "field": self.field, "message": self.message}


@dataclass
class ImportSummary:
    total_rows: int = 0
    imported: int = 0
    skipped_duplicates: int = 0
    failed: int = 0
    created_candidate_ids: list[int] = field(default_factory=list)
    duplicate_rows: list[dict[str, Any]] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    detected_columns: dict[str, Optional[str]] = field(default_factory=dict)
    missing_required: list[str] = field(default_factory=list)
    source_file: Optional[str] = None

    @property
    def ok(self) -> bool:
        return not self.missing_required and self.failed == 0 and self.imported > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "total_rows": self.total_rows,
            "imported": self.imported,
            "skipped_duplicates": self.skipped_duplicates,
            "failed": self.failed,
            "created_candidate_ids": self.created_candidate_ids,
            "duplicate_rows": self.duplicate_rows,
            "missing_required_columns": self.missing_required,
            "detected_columns": self.detected_columns,
            "errors": [error.to_dict() for error in self.errors[:MAX_ROW_ERRORS]],
            "errors_truncated": len(self.errors) > MAX_ROW_ERRORS,
            "canonical_columns": {
                key: list(aliases) for key, aliases in COLUMN_ALIASES.items()
            },
            "required_columns": list(REQUIRED_COLUMNS),
        }


# --------------------------------------------------------------------- #
# Header resolution
# --------------------------------------------------------------------- #
def _normalise_header(value: object) -> str:
    return str(value or "").strip().lower().replace("_", " ")


def _resolve_columns(
    headers: list[str], column_mapping: Optional[dict[str, str]] = None
) -> dict[str, Optional[int]]:
    """Map canonical field -> column index.

    ``column_mapping`` maps canonical field -> the exact header text to use,
    letting HR point at a non-standard sheet without renaming columns.
    """
    lookup: dict[str, int] = {}
    for index, header in enumerate(headers):
        key = _normalise_header(header)
        if key and key not in lookup:
            lookup[key] = index

    mapping: dict[str, Optional[int]] = {}
    for canonical, aliases in COLUMN_ALIASES.items():
        # Explicit override wins.
        if column_mapping and canonical in column_mapping:
            override = _normalise_header(column_mapping[canonical])
            mapping[canonical] = lookup.get(override)
            continue
        for alias in aliases:
            if alias in lookup:
                mapping[canonical] = lookup[alias]
                break
        else:
            mapping[canonical] = None
    return mapping


def _cell(row: tuple, index: Optional[int]) -> Any:
    if index is None or index >= len(row):
        return None
    return row[index]


# --------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------- #
def import_candidates(
    db: Session,
    file_obj: BinaryIO,
    *,
    filename: Optional[str] = None,
    column_mapping: Optional[dict[str, str]] = None,
    default_source: CandidateSource = CandidateSource.EXCEL_IMPORT,
    actor: str = "local-hr-agent",
) -> ImportSummary:
    """Import candidates from an .xlsx workbook (first worksheet)."""
    summary = ImportSummary(source_file=filename)

    try:
        workbook = load_workbook(file_obj, read_only=True, data_only=True)
    except Exception as exc:
        raise ImportError_(
            "The uploaded file could not be read as an Excel workbook (.xlsx).",
            details={"reason": str(exc)},
        ) from exc

    try:
        sheet = workbook.active
        if sheet is None:
            raise ImportError_("The workbook contains no worksheets.")

        rows = sheet.iter_rows(values_only=True)
        try:
            header_row = next(rows)
        except StopIteration as exc:
            raise ImportError_("The workbook is empty.") from exc

        headers = [str(value) if value is not None else "" for value in header_row]
        mapping = _resolve_columns(headers, column_mapping)
        summary.detected_columns = {
            canonical: (headers[index] if index is not None else None)
            for canonical, index in mapping.items()
        }

        missing = [c for c in REQUIRED_COLUMNS if mapping.get(c) is None]
        if missing:
            summary.missing_required = missing
            summary.errors.append(
                RowError(
                    row=1,
                    field=", ".join(missing),
                    message=(
                        "Required column(s) not found. Expected any of the "
                        "documented header aliases."
                    ),
                )
            )
            return summary

        for offset, row in enumerate(rows, start=2):
            if row is None or all(cell is None or str(cell).strip() == "" for cell in row):
                continue  # skip blank rows silently — they carry no data
            summary.total_rows += 1
            _import_row(db, row, offset, mapping, summary, default_source, actor)

    finally:
        workbook.close()

    record_audit(
        db,
        entity_type="candidate",
        entity_id=0,
        action="candidates.imported",
        change_summary={
            "file": {"from": None, "to": filename},
            "imported": {"from": None, "to": summary.imported},
            "skipped_duplicates": {"from": None, "to": summary.skipped_duplicates},
            "failed": {"from": None, "to": summary.failed},
        },
        entity_label=filename or "Excel import",
        actor=actor,
    )
    db.flush()
    return summary


def _import_row(
    db: Session,
    row: tuple,
    row_number: int,
    mapping: dict[str, Optional[int]],
    summary: ImportSummary,
    default_source: CandidateSource,
    actor: str,
) -> None:
    """Validate and import a single spreadsheet row."""
    raw_name = _cell(row, mapping.get("full_name"))
    raw_phone = _cell(row, mapping.get("phone_number"))
    raw_email = _cell(row, mapping.get("email"))

    name = str(raw_name).strip() if raw_name is not None else ""
    phone = str(raw_phone).strip() if raw_phone is not None else ""

    # Excel sometimes stores numbers as floats: 919000000001.0
    if isinstance(raw_phone, float) and raw_phone.is_integer():
        phone = str(int(raw_phone))

    if not name:
        summary.failed += 1
        summary.errors.append(RowError(row_number, "full_name", "Full name is required."))
        return
    if not phone:
        summary.failed += 1
        summary.errors.append(
            RowError(row_number, "phone_number", "Phone number is required.")
        )
        return

    try:
        normalise_phone(phone)
    except ValueError as exc:
        summary.failed += 1
        summary.errors.append(RowError(row_number, "phone_number", str(exc)))
        return

    email_value = str(raw_email).strip() if raw_email is not None else ""
    if email_value:
        try:
            normalise_email(email_value)
        except ValueError as exc:
            summary.failed += 1
            summary.errors.append(RowError(row_number, "email", str(exc)))
            return
    else:
        email_value = ""

    # Duplicate detection before creation.
    existing = candidate_service.find_duplicate(
        db, phone_number=phone, email=email_value or None
    )
    if existing is not None:
        summary.skipped_duplicates += 1
        summary.duplicate_rows.append(
            {
                "row": row_number,
                "existing_candidate_id": existing.id,
                "existing_candidate_name": existing.full_name,
                "phone_number": phone,
                "reason": "A candidate with this phone number or email already exists.",
            }
        )
        return

    raw_location = _cell(row, mapping.get("current_location"))
    raw_total = _cell(row, mapping.get("total_experience_years"))
    raw_relevant = _cell(row, mapping.get("relevant_experience_years"))
    raw_skills = _cell(row, mapping.get("skills"))

    from app.utils.normalization import parse_float

    try:
        total_exp = parse_float(raw_total, "Total experience")
        relevant_exp = parse_float(raw_relevant, "Relevant experience")
    except ValueError as exc:
        summary.failed += 1
        summary.errors.append(RowError(row_number, "experience", str(exc)))
        return

    try:
        payload = CandidateCreate(
            full_name=name,
            phone_number=phone,
            email=email_value or None,
            current_location=str(raw_location).strip() if raw_location else None,
            total_experience_years=total_exp,
            relevant_experience_years=relevant_exp,
            skills=split_skills(raw_skills),
            candidate_source=default_source,
        )
        candidate = candidate_service.create_candidate(db, payload)
    except Exception as exc:  # noqa: BLE001 - one bad row must not abort the import
        summary.failed += 1
        message = getattr(exc, "message", str(exc))
        summary.errors.append(RowError(row_number, None, str(message)))
        return

    summary.imported += 1
    summary.created_candidate_ids.append(candidate.id)


# --------------------------------------------------------------------- #
# Template
# --------------------------------------------------------------------- #
def build_import_template() -> bytes:
    """Return a starter .xlsx with the documented headers and two example rows."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Candidates"

    headers = [EXPORT_HEADERS[key] for key in COLUMN_ALIASES]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(horizontal="left")

    # Clearly synthetic example rows.
    sheet.append(
        [
            "Example Candidate A",
            "+919000000101",
            "example.a@example.invalid",
            "Bengaluru, Karnataka",
            5,
            3,
            "Python, SQL, Excel",
        ]
    )
    sheet.append(
        [
            "Example Candidate B",
            "+919000000102",
            "example.b@example.invalid",
            "Pune, Maharashtra",
            2.5,
            2,
            "React, TypeScript",
        ]
    )

    widths = [24, 18, 28, 24, 22, 24, 30]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"

    notes = workbook.create_sheet("Instructions")
    notes.append(["Draven — candidate import instructions"])
    notes["A1"].font = Font(bold=True, size=13)
    notes.append([])
    notes.append(["1.", "Use the 'Candidates' sheet. Do not rename the columns."])
    notes.append(["2.", "Full Name and Phone Number are required on every row."])
    notes.append(
        ["3.", "Accepted header aliases are listed below; matching is case-insensitive."]
    )
    notes.append([])
    notes.append(["Field", "Accepted headers"])
    for cell in notes[7]:
        cell.font = Font(bold=True)
    for canonical, aliases in COLUMN_ALIASES.items():
        notes.append([canonical, "", ". ".join(aliases)])
        notes.cell(row=notes.max_row, column=2).value = " / ".join(aliases)
    notes.append([])
    notes.append(
        [
            "",
            "Rows that fail validation are reported with their row number and are "
            "not imported. Duplicate phone/email rows are skipped and reported.",
        ]
    )
    notes.column_dimensions["A"].width = 20
    notes.column_dimensions["B"].width = 90

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------- #
CANDIDATE_EXPORT_HEADERS = [
    "Candidate ID",
    "Full Name",
    "Phone Number",
    "Email",
    "Current Location",
    "Total Experience (years)",
    "Relevant Experience (years)",
    "Skills",
    "Source",
    "Contact Permission",
    "AI Processing Permission",
    "Recording Permission",
    "Do Not Contact",
    "Applications",
    "Created At",
]

SCREENING_EXPORT_HEADERS = [
    "Call ID",
    "Candidate ID",
    "Candidate Name",
    "Job Title",
    "Application Status",
    "Call Status",
    "Call Outcome",
    "Simulated",
    "Call Started",
    "Duration (seconds)",
    "Recording Status",
    "Field Key",
    "Question",
    "AI Extracted Answer",
    "HR Corrected Answer",
    "HR Comment",
    "Review Status",
    "Confidence",
    "Evidence",
]


def export_candidates_workbook(
    db: Session,
    *,
    job_id: Optional[int] = None,
    include_screening: bool = True,
) -> bytes:
    """Build the export workbook.

    ``job_id`` restricts the export to candidates with an application to that
    job. ``include_screening`` adds the per-answer screening sheet.
    """
    workbook = Workbook()

    candidate_sheet = workbook.active
    candidate_sheet.title = "Candidates"
    candidate_sheet.append(CANDIDATE_EXPORT_HEADERS)
    _style_header(candidate_sheet)

    stmt = select(Candidate).order_by(Candidate.id)
    candidates = db.scalars(stmt).all()

    if job_id is not None:
        allowed = set(
            db.scalars(
                select(Application.candidate_id).where(Application.job_id == job_id)
            ).all()
        )
        candidates = [c for c in candidates if c.id in allowed]

    for candidate in candidates:
        applications = db.scalars(
            select(Application).where(Application.candidate_id == candidate.id)
        ).all()
        summary = "; ".join(
            f"#{a.id} {_job_title(db, a.job_id)} [{a.recruitment_status}]"
            for a in applications
        )
        candidate_sheet.append(
            [
                candidate.id,
                candidate.full_name,
                candidate.phone_number,
                candidate.email or "",
                candidate.current_location or "",
                candidate.total_experience_years,
                candidate.relevant_experience_years,
                ", ".join(candidate.skills or []),
                candidate.candidate_source,
                candidate.contact_permission,
                candidate.ai_processing_permission,
                candidate.recording_permission,
                "Yes" if candidate.do_not_contact else "No",
                summary,
                _iso(candidate.created_at),
            ]
        )

    _autosize(candidate_sheet, CANDIDATE_EXPORT_HEADERS)

    if include_screening:
        screening_sheet = workbook.create_sheet("Screening")
        screening_sheet.append(SCREENING_EXPORT_HEADERS)
        _style_header(screening_sheet)

        call_stmt = (
            select(Call)
            .join(Application, Call.application_id == Application.id)
            .order_by(Call.id)
        )
        if job_id is not None:
            call_stmt = call_stmt.where(Application.job_id == job_id)

        for call in db.scalars(call_stmt).all():
            candidate = db.get(Candidate, call.candidate_id)
            application = db.get(Application, call.application_id)
            job = db.get(Job, application.job_id) if application else None
            answers = db.scalars(
                select(ScreeningAnswer)
                .where(ScreeningAnswer.call_id == call.id)
                .order_by(ScreeningAnswer.display_order, ScreeningAnswer.id)
            ).all()

            if not answers:
                screening_sheet.append(
                    [
                        call.id,
                        call.candidate_id,
                        candidate.full_name if candidate else "",
                        job.title if job else "",
                        application.recruitment_status if application else "",
                        call.call_status,
                        call.call_outcome or "",
                        "Yes" if call.is_simulated else "No",
                        _iso(call.started_at),
                        call.duration_seconds,
                        call.recording_status,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                    ]
                )
                continue

            for answer in answers:
                screening_sheet.append(
                    [
                        call.id,
                        call.candidate_id,
                        candidate.full_name if candidate else "",
                        job.title if job else "",
                        application.recruitment_status if application else "",
                        call.call_status,
                        call.call_outcome or "",
                        "Yes" if call.is_simulated else "No",
                        _iso(call.started_at),
                        call.duration_seconds,
                        call.recording_status,
                        answer.field_key,
                        answer.question_text,
                        answer.original_answer or "",
                        answer.hr_answer or "",
                        answer.hr_comment or "",
                        answer.review_status,
                        answer.confidence,
                        answer.evidence_reference or "",
                    ]
                )

        _autosize(screening_sheet, SCREENING_EXPORT_HEADERS)

    record_audit(
        db,
        entity_type="candidate",
        entity_id=0,
        action="candidates.exported",
        change_summary={
            "candidate_count": {"from": None, "to": len(candidates)},
            "job_filter": {"from": None, "to": job_id},
            "include_screening": {"from": None, "to": include_screening},
        },
        entity_label="Excel export",
    )

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _job_title(db: Session, job_id: int) -> str:
    job = db.get(Job, job_id)
    return job.title if job else f"job {job_id}"


def _iso(value: Optional[datetime]) -> str:
    return value.isoformat() if value else ""


def _style_header(sheet) -> None:
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(horizontal="left")
    sheet.freeze_panes = "A2"


def _autosize(sheet, headers: list[str]) -> None:
    for index, header in enumerate(headers, start=1):
        longest = len(header)
        for row in sheet.iter_rows(
            min_row=2, min_col=index, max_col=index, values_only=True
        ):
            value = row[0]
            if value is not None:
                longest = max(longest, len(str(value)))
        sheet.column_dimensions[get_column_letter(index)].width = min(
            max(12, longest + 2), 48
        )
