import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.resources import files as resource_files
from io import BytesIO
from threading import Event

import pymupdf
import pytest
import pytest_asyncio
from docx import Document
from dotenv import load_dotenv
from fabrikam.accounts import seed_account
from fabrikam.api.app import create_app
from fabrikam.api.dependencies import COOKIE
from fabrikam.api.http import Submission
from fabrikam.contracts.extraction import CvSelection, TextRegion
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelImage,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.contracts.word import MappingReview, MappingValidationError
from fabrikam.database import connect, fetch, new_id, rows
from fabrikam.engines import default_pdf
from fabrikam.migrations.__main__ import migrate
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import ClaimLost, Executor, Queue, worker_lease
from httpx import ASGITransport, AsyncClient, Response
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from tests.fixtures.documents import (
    pdf_at_size,
    pdf_bytes,
    template_at_size,
    template_bytes,
)
from tests.fixtures.portal import Clock, Pdf, Provider, Word, model_request

ORIGIN = "https://portal.test"
AUTH = {"origin": ORIGIN}
USER_PASSWORD = "temporary-test-password"
type FilePart = tuple[str, tuple[str, bytes, str]]


@pytest_asyncio.fixture
async def database(request: pytest.FixtureRequest) -> AsyncIterator[str]:
    load_dotenv()
    url = os.environ.get("PORTAL_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("Configure PORTAL_TEST_DATABASE_URL (or a dedicated DATABASE_URL).")
    schema = "portal_test_" + new_id()
    identifier = sql.Identifier(schema)
    async with connect(url) as connection:
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
    scoped = make_conninfo(url, options=f"-c search_path={schema}")
    try:
        if getattr(request, "param", None) == "prototype":
            async with connect(scoped) as connection, connection.transaction():
                initial = resource_files("fabrikam.migrations").joinpath(
                    "001_portal.sql"
                )
                await connection.execute(initial.read_text(encoding="utf-8"))
                await connection.execute(
                    "CREATE TABLE schema_migrations (version text PRIMARY KEY)"
                )
                await connection.execute(
                    "INSERT INTO schema_migrations VALUES (%s)", (initial.name,)
                )
        else:
            await migrate(scoped)
        yield scoped
    finally:
        async with connect(url) as connection:
            await connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(identifier)
            )


@dataclass
class PortalTest:
    url: str
    client: AsyncClient
    clock: Clock
    provider: Provider
    word: Word
    pdf: Pdf

    @asynccontextmanager
    async def worker(self, *, jitter: int = 0) -> AsyncIterator[Worker]:
        async with worker_lease(self.url) as connection:
            assert connection is not None
            yield Worker(
                Queue(connection, self.clock, self.clock.sleep, lambda: jitter),
                self.word,
                self.pdf,
                self.provider,
            )

    async def work(self) -> None:
        async with self.worker() as worker:
            while await worker.run_once():
                pass


@pytest_asyncio.fixture
async def app(database: str) -> AsyncIterator[PortalTest]:
    for user, role in [
        ("manager", "Manager"),
        ("second-manager", "Manager"),
        ("consultant", "Consultant"),
        ("second", "Consultant"),
    ]:
        await seed_account(database, user, USER_PASSWORD, role)
    clock, provider, word, pdf = Clock(), Provider(), Word(), Pdf()
    api = create_app(
        url=database, origin=ORIGIN, secure_cookie=True, clock=clock, word=word, pdf=pdf
    )
    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api),
            base_url=ORIGIN + "/api/v1",
            headers=AUTH,
        ) as client,
    ):
        yield PortalTest(database, client, clock, provider, word, pdf)


def key(value: str) -> dict[str, str]:
    return {"idempotency-key": value}


def file_part(field: str, name: str, data: bytes) -> FilePart:
    return field, (name, data, "application/octet-stream")


async def sign_in(client: AsyncClient, username: str) -> Response:
    response = await client.post(
        "/session", json={"username": username, "password": USER_PASSWORD}
    )
    assert response.status_code == 200
    return response


async def position(
    client: AsyncClient, request_key: str = "position"
) -> dict[str, str]:
    response = await client.post(
        "/positions",
        json={"job_title": " Platform Lead ", "hiring_company": " Example Hiring "},
        headers=key(request_key),
    )
    assert response.status_code == 201
    return response.json()


async def upload_template(client: AsyncClient, request_key: str, source: bytes) -> str:
    response = await client.post(
        "/templates",
        files=[file_part("file", "template.docx", source)],
        headers=key(request_key),
    )
    assert response.status_code == 202
    return response.json()["proposal_id"]


async def confirm(client: AsyncClient, proposal_id: str, revision: int) -> Response:
    return await client.post(
        f"/templates/{proposal_id}/confirm", json={"expected_revision": revision}
    )


async def active_template(app: PortalTest, tag: str = "v1") -> str:
    await sign_in(app.client, "manager")
    source = template_bytes("v1" if tag == "v1" else "v2")
    proposal_id = await upload_template(app.client, tag, source)
    await app.work()
    confirmed = await confirm(app.client, proposal_id, 1)
    assert confirmed.status_code == 200
    version_id = confirmed.json()["template_version_id"]
    assert (
        await app.client.post(f"/templates/{version_id}/activate")
    ).status_code == 200
    return version_id


async def batch(
    client: AsyncClient,
    pos: str,
    parts: list[FilePart],
    request_key: str,
    *,
    origin: str = ORIGIN,
) -> Response:
    return await client.post(
        f"/positions/{pos}/candidates",
        files=parts,
        headers={**key(request_key), "origin": origin},
    )


async def status(client: AsyncClient, candidate_id: str) -> dict[str, object]:
    result = await client.get(f"/candidates/{candidate_id}")
    assert result.status_code == 200
    return result.json()


async def download(client: AsyncClient, candidate_id: str) -> Response:
    return await client.get(f"/candidates/{candidate_id}/report")


def report_text(response: Response) -> str:
    assert response.status_code == 200
    return "\n".join(p.text for p in Document(BytesIO(response.content)).paragraphs)


async def test_sessions_origin_rbac_and_idempotency_expiry(app: PortalTest) -> None:
    client = app.client
    unauth = await client.get("/candidates/missing/report")
    assert unauth.status_code == 401
    assert unauth.headers["cache-control"] == "no-store"
    login = await sign_in(client, " consultant ")
    cookie = login.headers["set-cookie"]
    for attribute in (
        "HttpOnly",
        "Max-Age=86400",
        "Path=/api/v1",
        "SameSite=lax",
        "Secure",
    ):
        assert attribute in cookie
    token = client.cookies[COOKIE]
    created = await position(client)
    assert created["created_by"] == login.json()["account_id"]
    assert created["job_title"] == "Platform Lead"
    assert (await client.get("/session")).json() == login.json()

    for headers in ({"origin": "null"}, {"origin": "https://elsewhere.test"}):
        replay = await client.post(
            "/positions",
            json={"job_title": "Platform Lead", "hiring_company": "Example Hiring"},
            headers={**key("position"), **headers},
        )
        assert replay.status_code == 403
        assert replay.json()["code"] == "invalid_origin"

    app.clock.advance(86399)
    assert await position(client) == created
    assert (await client.get("/session")).status_code == 200
    app.clock.advance(1)
    assert (await client.get("/session")).status_code == 401
    await sign_in(client, "consultant")
    assert (await position(client))["position_id"] != created["position_id"]
    rejected = await client.get("/session", headers={"cookie": f"{COOKIE}={token}"})
    assert rejected.status_code == 401

    await sign_in(client, "second")
    detail = await client.get(f"/positions/{created['position_id']}")
    assert detail.status_code == 200
    assert detail.json()["created_by"] == created["created_by"]
    for route, method in [
        ("/templates", "GET"),
        ("/templates", "POST"),
        ("/templates/missing/mapping", "PATCH"),
        ("/templates/missing/activate", "POST"),
        ("/templates/missing/cancel", "POST"),
        ("/templates/missing", "DELETE"),
        ("/templates/missing/confirm", "POST"),
        ("/templates/missing/retry-analysis", "POST"),
        ("/templates/missing/preview", "POST"),
        ("/positions/missing", "DELETE"),
        ("/candidates/missing", "DELETE"),
    ]:
        result = await client.request(method, route)
        assert result.status_code == 403 and result.json()["code"] == "forbidden"

    token = client.cookies[COOKIE]
    logout = await client.delete("/session")
    assert logout.status_code == 204 and logout.content == b""
    assert "Max-Age=0" in logout.headers["set-cookie"]
    expired = await client.get("/positions", headers={"cookie": f"{COOKIE}={token}"})
    assert expired.status_code == 401


async def test_mixed_batch_replay_and_deleted_tombstone(app: PortalTest) -> None:
    client = app.client
    v1 = await active_template(app)
    v2 = await active_template(app, "v2")
    assert v1 != v2
    assert (await client.post(f"/templates/{v1}/activate")).status_code == 200
    await sign_in(client, "consultant")
    pos = (await position(client))["position_id"]
    parts = [
        file_part("files", "cv.pdf", pdf_bytes()),
        file_part("files", "broken.pdf", b"not a PDF"),
        file_part("files", "letter.pdf", pdf_bytes("letter")),
    ]
    repeat = "mixed"
    original, concurrent = await asyncio.gather(
        *(batch(client, pos, parts, repeat) for _ in range(2))
    )
    assert original.status_code == 201 and concurrent.json() == original.json()
    accepted = original.json()["accepted"]
    assert [item["file_index"] for item in accepted] == [0, 2]
    assert original.json()["issues"] == [{"file_index": 1, "code": "invalid_pdf"}]
    candidate_id, letter = (item["candidate_id"] for item in accepted)
    early = await download(client, candidate_id)
    assert early.status_code == 404 and early.json()["code"] == "report_not_available"

    await sign_in(client, "manager")
    assert (await client.post(f"/templates/{v2}/activate")).status_code == 200
    await sign_in(client, "consultant")
    assert (await batch(client, pos, parts, repeat)).json() == original.json()
    changed = await batch(client, pos, parts[::-1], repeat)
    assert (
        changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"
    )

    detail = (await client.get(f"/positions/{pos}")).json()
    assert detail["active_template_version_id"] == v2
    assert len(detail["candidates"]) == 2
    await app.work()
    letter_status = await status(client, letter)
    assert letter_status["latest_attempt"]["state"] == "failed"
    assert letter_status["latest_attempt"]["error_code"] == "not_a_cv"
    assert letter_status["available_artifact"] is None
    unavailable = await download(client, letter)
    assert unavailable.status_code == 404
    assert unavailable.json()["code"] == "report_not_available"
    assert app.word.render_calls == 1
    report = report_text(await download(client, candidate_id))
    assert report.startswith("Platform Lead")
    assert "Synthetic Engineering Guild" not in report
    async with connect(app.url) as connection:
        assert (await fetch(connection, "SELECT COUNT(*) AS n FROM cv_revisions"))[
            "n"
        ] == 2
        assert await rows(
            connection,
            "SELECT DISTINCT version_id FROM jobs WHERE candidate_id IS NOT NULL",
        ) == [{"version_id": v1}]
        assert (await fetch(connection, "SELECT COUNT(*) AS n FROM report_artifacts"))[
            "n"
        ] == 1

    await sign_in(client, "manager")
    assert (await client.delete(f"/candidates/{candidate_id}")).status_code == 204
    await sign_in(client, "consultant")
    response = await batch(client, pos, parts, repeat)
    assert response.status_code == 404 and response.json()["code"] == "not_found"
    async with connect(app.url) as connection:
        assert (await fetch(connection, "SELECT COUNT(*) AS n FROM candidates"))[
            "n"
        ] == 1


async def test_batch_requires_active_template_and_invalid_batch_leaves_key_unused(
    app: PortalTest,
) -> None:
    client = app.client
    await sign_in(client, "consultant")
    pos = (await position(client))["position_id"]
    detail = (await client.get(f"/positions/{pos}")).json()
    assert detail["active_template_version_id"] is None
    assert (
        await client.patch(f"/positions/{pos}/missing-fields", json={})
    ).status_code == 404

    valid_parts = [file_part("files", "cv.pdf", pdf_bytes())]
    invalid_parts = [file_part("files", "broken.pdf", b"bad")]
    for parts in (valid_parts, invalid_parts):
        response = await batch(client, pos, parts, "initial")
        assert response.status_code == 409
        assert response.json()["code"] == "no_active_template"

    version = await active_template(app)
    await sign_in(client, "consultant")
    invalid = await batch(client, pos, invalid_parts, "initial")
    assert invalid.status_code == 422 and invalid.json()["code"] == "invalid_batch"
    detail = (await client.get(f"/positions/{pos}")).json()
    assert detail["active_template_version_id"] == version
    assert detail["candidates"] == []
    corrected = await batch(client, pos, valid_parts, "initial")
    assert corrected.status_code == 201
    cid = corrected.json()["accepted"][0]["candidate_id"]

    async with connect(app.url) as connection:
        await connection.execute("UPDATE portal_state SET active_version_id = NULL")
    assert (await batch(client, pos, valid_parts, "initial")).json() == corrected.json()
    rejected = await client.post(f"/candidates/{cid}/generations", headers=key("gen"))
    assert (
        rejected.status_code == 409 and rejected.json()["code"] == "no_active_template"
    )
    assert (await status(client, cid))["latest_attempt"]["generation_number"] == 1


@pytest.mark.parametrize("database", ["prototype"], indirect=True)
async def test_migration_preserves_history_and_reselects_eligible_downloads(
    app: PortalTest,
) -> None:
    client = app.client
    now = app.clock()
    pos = new_id()
    async with connect(app.url) as connection:
        manager = await fetch(
            connection, "SELECT id FROM accounts WHERE username = 'manager'"
        )
        assert manager is not None
        account = manager["id"]
        await connection.execute(
            """
            INSERT INTO positions (id, job_title, hiring_company, created_by, created_at)
            VALUES (%s, 'Platform Lead', 'Example Hiring', %s, %s)
            """,
            (pos, account, now),
        )
    cv, letter = pdf_bytes(), pdf_bytes("letter")
    docx = template_bytes()
    parts = [file_part("files", "cv.pdf", cv)]
    old_key = "prototype-batch"
    legacy_batch = Submission.create(
        account,
        "position.batch",
        pos,
        old_key,
        ("v1", [("cv.pdf", hashlib.sha256(cv).hexdigest())]),
    )
    async with connect(app.url) as connection, connection.transaction():
        for version in ("v1", "v2"):
            proposal_id = f"proposal-{version}"
            await connection.execute(
                """
                INSERT INTO template_proposals (id, filename, docx, created_at, revision, state)
                VALUES (%s, 'template.docx', %s, %s, 1, 'confirmed')
                """,
                (proposal_id, docx, now),
            )
            await connection.execute(
                """
                INSERT INTO template_versions (id, proposal_id, confirmed_at, checklist)
                VALUES (%s, %s, %s, '[]')
                """,
                (version, proposal_id, now),
            )
        await connection.execute("UPDATE portal_state SET active_version_id = 'v2'")
        await connection.execute(
            "UPDATE positions SET pinned_version_id = 'v1' WHERE id = %s", (pos,)
        )
        await connection.execute(
            "INSERT INTO position_checklists VALUES (%s, 'v1', ARRAY['location'])",
            (pos,),
        )
        # Oldest and newest eligible reports, plus legacy non-CVs with and without warnings.
        for cid, kinds in (
            ("with-cv", ("cv", "cv", "cover_letter")),
            ("only-letter", ("cover_letter",)),
            ("unknown", ("unknown",)),
        ):
            last = f"{cid}-{len(kinds)}"
            await connection.execute(
                """
                INSERT INTO candidates (id, position_id, created_at, latest_cv_revision_id, available_artifact_id)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (cid, pos, now, f"cv-{last}", f"artifact-{last}"),
            )
            for generation, kind in enumerate(kinds, start=1):
                identity = f"{cid}-{generation}"
                revision_id, job_id = f"cv-{identity}", f"job-{identity}"
                await connection.execute(
                    "INSERT INTO cv_revisions (id, candidate_id, filename, pdf) VALUES (%s, %s, %s, %s)",
                    (
                        revision_id,
                        cid,
                        f"{identity}.pdf",
                        cv if kind == "cv" else letter,
                    ),
                )
                await connection.execute(
                    """
                    INSERT INTO jobs (id, candidate_id, cv_revision_id, version_id, generation_number,
                                      job_title, hiring_company, keep_label_field_ids, created_at,
                                      state, warning_code)
                    VALUES (%s, %s, %s, 'v1', %s, 'Platform Lead',
                            'Example Hiring', ARRAY['location'], %s, 'succeeded', %s)
                    """,
                    (
                        job_id,
                        cid,
                        revision_id,
                        generation,
                        now,
                        "cover_letter_partial" if kind == "cover_letter" else None,
                    ),
                )
                await connection.execute(
                    """
                    INSERT INTO report_artifacts (id, candidate_id, job_id, filename, docx, extraction)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        f"artifact-{identity}",
                        cid,
                        job_id,
                        f"{identity}.docx",
                        docx,
                        Jsonb(
                            {
                                "document_kind": kind,
                                "root": {"fields": {}, "groups": {}},
                            }
                        ),
                    ),
                )
        app.clock.advance(1)
        retry_at = app.clock()
        await connection.execute(
            """
            INSERT INTO jobs (id, candidate_id, cv_revision_id, version_id, generation_number,
                              job_title, hiring_company, keep_label_field_ids, created_at,
                              state, retry_count, next_attempt_at)
            VALUES ('waiting', 'unknown', 'cv-unknown-1', 'v1', 2, 'Saved title',
                    'Saved company', ARRAY['location'], %s, 'retry_wait', 1, %s)
            """,
            (now, retry_at),
        )
        await legacy_batch.remember(
            connection,
            now,
            201,
            {
                "accepted": [
                    {
                        "file_index": 0,
                        "candidate_id": "with-cv",
                        "cv_revision_id": "cv-with-cv-1",
                        "job_id": "job-with-cv-1",
                    }
                ],
                "issues": [],
            },
            [pos, "with-cv"],
        )
        waiting = await fetch(connection, "SELECT * FROM jobs WHERE id = 'waiting'")
        history = await rows(connection, "SELECT * FROM report_artifacts ORDER BY id")

    await migrate(app.url)
    await migrate(app.url)
    login = await sign_in(client, "manager")
    assert login.json()["account_id"] == account
    existing = await status(client, "with-cv")
    assert existing["latest_attempt"]["state"] == "failed"
    assert existing["latest_attempt"]["error_code"] == "not_a_cv"
    assert existing["latest_attempt"]["job_id"] == "job-with-cv-3"
    assert existing["available_artifact"] == {
        "artifact_id": "artifact-with-cv-2",
        "generation_number": 2,
        "cv_revision_id": "cv-with-cv-2",
        "filename": "with-cv-2.docx",
    }
    restored = await download(client, "with-cv")
    assert restored.content == docx
    assert "with-cv-2.docx" in restored.headers["content-disposition"]

    only_letter = await status(client, "only-letter")
    assert only_letter["latest_attempt"]["error_code"] == "not_a_cv"
    assert only_letter["available_artifact"] is None
    for cid in ("only-letter", "unknown"):
        unavailable = await download(client, cid)
        assert unavailable.status_code == 404
        assert unavailable.json()["code"] == "report_not_available"
    still_waiting = await status(client, "unknown")
    assert still_waiting["latest_attempt"]["job_id"] == "waiting"
    assert still_waiting["latest_attempt"]["state"] == "retry_wait"

    detail = (await client.get(f"/positions/{pos}")).json()
    assert detail["active_template_version_id"] == "v2"
    rejected = await batch(client, pos, parts, old_key)
    assert (
        rejected.status_code == 409
        and rejected.json()["code"] == "idempotency_conflict"
    )
    async with connect(app.url) as connection:
        assert (
            await rows(connection, "SELECT * FROM report_artifacts ORDER BY id")
            == history
        )
        migrated = await fetch(connection, "SELECT * FROM jobs WHERE id = 'waiting'")
        assert migrated is not None
        assert migrated.pop("template_analysis_progress") is None
        assert migrated.pop("cv_extraction_repair") is None
        for column in (
            "correction_proposal_id",
            "correction_revision",
            "correction_instruction",
            "correction_result",
        ):
            assert migrated.pop(column) is None
        assert migrated == waiting
        assert await fetch(connection, "SELECT COUNT(*) AS n FROM jobs") == {"n": 6}
        assert await fetch(connection, "SELECT COUNT(*) AS n FROM candidates") == {
            "n": 3
        }
        assert await fetch(
            connection, "SELECT state, error_code FROM jobs WHERE id = 'job-unknown-1'"
        ) == {"state": "failed", "error_code": "not_a_cv"}
        assert await fetch(
            connection, "SELECT pinned_version_id FROM positions WHERE id = %s", (pos,)
        ) == {"pinned_version_id": "v1"}
        assert await fetch(
            connection,
            "SELECT field_ids FROM position_checklists WHERE position_id = %s",
            (pos,),
        ) == {"field_ids": ["location"]}

    app.clock.advance(86400 - 1)
    await sign_in(client, "manager")
    fresh = await batch(client, pos, parts, old_key)
    assert fresh.status_code == 201
    new_job = fresh.json()["accepted"][0]["job_id"]
    generated = await client.post("/candidates/with-cv/generations", headers=key("v2"))
    assert generated.status_code == 202 and generated.json()["generation_number"] == 4
    async with connect(app.url) as connection:
        assert await rows(
            connection,
            "SELECT DISTINCT version_id, keep_label_field_ids FROM jobs WHERE id = ANY(%s)",
            ([new_job, generated.json()["job_id"]],),
        ) == [{"version_id": "v2", "keep_label_field_ids": None}]


async def test_transport_and_size_limits(app: PortalTest) -> None:
    client = app.client
    v1 = await active_template(app)
    pos = (await position(client))["position_id"]
    batch_path = f"/positions/{pos}/candidates"
    for files in [
        [file_part("file", "cv.pdf", pdf_bytes())],
        [
            file_part("files", "cv.pdf", pdf_bytes()),
            ("expected_template_version_id", (None, v1)),
        ],
        [("other", (None, "other"))],
    ]:
        wrong = await client.post(
            batch_path,
            files=files,
            headers=key("reusable"),
        )
        assert (
            wrong.status_code == 422 and wrong.json()["code"] == "upload_parts_invalid"
        )

    truncated = await client.post(
        batch_path,
        content=b'--cut\r\nContent-Disposition: form-data; name="files"; filename="bad"\r\n\r\n',
        headers={
            **key("reusable"),
            "content-type": "multipart/form-data; boundary=cut",
        },
    )
    assert (
        truncated.status_code == 400 and truncated.json()["code"] == "upload_incomplete"
    )
    assert (
        await client.post(
            "/positions",
            content=b"{",
            headers={
                "content-type": "application/json",
                **key("x"),
            },
        )
    ).json()["code"] == "request_json_invalid"
    assert (await client.post("/positions", content=b"plain")).status_code == 415
    assert (await client.get("/positions?x=1")).status_code == 422
    assert (
        await client.post(
            "/positions",
            content=b'{"job_title":"a","job_title":"b","hiring_company":"c"}',
            headers={"content-type": "application/json"},
        )
    ).status_code == 422

    limit = 15 * 1024 * 1024
    exact, oversized = pdf_at_size(limit), pdf_at_size(limit + 1)
    mixed = await batch(
        client,
        pos,
        [
            file_part("files", "large.pdf", oversized),
            file_part("files", "exact.pdf", exact),
        ],
        "reusable",
    )
    assert mixed.status_code == 201
    assert mixed.json()["issues"] == [{"file_index": 0, "code": "file_too_large"}]
    assert mixed.json()["accepted"][0]["file_index"] == 1
    cid = mixed.json()["accepted"][0]["candidate_id"]
    revisions = f"/candidates/{cid}/cv-revisions"
    for endpoint, filename, exact_data, too_large, expected in [
        (revisions, "replacement.pdf", exact, oversized, 201),
        (
            "/templates",
            "large.docx",
            template_at_size(limit),
            template_at_size(limit + 1),
            202,
        ),
    ]:
        wrong = await client.post(
            endpoint,
            files=[file_part("file", filename, too_large)],
            headers=key("size"),
        )
        assert wrong.status_code == 413 and wrong.json()["code"] == "file_too_large"
        accepted = await client.post(
            endpoint,
            files=[file_part("file", filename, exact_data)],
            headers=key("size"),
        )
        assert accepted.status_code == expected


async def test_cv_page_limit(app: PortalTest, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = default_pdf()
    monkeypatch.setattr(app.pdf, "validate_pdf_upload", pdf.validate_pdf_upload)
    with pymupdf.open() as document:
        for _ in range(10):
            document.new_page()
        at_limit = document.tobytes()
        document.new_page()
        over_limit = document.tobytes()

    await active_template(app)
    client = app.client
    pos = (await position(client))["position_id"]
    mixed = await batch(
        client,
        pos,
        [
            file_part("files", "over-limit.pdf", over_limit),
            file_part("files", "at-limit.pdf", at_limit),
        ],
        "pages",
    )
    assert mixed.status_code == 201
    assert mixed.json()["issues"] == [
        {"file_index": 0, "code": "pdf_page_limit_exceeded"}
    ]
    (accepted,) = mixed.json()["accepted"]
    assert accepted["file_index"] == 1
    candidate_path = f"/candidates/{accepted['candidate_id']}"
    rejected = await client.post(
        f"{candidate_path}/cv-revisions",
        files=[file_part("file", "over-limit.pdf", over_limit)],
        headers=key("replace-pages"),
    )
    assert rejected.status_code == 413
    assert rejected.json()["code"] == "pdf_page_limit_exceeded"
    assert (await client.get(candidate_path)).json()[
        "latest_cv_revision_id"
    ] == accepted["cv_revision_id"]

    # Simulate a CV saved before the page limit was introduced.
    async with connect(app.url) as connection:
        await connection.execute(
            "UPDATE cv_revisions SET pdf = %s WHERE id = %s",
            (over_limit, accepted["cv_revision_id"]),
        )
    calls = len(app.provider.calls)
    async with app.worker() as worker:
        worker.pdf = pdf
        assert await worker.run_once()
    attempt = (await client.get(candidate_path)).json()["latest_attempt"]
    assert attempt["state"] == "failed"
    assert attempt["error_code"] == "pdf_page_limit_exceeded"
    assert len(app.provider.calls) == calls


async def test_template_selection_confirm_rollback_and_cancel(app: PortalTest) -> None:
    client = app.client
    v1 = await active_template(app)
    proposal_id = await upload_template(
        client, "ambiguous", template_bytes("v2-ambiguous")
    )
    path = f"/templates/{proposal_id}"
    assert (await client.get(path)).json()["revision"] == 0
    await app.work()
    review = (await client.get(path)).json()
    assert review["revision"] == 1
    choice = review["issues"][0]["choices"][0]
    assert set(choice) == {"id", "context"}
    assert (await confirm(client, proposal_id, 1)).json()[
        "code"
    ] == "template_mapping_blocked"
    selected = {
        "expected_revision": 1,
        "field_id": "professional_membership",
        "choice_id": choice["id"],
    }
    assert (
        await client.patch(path + "/mapping", json={**selected, "choice_id": "invalid"})
    ).status_code == 422

    async with AsyncClient(
        transport=client._transport, base_url=ORIGIN + "/api/v1", headers=AUTH
    ) as other:
        await sign_in(other, "second-manager")
        results = await asyncio.gather(
            *(
                agent.patch(path + "/mapping", json=selected)
                for agent in (client, other)
            )
        )
    assert sorted(response.status_code for response in results) == [200, 409]
    assert (
        next(response for response in results if response.status_code == 409).json()[
            "current_revision"
        ]
        == 2
    )
    assert (await confirm(client, proposal_id, 1)).json()["current_revision"] == 2
    confirmed = (await confirm(client, proposal_id, 2)).json()
    v2 = confirmed["template_version_id"]
    assert not confirmed["is_active"]
    assert (await confirm(client, proposal_id, 1)).json()["template_version_id"] == v2
    assert (await client.post(f"/templates/{v2}/activate")).json()["is_active"]
    assert (await confirm(client, proposal_id, 0)).json()["is_active"]
    assert (await client.post(f"/templates/{v1}/activate")).json()["is_active"]
    assert (await client.post(path + "/cancel")).json()[
        "code"
    ] == "template_already_confirmed"
    assert len(app.provider.calls) == 2

    pending = await upload_template(client, "cancel", template_bytes())
    async with app.worker() as worker:
        claim = await worker.queue.claim_next()
        assert claim
        inputs = await worker.queue.inputs(claim)
        outcome = await worker.analyze(
            inputs, Executor(worker.queue, claim, app.provider)
        )
        for _ in range(2):
            assert (
                await client.post(f"/templates/{pending}/cancel")
            ).status_code == 204
        with pytest.raises(ClaimLost):
            await worker.queue.succeed(claim, outcome)
    canceled = (await client.get(f"/templates/{pending}")).json()
    assert canceled["review_state"] == "canceled" and canceled["analysis_state"] is None
    assert canceled["mapping"] is None and canceled["issues"] == []
    blocked = await client.post(
        f"/templates/{pending}/retry-analysis",
        json={"expected_revision": canceled["revision"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "template_analysis_not_retryable"


@pytest.mark.parametrize(
    "state", ["queued", "running", "retry_wait", "failed", "canceled", "reviewable"]
)
async def test_delete_template_proposal(app: PortalTest, state: str) -> None:
    client = app.client
    await sign_in(client, "manager")
    docx = template_bytes()
    proposal_id = await upload_template(client, "discard", docx)
    path = f"/templates/{proposal_id}"

    if state == "reviewable":
        await app.work()
        stale = await client.request("DELETE", path, json={"expected_revision": 0})
        assert stale.status_code == 409
        assert stale.json()["code"] == "template_proposal_changed"
    elif state == "canceled":
        assert (await client.post(path + "/cancel")).status_code == 204

    async with app.worker() as worker:
        claim = None
        outcome = None
        if state in {"running", "retry_wait", "failed"}:
            claim = await worker.queue.claim_next()
            assert claim
            if state == "running":
                inputs = await worker.queue.inputs(claim)
                outcome = await worker.analyze(
                    inputs, Executor(worker.queue, claim, app.provider)
                )
            elif state == "failed":
                await worker.queue.fail(claim, "template_analysis_failed")
            elif state == "retry_wait":
                await worker.queue.rate_limit(claim, ModelRateLimited(app.clock()))

        record = (await client.get(path)).json()
        request = {"expected_revision": record["revision"]}
        for _ in range(2):
            assert (
                await client.request("DELETE", path, json=request)
            ).status_code == 204
        if claim:
            with pytest.raises(ClaimLost):
                await worker.queue.fail(claim, "internal_error")
            if outcome:
                with pytest.raises(ClaimLost):
                    await worker.queue.succeed(claim, outcome)
        assert await worker.queue.claim_next() is None

    assert (await client.get(path)).status_code == 404
    assert (await client.get("/templates")).json()["proposals"] == []
    assert (await confirm(client, proposal_id, record["revision"])).status_code == 404
    files = [file_part("file", "template.docx", docx)]
    replay = await client.post("/templates", files=files, headers=key("discard"))
    assert replay.status_code == 404 and replay.json()["code"] == "not_found"
    assert await upload_template(client, "fresh", docx) != proposal_id


async def test_confirmed_proposal_keeps_version_and_reports(app: PortalTest) -> None:
    client = app.client
    version_id = await active_template(app)
    original = (await client.get("/templates")).json()["proposals"][0]
    path = f"/templates/{original['proposal_id']}"
    position_id = (await position(client))["position_id"]
    parts = [file_part("files", "cv.pdf", pdf_bytes())]
    saved = (await batch(client, position_id, parts, "historical")).json()
    historical = saved["accepted"][0]["candidate_id"]
    await app.work()
    before = await download(client, historical)
    assert before.status_code == 200
    queued = (await batch(client, position_id, parts, "queued")).json()["accepted"][0][
        "candidate_id"
    ]
    blocked = await client.request(
        "DELETE", path, json={"expected_revision": original["revision"]}
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "template_already_confirmed"
    assert (await client.get("/templates")).json()["active_version_id"] == version_id
    draft = await client.post(f"/templates/{version_id}/draft")
    assert draft.status_code == 201 and draft.json()["mapping"] == original["mapping"]
    await app.work()
    assert (await download(client, historical)).content == before.content
    assert (await download(client, queued)).status_code == 200


async def test_retry_legacy_analysis_reuses_source_job_and_revision(
    app: PortalTest,
) -> None:
    client = app.client
    await sign_in(client, "manager")
    docx = template_bytes("v2-ambiguous")
    proposal_id = await upload_template(client, "recover", docx)
    path = f"/templates/{proposal_id}"
    retry_path = path + "/retry-analysis"
    request = {"expected_revision": 0}
    queued = (await client.get(path)).json()
    assert queued["revision"] == 0 and not queued["can_retry_analysis"]
    assert (await client.post(retry_path, json=request)).json()["code"] == (
        "template_analysis_not_retryable"
    )
    async with app.worker() as worker:
        claim = await worker.queue.claim_next()
        assert claim is not None
        await worker.queue.fail(claim, "template_analysis_failed")
        await worker.queue.connection.execute(
            """
            UPDATE jobs SET retry_count = 2, template_analysis_progress = '{}'::jsonb
            WHERE id = %s
            """,
            (claim.job_id,),
        )
    failed = (await client.get(path)).json()
    assert failed["can_retry_analysis"]
    assert (await client.get("/templates")).json()["proposals"] == [failed]

    async with AsyncClient(
        transport=client._transport, base_url=ORIGIN + "/api/v1", headers=AUTH
    ) as other:
        await sign_in(other, "second-manager")
        responses = await asyncio.gather(
            *[agent.post(retry_path, json=request) for agent in (client, other)]
        )
    assert [response.status_code for response in responses] == [202, 202]
    recovery = responses[0].json()
    assert responses[1].json() == recovery
    assert recovery["proposal_id"] == proposal_id
    assert recovery["analysis_job_id"] == failed["analysis_job_id"]
    assert recovery["revision"] == 1 and recovery["analysis_state"] == "queued"
    assert recovery["error_code"] is None and not recovery["can_retry_analysis"]
    invalid_origin = await client.post(
        retry_path, json=request, headers={"origin": "https://foreign.test"}
    )
    assert (
        invalid_origin.status_code == 403
        and invalid_origin.json()["code"] == "invalid_origin"
    )
    async with app.worker() as worker:
        repeated_claim = await worker.queue.claim_next()
        assert repeated_claim is not None and repeated_claim.job_id == claim.job_id
        assert repeated_claim.token != claim.token
        inputs = await worker.queue.inputs(repeated_claim)
        assert inputs["source_docx"] == docx and inputs["retry_count"] == 0
        assert inputs["template_analysis_progress"] is None
        with pytest.raises(ClaimLost):
            await worker.queue.fail(claim, "internal_error")
        repeated = await client.post(retry_path, json=request)
        assert (
            repeated.status_code == 202
            and repeated.json()["analysis_state"] == "running"
        )
        assert repeated.json()["revision"] == 1
        await worker.queue.rate_limit(repeated_claim, ModelRateLimited(app.clock()))
        waiting = (await client.get(path)).json()
        assert waiting["analysis_state"] == "retry_wait"
        assert (await client.post(retry_path, json=request)).json() == waiting
        app.clock.advance(5)
        due = await worker.queue.claim_next()
        assert due is not None and due.job_id == claim.job_id
        await worker.queue.fail(due, "model_call_failed")

    stale = await client.post(retry_path, json=request)
    assert (
        stale.status_code == 409 and stale.json()["code"] == "template_proposal_changed"
    )
    assert stale.json()["current_revision"] == 1
    second_recovery = await client.post(retry_path, json={"expected_revision": 1})
    assert (
        second_recovery.status_code == 202 and second_recovery.json()["revision"] == 2
    )
    assert app.provider.calls == []
    await app.work()
    published = (await client.get(path)).json()
    assert published["proposal_id"] == proposal_id
    assert published["analysis_job_id"] == claim.job_id
    assert published["revision"] == 3 and published["review_state"] == "reviewable"
    assert published["editable_targets"] and not published["can_retry_analysis"]
    target = published["editable_targets"][0]
    stale = await client.patch(
        path + "/mapping",
        json={
            "expected_revision": 2,
            "field_id": target["field_id"],
            "choice_id": target["choices"][0]["id"],
        },
    )
    assert stale.status_code == 409 and stale.json()["current_revision"] == 3
    assert len(app.provider.calls) == 1


@pytest.mark.parametrize(
    ("error", "retain_source"),
    [("model_call_failed", False), ("model_request_over_budget", True)],
)
async def test_retry_requires_recoverable_failure_and_source(
    app: PortalTest, error: str, retain_source: bool
) -> None:
    client = app.client
    await sign_in(client, "manager")
    proposal_id = await upload_template(client, "ineligible", template_bytes())
    async with app.worker() as worker:
        claim = await worker.queue.claim_next()
        assert claim is not None
        await worker.queue.fail(claim, error)
        if not retain_source:
            await worker.queue.connection.execute(
                "UPDATE template_proposals SET docx = NULL WHERE id = %s",
                (proposal_id,),
            )
    path = f"/templates/{proposal_id}"
    detail = (await client.get(path)).json()
    assert not detail["can_retry_analysis"]
    assert (await client.get("/templates")).json()["proposals"] == [detail]
    rejected = await client.post(
        path + "/retry-analysis", json={"expected_revision": 0}
    )
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "template_analysis_not_retryable"
    assert (await client.get(path)).json() == detail


async def test_saved_template_review_omits_warnings(app: PortalTest) -> None:
    client = app.client
    await sign_in(client, "manager")
    proposal_id = await upload_template(
        client, "legacy-warnings", template_bytes("v2-ambiguous")
    )
    await app.work()
    warnings = [
        {
            "code": "no_removable_block",
            "message": "A missing value will leave the surrounding line in place.",
            "severity": "warning",
            "field_id": field_id,
            "group_id": None,
            "location": None,
            "choices": [],
        }
        for field_id in ("candidate_name", "location")
    ]
    async with connect(app.url) as connection:
        await connection.execute(
            """
            UPDATE template_proposals
            SET review = jsonb_set(review, '{issues}', %s || (review -> 'issues'))
            WHERE id = %s
            """,
            (Jsonb(warnings), proposal_id),
        )

    detail = (await client.get(f"/templates/{proposal_id}")).json()
    assert [issue["code"] for issue in detail["issues"]] == ["ambiguous_target"]
    assert len(detail["issues"][0]["choices"]) == 2
    assert (await client.get("/templates")).json()["proposals"] == [detail]


async def test_saved_template_choices_and_revision_checked_preview(
    app: PortalTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.client
    await sign_in(client, "manager")
    docx = template_bytes("v2-ambiguous")
    proposal_id = await upload_template(client, "editable-legacy", docx)
    path = f"/templates/{proposal_id}"
    await app.work()
    async with connect(app.url) as connection:
        await connection.execute(
            """
            UPDATE template_proposals
            SET editable_targets = NULL,
              review = jsonb_set(
                jsonb_set(review, '{issues,0,code}', '"overlapping_targets"'),
                '{issues,0,choices}', '[]'
              )
            WHERE id = %s
            """,
            (proposal_id,),
        )
    calls = app.word.editable_calls
    legacy = (await client.get("/templates")).json()["proposals"][0]
    targets = legacy["editable_targets"]
    assert legacy["issues"][0]["code"] == "overlapping_targets"
    assert legacy["issues"][0]["choices"] == targets[0]["choices"]
    assert len(targets[0]["choices"]) == 2
    assert all(set(choice) == {"id", "context"} for choice in targets[0]["choices"])
    assert app.word.editable_calls == calls + 1
    for _ in range(2):
        assert (await client.get(path)).json() == legacy
        assert (await client.get("/templates")).json()["proposals"] == [legacy]
    assert app.word.editable_calls == calls + 1

    preview_path = path + "/preview"
    blocked = await client.post(preview_path, json={"expected_revision": 1})
    assert (
        blocked.status_code == 409
        and blocked.json()["code"] == "template_mapping_blocked"
    )
    assert app.word.preview_calls == 0
    selection = {
        "expected_revision": 1,
        "field_id": targets[0]["field_id"],
        "choice_id": targets[0]["choices"][0]["id"],
    }
    forged = await client.patch(
        path + "/mapping", json={**selection, "choice_id": "forged"}
    )
    assert (
        forged.status_code == 422 and forged.json()["code"] == "invalid_mapping_choice"
    )
    assert (await client.get(path)).json() == legacy
    saved = await client.patch(path + "/mapping", json=selection)
    assert saved.status_code == 200
    review = saved.json()
    assert review["revision"] == 2 and review["issues"] == []
    assert (await client.get(path)).json() == review
    assert (await client.get("/templates")).json()["proposals"] == [review]
    stale = await client.post(preview_path, json={"expected_revision": 1})
    assert stale.status_code == 409 and stale.json()["current_revision"] == 2
    invalid_origin = await client.post(
        preview_path,
        json={"expected_revision": 2},
        headers={"origin": "https://foreign.test"},
    )
    assert (
        invalid_origin.status_code == 403
        and invalid_origin.json()["code"] == "invalid_origin"
    )

    started, release = Event(), Event()
    render = app.word.render_mapping_preview

    def slow_render(data: bytes, mapping: MappingReview) -> bytes:
        started.set()
        assert release.wait(timeout=5)
        return render(data, mapping)

    monkeypatch.setattr(app.word, "render_mapping_preview", slow_render)
    racing_preview = asyncio.create_task(
        client.post(preview_path, json={"expected_revision": 2})
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        moved = await client.patch(
            path + "/mapping",
            json={
                **selection,
                "expected_revision": 2,
                "choice_id": review["editable_targets"][0]["choices"][0]["id"],
            },
        )
    finally:
        release.set()
        raced = await racing_preview
    assert moved.status_code == 200 and moved.json()["revision"] == 3
    assert (
        raced.status_code == 409 and raced.json()["code"] == "template_proposal_changed"
    )
    assert raced.json()["current_revision"] == 3
    monkeypatch.setattr(app.word, "render_mapping_preview", render)

    def fail_final_validation(*_: object) -> None:
        raise MappingValidationError()

    with monkeypatch.context() as patch:
        patch.setattr(app.word, "validate_approved_mapping", fail_final_validation)
        rejected = await client.post(preview_path, json={"expected_revision": 3})
        assert (
            rejected.status_code == 409
            and rejected.json()["code"] == "template_mapping_blocked"
        )
        assert app.word.preview_calls == 1

    download = await client.post(preview_path, json={"expected_revision": 3})
    assert download.status_code == 200
    assert download.headers["content-disposition"] == (
        'attachment; filename="Fabrikam_Template_Preview.docx"'
    )
    assert download.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    original = [p.text for p in Document(BytesIO(docx)).paragraphs]
    expected = original.copy()
    target = max(
        index
        for index, paragraph in enumerate(original)
        if paragraph.startswith("Membership:")
    )
    expected[target] = "Membership: Synthetic Engineering Guild"
    assert [p.text for p in Document(BytesIO(download.content)).paragraphs] == expected
    assert (await client.get(path)).json() == moved.json()
    async with connect(app.url) as connection:
        stored = await fetch(
            connection,
            "SELECT docx FROM template_proposals WHERE id = %s",
            (proposal_id,),
        )
        assert stored is not None and stored["docx"] == docx
        for table in ("candidates", "report_artifacts", "template_versions"):
            assert await fetch(
                connection, f"SELECT count(*) AS total FROM {table}"
            ) == {"total": 0}
    assert len(app.provider.calls) == 1
    confirmed = await confirm(client, proposal_id, 3)
    assert confirmed.status_code == 200 and not confirmed.json()["is_active"]
    listing = (await client.get("/templates")).json()
    assert listing["active_version_id"] is None
    assert listing["proposals"][0]["editable_targets"] == []


async def test_non_cv_replacement_preserves_previous_report_until_valid_rerun(
    app: PortalTest,
) -> None:
    client = app.client
    await active_template(app)
    await sign_in(client, "consultant")
    pos = (await position(client))["position_id"]
    submitted = await batch(
        client, pos, [file_part("files", "cv.pdf", pdf_bytes())], "cvs"
    )
    item = submitted.json()["accepted"][0]
    cid = item["candidate_id"]
    await app.work()
    original = await download(client, cid)
    assert "Lead Engineer" in report_text(original)
    assert (
        "Alex_Example_Platform_Lead_Fabrikam.docx"
        in original.headers["content-disposition"]
    )

    await sign_in(client, "second")
    revisions = f"/candidates/{cid}/cv-revisions"
    generations = f"/candidates/{cid}/generations"
    rejected = await client.post(
        revisions,
        headers=key("non-cv"),
        files=[file_part("file", "letter.pdf", pdf_bytes("letter"))],
    )
    assert rejected.status_code == 201
    current = await status(client, cid)
    assert current["latest_attempt"]["job_id"] == item["job_id"]
    assert current["latest_cv_revision_id"] == rejected.json()["cv_revision_id"]

    v2 = await active_template(app, "v2")
    await sign_in(client, "second")
    rerun = await client.post(generations, headers=key("rerun"))
    assert rerun.status_code == 202 and rerun.json()["generation_number"] == 2
    assert (await download(client, cid)).content == original.content
    await app.work()
    current = await status(client, cid)
    assert current["latest_attempt"] == {
        "job_id": rerun.json()["job_id"],
        "generation_number": 2,
        "cv_revision_id": rejected.json()["cv_revision_id"],
        "state": "failed",
        "next_attempt_at": None,
        "error_code": "not_a_cv",
    }
    assert current["available_artifact"]["generation_number"] == 1
    surviving = await download(client, cid)
    assert surviving.content == original.content
    assert (
        surviving.headers["content-disposition"]
        == original.headers["content-disposition"]
    )
    assert app.word.render_calls == 1

    revised = await client.post(
        revisions,
        headers=key("new-cv"),
        files=[file_part("file", "revised.pdf", pdf_bytes("revised"))],
    )
    assert revised.status_code == 201
    newer = await client.post(generations, headers=key("valid-rerun"))
    assert newer.status_code == 202 and newer.json()["generation_number"] == 3
    assert newer.json()["cv_revision_id"] == revised.json()["cv_revision_id"]
    assert (await download(client, cid)).content == original.content
    await app.work()
    report = report_text(await download(client, cid))
    assert "Principal Engineer" in report and "Synthetic Engineering Guild" in report
    current = await status(client, cid)
    assert current["available_artifact"]["generation_number"] == 3
    async with connect(app.url) as connection:
        artifacts = await rows(
            connection,
            """
            SELECT j.version_id, j.generation_number, a.extraction
            FROM jobs j LEFT JOIN report_artifacts a ON a.job_id = j.id
            WHERE j.candidate_id = %s ORDER BY j.generation_number
            """,
            (cid,),
        )
        assert artifacts[1] == {
            "version_id": v2,
            "generation_number": 2,
            "extraction": None,
        }
        assert artifacts[2]["version_id"] == v2
        assert (
            artifacts[2]["extraction"]["root"]["fields"]["role"]["evidence"][0]["quote"]
            == "Principal Engineer"
        )


async def test_template_rollback_during_retry_preserves_saved_generation(
    app: PortalTest,
) -> None:
    client = app.client
    v1 = await active_template(app)
    pos = (await position(client))["position_id"]
    parts = [file_part("files", "cv.pdf", pdf_bytes())]
    original_batch = await batch(client, pos, parts, "v1-batch")
    cid = original_batch.json()["accepted"][0]["candidate_id"]
    await app.work()
    original = await download(client, cid)

    v2 = await active_template(app, "v2")
    new_batch = await batch(client, pos, parts, "v2-batch")
    new_candidate = new_batch.json()["accepted"][0]["candidate_id"]
    await app.work()
    assert "Synthetic Engineering Guild" in report_text(
        await download(client, new_candidate)
    )

    generations = f"/candidates/{cid}/generations"
    saved = await client.post(generations, headers=key("v2-generation"))
    assert saved.status_code == 202
    app.provider.outcomes.append(ModelRateLimited(app.clock()))
    await app.work()
    assert (await status(client, cid))["latest_attempt"]["state"] == "retry_wait"
    assert (await download(client, cid)).content == original.content

    assert (await client.post(f"/templates/{v1}/activate")).status_code == 200
    assert (
        await client.post(generations, headers=key("v2-generation"))
    ).json() == saved.json()
    rollback = await client.post(generations, headers=key("rollback"))
    assert rollback.status_code == 202
    await app.work()
    after_rollback = await download(client, cid)
    assert "Synthetic Engineering Guild" not in report_text(after_rollback)
    app.clock.advance(5)
    await app.work()
    assert (await download(client, cid)).content == after_rollback.content
    assert (await status(client, cid))["available_artifact"]["generation_number"] == 3
    async with connect(app.url) as connection:
        jobs = await rows(
            connection,
            """
            SELECT j.version_id, j.state, j.retry_count, a.extraction
            FROM jobs j JOIN report_artifacts a ON a.job_id = j.id
            WHERE j.candidate_id = %s ORDER BY j.generation_number
            """,
            (cid,),
        )
        assert [job["version_id"] for job in jobs] == [v1, v2, v1]
        assert [job["state"] for job in jobs] == ["succeeded"] * 3
        assert [job["retry_count"] for job in jobs] == [0, 1, 0]
        assert "professional_membership" in jobs[1]["extraction"]["root"]["fields"]
        assert "professional_membership" not in jobs[2]["extraction"]["root"]["fields"]


async def test_keys_on_every_submission_and_loss_replay(app: PortalTest) -> None:
    client = app.client
    await sign_in(client, "manager")
    template_files = [file_part("file", "template.docx", template_bytes())]
    template_upload = await client.post(
        "/templates", files=template_files, headers=key("template")
    )
    assert template_upload.status_code == 202
    async with connect(app.url) as connection:
        await connection.execute(
            """
            UPDATE submissions SET response = response - 'editable_targets' - 'can_retry_analysis'
            WHERE operation = 'template.upload' AND request_key = 'template'
            """
        )
    template_replay = await client.post(
        "/templates", files=template_files, headers=key("template")
    )
    assert template_replay.json() == template_upload.json()
    assert (await client.post("/templates", files=template_files)).json()[
        "code"
    ] == "idempotency_key_required"

    await active_template(app)
    position_body = {"job_title": "Platform Lead", "hiring_company": "Example Hiring"}
    assert (await client.post("/positions", json=position_body)).json()[
        "code"
    ] == "idempotency_key_required"
    for headers in (
        [("idempotency-key", "first"), ("idempotency-key", "second")],
        [("idempotency-key", "too long" * 30)],
    ):
        bad = await client.post(
            "/positions", json=position_body, headers=headers + [("origin", ORIGIN)]
        )
        assert bad.json()["code"] == "invalid_idempotency_key"
    pos = (await position(client))["position_id"]
    parts = [file_part("files", "cv.pdf", pdf_bytes())]
    batch_path = f"/positions/{pos}/candidates"
    assert (await client.post(batch_path, files=parts)).json()[
        "code"
    ] == "idempotency_key_required"
    cid = (await batch(client, pos, parts, "first")).json()["accepted"][0][
        "candidate_id"
    ]
    cv_path, gen_path = (
        f"/candidates/{cid}/{part}" for part in ("cv-revisions", "generations")
    )
    replacement = [file_part("file", "replacement.pdf", pdf_bytes("revised"))]
    assert (await client.post(cv_path, files=replacement)).json()[
        "code"
    ] == "idempotency_key_required"
    assert (await client.post(gen_path)).json()["code"] == "idempotency_key_required"
    saved = await client.post(cv_path, files=replacement, headers=key("replace"))
    assert saved.status_code == 201
    assert (
        await client.post(cv_path, files=replacement, headers=key("replace"))
    ).json() == saved.json()
    generated = await client.post(gen_path, headers=key("generate"))
    assert generated.status_code == 202
    assert (
        await client.post(gen_path, headers=key("generate"))
    ).json() == generated.json()
    assert (await client.post(gen_path, headers=key("again"))).json()[
        "generation_number"
    ] == 3


async def test_promotion_order_and_position_deletion_in_flight(app: PortalTest) -> None:
    client = app.client
    await active_template(app)
    pos = (await position(client))["position_id"]
    parts = [file_part("files", "cv.pdf", pdf_bytes())]
    cid = (await batch(client, pos, parts, "start")).json()["accepted"][0][
        "candidate_id"
    ]
    async with app.worker() as worker:
        first = await worker.queue.claim_next()
        assert first
        await client.post(
            f"/candidates/{cid}/cv-revisions",
            headers=key("replacement"),
            files=[file_part("file", "revised.pdf", pdf_bytes("revised"))],
        )
        await client.post(f"/candidates/{cid}/generations", headers=key("second"))
        second = await worker.queue.claim_next()
        assert second and second != first
        await worker.run_claim(second)
        current = await download(client, cid)
        assert "Principal Engineer" in report_text(current)
        await worker.run_claim(first)
        assert (await download(client, cid)).content == current.content
        assert (await status(client, cid))["available_artifact"][
            "generation_number"
        ] == 2
        async with connect(app.url) as connection:
            assert (
                await fetch(connection, "SELECT COUNT(*) AS n FROM report_artifacts")
            )["n"] == 2

        await client.post(f"/candidates/{cid}/generations", headers=key("third"))
        third = await worker.queue.claim_next()
        assert third
        report = await worker.generate(
            await worker.queue.inputs(third),
            Executor(worker.queue, third, app.provider),
        )
        assert (await client.delete(f"/positions/{pos}")).status_code == 204
        with pytest.raises(ClaimLost):
            await worker.queue.succeed(third, report)
    assert (await download(client, cid)).status_code == 404
    assert (await client.get(f"/candidates/{cid}")).status_code == 404
    assert (await batch(client, pos, parts, "start")).status_code == 404
    async with connect(app.url) as connection:
        for table in ("candidates", "report_artifacts", "cv_revisions"):
            assert (
                await (
                    await connection.execute(
                        sql.SQL("SELECT 1 FROM {}").format(sql.Identifier(table))
                    )
                ).fetchone()
            ) is None


async def test_recovery_replays_snapshot_and_fences_old_claim(app: PortalTest) -> None:
    client = app.client
    v1 = await active_template(app)
    v2 = await active_template(app, "v2")
    pos = (await position(client))["position_id"]
    inputs = [file_part("files", "scan.pdf", pdf_bytes("scan"))]
    cid = (await batch(client, pos, inputs, "scan")).json()["accepted"][0][
        "candidate_id"
    ]
    async with app.worker() as interrupted:
        old = await interrupted.queue.claim_next()
        assert old
        saved = await interrupted.queue.inputs(old)
        await Executor(interrupted.queue, old, app.provider).execute(
            model_request("cv_extraction")
        )
        selection = CvSelection(
            is_cv=True,
            cv_regions=(TextRegion(kind="text", page=1, first_line=1, last_line=1),),
        )
        await interrupted.queue.save_cv_selection(old, selection)
        async with worker_lease(app.url) as peer:
            assert peer is None

    await client.post(
        f"/candidates/{cid}/cv-revisions",
        headers=key("replace"),
        files=[file_part("file", "revised.pdf", pdf_bytes("revised"))],
    )
    assert (await client.post(f"/templates/{v1}/activate")).status_code == 200
    async with app.worker() as replacement:
        current = await replacement.queue.claim_next()
        assert current and current.job_id == old.job_id and current.token != old.token
        restored = await replacement.queue.inputs(current)
        assert restored["cv_revision_id"] == saved["cv_revision_id"]
        assert restored["version_id"] == saved["version_id"] == v2
        assert restored["pdf"] == saved["pdf"]
        assert restored["source_docx"] == saved["source_docx"]
        assert restored["cv_selection"] == selection.model_dump(mode="json")
        outcome = await replacement.generate(
            restored, Executor(replacement.queue, current, app.provider)
        )
        with pytest.raises(ClaimLost):
            await replacement.queue.succeed(old, outcome)
        with pytest.raises(ClaimLost):
            await replacement.queue.save_cv_selection(old, selection)
        await replacement.queue.rate_limit(old, ModelRateLimited(app.clock()))
        assert (await replacement.queue.current(current))["retry_count"] == 0
        await replacement.queue.succeed(current, outcome)

    wrapped = await status(client, cid)
    assert wrapped["available_artifact"]["cv_revision_id"] == saved["cv_revision_id"]
    assert "Location:" not in report_text(await download(client, cid))
    assert [item.purpose for item in app.provider.calls] == [
        "template_analysis"
    ] * 2 + ["cv_extraction"] * 2
    async with connect(app.url) as connection:
        assert (await fetch(connection, "SELECT COUNT(*) AS n FROM report_artifacts"))[
            "n"
        ] == 1


async def test_shared_budget_across_workflows_and_restart(app: PortalTest) -> None:
    client = app.client
    await active_template(app)
    pos = (await position(client))["position_id"]
    # Discard the setup reservation by advancing one full window.
    app.clock.advance(60)
    await upload_template(client, "budget-template", template_bytes())
    async with app.worker() as first:
        template_claim = await first.queue.claim_next()
        assert template_claim
        app.provider.estimate = 5990
        await Executor(first.queue, template_claim, app.provider).execute(
            model_request("template_analysis")
        )
        await first.queue.fail(template_claim, "internal_error")
        app.clock.advance(10)
        queued = await batch(
            client, pos, [file_part("files", "cv.pdf", pdf_bytes())], "budget-cv"
        )
        assert queued.status_code == 201
        cv_claim = await first.queue.claim_next()
        assert cv_claim
        app.provider.estimate = 2990
        request = model_request("cv_extraction").model_copy(
            update={"images": (ModelImage(page=2, png_bytes=b"test"),)}
        )
        await Executor(first.queue, cv_claim, app.provider).execute(request)
        assert app.provider.calls[-1].images[0].page == 2

    async with app.worker() as resumed:
        cv_claim = await resumed.queue.claim_next()
        assert cv_claim
        app.provider.estimate = 490
        await Executor(resumed.queue, cv_claim, app.provider).execute(
            model_request("cv_extraction")
        )
        assert app.clock.waits == [50.0]
        calls = len(app.provider.calls)
        app.provider.estimate = 9000
        with pytest.raises(ModelExecutionError, match="model_request_over_budget"):
            await Executor(resumed.queue, cv_claim, app.provider).execute(
                model_request("cv_extraction")
            )
        assert len(app.provider.calls) == calls
        reservations = await rows(
            resumed.queue.connection,
            "SELECT tokens FROM model_reservations ORDER BY id",
        )
        assert [row["tokens"] for row in reservations] == [3000, 500]


async def test_retries_replay_after_later_429_and_persist_shared_pause(
    app: PortalTest,
) -> None:
    client = app.client
    await active_template(app)
    pos = (await position(client))["position_id"]
    template_id = await upload_template(client, "rate-limit", template_bytes())
    start = app.clock()
    app.provider.outcomes.append(ModelRateLimited(start, start.replace(second=30)))
    async with app.worker(jitter=5000) as worker:
        assert await worker.run_once()
    retry = (await client.get(f"/templates/{template_id}")).json()
    assert retry["analysis_state"] == "retry_wait"
    assert retry["next_attempt_at"] == start.replace(second=35).isoformat().replace(
        "+00:00", "Z"
    )

    app.clock.advance(10)
    cvs = await batch(
        client, pos, [file_part("files", "scan.pdf", pdf_bytes("scan"))], "retry-cv"
    )
    cid = cvs.json()["accepted"][0]["candidate_id"]
    app.provider.outcomes.extend(
        [ModelResponse(output_json="{}"), ModelRateLimited(start.replace(second=30))]
    )
    async with app.worker(jitter=0) as worker:
        assert await worker.run_once()
        assert app.clock.waits == [20.0]
        assert app.clock() == start.replace(second=30)
        assert (await client.get(f"/templates/{template_id}")).json() == retry
        assert not await worker.run_once()
    cv_retry = (await status(client, cid))["latest_attempt"]
    assert (
        cv_retry["state"] == "retry_wait"
        and cv_retry["next_attempt_at"] == retry["next_attempt_at"]
    )
    app.clock.advance(5)
    length = len(app.provider.calls)
    await app.work()
    assert (await status(client, cid))["latest_attempt"]["state"] == "succeeded"
    assert [call.purpose for call in app.provider.calls[length:]].count(
        "cv_extraction"
    ) == 1


async def test_two_retries_jitter_and_final_pause(app: PortalTest) -> None:
    client = app.client
    await sign_in(client, "manager")
    proposal_id = await upload_template(client, "retries", template_bytes())
    path = f"/templates/{proposal_id}"
    start = app.clock()
    app.provider.outcomes.append(ModelRateLimited(start))
    async with app.worker(jitter=1000) as worker:
        assert await worker.run_once()
        assert not await worker.run_once()
    assert (await client.get(path)).json()["next_attempt_at"].endswith("06Z")
    app.clock.advance(6)
    app.provider.outcomes.append(ModelRateLimited(app.clock()))
    async with app.worker(jitter=2000) as worker:
        assert await worker.run_once()
    waiting = (await client.get(path)).json()
    assert waiting["next_attempt_at"].endswith("16Z")
    async with app.worker() as worker:
        assert not await worker.run_once()
        assert (await client.get(path)).json() == waiting
        app.clock.advance(10)
        retry_after = start.replace(second=45)
        app.provider.outcomes.append(ModelRateLimited(app.clock(), retry_after))
        assert await worker.run_once()
        result = (await client.get(path)).json()
        assert result["analysis_state"] == "failed"
        assert (
            result["error_code"] == "model_rate_limited"
            and result["next_attempt_at"] is None
        )
        stored = await fetch(
            worker.queue.connection, "SELECT model_pause_until FROM portal_state"
        )
        assert stored["model_pause_until"] == retry_after
        assert not await worker.run_once()
    assert len(app.provider.calls) == 3


def test_provider_configuration_and_stub_injection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fabrikam import model
    from fabrikam.worker.__main__ import load_provider

    received: dict[str, str] = {}

    def default(*, endpoint: str, deployment: str, api_key: str) -> Provider:
        received.update(endpoint=endpoint, deployment=deployment, api_key=api_key)
        return Provider()

    monkeypatch.delenv("FABRIKAM_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(model, "AzureOpenAIProvider", default, raising=False)
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://synthetic.invalid")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "synthetic")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "synthetic-credential")
    assert isinstance(load_provider(), Provider)
    assert received == {
        "endpoint": "https://synthetic.invalid",
        "deployment": "synthetic",
        "api_key": "synthetic-credential",
    }
    monkeypatch.setenv("FABRIKAM_MODEL_PROVIDER", "tests.fixtures.portal:Provider")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY")
    assert isinstance(load_provider(), Provider)
    assert capsys.readouterr() == ("", "")


def test_worker_selects_openai_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from fabrikam import model
    from fabrikam.worker.__main__ import load_provider

    provider = Provider()

    def configured(*, model: str, api_key: str) -> Provider:
        assert model == "synthetic-model"
        assert api_key == "synthetic-openai-credential"
        return provider

    monkeypatch.setenv("FABRIKAM_MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_MODEL", "synthetic-model")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai-credential")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "synthetic-azure-credential")
    monkeypatch.setattr(model, "OpenAIProvider", configured)

    assert load_provider() is provider


async def test_lock_connection_loss_during_provider_call(app: PortalTest) -> None:
    from psycopg import OperationalError

    started = asyncio.Event()
    release = asyncio.Event()

    class PausedProvider(Provider):
        async def send(self, request: ModelRequest) -> ModelResponse:
            started.set()
            await release.wait()
            return await super().send(request)

    client = app.client
    await active_template(app)
    pos = (await position(client))["position_id"]
    submitted = await batch(
        client,
        pos,
        [
            file_part("files", "cv.pdf", pdf_bytes()),
        ],
        "takeover",
    )
    accepted = submitted.json()["accepted"][0]
    paused = PausedProvider()
    async with app.worker() as interrupted:
        interrupted.provider = paused
        old_claim = await interrupted.queue.claim_next()
        assert old_claim
        attempt = asyncio.create_task(interrupted.run_claim(old_claim))
        try:
            await asyncio.wait_for(started.wait(), 3)
            old_pid = interrupted.queue.connection.info.backend_pid
            async with connect(app.url) as outside:
                killed = await fetch(
                    outside,
                    "SELECT pg_terminate_backend(%s, 1000) AS killed",
                    (old_pid,),
                )
                assert killed["killed"]
            async with app.worker() as replacement:
                takeover = await replacement.queue.claim_next()
                assert (
                    takeover
                    and takeover.job_id == old_claim.job_id
                    and takeover.token != old_claim.token
                )
                release.set()
                with pytest.raises(OperationalError):
                    await attempt
                assert (
                    await download(client, accepted["candidate_id"])
                ).status_code == 404
                await replacement.run_claim(takeover)
        finally:
            release.set()
            await asyncio.gather(attempt, return_exceptions=True)
    assert (await download(client, accepted["candidate_id"])).status_code == 200
    async with connect(app.url) as connection:
        assert (await fetch(connection, "SELECT COUNT(*) AS n FROM report_artifacts"))[
            "n"
        ] == 1


def test_generated_openapi_matches_workflow_operations() -> None:
    import json
    from pathlib import Path

    from openapi_spec_validator import validate

    generated = create_app().openapi()
    validate(generated)
    multipart = generated["paths"]["/positions/{id}/candidates"]["post"]["requestBody"]
    batch_schema = multipart["content"]["multipart/form-data"]["schema"]
    assert batch_schema["required"] == ["files"]
    assert set(batch_schema["properties"]) == {"files"}
    assert "/positions/{id}/missing-fields" not in generated["paths"]
    schemas = generated["components"]["schemas"]
    assert "active_template_version_id" in schemas["PositionDetail"]["properties"]
    for model in ("ReportAttempt", "ReportArtifact"):
        assert "warning_code" not in schemas[model]["properties"]
    for action in ("retry-analysis", "preview"):
        operation = generated["paths"][f"/templates/{{id}}/{action}"]["post"]
        assert operation["x-access"] == "Manager"
        assert operation["security"] == [{"session": []}]
        body = operation["requestBody"]["content"]["application/json"]["schema"]
        assert body["required"] == ["expected_revision"]
    preview = generated["paths"]["/templates/{id}/preview"]["post"]["responses"]["200"]
    assert "Content-Disposition" in preview["headers"]
    assert list(preview["content"].values()) == [
        {"schema": {"type": "string", "format": "binary"}}
    ]
    assert {"editable_targets", "can_retry_analysis"} <= set(
        schemas["TemplateProposal"]["required"]
    )
    assert generated == json.loads(Path("docs/openapi.json").read_text())


async def test_entra_route_authorization(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import json
    from uuid import uuid4

    tenant, oid = str(uuid4()), str(uuid4())
    monkeypatch.setenv("PORTAL_AUTH_MODE", "entra")
    monkeypatch.setenv("PORTAL_ENTRA_TENANT_ID", tenant)
    api = create_app(url=database, origin=ORIGIN)

    def identity(*roles: str, tid: str = tenant) -> dict[str, str]:
        claims = [
            {"typ": "oid", "val": oid},
            {"typ": "tid", "val": tid},
            {"typ": "preferred_username", "val": "synthetic@example.test"},
        ]
        claims.extend({"typ": "roles", "val": role} for role in roles)
        payload = json.dumps({"auth_typ": "aad", "claims": claims}).encode()
        return {"x-ms-client-principal": base64.b64encode(payload).decode()}

    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api), base_url=ORIGIN + "/api/v1", headers=AUTH
        ) as client,
    ):
        assert (await client.get("/templates")).status_code == 401
        assert (
            await client.get(
                "/positions", headers=identity("Manager", tid=str(uuid4()))
            )
        ).status_code == 401
        assert (await client.get("/positions", headers=identity())).status_code == 403
        assert (
            await client.get("/templates", headers=identity("Consultant"))
        ).status_code == 403
        assert (
            await client.get("/templates", headers=identity("Manager"))
        ).status_code == 200
        client.headers.update(identity("Consultant"))
        account = (await client.get("/session")).json()
        assert account["account_id"] == f"entra:{tenant}:{oid}"
        assert account["role"] == "Consultant" and account["expires_at"] is None
        pos = await position(client)
        assert pos["created_by"] == account["account_id"]
        assert (await client.get("/templates")).status_code == 403
        assert (
            await client.post(
                "/session", json={"username": "manager", "password": "unused"}
            )
        ).status_code == 403
        assert (
            await client.post(
                "/positions", headers={"origin": "https://elsewhere.test"}
            )
        ).status_code == 403
        assert (await client.delete("/session")).status_code == 403


async def test_manager_sees_specific_mapping_failure_and_can_retry(
    app: PortalTest,
) -> None:
    from fabrikam.contracts.failures import TemplateFailure
    from fabrikam.contracts.word import MappingValidationError

    await sign_in(app.client, "manager")
    proposal_id = await upload_template(app.client, "error-code", template_bytes())
    app.provider.outcomes.append(
        MappingValidationError(
            "private model output", code=TemplateFailure.SCHEMA_EXTRA
        )
    )
    await app.work()
    path = f"/templates/{proposal_id}"
    response = await app.client.get(path)
    assert response.json()["error_code"] == "template_schema_extra"
    assert "private model output" not in response.text
    assert response.json()["can_retry_analysis"]
    assert (
        await app.client.post(
            path + "/retry-analysis",
            json={"expected_revision": response.json()["revision"]},
        )
    ).status_code == 202
    await app.work()
    assert (await app.client.get(path)).json()["review_state"] == "reviewable"


async def test_sign_in_limits_repeated_failures_per_account(app: PortalTest) -> None:
    for _ in range(10):
        response = await app.client.post(
            "/session", json={"username": "manager", "password": "incorrect"}
        )
        assert response.status_code == 401
    blocked = await app.client.post(
        "/session", json={"username": "manager", "password": USER_PASSWORD}
    )
    assert blocked.status_code == 429
    await sign_in(app.client, "consultant")
    async with connect(app.url) as connection:
        await connection.execute(
            "UPDATE login_attempts SET started_at = now() - interval '5 minutes'"
        )
    await sign_in(app.client, "manager")
