"""Use the public routes and durable queue with only the model transport stubbed."""

import json
import re
from typing import Literal

import pymupdf
import pytest
from fabrikam.accounts import seed_account
from fabrikam.api.app import create_app
from fabrikam.contracts.model import ModelRateLimited, ModelRequest, ModelResponse
from fabrikam.database import connect, fetch
from fabrikam.docx import slots
from fabrikam.engines import default_pdf, default_word
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Queue, worker_lease
from httpx import ASGITransport, AsyncClient

from tests.fixtures.documents import pdf_bytes, template_bytes
from tests.fixtures.model_responses import (
    cv_response,
    extraction_response,
    selection_response,
)
from tests.fixtures.portal import Clock
from tests.fixtures.template_analysis import template_analysis_response
from tests.fixtures.x_columns import XColumnProvider, x_column_template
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
    def __init__(self) -> None:
        self.cv_calls: list[str] = []
        self.report_dates: list[str] = []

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
            response = cv_response("letter", version=version)
        elif "Principal Engineer" in request.input_text:
            response = cv_response("revised", version=version)
        elif "Synthetic Engineering Guild" not in request.input_text:
            response = cv_response("missing", version=version)
        else:
            response = cv_response(version=version)
        if "root" in request.response_schema["properties"]:
            metadata = request.input_text.rsplit(
                "--- Report assignment metadata ---\n", 1
            )[1]
            assert json.loads(metadata.splitlines()[0].removeprefix("position: ")) == {
                "job_title": "Platform Lead",
                "hiring_company": "Example Hiring",
            }
            self.report_dates.append(metadata.splitlines()[-1])
            self.cv_calls.append("extract")
            return extraction_response(response)
        assert "Report assignment metadata" not in request.input_text
        self.cv_calls.append("classify")
        return selection_response(response)


@pytest.mark.parametrize(
    "interruption", ["none", "rate_limit", "before_dispatch", "after_dispatch"]
)
async def test_report_repairs_invalid_model_output_in_the_same_job(
    database: str, interruption: str
) -> None:
    class WorkerInterrupted(BaseException):
        pass

    clock = Clock()

    class RepairProvider(WorkflowProvider):
        def estimate_input_tokens(self, request: ModelRequest) -> int:
            if (
                request.purpose == "cv_extraction"
                and "root" in request.response_schema["properties"]
            ):
                return 4500
            return super().estimate_input_tokens(request)

        async def send(self, request: ModelRequest) -> ModelResponse:
            response = await super().send(request)
            if (
                request.purpose != "cv_extraction"
                or "root" not in request.response_schema["properties"]
            ):
                return response
            if self.cv_calls.count("extract") == 1 and "repair" not in self.cv_calls:
                return ModelResponse(output_json='{"root":{"fields":{}}}')
            assert "include both fields and groups" in request.system_prompt.lower()
            self.cv_calls[-1] = "repair"
            if interruption == "rate_limit" and self.cv_calls.count("repair") == 1:
                raise ModelRateLimited(clock())
            if interruption == "after_dispatch":
                raise WorkerInterrupted()
            return response

    provider = RepairProvider()
    interrupted = False

    async def sleep(seconds: float) -> None:
        nonlocal interrupted
        if (
            interruption == "before_dispatch"
            and provider.cv_calls == ["classify", "extract"]
            and not interrupted
        ):
            interrupted = True
            raise WorkerInterrupted()
        await clock.sleep(seconds)

    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    api = create_app(url=database, origin=ORIGIN, secure_cookie=True, clock=clock)
    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api), base_url=ORIGIN + "/api/v1", headers=AUTH
        ) as client,
    ):
        async with worker_lease(database) as connection:
            assert connection is not None
            worker = Worker(
                Queue(connection, clock, sleep, lambda: 0),
                default_word(),
                default_pdf(),
                provider,
            )
            await sign_in(client, "manager")
            proposal = await upload_template(client, "repair", template_bytes())
            assert await worker.run_once()
            confirmed = await confirm(client, proposal, 1)
            assert confirmed.status_code == 200
            version = confirmed.json()["template_version_id"]
            assert (
                await client.post(f"/templates/{version}/activate")
            ).status_code == 200
            await sign_in(client, "consultant")
            pos = (await position(client))["position_id"]
            batch_response = await batch(
                client, pos, [file_part("files", "example.pdf", pdf_bytes())], "repair"
            )
            assert batch_response.status_code == 201
            candidate_id = batch_response.json()["accepted"][0]["candidate_id"]
            if interruption in ("before_dispatch", "after_dispatch"):
                with pytest.raises(WorkerInterrupted):
                    await worker.run_once()
            else:
                assert await worker.run_once()

        if interruption == "rate_limit":
            pending = (await client.get(f"/candidates/{candidate_id}")).json()
            assert pending["latest_attempt"]["state"] == "retry_wait"
            clock.advance(10)
        if interruption != "none":
            async with worker_lease(database) as replacement:
                assert replacement is not None
                worker = Worker(
                    Queue(replacement, clock, sleep, lambda: 0),
                    default_word(),
                    default_pdf(),
                    provider,
                )
                assert await worker.run_once()
                assert not await worker.run_once()

        result = (await client.get(f"/candidates/{candidate_id}")).json()
        report = await download(client, candidate_id)
        if interruption == "after_dispatch":
            assert result["latest_attempt"]["error_code"] == "invalid_extraction_result"
            assert report.status_code == 404
        else:
            assert result["latest_attempt"]["state"] == "succeeded"
            assert report.status_code == 200
            assert "Alex Example" in report_text(report)
        expected = ["classify", "extract", "repair"]
        if interruption == "rate_limit":
            expected.append("repair")
        assert provider.cv_calls == expected


async def test_revised_template_download_traces_to_revision(database: str) -> None:
    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    clock = Clock()
    # Queue the first report a minute before UTC midnight.
    clock.advance(12 * 3600 - 60)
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
        candidates: dict[str, str] = {}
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
            candidates[variant] = item["candidate_id"]
            queued_date = clock().date().isoformat()
            clock.advance(120)
            before = len(provider.cv_calls)
            assert await worker.run_once()
            assert provider.report_dates[-1] == f"report_date: {queued_date}"
            assert provider.cv_calls[before:] == ["classify", "extract"]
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

        # Reuse the v1 revision's selection while extracting for the newly active v2 mapping.
        original = candidates["v1"]
        regenerate = await client.post(
            f"/candidates/{original}/generations",
            headers={"Idempotency-Key": "same-revision-v2"},
        )
        assert regenerate.status_code == 202
        before = len(provider.cv_calls)
        assert await worker.run_once()
        assert provider.cv_calls[before:] == ["extract"]
        assert "Membership: Synthetic Engineering Guild" in report_text(
            await download(client, original)
        )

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
        queued = await client.post(
            f"/candidates/{rejected}/generations",
            headers={"Idempotency-Key": "same-non-cv"},
        )
        assert queued.status_code == 202
        before = len(provider.cv_calls)
        assert await worker.run_once()
        assert provider.cv_calls[before:] == []
        failure = (await client.get(f"/candidates/{rejected}")).json()
        assert failure["latest_attempt"]["error_code"] == "not_a_cv"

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

        before = len(provider.cv_calls)
        await generate_replacement("fixed", pdf_bytes("revised"))
        assert provider.cv_calls[before:] == ["classify", "extract"]
        fixed_report = await download(client, rejected)
        output = report_text(fixed_report)
        assert "Principal Engineer" in output and "Membership:" not in output

        before = len(provider.cv_calls)
        await generate_replacement("letter-again", letter)
        assert provider.cv_calls[before:] == ["classify"]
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


async def test_legacy_x_column_recovers_in_new_draft_with_version_snapshots(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    clock = Clock()
    api = create_app(url=database, origin=ORIGIN, secure_cookie=True, clock=clock)
    source = x_column_template()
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
            XColumnProvider(),
        )
        await sign_in(client, "manager")
        # Reproduce the former scanner and confirmation behavior on the same source.
        with monkeypatch.context() as legacy:
            legacy.setattr(slots, "_X_COLUMN", re.compile(r"(?!)"))
            original = await upload_template(client, "original-x", source)
            assert await worker.run_once()
            confirmed = await confirm(client, original, 1)
        assert confirmed.status_code == 200
        old = confirmed.json()["template_version_id"]
        assert (await client.post(f"/templates/{old}/activate")).status_code == 200

        await sign_in(client, "consultant")
        pos = (await position(client))["position_id"]
        uploaded = await batch(
            client, pos, [file_part("files", "example.pdf", pdf_bytes())], "cv-x"
        )
        assert uploaded.status_code == 201
        candidate_id = uploaded.json()["accepted"][0]["candidate_id"]
        assert await worker.run_once()
        initial = await download(client, candidate_id)
        assert "XXXX\tLead Engineer" in report_text(initial)
        assert (await client.post(f"/templates/{old}/draft")).status_code == 403

        await sign_in(client, "manager")
        response = await client.post(f"/templates/{old}/draft")
        assert response.status_code == 201
        draft = response.json()["proposal_id"]
        assert response.json()["review_state"] == "pending"
        assert await worker.run_once()
        review = (await client.get(f"/templates/{draft}")).json()
        preview = await client.post(
            f"/templates/{draft}/preview",
            json={"expected_revision": review["revision"]},
        )
        assert "Sample Role period\tSample Role" in report_text(preview)
        confirmed = await confirm(client, draft, review["revision"])
        assert confirmed.status_code == 200
        new = confirmed.json()["template_version_id"]
        assert new != old
        assert (await client.get("/templates")).json()["active_version_id"] == old

        await sign_in(client, "consultant")

        async def queue_report(request_key: str) -> str:
            queued = await client.post(
                f"/candidates/{candidate_id}/generations",
                headers={"idempotency-key": request_key},
            )
            assert queued.status_code == 202
            return queued.json()["job_id"]

        queued_old = await queue_report("old-x")
        await sign_in(client, "manager")
        assert (await client.post(f"/templates/{new}/activate")).status_code == 200
        await sign_in(client, "consultant")
        assert await worker.run_once()
        assert "XXXX\tLead Engineer" in report_text(
            await download(client, candidate_id)
        )
        queued_new = await queue_report("new-x")
        assert await worker.run_once()
        corrected = report_text(await download(client, candidate_id))
        assert "Mar 2023–Present\tLead Engineer" in corrected
        assert "[Retain this prompt]" in corrected
        assert "XXXX" not in corrected

        async with connect(database) as db:
            records = await (
                await db.execute(
                    """SELECT j.id, j.version_id, a.docx FROM jobs j
                       JOIN report_artifacts a ON a.job_id=j.id
                       WHERE j.candidate_id=%s ORDER BY j.generation_number""",
                    (candidate_id,),
                )
            ).fetchall()
            assert [r["version_id"] for r in records] == [old, old, new]
            assert records[0]["docx"] == initial.content
            assert [r["id"] for r in records[1:]] == [queued_old, queued_new]
            kept_source = await fetch(
                db, "SELECT docx FROM template_proposals WHERE id=%s", (draft,)
            )
            assert kept_source is not None and kept_source["docx"] == source
