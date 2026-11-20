import unicodedata
from collections.abc import Callable
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from psycopg.rows import DictRow
from starlette.concurrency import run_in_threadpool

from fabrikam.api.dependencies import Both, Database, Manager, PortalConfig
from fabrikam.api.http import (
    ApiError,
    HttpData,
    MissingFields,
    PositionInput,
    Submission,
    Upload,
    invalidate_submissions,
    not_found,
    read_json,
    read_uploads,
    request_key,
    require_empty,
)
from fabrikam.api.openapi import transport
from fabrikam.api.views import (
    CANDIDATES,
    BatchResult,
    CandidateStatus,
    GenerationQueued,
    PositionDetail,
    PositionList,
    PositionSummary,
    RevisionCreated,
    candidate_status,
    position,
    position_detail,
    position_summary,
)
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.database import Connection, fetch, new_id, rows, write_lock

router = APIRouter()
WORD_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def reply(result: tuple[int, HttpData]) -> JSONResponse:
    status, body = result
    return JSONResponse(body, status_code=status)


def submission(
    request: Request, session: HttpData, operation: str, target: str, values: object
) -> Submission:
    return Submission.create(
        str(session["account_id"]), operation, target, request_key(request), values
    )


async def candidate(connection: Connection, candidate_id: str) -> DictRow:
    row = await fetch(
        connection, "SELECT * FROM candidates WHERE id = %s", (candidate_id,)
    )
    if row is None:
        raise not_found()
    return row


def effective(row: DictRow, expected: str | None = None) -> str:
    version_id = row["effective_version_id"]
    if version_id is None:
        raise ApiError(
            409, "no_active_template", "A Manager must activate a template first."
        )
    if expected is not None and expected != version_id:
        raise ApiError(
            409,
            "template_version_changed",
            "Review the current template checklist.",
            effective_template_version_id=version_id,
        )
    return version_id


async def ensure_pinned(connection: Connection, row: DictRow, version_id: str) -> None:
    if row["pinned_version_id"] is None:
        await connection.execute(
            "UPDATE positions SET pinned_version_id = %s WHERE id = %s",
            (version_id, row["id"]),
        )


async def validated_upload(
    upload: Upload, validate: Callable[[bytes], None], format_code: str
) -> tuple[bytes | None, str | None]:
    if upload.too_large:
        return None, "file_too_large"
    data = await upload.file.read()
    try:
        await run_in_threadpool(validate, data)
    except UploadFormatError:
        return None, format_code
    return data, None


async def require_valid_file(
    upload: Upload, validate: Callable[[bytes], None], format_code: str
) -> bytes:
    data, issue = await validated_upload(upload, validate, format_code)
    if issue == "file_too_large":
        raise ApiError(413, issue, "The file exceeds 15 MiB.")
    if issue is not None:
        raise ApiError(422, issue, "The file could not be read.")
    assert data is not None
    return data


async def save_revision(
    connection: Connection,
    candidate_id: str,
    revision_id: str,
    filename: str,
    data: bytes,
) -> None:
    await connection.execute(
        "INSERT INTO cv_revisions (id, candidate_id, filename, pdf) VALUES (%s, %s, %s, %s)",
        (revision_id, candidate_id, filename, data),
    )


async def enqueue_report(
    connection: Connection,
    *,
    candidate_id: str,
    revision_id: str,
    generation: int,
    position_row: DictRow,
    version_id: str,
    now: datetime,
) -> str:
    job_id = new_id()
    await connection.execute(
        """
        INSERT INTO jobs (id, candidate_id, cv_revision_id, version_id, generation_number,
                          job_title, hiring_company, keep_label_field_ids, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            job_id,
            candidate_id,
            revision_id,
            version_id,
            generation,
            position_row["job_title"],
            position_row["hiring_company"],
            position_row["keep_label_field_ids"] or [],
            now,
        ),
    )
    return job_id


@router.get("/positions", response_model=PositionList)
async def list_positions(request: Request, _: Both, connection: Database) -> HttpData:
    await require_empty(request)
    records = await rows(
        connection, "SELECT * FROM positions ORDER BY created_at DESC, id"
    )
    return {"positions": [position_summary(row) for row in records]}


@router.post(
    "/positions",
    status_code=201,
    response_model=PositionSummary,
    openapi_extra=transport(PositionInput, keyed=True),
)
async def create_position(
    request: Request, session: Both, config: PortalConfig, connection: Database
) -> JSONResponse:
    body = await read_json(request, PositionInput)
    repeat = submission(request, session, "position.create", "", body.model_dump())
    async with connection.transaction():
        await write_lock(connection)
        if saved := await repeat.replay(connection, config.clock()):
            return reply(saved)
        pos_id = new_id()
        row = await fetch(
            connection,
            """
            INSERT INTO positions (id, job_title, hiring_company, created_by, created_at)
            VALUES (%s, %s, %s, %s, %s) RETURNING *
            """,
            (
                pos_id,
                body.job_title,
                body.hiring_company,
                session["account_id"],
                config.clock(),
            ),
        )
        assert row is not None
        return reply(
            await repeat.remember(
                connection, config.clock(), 201, position_summary(row), [pos_id]
            )
        )


@router.get("/positions/{id}", response_model=PositionDetail)
async def get_position(
    id: str, request: Request, _: Both, connection: Database
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await connection.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        return JSONResponse(
            await position_detail(connection, await position(connection, id))
        )


@router.patch(
    "/positions/{id}/missing-fields",
    response_model=PositionDetail,
    openapi_extra=transport(MissingFields),
)
async def set_missing_fields(
    id: str, request: Request, _: Both, connection: Database
) -> Response:
    await position(connection, id)
    body = await read_json(request, MissingFields)
    async with connection.transaction():
        await write_lock(connection)
        row = await position(connection, id)
        version_id = effective(row, body.expected_template_version_id)
        available = [field["field_id"] for field in row["checklist"]]
        selected = set(body.keep_label_field_ids)
        if len(selected) != len(body.keep_label_field_ids) or not selected.issubset(
            available
        ):
            raise ApiError(
                422,
                "invalid_keep_label_fields",
                "Select only fields from this checklist.",
            )
        ordered = [field_id for field_id in available if field_id in selected]
        await connection.execute(
            """
            INSERT INTO position_checklists (position_id, version_id, field_ids) VALUES (%s, %s, %s)
            ON CONFLICT (position_id, version_id) DO UPDATE SET field_ids = EXCLUDED.field_ids
            """,
            (id, version_id, ordered),
        )
        row["keep_label_field_ids"] = ordered
        return JSONResponse(await position_detail(connection, row))


@router.post(
    "/positions/{id}/candidates",
    status_code=201,
    response_model=BatchResult,
    openapi_extra=transport("batch", keyed=True),
)
async def upload_batch(
    id: str, request: Request, session: Both, config: PortalConfig, connection: Database
) -> JSONResponse:
    await position(connection, id)
    async with read_uploads(request, batch=True, extension="pdf") as (
        expected,
        uploads,
    ):
        repeat = submission(
            request,
            session,
            "position.batch",
            id,
            (expected, [upload.fingerprint_parts() for upload in uploads]),
        )
        async with connection.transaction():
            await write_lock(connection)
            row = await position(connection, id)
            if saved := await repeat.replay(connection, config.clock()):
                return reply(saved)
            version_id = effective(row, expected)
            accepted: list[HttpData] = []
            issues: list[HttpData] = []
            resources = [id]
            now = config.clock()
            for index, upload in enumerate(uploads):
                data, issue = await validated_upload(
                    upload, config.pdf.validate_pdf_upload, "invalid_pdf"
                )
                if issue is not None:
                    issues.append({"file_index": index, "code": issue})
                    continue
                candidate_id, revision_id = new_id(), new_id()
                await connection.execute(
                    """
                    INSERT INTO candidates (id, position_id, created_at, latest_cv_revision_id)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (candidate_id, id, now, revision_id),
                )
                assert data is not None
                await save_revision(
                    connection, candidate_id, revision_id, upload.filename, data
                )
                job_id = await enqueue_report(
                    connection,
                    candidate_id=candidate_id,
                    revision_id=revision_id,
                    generation=1,
                    position_row=row,
                    version_id=version_id,
                    now=now,
                )
                accepted.append(
                    {
                        "file_index": index,
                        "candidate_id": candidate_id,
                        "cv_revision_id": revision_id,
                        "job_id": job_id,
                    }
                )
                resources.append(candidate_id)
            if not accepted:
                raise ApiError(
                    422, "invalid_batch", "No PDFs could be accepted.", issues=issues
                )
            await ensure_pinned(connection, row, version_id)
            return reply(
                await repeat.remember(
                    connection,
                    config.clock(),
                    201,
                    {"accepted": accepted, "issues": issues},
                    resources,
                )
            )


@router.get("/candidates/{id}", response_model=CandidateStatus)
async def get_candidate(
    id: str, request: Request, _: Both, connection: Database
) -> HttpData:
    await require_empty(request)
    row = await fetch(connection, CANDIDATES + " WHERE c.id = %s", (id,))
    if row is None:
        raise not_found()
    return candidate_status(row)


@router.post(
    "/candidates/{id}/cv-revisions",
    status_code=201,
    response_model=RevisionCreated,
    openapi_extra=transport("file", keyed=True),
)
async def replace_cv(
    id: str, request: Request, session: Both, config: PortalConfig, connection: Database
) -> JSONResponse:
    await candidate(connection, id)
    async with read_uploads(request, batch=False, extension="pdf") as (_, (upload,)):
        repeat = submission(
            request, session, "candidate.replace_cv", id, upload.fingerprint_parts()
        )
        async with connection.transaction():
            await write_lock(connection)
            await candidate(connection, id)
            if saved := await repeat.replay(connection, config.clock()):
                return reply(saved)
            data = await require_valid_file(
                upload, config.pdf.validate_pdf_upload, "invalid_pdf"
            )
            revision_id = new_id()
            await save_revision(connection, id, revision_id, upload.filename, data)
            await connection.execute(
                "UPDATE candidates SET latest_cv_revision_id = %s WHERE id = %s",
                (revision_id, id),
            )
            return reply(
                await repeat.remember(
                    connection,
                    config.clock(),
                    201,
                    {"candidate_id": id, "cv_revision_id": revision_id},
                    [id],
                )
            )


@router.post(
    "/candidates/{id}/generations",
    status_code=202,
    response_model=GenerationQueued,
    openapi_extra=transport(keyed=True),
)
async def regenerate(
    id: str, request: Request, session: Both, config: PortalConfig, connection: Database
) -> JSONResponse:
    await candidate(connection, id)
    await require_empty(request)
    repeat = submission(request, session, "candidate.regenerate", id, ())
    async with connection.transaction():
        await write_lock(connection)
        record = await candidate(connection, id)
        if saved := await repeat.replay(connection, config.clock()):
            return reply(saved)
        row = await position(connection, record["position_id"])
        version_id = effective(row)
        await ensure_pinned(connection, row, version_id)
        current = await fetch(
            connection,
            "SELECT max(generation_number) AS number FROM jobs WHERE candidate_id = %s",
            (id,),
        )
        assert current is not None
        generation = (current["number"] or 0) + 1
        revision_id = record["latest_cv_revision_id"]
        job_id = await enqueue_report(
            connection,
            candidate_id=id,
            revision_id=revision_id,
            generation=generation,
            position_row=row,
            version_id=version_id,
            now=config.clock(),
        )
        return reply(
            await repeat.remember(
                connection,
                config.clock(),
                202,
                {
                    "job_id": job_id,
                    "generation_number": generation,
                    "cv_revision_id": revision_id,
                },
                [id],
            )
        )


@router.get(
    "/candidates/{id}/report",
    response_class=Response,
    responses={
        200: {
            "content": {WORD_MEDIA: {"schema": {"type": "string", "format": "binary"}}}
        }
    },
)
async def download_report(
    id: str, request: Request, _: Both, connection: Database
) -> Response:
    await require_empty(request)
    row = await fetch(
        connection,
        """
        SELECT a.filename, a.docx FROM candidates c LEFT JOIN report_artifacts a
          ON a.id = c.available_artifact_id WHERE c.id = %s
        """,
        (id,),
    )
    if row is None:
        raise not_found()
    if row["docx"] is None:
        raise ApiError(404, "report_not_available", "The report is not available yet.")
    filename = row["filename"]
    ascii_name = "".join(
        char
        for char in unicodedata.normalize("NFKD", filename)
        if char.isascii() and (char.isalnum() or char in "_.")
    ).strip("_")
    quoted = quote(filename, safe="")
    return Response(
        row["docx"],
        media_type=WORD_MEDIA,
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}",
        },
    )


@router.delete("/positions/{id}", status_code=204)
async def delete_position(
    id: str, request: Request, _: Manager, connection: Database
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await write_lock(connection)
        await position(connection, id)
        children = await rows(
            connection, "SELECT id FROM candidates WHERE position_id = %s", (id,)
        )
        await invalidate_submissions(connection, [id, *(row["id"] for row in children)])
        await connection.execute("DELETE FROM positions WHERE id = %s", (id,))
    return Response(status_code=204)


@router.delete("/candidates/{id}", status_code=204)
async def delete_candidate(
    id: str, request: Request, _: Manager, connection: Database
) -> Response:
    await require_empty(request)
    async with connection.transaction():
        await write_lock(connection)
        await candidate(connection, id)
        await invalidate_submissions(connection, [id])
        await connection.execute("DELETE FROM candidates WHERE id = %s", (id,))
    return Response(status_code=204)
