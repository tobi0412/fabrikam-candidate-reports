import asyncio
import json
import re
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from secrets import randbelow
from typing import Literal

from psycopg import sql
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import JsonValue

from fabrikam.contracts.extraction import (
    CvExtractionRepair,
    CvRepairReason,
    CvSelection,
    ExtractionResult,
)
from fabrikam.contracts.failures import ModelFailure
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelProvider,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.contracts.render import RenderedReport
from fabrikam.contracts.word import CorrectionResult, MappingReview, MappingSummary
from fabrikam.database import (
    WORKER_LOCK,
    Connection,
    connect,
    fetch,
    new_id,
    now_utc,
    rows,
    write_lock,
)
from fabrikam.docx.analysis_workflow import AnalysisProgress

BUDGET = 9000
WINDOW = timedelta(seconds=60)
type RepairColumn = Literal["template_analysis_progress", "cv_extraction_repair"]


class ClaimLost(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    job_id: str
    token: str


@dataclass(frozen=True)
class Analysis:
    review: MappingReview
    summary: MappingSummary
    editable_targets: list[JsonValue]


@dataclass(frozen=True)
class Report:
    rendered: RenderedReport
    extraction: ExtractionResult


def report_filename(name: str | None, job_title: str) -> str:
    def component(text: str, fallback: str) -> str:
        safe = "".join(
            char if char.isalpha() or char.isdigit() else "_"
            for char in unicodedata.normalize("NFC", text)
        )
        return re.sub(r"_+", "_", safe).strip("_") or fallback

    return f"{component(name or '', 'Candidate')}_{component(job_title, 'Position')}_Fabrikam.docx"


@asynccontextmanager
async def worker_lease(url: str) -> AsyncIterator[Connection | None]:
    # All worker database operations use this connection. Losing it also loses
    # the advisory lock, and prevents any further attempt or reservation writes.
    async with connect(url) as connection:
        acquired = await fetch(
            connection, "SELECT pg_try_advisory_lock(%s) AS acquired", (WORKER_LOCK,)
        )
        if acquired is None or not acquired["acquired"]:
            yield None
            return
        async with connection.transaction():
            await write_lock(connection)
            await connection.execute("""
                UPDATE jobs SET state = 'queued', claim_token = NULL WHERE state = 'running'
                """)
        yield connection


@dataclass
class Queue:
    connection: Connection
    clock: Callable[[], datetime] = now_utc
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    jitter_ms: Callable[[], int] = lambda: randbelow(5001)

    async def claim_next(self) -> Claim | None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            token = new_id()
            row = await fetch(
                self.connection,
                """
                WITH eligible AS (
                  SELECT id FROM jobs WHERE state = 'queued'
                    OR (state = 'retry_wait' AND next_attempt_at <= %s)
                  ORDER BY created_at, id LIMIT 1
                )
                UPDATE jobs j SET state = 'running', claim_token = %s, next_attempt_at = NULL
                FROM eligible WHERE j.id = eligible.id RETURNING j.id
                """,
                (self.clock(), token),
            )
        return Claim(row["id"], token) if row else None

    async def current(self, claim: Claim) -> DictRow:
        row = await fetch(
            self.connection,
            """
            SELECT * FROM jobs WHERE id = %s AND state = 'running' AND claim_token = %s
            """,
            (claim.job_id, claim.token),
        )
        if row is None:
            raise ClaimLost()
        return row

    async def inputs(self, claim: Claim) -> DictRow:
        row = await fetch(
            self.connection,
            """
            SELECT j.*, p.docx AS source_docx, p.review, p.revision AS draft_revision,
                p.state AS draft_state, cv.pdf, cv.cv_selection
            FROM jobs j
            LEFT JOIN cv_revisions cv ON cv.id = j.cv_revision_id
            LEFT JOIN template_versions v ON v.id = j.version_id
            JOIN template_proposals p ON p.id =
                COALESCE(j.proposal_id, j.correction_proposal_id, v.proposal_id)
            WHERE j.id = %s AND j.state = 'running' AND j.claim_token = %s
            """,
            (claim.job_id, claim.token),
        )
        if row is None:
            raise ClaimLost()
        return row

    async def save_cv_selection(self, claim: Claim, selection: CvSelection) -> None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            row = await self.current(claim)
            await self.connection.execute(
                """
                UPDATE cv_revisions SET cv_selection = %s
                WHERE id = %s AND cv_selection IS NULL
                """,
                (Jsonb(selection.model_dump(mode="json")), row["cv_revision_id"]),
            )

    async def save_cv_extraction_repair(
        self, claim: Claim, reason: CvRepairReason
    ) -> None:
        repair = CvExtractionRepair(status="repair_ready", reason=reason)
        async with self.connection.transaction():
            await write_lock(self.connection)
            await self.current(claim)
            await self.connection.execute(
                "UPDATE jobs SET cv_extraction_repair = %s WHERE id = %s",
                (Jsonb(repair.model_dump(mode="json")), claim.job_id),
            )

    async def save_template_progress(
        self, claim: Claim, progress: AnalysisProgress
    ) -> None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            await self.current(claim)
            await self.connection.execute(
                "UPDATE jobs SET template_analysis_progress = %s WHERE id = %s",
                (Jsonb(progress.model_dump(mode="json")), claim.job_id),
            )

    async def succeed(
        self, claim: Claim, outcome: Analysis | Report | CorrectionResult
    ) -> None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            row = await self.current(claim)
            if isinstance(outcome, CorrectionResult):
                await self.connection.execute(
                    """
                    UPDATE jobs SET state = 'succeeded', claim_token = NULL,
                        correction_instruction = NULL, correction_result = %s
                    WHERE id = %s
                    """,
                    (Jsonb(outcome.model_dump(mode="json")), claim.job_id),
                )
                return
            if isinstance(outcome, Analysis):
                await self.connection.execute(
                    """
                    UPDATE template_proposals SET state = 'reviewable',
                        revision = GREATEST(revision + 1, 1), review = %s,
                        summary = %s, editable_targets = %s
                    WHERE id = %s
                    """,
                    (
                        Jsonb(outcome.review.model_dump(mode="json")),
                        Jsonb(outcome.summary.model_dump(mode="json")),
                        Jsonb(outcome.editable_targets),
                        row["proposal_id"],
                    ),
                )
            else:
                artifact_id = new_id()
                await self.connection.execute(
                    """
                    INSERT INTO report_artifacts (id, candidate_id, job_id, filename, docx, extraction)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        artifact_id,
                        row["candidate_id"],
                        claim.job_id,
                        report_filename(
                            outcome.rendered.candidate_name, row["job_title"]
                        ),
                        outcome.rendered.docx_bytes,
                        Jsonb(outcome.extraction.model_dump(mode="json")),
                    ),
                )
                await self.connection.execute(
                    """
                    UPDATE candidates c SET available_artifact_id = %s WHERE c.id = %s
                      AND %s > COALESCE((
                        SELECT j.generation_number FROM report_artifacts a JOIN jobs j ON j.id = a.job_id
                        WHERE a.id = c.available_artifact_id
                      ), 0)
                    """,
                    (artifact_id, row["candidate_id"], row["generation_number"]),
                )
            await self.connection.execute(
                """
                UPDATE jobs SET state = 'succeeded', claim_token = NULL,
                    template_analysis_progress = NULL, cv_extraction_repair = NULL
                WHERE id = %s
                """,
                (claim.job_id,),
            )

    async def fail(self, claim: Claim, code: str) -> None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            await self.current(claim)
            await self.connection.execute(
                """
                UPDATE jobs SET state = 'failed', claim_token = NULL, error_code = %s,
                    template_analysis_progress = NULL, cv_extraction_repair = NULL,
                    correction_instruction = NULL
                WHERE id = %s
                """,
                (code, claim.job_id),
            )

    async def rate_limit(self, claim: Claim, error: ModelRateLimited) -> None:
        async with self.connection.transaction():
            await write_lock(self.connection)
            if error.retry_not_before is not None:
                await self.connection.execute(
                    """
                    UPDATE portal_state SET model_pause_until = GREATEST(model_pause_until, %s)
                    """,
                    (error.retry_not_before,),
                )
            try:
                row = await self.current(claim)
            except ClaimLost:
                # A canceled/deleted attempt can still observe a provider pause.
                return
            retry = row["retry_count"] + 1
            if retry > 2:
                await self.connection.execute(
                    """
                    UPDATE jobs SET state = 'failed', claim_token = NULL,
                        error_code = 'model_rate_limited', template_analysis_progress = NULL,
                        cv_extraction_repair = NULL, correction_instruction = NULL
                    WHERE id = %s
                    """,
                    (claim.job_id,),
                )
                return
            baseline = error.rejected_at + timedelta(
                seconds=min(5 * 2 ** (retry - 1), 8)
            )
            due = max(baseline, error.retry_not_before or baseline) + timedelta(
                milliseconds=self.jitter_ms()
            )
            await self.connection.execute(
                """
                UPDATE jobs SET state = 'retry_wait', claim_token = NULL,
                    retry_count = %s, next_attempt_at = %s,
                    template_analysis_progress = CASE
                      WHEN template_analysis_progress->>'status' = 'repair_started'
                      THEN jsonb_set(template_analysis_progress, '{status}', '"repair_ready"')
                      ELSE template_analysis_progress
                    END,
                    cv_extraction_repair = CASE
                      WHEN cv_extraction_repair->>'status' = 'repair_started'
                      THEN jsonb_set(cv_extraction_repair, '{status}', '"repair_ready"')
                      ELSE cv_extraction_repair
                    END
                WHERE id = %s
                """,
                (retry, due, claim.job_id),
            )

    async def reserve(
        self, claim: Claim, tokens: int, *, repair: RepairColumn | None = None
    ) -> None:
        while True:
            async with self.connection.transaction():
                await write_lock(self.connection)
                await self.current(claim)
                now = self.clock()
                earliest = await self.next_reservation(now, tokens)
                if earliest <= now:
                    await self.connection.execute(
                        "INSERT INTO model_reservations (reserved_at, tokens) VALUES (%s, %s)",
                        (now, tokens),
                    )
                    if repair is not None:
                        updated = await self.connection.execute(
                            sql.SQL("""
                                UPDATE jobs SET {checkpoint} =
                                  jsonb_set({checkpoint}, '{{status}}', '"repair_started"')
                                WHERE id = %s AND {checkpoint}->>'status' = 'repair_ready'
                                """).format(checkpoint=sql.Identifier(repair)),
                            (claim.job_id,),
                        )
                        if updated.rowcount != 1:
                            raise ClaimLost()
                    return
            await self.sleep((earliest - now).total_seconds())

    async def next_reservation(self, now: datetime, tokens: int) -> datetime:
        state = await fetch(
            self.connection, "SELECT model_pause_until FROM portal_state"
        )
        assert state is not None
        available_at = max(now, state["model_pause_until"] or now)
        await self.connection.execute(
            "DELETE FROM model_reservations WHERE reserved_at <= %s", (now - WINDOW,)
        )
        reservations = await rows(
            self.connection,
            "SELECT reserved_at, tokens FROM model_reservations ORDER BY reserved_at, id",
        )
        excess = tokens + sum(item["tokens"] for item in reservations) - BUDGET
        for item in reservations:
            if excess <= 0:
                break
            excess -= item["tokens"]
            available_at = max(available_at, item["reserved_at"] + WINDOW)
        return available_at


@dataclass(frozen=True)
class Executor:
    queue: Queue
    claim: Claim
    provider: ModelProvider

    @property
    def supports_tool_calls(self) -> bool:
        return getattr(self.provider, "supports_tool_calls", False) is True

    async def load_template_progress(self) -> AnalysisProgress | None:
        row = await self.queue.current(self.claim)
        saved = row["template_analysis_progress"]
        return (
            AnalysisProgress.model_validate_json(json.dumps(saved)) if saved else None
        )

    async def save_template_progress(self, progress: AnalysisProgress) -> None:
        await self.queue.save_template_progress(self.claim, progress)

    async def execute_template_repair(self, request: ModelRequest) -> ModelResponse:
        return await self._execute(request, repair="template_analysis_progress")

    async def load_cv_extraction_repair(self) -> CvExtractionRepair | None:
        row = await self.queue.current(self.claim)
        saved = row["cv_extraction_repair"]
        return CvExtractionRepair.model_validate(saved) if saved is not None else None

    async def save_cv_extraction_repair(self, reason: CvRepairReason) -> None:
        await self.queue.save_cv_extraction_repair(self.claim, reason)

    async def execute_cv_extraction_repair(
        self, request: ModelRequest
    ) -> ModelResponse:
        return await self._execute(request, repair="cv_extraction_repair")

    async def execute(self, request: ModelRequest) -> ModelResponse:
        return await self._execute(request)

    async def _execute(
        self, request: ModelRequest, *, repair: RepairColumn | None = None
    ) -> ModelResponse:
        await self.queue.current(self.claim)
        pages = [image.page for image in request.images]
        if (
            request.max_output_tokens <= 0
            or any(page < 1 for page in pages)
            or len(pages) != len(set(pages))
        ):
            raise ModelExecutionError(ModelFailure.REQUEST_INVALID)
        estimate = self.provider.estimate_input_tokens(request)
        if type(estimate) is not int or estimate < 0:
            raise ModelExecutionError(ModelFailure.REQUEST_INVALID)
        tokens = estimate + request.max_output_tokens
        if tokens > BUDGET:
            raise ModelExecutionError("model_request_over_budget")
        await self.queue.reserve(self.claim, tokens, repair=repair)
        await self.queue.current(self.claim)
        return await self.provider.send(request)
