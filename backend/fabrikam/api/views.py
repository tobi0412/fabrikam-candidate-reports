from typing import Literal

from psycopg.rows import DictRow
from pydantic import BaseModel

from fabrikam.api.http import HttpData, not_found, timestamp
from fabrikam.contracts.render import KeepLabelField
from fabrikam.contracts.word import MappingIssueCode, MappingSummary
from fabrikam.database import Connection, fetch, rows

type Role = Literal["Consultant", "Manager"]
type JobState = Literal["queued", "running", "retry_wait", "succeeded", "failed"]
type WarningCode = Literal["cover_letter_partial"]
type JobError = Literal[
    "model_rate_limited",
    "model_request_over_budget",
    "model_call_failed",
    "internal_error",
]
type AnalysisError = JobError | Literal["template_analysis_failed"]
type ReportError = (
    JobError | Literal["invalid_extraction_result", "report_render_failed"]
)


class Session(BaseModel):
    account_id: str
    username: str
    role: Role
    expires_at: str


class PositionSummary(BaseModel):
    position_id: str
    job_title: str
    hiring_company: str
    created_by: str
    created_at: str


class ReportAttempt(BaseModel):
    job_id: str
    generation_number: int
    cv_revision_id: str
    state: JobState
    next_attempt_at: str | None
    warning_code: WarningCode | None
    error_code: ReportError | None


class ReportArtifact(BaseModel):
    artifact_id: str
    generation_number: int
    cv_revision_id: str
    filename: str
    warning_code: WarningCode | None


class CandidateStatus(BaseModel):
    candidate_id: str
    position_id: str
    latest_cv_revision_id: str
    latest_cv_filename: str
    latest_attempt: ReportAttempt
    available_artifact: ReportArtifact | None


class PositionDetail(PositionSummary):
    pinned_template_version_id: str | None
    effective_template_version_id: str | None
    available_keep_label_fields: list[KeepLabelField]
    keep_label_field_ids: list[str]
    candidates: list[CandidateStatus]


class PositionList(BaseModel):
    positions: list[PositionSummary]


class AcceptedFile(BaseModel):
    file_index: int
    candidate_id: str
    cv_revision_id: str
    job_id: str


class FileIssue(BaseModel):
    file_index: int
    code: Literal["file_too_large", "invalid_pdf"]


class BatchResult(BaseModel):
    accepted: list[AcceptedFile]
    issues: list[FileIssue]


class RevisionCreated(BaseModel):
    candidate_id: str
    cv_revision_id: str


class GenerationQueued(BaseModel):
    job_id: str
    generation_number: int
    cv_revision_id: str


class ReviewChoice(BaseModel):
    id: str
    context: str


class ReviewIssue(BaseModel):
    code: MappingIssueCode
    message: str
    severity: Literal["warning", "blocking"]
    field_id: str | None
    group_id: str | None
    location: str | None
    choices: list[ReviewChoice]


class TemplateProposal(BaseModel):
    proposal_id: str
    filename: str
    revision: int
    analysis_job_id: str
    analysis_state: JobState | None
    next_attempt_at: str | None
    error_code: AnalysisError | None
    review_state: Literal["pending", "reviewable", "confirmed", "canceled"]
    confirmed_version_id: str | None
    mapping: MappingSummary | None
    issues: list[ReviewIssue]


class TemplateVersion(BaseModel):
    template_version_id: str
    proposal_id: str
    filename: str
    confirmed_at: str
    is_active: bool


class TemplateList(BaseModel):
    active_version_id: str | None
    proposals: list[TemplateProposal]
    versions: list[TemplateVersion]


def position_summary(row: DictRow) -> HttpData:
    return {
        "position_id": row["id"],
        "job_title": row["job_title"],
        "hiring_company": row["hiring_company"],
        "created_by": row["created_by"],
        "created_at": timestamp(row["created_at"]),
    }


async def position(connection: Connection, position_id: str) -> DictRow:
    row = await fetch(
        connection,
        """
        SELECT p.id, p.job_title, p.hiring_company, p.created_by, p.created_at,
          p.pinned_version_id, v.id AS effective_version_id, v.checklist,
          s.field_ids AS keep_label_field_ids
        FROM positions p CROSS JOIN portal_state state
        LEFT JOIN template_versions v ON v.id = COALESCE(p.pinned_version_id, state.active_version_id)
        LEFT JOIN position_checklists s ON s.position_id = p.id AND s.version_id = v.id
        WHERE p.id = %s
        """,
        (position_id,),
    )
    if row is None:
        raise not_found()
    return row


CANDIDATES = """
    SELECT c.id, c.position_id, c.latest_cv_revision_id, cv.filename AS latest_cv_filename,
      j.id AS job_id, j.generation_number, j.cv_revision_id, j.state, j.next_attempt_at,
      j.warning_code, j.error_code,
      a.id AS artifact_id, a.filename AS artifact_filename,
      aj.generation_number AS artifact_generation_number,
      aj.cv_revision_id AS artifact_revision_id, aj.warning_code AS artifact_warning_code
    FROM candidates c
    JOIN cv_revisions cv ON cv.id = c.latest_cv_revision_id
    JOIN LATERAL (
      SELECT * FROM jobs WHERE candidate_id = c.id ORDER BY generation_number DESC LIMIT 1
    ) j ON TRUE
    LEFT JOIN report_artifacts a ON a.id = c.available_artifact_id
    LEFT JOIN jobs aj ON aj.id = a.job_id
"""


def candidate_status(row: DictRow) -> HttpData:
    artifact = None
    if row["artifact_id"] is not None:
        artifact = {
            "artifact_id": row["artifact_id"],
            "generation_number": row["artifact_generation_number"],
            "cv_revision_id": row["artifact_revision_id"],
            "filename": row["artifact_filename"],
            "warning_code": row["artifact_warning_code"],
        }
    return {
        "candidate_id": row["id"],
        "position_id": row["position_id"],
        "latest_cv_revision_id": row["latest_cv_revision_id"],
        "latest_cv_filename": row["latest_cv_filename"],
        "latest_attempt": {
            "job_id": row["job_id"],
            "generation_number": row["generation_number"],
            "cv_revision_id": row["cv_revision_id"],
            "state": row["state"],
            "next_attempt_at": timestamp(row["next_attempt_at"]),
            "warning_code": row["warning_code"],
            "error_code": row["error_code"],
        },
        "available_artifact": artifact,
    }


async def position_detail(connection: Connection, row: DictRow) -> HttpData:
    candidates = await rows(
        connection,
        CANDIDATES
        + """
        WHERE c.position_id = %s ORDER BY c.created_at, c.id
        """,
        (row["id"],),
    )
    return {
        **position_summary(row),
        "pinned_template_version_id": row["pinned_version_id"],
        "effective_template_version_id": row["effective_version_id"],
        "available_keep_label_fields": row["checklist"] or [],
        "keep_label_field_ids": row["keep_label_field_ids"] or [],
        "candidates": [candidate_status(candidate) for candidate in candidates],
    }


PROPOSALS = """
    SELECT p.id, p.filename, p.revision, p.state, p.review, p.summary,
      j.id AS job_id, j.state AS job_state, j.next_attempt_at, j.error_code,
      v.id AS confirmed_version_id
    FROM template_proposals p
    JOIN jobs j ON j.proposal_id = p.id
    LEFT JOIN template_versions v ON v.proposal_id = p.id
"""

VERSIONS = """
    SELECT v.id, v.proposal_id, p.filename, v.confirmed_at,
      COALESCE(s.active_version_id = v.id, FALSE) AS is_active
    FROM template_versions v JOIN template_proposals p ON p.id = v.proposal_id
    CROSS JOIN portal_state s
"""


async def proposal(connection: Connection, proposal_id: str) -> DictRow:
    row = await fetch(connection, PROPOSALS + " WHERE p.id = %s", (proposal_id,))
    if row is None:
        raise not_found()
    return row


def proposal_view(row: DictRow) -> HttpData:
    issues: list[HttpData] = []
    if row["review"] is not None:
        for issue in row["review"]["issues"]:
            issues.append(
                {
                    **issue,
                    "choices": [
                        {"id": choice["id"], "context": choice["context"]}
                        for choice in issue["choices"]
                    ],
                }
            )
    return {
        "proposal_id": row["id"],
        "filename": row["filename"],
        "revision": row["revision"],
        "analysis_job_id": row["job_id"],
        "analysis_state": row["job_state"] if row["job_state"] != "canceled" else None,
        "next_attempt_at": timestamp(row["next_attempt_at"]),
        "error_code": row["error_code"],
        "review_state": row["state"],
        "confirmed_version_id": row["confirmed_version_id"],
        "mapping": row["summary"],
        "issues": issues,
    }


def version_view(row: DictRow) -> HttpData:
    return {
        "template_version_id": row["id"],
        "proposal_id": row["proposal_id"],
        "filename": row["filename"],
        "confirmed_at": timestamp(row["confirmed_at"]),
        "is_active": row["is_active"],
    }


async def version(connection: Connection, version_id: str) -> HttpData:
    row = await fetch(connection, VERSIONS + " WHERE v.id = %s", (version_id,))
    if row is None:
        raise not_found()
    return version_view(row)
