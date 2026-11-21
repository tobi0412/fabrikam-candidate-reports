"""Use the public routes and durable queue with only the model transport stubbed."""

import json
from typing import Literal

import pymupdf
from fabrikam.accounts import seed_account
from fabrikam.api.app import create_app
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.database import connect, fetch
from fabrikam.engines import default_pdf, default_word
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Queue, worker_lease
from httpx import ASGITransport, AsyncClient

from tests.fixtures.documents import pdf_bytes, template_bytes
from tests.fixtures.model_responses import cv_response
from tests.fixtures.portal import Clock
from tests.fixtures.template_analysis import template_analysis_response
from tests.test_portal import (
    AUTH,
    ORIGIN,
    USER_PASSWORD,
    batch,
    confirm,
    database,
    download,
    file_part,
    position,
    report_text,
    sign_in,
    upload_template,
)

__all__ = ["database"]


class WorkflowProvider:
    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return 600

    async def send(self, request: ModelRequest) -> ModelResponse:
        if request.purpose == "template_analysis":
            return template_analysis_response(request)
        version = (
            "v2"
            if "professional_membership" in json.dumps(request.response_schema)
            else "v1"
        )
        if "Application letter" in request.input_text:
            return cv_response("letter", version=version)
        if "Principal Engineer" in request.input_text:
            return cv_response("revised", version=version)
        if "Synthetic Engineering Guild" not in request.input_text:
            return cv_response("missing", version=version)
        return cv_response(version=version)


async def test_revised_template_download_traces_to_revision(database: str) -> None:
    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    clock = Clock()
    api = create_app(url=database, origin=ORIGIN, secure_cookie=True, clock=clock)
    versions: tuple[Literal["v1", "v2"], ...] = ("v1", "v2")
    provider = WorkflowProvider()
    source = pdf_bytes()
    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api), base_url=ORIGIN + "/api/v1", headers=AUTH
        ) as client,
        worker_lease(database) as connection,
    ):
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep, lambda: 0),
            default_word(),
            default_pdf(),
            provider,
        )
        await sign_in(client, "consultant")
        pos = (await position(client))["position_id"]
        confirmed_versions: dict[str, str] = {}
        for variant in versions:
            await sign_in(client, "manager")
            proposal = await upload_template(client, variant, template_bytes(variant))
            assert await worker.run_once()
            confirmed = await confirm(client, proposal, 1)
            assert confirmed.status_code == 200
            version = confirmed.json()["template_version_id"]
            assert (
                await client.post(f"/templates/{version}/activate")
            ).status_code == 200
            await sign_in(client, "consultant")
            confirmed_versions[variant] = version
            response = await batch(
                client,
                pos,
                [file_part("files", "example.pdf", source)],
                variant,
            )
            assert response.status_code == 201
            item = response.json()["accepted"][0]
            assert await worker.run_once()
            attachment = await download(client, item["candidate_id"])
            rendered = report_text(attachment)
            assert ("Membership: Synthetic Engineering Guild" in rendered) == (
                variant == "v2"
            )
            if variant == "v2":
                async with connect(database) as db:
                    saved = await fetch(
                        db,
                        """
                        SELECT a.docx, a.extraction, j.version_id, r.id, r.pdf
                        FROM candidates c JOIN report_artifacts a ON a.id=c.available_artifact_id
                        JOIN jobs j ON j.id=a.job_id JOIN cv_revisions r ON r.id=j.cv_revision_id
                        WHERE c.id=%s AND j.id=%s
                        """,
                        (item["candidate_id"], item["job_id"]),
                    )
                assert saved is not None
                assert saved["docx"] == attachment.content
                assert saved["version_id"] == version
                assert saved["id"] == item["cv_revision_id"]
                assert saved["pdf"] == source
                assert saved["extraction"]["is_cv"] is True
                field = saved["extraction"]["root"]["fields"]["professional_membership"]
                assert field["value"] in rendered
                evidence = field["evidence"][0]
                assert evidence["kind"] == "text" and evidence["page"] == 1
                with pymupdf.open(stream=saved["pdf"]) as cv:
                    assert evidence["quote"] in cv[evidence["page"] - 1].get_text()

        # Enqueue while v2 is active, then roll back before the worker takes the batch.
        letter = pdf_bytes("letter")
        mixed_parts = [
            file_part("files", "example.pdf", source),
            file_part("files", "letter.pdf", letter),
        ]
        mixed = await batch(client, pos, mixed_parts, "mixed")
        assert mixed.status_code == 201
        await sign_in(client, "manager")
        assert (
            await client.post(f"/templates/{confirmed_versions['v1']}/activate")
        ).status_code == 200
        await sign_in(client, "consultant")
        replay = await batch(client, pos, mixed_parts, "mixed")
        assert replay.status_code == 201 and replay.json() == mixed.json()
        assert await worker.run_once()
        assert await worker.run_once()
        valid, rejected = (
            record["candidate_id"] for record in mixed.json()["accepted"]
        )
        assert "Membership: Synthetic Engineering Guild" in report_text(
            await download(client, valid)
        )
        failure = (await client.get(f"/candidates/{rejected}")).json()
        assert failure["latest_attempt"]["error_code"] == "not_a_cv"
        assert (await download(client, rejected)).status_code == 404

        # The same Candidate recovers under v1 and retains that CV report on a rejected rerun.
        base = f"/candidates/{rejected}"

        async def generate_replacement(tag: str, content: bytes) -> None:
            replacement = await client.post(
                base + "/cv-revisions",
                files=[file_part("file", tag + ".pdf", content)],
                headers={"Idempotency-Key": tag},
            )
            assert replacement.status_code == 201
            queued = await client.post(
                base + "/generations", headers={"Idempotency-Key": tag}
            )
            assert queued.status_code == 202
            assert await worker.run_once()

        await generate_replacement("fixed", pdf_bytes("revised"))
        fixed_report = await download(client, rejected)
        output = report_text(fixed_report)
        assert "Principal Engineer" in output and "Membership:" not in output

        await generate_replacement("letter-again", letter)
        assert (await client.get(base)).json()["latest_attempt"][
            "error_code"
        ] == "not_a_cv"
        retained = await download(client, rejected)
        assert retained.status_code == 200 and retained.content == fixed_report.content

        await sign_in(client, "manager")
        assert (
            await client.post(f"/templates/{confirmed_versions['v2']}/activate")
        ).status_code == 200
        await sign_in(client, "consultant")
        second = (await position(client, "second-position"))["position_id"]
        missing_parts = [file_part("files", "missing.pdf", pdf_bytes("missing"))]
        rendered_reports = []
        for position_id in (pos, second):
            submitted = await batch(client, position_id, missing_parts, "missing")
            assert submitted.status_code == 201
            assert await worker.run_once()
            rendered_reports.append(
                report_text(
                    await download(
                        client, submitted.json()["accepted"][0]["candidate_id"]
                    )
                )
            )
        assert rendered_reports[0] == rendered_reports[1]
        lines = [line.strip() for line in rendered_reports[0].splitlines()]
        assert "Membership:" in lines and all("Location:" not in line for line in lines)
