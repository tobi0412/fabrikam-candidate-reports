import json

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

from fabrikam.api.candidates import WORD_MEDIA, reply, require_valid_file, submission
from fabrikam.api.dependencies import Database, Manager, PortalConfig
from fabrikam.api.http import (
    ApiError,
    ConfirmTemplate,
    CorrectionRequest,
    DocumentViewRequest,
    FieldMutation,
    FieldOptionsRequest,
    HttpData,
    MappingSelection,
    TemplateRevision,
    invalid,
    invalidate_submissions,
    not_found,
    read_json,
    read_uploads,
    require_empty,
    timestamp,
)
from fabrikam.api.openapi import transport
from fabrikam.api.views import (
    PROPOSALS,
    VERSIONS,
    TemplateCorrection,
    TemplateList,
    TemplateProposal,
    TemplateVersion,
    can_retry_analysis,
    proposal,
    proposal_view,
    version,
    version_view,
)
from fabrikam.contracts.render import RenderError
from fabrikam.contracts.word import (
    CorrectionResult,
    DocumentPages,
    FieldEditError,
    FieldEditorOptions,
    InvalidMappingChoice,
    MappingReview,
    MappingValidationError,
)
from fabrikam.database import Connection, fetch, new_id, rows, write_lock
from fabrikam.docx.document_view import (
    DocumentViewBusy,
    DocumentViewError,
    render_document_view,
)
from fabrikam.docx.slots import unmapped_placeholder_message

router = APIRouter()


def require_revision(record: DictRow, expected_revision: int) -> None:
    if expected_revision != record["revision"]:
        raise ApiError(
            409,
            "template_proposal_changed",
            "Reload the current template review.",
            current_revision=record["revision"],
        )


def require_reviewable(record: DictRow, expected_revision: int) -> None:
    require_revision(record, expected_revision)
    if record["state"] != "reviewable" or not record["has_source"]:
        raise ApiError(
            409, "template_not_reviewable", "The template is unavailable for review."
        )


def mapping_review(record: DictRow) -> MappingReview:
    return MappingReview.model_validate_json(json.dumps(record["review"]))


def mapping_blocked() -> ApiError:
    return ApiError(
        409, "template_mapping_blocked", "Resolve the blocking mapping issues first."
    )


async def source(connection: Connection, proposal_id: str) -> bytes:
    row = await fetch(
        connection, "SELECT docx FROM template_proposals WHERE id = %s", (proposal_id,)
    )
    assert row is not None and row["docx"] is not None
    return row["docx"]


async def editable_choices(
    config: PortalConfig, docx: bytes, review: MappingReview
) -> list[HttpData]:
    fields = await run_in_threadpool(config.word.editable_targets, docx, review)
    return [
        {
            "field_id": field.field_id,
            "choices": [
                {"id": choice.id, "context": choice.context} for choice in field.choices
            ],
        }
        for field in fields
    ]


async def save_mapping(
    connection: Connection,
    config: PortalConfig,
    id: str,
    docx: bytes,
    review: MappingReview,
) -> Response:
    summary = await run_in_threadpool(config.word.describe_mapping, docx, review)
    choices = await editable_choices(config, docx, review)
    await connection.execute(
        """
        UPDATE template_proposals SET review = %s, summary = %s,
          editable_targets = %s, revision = revision + 1
        WHERE id = %s
        """,
        (
            Jsonb(review.model_dump(mode="json")),
            Jsonb(summary.model_dump(mode="json")),
            Jsonb(choices),
            id,
        ),
    )
    return JSONResponse(proposal_view(await proposal(connection, id)))


async def cache_legacy_review(
    config: PortalConfig, connection: Connection, record: DictRow
) -> None:
    docx = record["legacy_source"]
    if docx is None:
        return
    review = mapping_review(record)
    choices = None
    summary = None
    if record["state"] == "reviewable" and record["editable_targets"] is None:
        try:
            choices = await editable_choices(config, docx, review)
        except MappingValidationError:
            choices = []
        record["editable_targets"] = choices
    saved_summary = record["summary"]
    if saved_summary is not None and saved_summary.get("document_outline") is None:
        try:
            described = await run_in_threadpool(
                config.word.describe_mapping, docx, review
            )
            summary = described.model_dump(mode="json")
            record["summary"] = summary
        except MappingValidationError:
            pass
    if choices is None and summary is None:
        return
    # A concurrent edit can publish a newer summary while the Word package opens.
    await connection.execute(
        """
        UPDATE template_proposals
        SET editable_targets = COALESCE(editable_targets, %s),
            summary = CASE WHEN summary->>'document_outline' IS NULL
              THEN COALESCE(%s, summary) ELSE summary END
        WHERE id = %s AND revision = %s AND state = %s
        """,
        (
            Jsonb(choices) if choices is not None else None,
            Jsonb(summary) if summary is not None else None,
            record["id"],
            record["revision"],
            record["state"],
        ),
    )


@router.get("/templates", response_model=TemplateList)
async def list_templates(
    request: Request, _: Manager, config: PortalConfig, connection: Database
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await connection.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        state = await fetch(connection, "SELECT active_version_id FROM portal_state")
        assert state is not None
        proposals = await rows(
            connection, PROPOSALS + " ORDER BY p.created_at DESC, p.id"
        )
        versions = await rows(
            connection, VERSIONS + " ORDER BY v.confirmed_at DESC, v.id"
        )
    for record in proposals:
        await cache_legacy_review(config, connection, record)
    return JSONResponse(
        {
            "active_version_id": state["active_version_id"],
            "proposals": [proposal_view(record) for record in proposals],
            "versions": [version_view(record) for record in versions],
        }
    )


@router.post(
    "/templates",
    status_code=202,
    response_model=TemplateProposal,
    openapi_extra=transport("file", keyed=True),
)
async def upload_template(
    request: Request, session: Manager, config: PortalConfig, connection: Database
) -> JSONResponse:
    async with read_uploads(request, batch=False, extension="docx") as (upload,):
        repeat = submission(
            request, session, "template.upload", "", upload.fingerprint_parts()
        )
        async with connection.transaction():
            await write_lock(connection)
            if saved := await repeat.replay(connection, config.clock()):
                status, body = saved
                return reply(
                    (
                        status,
                        {"editable_targets": [], "can_retry_analysis": False, **body},
                    )
                )
            data = await require_valid_file(
                upload, config.word.validate_docx_upload, "invalid_docx"
            )
            proposal_id, job_id = new_id(), new_id()
            now = config.clock()
            await connection.execute(
                "INSERT INTO template_proposals (id, filename, docx, created_at) VALUES (%s, %s, %s, %s)",
                (proposal_id, upload.filename, data, now),
            )
            await connection.execute(
                "INSERT INTO jobs (id, proposal_id, created_at) VALUES (%s, %s, %s)",
                (job_id, proposal_id, now),
            )
            body = proposal_view(await proposal(connection, proposal_id))
            return reply(
                await repeat.remember(
                    connection, config.clock(), 202, body, [proposal_id]
                )
            )


@router.get("/templates/{id}", response_model=TemplateProposal)
async def get_template(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> Response:
    await require_empty(request)
    record = await proposal(connection, id)
    await cache_legacy_review(config, connection, record)
    return JSONResponse(proposal_view(record))


@router.delete(
    "/templates/{id}", status_code=204, openapi_extra=transport(TemplateRevision)
)
async def delete_template(
    id: str, request: Request, _: Manager, connection: Database
) -> Response:
    body = await read_json(request, TemplateRevision)
    async with connection.transaction():
        await write_lock(connection)
        record = await fetch(
            connection,
            """
            SELECT p.state, p.revision, v.id AS confirmed_version_id
            FROM template_proposals p
            LEFT JOIN template_versions v ON v.proposal_id = p.id
            WHERE p.id = %s
            """,
            (id,),
        )
        if record is not None:
            if record["state"] == "confirmed" or record["confirmed_version_id"]:
                raise ApiError(
                    409,
                    "template_already_confirmed",
                    "A confirmed proposal must be kept with its template version.",
                )
            require_revision(record, body.expected_revision)
            await invalidate_submissions(connection, [id])
            # Removing the job under the worker write lock revokes its claim.
            await connection.execute("DELETE FROM jobs WHERE proposal_id = %s", (id,))
            await connection.execute(
                "DELETE FROM template_proposals WHERE id = %s", (id,)
            )
    return Response(status_code=204)


@router.post(
    "/templates/{id}/retry-analysis",
    status_code=202,
    response_model=TemplateProposal,
    openapi_extra=transport(TemplateRevision),
)
async def retry_analysis(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> JSONResponse:
    body = await read_json(request, TemplateRevision)
    async with connection.transaction():
        await write_lock(connection)
        record = await proposal(connection, id)
        if (
            record["state"] == "pending"
            and record["has_source"]
            and record["job_state"] in {"queued", "running", "retry_wait"}
            and body.expected_revision == record["revision"] - 1
        ):
            return JSONResponse(proposal_view(record), status_code=202)
        require_revision(record, body.expected_revision)
        if not can_retry_analysis(record):
            raise ApiError(
                409,
                "template_analysis_not_retryable",
                "This analysis cannot be retried.",
            )
        await connection.execute(
            """
            UPDATE jobs SET state = 'queued', created_at = %s, claim_token = NULL,
              retry_count = 0, next_attempt_at = NULL, error_code = NULL,
              template_analysis_progress = NULL
            WHERE id = %s
            """,
            (config.clock(), record["job_id"]),
        )
        await connection.execute(
            """
            UPDATE template_proposals SET revision = revision + 1, review = NULL,
              summary = NULL, editable_targets = NULL
            WHERE id = %s
            """,
            (id,),
        )
        return JSONResponse(
            proposal_view(await proposal(connection, id)), status_code=202
        )


@router.patch(
    "/templates/{id}/mapping",
    response_model=TemplateProposal,
    openapi_extra=transport(MappingSelection),
)
async def select_target(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> Response:
    await proposal(connection, id)
    body = await read_json(request, MappingSelection)
    async with connection.transaction():
        await write_lock(connection)
        record = await proposal(connection, id)
        require_reviewable(record, body.expected_revision)
        review = mapping_review(record)
        docx = await source(connection, id)
        try:
            updated = await run_in_threadpool(
                config.word.select_mapping_target,
                docx,
                review,
                field_id=body.field_id,
                choice_id=body.choice_id,
            )
            return await save_mapping(connection, config, id, docx, updated)
        except (InvalidMappingChoice, MappingValidationError):
            raise ApiError(
                422, "invalid_mapping_choice", "Select a target offered for this field."
            ) from None


@router.post(
    "/templates/{id}/corrections",
    status_code=202,
    response_model=TemplateCorrection,
    openapi_extra=transport(CorrectionRequest),
)
async def request_correction(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> TemplateCorrection:
    body = await read_json(request, CorrectionRequest, limit=4096)
    async with connection.transaction():
        await write_lock(connection)
        require_reviewable(await proposal(connection, id), body.expected_revision)
        await connection.execute(
            """
            DELETE FROM jobs WHERE correction_proposal_id = %s
              AND correction_revision <> %s
            """,
            (id, body.expected_revision),
        )
        active = await fetch(
            connection,
            """
            SELECT id, state, correction_instruction, next_attempt_at FROM jobs
            WHERE correction_proposal_id = %s AND state IN ('queued', 'running', 'retry_wait')
            """,
            (id,),
        )
        if active is not None:
            if active["correction_instruction"] != body.instruction:
                raise ApiError(
                    409,
                    "correction_in_progress",
                    "Wait for the current correction to finish.",
                )
            return TemplateCorrection(
                job_id=active["id"],
                revision=body.expected_revision,
                state=active["state"],
                next_attempt_at=timestamp(active["next_attempt_at"]),
            )
        job_id = new_id()
        await connection.execute(
            """
            INSERT INTO jobs
                (id, correction_proposal_id, correction_revision, correction_instruction, created_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (job_id, id, body.expected_revision, body.instruction, config.clock()),
        )
    return TemplateCorrection(
        job_id=job_id, revision=body.expected_revision, state="queued"
    )


@router.get("/templates/{id}/corrections/{job_id}", response_model=TemplateCorrection)
async def get_correction(
    id: str, job_id: str, _: Manager, connection: Database
) -> TemplateCorrection:
    job = await fetch(
        connection,
        """
        SELECT state, correction_revision, correction_result, error_code, next_attempt_at
        FROM jobs
        WHERE id = %s AND correction_proposal_id = %s
        """,
        (job_id, id),
    )
    if job is None:
        raise not_found()
    require_reviewable(await proposal(connection, id), job["correction_revision"])
    result = CorrectionResult.model_validate(job["correction_result"] or {})
    return TemplateCorrection(
        job_id=job_id,
        revision=job["correction_revision"],
        state=job["state"],
        next_attempt_at=timestamp(job["next_attempt_at"]),
        suggestion=result.suggestion,
        error_code=job["error_code"],
    )


@router.post(
    "/templates/{id}/document-view",
    response_model=DocumentPages,
    openapi_extra=transport(DocumentViewRequest),
)
async def view_document(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> JSONResponse:
    body = await read_json(request, DocumentViewRequest, limit=64 * 1024)
    async with connection.transaction():
        await connection.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        record = await proposal(connection, id)
        require_revision(record, body.expected_revision)
        if (
            record["state"] not in ("reviewable", "confirmed")
            or not record["has_source"]
        ):
            raise ApiError(
                404, "document_view_unavailable", "The Word template is unavailable."
            )
        if body.mode in ("field", "location"):
            require_reviewable(record, body.expected_revision)
        docx = await source(connection, id)
        review = mapping_review(record)
    try:
        if body.mode == "field" and body.change is not None:
            review = await run_in_threadpool(
                config.word.change_mapping_field,
                docx,
                review,
                body.change,
                draft_key=f"{id}:{body.expected_revision}",
            )
        elif body.mode == "location" and body.field_id and body.choice_id:
            review = await run_in_threadpool(
                config.word.select_mapping_target,
                docx,
                review,
                field_id=body.field_id,
                choice_id=body.choice_id,
            )
        elif body.mode not in ("original", "draft"):
            raise invalid()
        content = await run_in_threadpool(
            render_document_view,
            docx,
            review,
            original=body.original or body.mode == "original",
            selected=body.selected,
        )
    except (FieldEditError, InvalidMappingChoice, MappingValidationError):
        raise ApiError(
            422,
            "invalid_field_edit",
            "Choose a valid field and Word location to preview.",
        ) from None
    except DocumentViewBusy:
        raise ApiError(
            503, "document_view_busy", "The Word viewer is busy. Try again."
        ) from None
    except DocumentViewError:
        raise ApiError(
            422,
            "document_view_unavailable",
            "The Word layout could not be displayed. You can still review the mapping.",
        ) from None
    require_revision(await proposal(connection, id), body.expected_revision)
    return JSONResponse(
        content.model_dump(), headers={"X-Content-Type-Options": "nosniff"}
    )


@router.post(
    "/templates/{id}/field-editor",
    response_model=FieldEditorOptions,
    openapi_extra=transport(FieldOptionsRequest),
)
async def get_field_editor(
    id: str,
    request: Request,
    _: Manager,
    config: PortalConfig,
    connection: Database,
) -> FieldEditorOptions:
    body = await read_json(request, FieldOptionsRequest)
    async with connection.transaction():
        await connection.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        record = await proposal(connection, id)
        require_reviewable(record, body.expected_revision)
        docx = await source(connection, id)
    try:
        options = await run_in_threadpool(
            config.word.field_editor_options,
            docx,
            mapping_review(record),
            field_id=body.field_id,
            draft_key=f"{id}:{body.expected_revision}",
        )
    except (FieldEditError, MappingValidationError) as error:
        raise ApiError(422, "invalid_field_edit", str(error)) from None
    require_reviewable(await proposal(connection, id), body.expected_revision)
    return options


@router.patch(
    "/templates/{id}/fields",
    response_model=TemplateProposal,
    openapi_extra=transport(FieldMutation),
)
async def edit_fields(
    id: str,
    request: Request,
    _: Manager,
    config: PortalConfig,
    connection: Database,
) -> Response:
    body = await read_json(request, FieldMutation)
    async with connection.transaction():
        await write_lock(connection)
        record = await proposal(connection, id)
        require_reviewable(record, body.expected_revision)
        docx = await source(connection, id)
        try:
            updated = await run_in_threadpool(
                config.word.change_mapping_field,
                docx,
                mapping_review(record),
                body.change,
                draft_key=f"{id}:{body.expected_revision}",
            )
            return await save_mapping(connection, config, id, docx, updated)
        except (FieldEditError, InvalidMappingChoice, MappingValidationError) as error:
            raise ApiError(422, "invalid_field_edit", str(error)) from None


@router.post("/templates/{id}/draft", status_code=201, response_model=TemplateProposal)
async def draft_from_version(
    id: str,
    request: Request,
    _: Manager,
    config: PortalConfig,
    connection: Database,
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await write_lock(connection)
        confirmed = await version(connection, id)
        original = await proposal(connection, confirmed["proposal_id"])
        if not original["has_source"] or original["review"] is None:
            raise ApiError(
                409,
                "template_source_unavailable",
                "The saved Word source is unavailable.",
            )
        draft_id = new_id()
        now = config.clock()
        unmapped = await run_in_threadpool(
            unmapped_placeholder_message,
            await source(connection, original["id"]),
            mapping_review(original).mapping,
        )
        reanalyze = unmapped is not None
        await connection.execute(
            """
            INSERT INTO template_proposals (id, filename, docx, created_at, state, review, summary, editable_targets)
            SELECT %(id)s, filename, docx, %(now)s, %(state)s,
                CASE WHEN NOT %(reanalyze)s THEN review END,
                CASE WHEN NOT %(reanalyze)s THEN summary END,
                CASE WHEN NOT %(reanalyze)s THEN editable_targets END
            FROM template_proposals WHERE id = %(original)s
            """,
            {
                "id": draft_id,
                "now": now,
                "state": "pending" if reanalyze else "reviewable",
                "reanalyze": reanalyze,
                "original": original["id"],
            },
        )
        await connection.execute(
            "INSERT INTO jobs (id, proposal_id, created_at, state) VALUES (%s, %s, %s, %s)",
            (new_id(), draft_id, now, "queued" if reanalyze else "succeeded"),
        )
        record = await proposal(connection, draft_id)
    await cache_legacy_review(config, connection, record)
    return JSONResponse(proposal_view(record), status_code=201)


@router.post(
    "/templates/{id}/preview",
    response_class=Response,
    responses={
        200: {
            "content": {WORD_MEDIA: {"schema": {"type": "string", "format": "binary"}}},
            "headers": {"Content-Disposition": {"schema": {"type": "string"}}},
        }
    },
    openapi_extra=transport(TemplateRevision),
)
async def preview_template(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> Response:
    body = await read_json(request, TemplateRevision)
    async with connection.transaction():
        await connection.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        record = await proposal(connection, id)
        require_reviewable(record, body.expected_revision)
        review = mapping_review(record)
        if any(issue.severity == "blocking" for issue in review.issues):
            raise mapping_blocked()
        docx = await source(connection, id)
    try:
        content = await run_in_threadpool(
            config.word.render_mapping_preview, docx, review
        )
    except (MappingValidationError, RenderError):
        raise mapping_blocked() from None
    # Rendering does not hold the application write lock. Reject a concurrent edit
    # or state change before returning the attachment.
    require_reviewable(await proposal(connection, id), body.expected_revision)
    return Response(
        content,
        media_type=WORD_MEDIA,
        headers={
            "Content-Disposition": 'attachment; filename="Fabrikam_Template_Preview.docx"'
        },
    )


@router.post(
    "/templates/{id}/confirm",
    response_model=TemplateVersion,
    openapi_extra=transport(ConfirmTemplate),
)
async def confirm_template(
    id: str, request: Request, _: Manager, config: PortalConfig, connection: Database
) -> HttpData:
    await proposal(connection, id)
    body = await read_json(request, ConfirmTemplate)
    async with connection.transaction():
        await write_lock(connection)
        record = await proposal(connection, id)
        if record["confirmed_version_id"] is not None:
            return await version(connection, record["confirmed_version_id"])
        require_reviewable(record, body.expected_revision)
        review = mapping_review(record)
        if any(issue.severity == "blocking" for issue in review.issues):
            raise mapping_blocked()
        docx = await source(connection, id)
        try:
            if message := await run_in_threadpool(
                unmapped_placeholder_message, docx, review.mapping
            ):
                raise ApiError(409, "template_mapping_blocked", message)
            await run_in_threadpool(
                config.word.validate_approved_mapping, docx, review.mapping
            )
        except MappingValidationError:
            raise mapping_blocked() from None
        version_id = new_id()
        await connection.execute(
            "INSERT INTO template_versions (id, proposal_id, confirmed_at) VALUES (%s, %s, %s)",
            (version_id, id, config.clock()),
        )
        await connection.execute(
            "UPDATE template_proposals SET state = 'confirmed' WHERE id = %s", (id,)
        )
        return await version(connection, version_id)


@router.post("/templates/{id}/activate", response_model=TemplateVersion)
async def activate_template(
    id: str, request: Request, _: Manager, connection: Database
) -> HttpData:
    await require_empty(request)
    async with connection.transaction():
        await write_lock(connection)
        await version(connection, id)
        await connection.execute(
            "UPDATE portal_state SET active_version_id = %s", (id,)
        )
        return await version(connection, id)


@router.post("/templates/{id}/cancel", status_code=204)
async def cancel_template(
    id: str, request: Request, _: Manager, connection: Database
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await write_lock(connection)
        record = await proposal(connection, id)
        if record["state"] == "confirmed":
            raise ApiError(
                409,
                "template_already_confirmed",
                "A confirmed template cannot be canceled.",
            )
        if record["state"] != "canceled":
            await connection.execute(
                """
                UPDATE jobs SET state = 'canceled', claim_token = NULL, next_attempt_at = NULL,
                  template_analysis_progress = NULL
                WHERE id = %s AND state IN ('queued', 'running', 'retry_wait')
                """,
                (record["job_id"],),
            )
            await connection.execute(
                """
                UPDATE template_proposals SET state = 'canceled', docx = NULL,
                  review = NULL, summary = NULL, editable_targets = NULL
                WHERE id = %s
                """,
                (id,),
            )
    return Response(status_code=204)
