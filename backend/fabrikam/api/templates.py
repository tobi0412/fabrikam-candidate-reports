import json

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

from fabrikam.api.candidates import reply, require_valid_file, submission
from fabrikam.api.dependencies import Database, Manager, PortalConfig
from fabrikam.api.http import (
    ApiError,
    ConfirmTemplate,
    HttpData,
    MappingSelection,
    read_json,
    read_uploads,
    require_empty,
)
from fabrikam.api.openapi import transport
from fabrikam.api.views import (
    PROPOSALS,
    VERSIONS,
    TemplateList,
    TemplateProposal,
    TemplateVersion,
    proposal,
    proposal_view,
    version,
    version_view,
)
from fabrikam.contracts.word import (
    InvalidMappingChoice,
    MappingReview,
    MappingValidationError,
)
from fabrikam.database import Connection, fetch, new_id, rows, write_lock

router = APIRouter()


def require_reviewable(record: DictRow, expected_revision: int) -> MappingReview:
    if record["state"] != "reviewable":
        raise ApiError(
            409, "template_not_reviewable", "The template is unavailable for review."
        )
    if expected_revision != record["revision"]:
        raise ApiError(
            409,
            "template_proposal_changed",
            "Reload the current template review.",
            current_revision=record["revision"],
        )
    return MappingReview.model_validate_json(json.dumps(record["review"]))


async def source(connection: Connection, proposal_id: str) -> bytes:
    row = await fetch(
        connection, "SELECT docx FROM template_proposals WHERE id = %s", (proposal_id,)
    )
    assert row is not None and row["docx"] is not None
    return row["docx"]


@router.get("/templates", response_model=TemplateList)
async def list_templates(
    request: Request, _: Manager, connection: Database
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
    async with read_uploads(request, batch=False, extension="docx") as (_, (upload,)):
        repeat = submission(
            request, session, "template.upload", "", upload.fingerprint_parts()
        )
        async with connection.transaction():
            await write_lock(connection)
            if saved := await repeat.replay(connection, config.clock()):
                return reply(saved)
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
    id: str, request: Request, _: Manager, connection: Database
) -> Response:
    await require_empty(request)
    return JSONResponse(proposal_view(await proposal(connection, id)))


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
        review = require_reviewable(record, body.expected_revision)
        docx = await source(connection, id)
        try:
            updated = await run_in_threadpool(
                config.word.select_mapping_target,
                docx,
                review,
                field_id=body.field_id,
                choice_id=body.choice_id,
            )
            summary = await run_in_threadpool(
                config.word.describe_mapping, docx, updated
            )
        except (InvalidMappingChoice, MappingValidationError):
            raise ApiError(
                422, "invalid_mapping_choice", "Select a target offered for this field."
            ) from None
        await connection.execute(
            "UPDATE template_proposals SET review = %s, summary = %s, revision = revision + 1 WHERE id = %s",
            (
                Jsonb(updated.model_dump(mode="json")),
                Jsonb(summary.model_dump(mode="json")),
                id,
            ),
        )
        return JSONResponse(proposal_view(await proposal(connection, id)))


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
        review = require_reviewable(record, body.expected_revision)
        if any(issue.severity == "blocking" for issue in review.issues):
            raise ApiError(
                409,
                "template_mapping_blocked",
                "Resolve the blocking mapping issues first.",
            )
        docx = await source(connection, id)
        try:
            await run_in_threadpool(
                config.word.validate_approved_mapping, docx, review.mapping
            )
        except MappingValidationError:
            raise ApiError(
                409,
                "template_mapping_blocked",
                "Resolve the blocking mapping issues first.",
            ) from None
        fields = config.word.keep_label_fields(review.mapping)
        version_id = new_id()
        await connection.execute(
            "INSERT INTO template_versions (id, proposal_id, confirmed_at, checklist) VALUES (%s, %s, %s, %s)",
            (
                version_id,
                id,
                config.clock(),
                Jsonb([field.model_dump(mode="json") for field in fields]),
            ),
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
                UPDATE jobs SET state = 'canceled', claim_token = NULL, next_attempt_at = NULL
                WHERE id = %s AND state IN ('queued', 'running', 'retry_wait')
                """,
                (record["job_id"],),
            )
            await connection.execute(
                """
                UPDATE template_proposals SET state = 'canceled', docx = NULL, review = NULL, summary = NULL
                WHERE id = %s
                """,
                (id,),
            )
    return Response(status_code=204)
