from typing import Literal

from psycopg.rows import DictRow
from pydantic import BaseModel, NonNegativeInt

from fabrikam.api.http import HttpData, not_found, timestamp
from fabrikam.contracts.failures import (
    ExtractionFailure,
    ModelFailure,
    ReportFailure,
    TemplateFailure,
)
from fabrikam.contracts.word import (
    CorrectionSuggestion,
    MappingIssueCode,
    MappingSummary,
)
from fabrikam.database import Connection, fetch, rows

type Role = Literal["Consultant", "Manager"]
type JobState = Literal["queued", "running", "retry_wait", "succeeded", "failed"]
type AnalysisMilestone = Literal["checking_fields", "preparing_review"]
type JobError = (
    ModelFailure
    | Literal[
        "model_rate_limited",
        "model_request_over_budget",
        "model_call_failed",
        "internal_error",
    ]
)
type AnalysisError = JobError | TemplateFailure | Literal["template_analysis_failed"]
type ReportError = (
    JobError
    | ExtractionFailure
    | ReportFailure
    | Literal[
        "invalid_extraction_result",
        "report_render_failed",
        "not_a_cv",
        "pdf_page_limit_exceeded",
    ]
)


class TemplateCorrection(BaseModel):
    job_id: str
    revision: int
    state: JobState
    next_attempt_at: str | None = None
    suggestion: CorrectionSuggestion | None = None
    error_code: JobError | None = None


class Session(BaseModel):
    account_id: str
    username: str
    role: Role
    expires_at: str | None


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
    error_code: ReportError | None


class ReportArtifact(BaseModel):
    artifact_id: str
    generation_number: int
    cv_revision_id: str
    filename: str


class CandidateStatus(BaseModel):
    candidate_id: str
    position_id: str
    latest_cv_revision_id: str
    latest_cv_filename: str
    latest_attempt: ReportAttempt
    available_artifact: ReportArtifact | None


class PositionDetail(PositionSummary):
    active_template_version_id: str | None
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
    code: Literal[
        "file_too_large",
        "invalid_pdf",
        "pdf_password_required",
        "pdf_empty",
        "pdf_page_limit_exceeded",
    ]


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


class EditableTargets(BaseModel):
    field_id: str
    choices: list[ReviewChoice]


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
    analysis_milestone: AnalysisMilestone | None = None
    analysis_field_count: NonNegativeInt | None = None
    next_attempt_at: str | None
    error_code: AnalysisError | None
    review_state: Literal["pending", "reviewable", "confirmed", "canceled"]
    confirmed_version_id: str | None
    mapping: MappingSummary | None
    issues: list[ReviewIssue]
    editable_targets: list[EditableTargets]
    can_retry_analysis: bool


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
          state.active_version_id
        FROM positions p CROSS JOIN portal_state state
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
      j.error_code,
      a.id AS artifact_id, a.filename AS artifact_filename,
      aj.generation_number AS artifact_generation_number,
      aj.cv_revision_id AS artifact_revision_id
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
        "active_template_version_id": row["active_version_id"],
        "candidates": [candidate_status(candidate) for candidate in candidates],
    }


PROPOSALS = """
    SELECT p.id, p.filename, p.revision, p.state, p.review, p.summary, p.editable_targets,
      p.docx IS NOT NULL AS has_source,
      CASE WHEN p.review IS NOT NULL AND (
        (p.state = 'reviewable' AND p.editable_targets IS NULL)
        OR (p.summary IS NOT NULL AND p.summary->>'document_outline' IS NULL)
      ) THEN p.docx END AS legacy_source,
      j.id AS job_id, j.state AS job_state, j.next_attempt_at, j.error_code,
      j.template_analysis_progress->>'status' AS analysis_checkpoint,
      CASE WHEN j.state = 'running' AND jsonb_typeof(
        j.template_analysis_progress #> '{draft,review,mapping,fields}'
      ) = 'array' THEN jsonb_array_length(jsonb_path_query_array(
        j.template_analysis_progress #> '{draft,review,mapping}',
        'strict $.**.fields[*] ? (@.type() == "object")', '{}', true
      )) END AS analysis_field_count,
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


_RETRYABLE_ANALYSIS_ERRORS = (
    set(TemplateFailure) - {TemplateFailure.WORD_UNREADABLE}
    | set(ModelFailure)
    | {
        "template_analysis_failed",
        "model_rate_limited",
        "model_call_failed",
        "internal_error",
    }
)


def can_retry_analysis(row: DictRow) -> bool:
    return (
        row["state"] == "pending"
        and row["job_state"] == "failed"
        and row["has_source"]
        and row["error_code"] in _RETRYABLE_ANALYSIS_ERRORS
    )


def analysis_milestone(row: DictRow) -> AnalysisMilestone | None:
    if row["state"] != "pending" or row["job_state"] != "running":
        return None
    match row.get("analysis_checkpoint"):
        case "repair_ready" | "repair_started" | "review_ready" | "reflection_ready":
            return "checking_fields"
        case "reflected":
            return "preparing_review"
        case _:
            return None


def proposal_view(row: DictRow) -> HttpData:
    milestone = analysis_milestone(row)
    editable_targets = (
        row["editable_targets"]
        if row["state"] == "reviewable" and row["has_source"]
        else None
    )
    eligible_choices = {
        field["field_id"]: field["choices"] for field in editable_targets or []
    }
    issues: list[HttpData] = []
    if row["review"] is not None:
        for issue in row["review"]["issues"]:
            if issue["severity"] != "blocking":
                continue
            choices = (
                eligible_choices.get(issue["field_id"], [])
                if editable_targets is not None
                else issue["choices"]
            )
            issues.append(
                {
                    "code": issue["code"],
                    "message": issue["message"],
                    "severity": issue["severity"],
                    "field_id": issue["field_id"],
                    "group_id": issue["group_id"],
                    "location": issue["location"],
                    "choices": [
                        {"id": choice["id"], "context": choice["context"]}
                        for choice in choices
                    ],
                }
            )
    return {
        "proposal_id": row["id"],
        "filename": row["filename"],
        "revision": row["revision"],
        "analysis_job_id": row["job_id"],
        "analysis_state": row["job_state"] if row["job_state"] != "canceled" else None,
        "analysis_milestone": milestone,
        "analysis_field_count": row.get("analysis_field_count") if milestone else None,
        "next_attempt_at": timestamp(row["next_attempt_at"]),
        "error_code": row["error_code"],
        "review_state": row["state"],
        "confirmed_version_id": row["confirmed_version_id"],
        "mapping": row["summary"],
        "issues": issues,
        "editable_targets": editable_targets or [],
        "can_retry_analysis": can_retry_analysis(row),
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
