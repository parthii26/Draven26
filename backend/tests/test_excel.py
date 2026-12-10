"""Excel import and export tests."""

from __future__ import annotations


def _drain_worker() -> None:
    """Run the durable queue to completion.

    M2 makes call execution asynchronous, so any test that needs a *finished*
    call must drive the worker. Kept as a tiny local helper rather than a fixture
    so the reason it is needed is visible at each call site.
    """
    from app.services.worker import CallWorker

    CallWorker().drain()

import io

import pytest
from openpyxl import Workbook, load_workbook


def _workbook_bytes(rows: list[list], headers: list[str] | None = None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers or [
        "Full Name",
        "Phone Number",
        "Email",
        "Current Location",
        "Total Experience (years)",
        "Relevant Experience (years)",
        "Skills",
    ])
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload(client, content: bytes, filename: str = "candidates.xlsx"):
    return client.post(
        "/api/candidates/import",
        files={
            "file": (
                filename,
                content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


# --------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------- #
def test_import_valid_rows(client):
    content = _workbook_bytes(
        [
            ["Import One", "+919000060001", "import1@example.invalid", "Bengaluru", 5, 3, "Python, SQL"],
            ["Import Two", "+919000060002", "import2@example.invalid", "Pune", 2.5, 2, "React"],
        ]
    )
    response = _upload(client, content)
    assert response.status_code == 200

    summary = response.json()
    assert summary["total_rows"] == 2
    assert summary["imported"] == 2
    assert summary["failed"] == 0
    assert summary["skipped_duplicates"] == 0
    assert len(summary["created_candidate_ids"]) == 2


def test_import_reports_invalid_rows_without_discarding_them(client):
    content = _workbook_bytes(
        [
            ["Good Row", "+919000060003", "good@example.invalid", "Chennai", 4, 3, "Java"],
            ["", "+919000060004", "noname@example.invalid", "Delhi", 1, 1, "Excel"],
            ["Bad Phone", "12", "badphone@example.invalid", "Mumbai", 1, 1, "Excel"],
            ["Bad Email", "+919000060005", "not-an-email", "Pune", 1, 1, "Excel"],
        ]
    )
    summary = _upload(client, content).json()

    assert summary["total_rows"] == 4
    assert summary["imported"] == 1
    assert summary["failed"] == 3

    errors = summary["errors"]
    assert len(errors) == 3
    reported_fields = {error["field"] for error in errors}
    assert "full_name" in reported_fields
    assert "phone_number" in reported_fields
    assert "email" in reported_fields
    # Row numbers point at the spreadsheet rows (header is row 1).
    assert {error["row"] for error in errors} == {3, 4, 5}


def test_import_detects_duplicates_against_existing_candidates(client, make_candidate):
    make_candidate(name="Existing", phone="+919000060006", email="existing@example.invalid")

    content = _workbook_bytes(
        [
            ["Duplicate Phone", "+919000060006", "new@example.invalid", "Pune", 1, 1, "SQL"],
            ["Brand New", "+919000060007", "brandnew@example.invalid", "Pune", 1, 1, "SQL"],
        ]
    )
    summary = _upload(client, content).json()

    assert summary["imported"] == 1
    assert summary["skipped_duplicates"] == 1
    assert summary["duplicate_rows"][0]["row"] == 2
    assert summary["duplicate_rows"][0]["existing_candidate_name"] == "Existing"


def test_import_missing_required_column_is_reported(client):
    content = _workbook_bytes([["No Phone Column"]], headers=["Full Name", "Email"])
    summary = _upload(client, content).json()

    assert summary["missing_required_columns"] == ["phone_number"]
    assert summary["imported"] == 0
    assert summary["errors"]


def test_import_skips_blank_rows(client):
    content = _workbook_bytes(
        [
            ["Real Row", "+919000060008", "real@example.invalid", "Pune", 1, 1, "SQL"],
            [None, None, None, None, None, None, None],
        ]
    )
    summary = _upload(client, content).json()
    assert summary["total_rows"] == 1
    assert summary["imported"] == 1


def test_import_rejects_non_xlsx(client):
    response = client.post(
        "/api/candidates/import",
        files={"file": ("candidates.csv", b"a,b,c", "text/csv")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "import_failed"


def test_import_records_audit_event(client, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    _upload(client, _workbook_bytes([["Audited", "+919000060009", None, "Pune", 1, 1, "SQL"]]))

    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "candidates.imported")
    ).all()
    assert len(events) == 1


def test_column_mapping_override(client):
    """Non-standard headers can be mapped explicitly."""
    content = _workbook_bytes(
        [["Mapped Person", "+919000060010", "mapped@example.invalid", "Pune", 2, 2, "Go"]],
        headers=["Candidate", "Mobile", "Email", "City", "Exp", "Rel Exp", "Skills"],
    )
    response = client.post(
        "/api/candidates/import",
        files={
            "file": (
                "mapped.xlsx",
                content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"column_mapping": '{"full_name": "Candidate", "phone_number": "Mobile"}'},
    )
    assert response.status_code == 200
    summary = response.json()
    assert summary["imported"] == 1
    assert summary["detected_columns"]["full_name"] == "Candidate"


# --------------------------------------------------------------------- #
# Template & export
# --------------------------------------------------------------------- #
def test_template_download_is_a_valid_workbook(client):
    response = client.get("/api/candidates/import/template")
    assert response.status_code == 200
    workbook = load_workbook(io.BytesIO(response.content))
    assert "Candidates" in workbook.sheetnames
    assert "Instructions" in workbook.sheetnames


def test_template_round_trips_through_import(client):
    template = client.get("/api/candidates/import/template").content

    response = client.post(
        "/api/candidates/import",
        files={
            "file": (
                "template.xlsx",
                template,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200
    # The template ships two synthetic example rows.
    assert response.json()["imported"] == 2


def test_export_contains_candidates_and_screening(client, make_candidate, make_job, make_application):
    candidate = make_candidate(name="Exported Person", phone="+919000060011")
    job = make_job(title="Export Job")
    application = make_application(candidate["id"], job["id"])

    client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    _drain_worker()

    response = client.get("/api/candidates/export/workbook")
    assert response.status_code == 200

    workbook = load_workbook(io.BytesIO(response.content))
    assert "Candidates" in workbook.sheetnames
    assert "Screening" in workbook.sheetnames

    candidate_sheet = workbook["Candidates"]
    names = [row[1] for row in candidate_sheet.iter_rows(min_row=2, values_only=True)]
    assert "Exported Person" in names

    screening_sheet = workbook["Screening"]
    field_keys = [
        row[11] for row in screening_sheet.iter_rows(min_row=2, values_only=True)
    ]
    assert any(key for key in field_keys)


def test_export_preserves_original_and_corrected_answers(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000060012")
    job = make_job(title="Export Correction Job")
    application = make_application(candidate["id"], job["id"])

    call = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    ).json()["call"]
    _drain_worker()
    answer = client.get(f"/api/calls/{call['id']}/answers").json()[0]
    client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": "HR VALUE"})

    workbook = load_workbook(
        io.BytesIO(client.get("/api/candidates/export/workbook").content)
    )
    sheet = workbook["Screening"]
    rows = [
        row for row in sheet.iter_rows(min_row=2, values_only=True)
        if row[11] == answer["field_key"]
    ]
    assert rows, "the corrected field should appear in the export"
    original_column, corrected_column = 13, 14
    assert rows[0][original_column] == answer["original_answer"]
    assert rows[0][corrected_column] == "HR VALUE"


def test_export_filtered_by_job(client, make_candidate, make_job, make_application):
    job_a = make_job(title="Job A")
    job_b = make_job(title="Job B")
    in_a = make_candidate(phone="+919000060013", email="a@example.invalid")
    in_b = make_candidate(phone="+919000060014", email="b@example.invalid")
    make_application(in_a["id"], job_a["id"])
    make_application(in_b["id"], job_b["id"])

    workbook = load_workbook(
        io.BytesIO(
            client.get("/api/candidates/export/workbook", params={"job_id": job_a["id"]}).content
        )
    )
    names = [
        row[1] for row in workbook["Candidates"].iter_rows(min_row=2, values_only=True)
    ]
    assert len(names) == 1
