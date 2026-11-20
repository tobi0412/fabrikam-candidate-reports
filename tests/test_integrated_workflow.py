"""Use the public routes and durable queue with only the model transport stubbed."""

from collections.abc import Iterator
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
    def __init__(self, responses: Iterator[ModelResponse]) -> None:
        self.responses = responses

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return 600

    async def send(self, request: ModelRequest) -> ModelResponse:
        if request.purpose == "template_analysis":
            return template_analysis_response(request)
        return next(self.responses)


async def test_revised_template_download_traces_to_revision(database: str) -> None:
    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    clock = Clock()
    api = create_app(url=database, origin=ORIGIN, secure_cookie=True, clock=clock)
    versions: tuple[Literal["v1", "v2"], ...] = ("v1", "v2")
    provider = WorkflowProvider(iter(cv_response(version=v) for v in versions))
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
            pos = (await position(client, variant))["position_id"]
            response = await batch(
                client,
                pos,
                version,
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
                field = saved["extraction"]["root"]["fields"]["professional_membership"]
                assert field["value"] in rendered
                evidence = field["evidence"][0]
                assert evidence["kind"] == "text" and evidence["page"] == 1
                with pymupdf.open(stream=saved["pdf"]) as cv:
                    assert evidence["quote"] in cv[evidence["page"] - 1].get_text()
