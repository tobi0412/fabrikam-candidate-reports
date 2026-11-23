import json
from dataclasses import dataclass
from datetime import UTC
from time import monotonic

from psycopg import Error as DatabaseError
from psycopg.rows import DictRow
from pydantic import JsonValue, ValidationError
from starlette.concurrency import run_in_threadpool

from fabrikam.analysis_diagnostics import (
    Stage,
    elapsed_ms,
    event,
    template_trace,
    word_failure,
)
from fabrikam.contracts.extraction import CvSelection, ExtractionError
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelProvider,
    ModelRateLimited,
)
from fabrikam.contracts.render import PositionValues, RenderError
from fabrikam.contracts.word import CorrectionResult, MappingReview
from fabrikam.docx.correction import suggest_correction
from fabrikam.engines import PdfEngine, WordEngine
from fabrikam.worker.queue import Analysis, Claim, ClaimLost, Executor, Queue, Report


class AnalysisFailed(Exception):
    pass


class NotACv(Exception):
    pass


@dataclass
class Worker:
    queue: Queue
    word: WordEngine
    pdf: PdfEngine
    provider: ModelProvider

    async def analyze(self, row: DictRow, executor: Executor) -> Analysis:
        docx = row["source_docx"]
        with template_trace(executor.claim.job_id):
            start = monotonic()
            stage: Stage = "word_mapping"
            event("analysis", "started")
            try:
                review = await self.word.analyze_template(docx, executor=executor)
                stage = "word_summary"
                summary = await run_in_threadpool(
                    self.word.describe_mapping, docx, review
                )
                targets = await run_in_threadpool(
                    self.word.editable_targets, docx, review
                )
            except ModelRateLimited:
                event(stage, "model_rate_limited", phase_ms=elapsed_ms(start))
                raise
            except ModelExecutionError as error:
                event(stage, error.code, phase_ms=elapsed_ms(start))
                raise
            except (ClaimLost, DatabaseError):
                raise
            except Exception as error:  # noqa: BLE001
                event(stage, word_failure(error), phase_ms=elapsed_ms(start))
                raise AnalysisFailed() from None
            blockers = sum(issue.severity == "blocking" for issue in review.issues)
            event(
                "analysis",
                "reviewable",
                phase_ms=elapsed_ms(start),
                fields=len(summary.fields),
                groups=len(summary.groups),
                warnings=len(review.issues) - blockers,
                blockers=blockers,
            )
        public_targets: list[JsonValue] = [
            {
                "field_id": entry.field_id,
                "choices": [
                    {"id": choice.id, "context": choice.context}
                    for choice in entry.choices
                ],
            }
            for entry in targets
        ]
        return Analysis(review, summary, public_targets)

    async def generate(self, row: DictRow, executor: Executor) -> Report:
        docx = row["source_docx"]
        mapping = MappingReview.model_validate_json(json.dumps(row["review"])).mapping
        request = self.word.build_extraction_request(row["version_id"], mapping)
        position = PositionValues(
            job_title=row["job_title"],
            hiring_company=row["hiring_company"],
            report_date=row["created_at"].astimezone(UTC).date(),
        )
        saved = row["cv_selection"]
        try:
            selection = (
                CvSelection.model_validate_json(json.dumps(saved))
                if saved is not None
                else None
            )
        except ValidationError:
            raise ExtractionError("invalid_extraction_result") from None

        async def save_selection(value: CvSelection) -> None:
            await self.queue.save_cv_selection(executor.claim, value)

        extraction = await self.pdf.extract_cv(
            row["pdf"],
            request,
            executor=executor,
            position=position,
            report_date=position.report_date,
            selection=selection,
            save_selection=save_selection,
        )
        if not extraction.is_cv:
            raise NotACv()
        rendered = await run_in_threadpool(
            self.word.render_report,
            docx,
            mapping,
            position,
            extraction,
        )
        return Report(rendered, extraction)

    async def run_claim(self, claim: Claim) -> None:
        try:
            await self._run_claim(claim)
        except ClaimLost:
            # Deletion or cancellation won the race.
            return

    async def _run_claim(self, claim: Claim) -> None:
        executor = Executor(self.queue, claim, self.provider)
        try:
            row = await self.queue.inputs(claim)
            if row["correction_proposal_id"] is not None:
                outcome = CorrectionResult()
                if (
                    row["correction_revision"] == row["draft_revision"]
                    and row["draft_state"] == "reviewable"
                ):
                    outcome = await suggest_correction(
                        self.word,
                        executor,
                        row["source_docx"],
                        MappingReview.model_validate_json(json.dumps(row["review"])),
                        row["correction_instruction"],
                        draft_key=f"{row['correction_proposal_id']}:{row['correction_revision']}",
                    )
            elif row["proposal_id"] is not None:
                outcome = await self.analyze(row, executor)
            else:
                outcome = await self.generate(row, executor)
        except (ClaimLost, DatabaseError):
            raise
        except ModelRateLimited as error:
            await self.queue.rate_limit(claim, error)
        except ModelExecutionError as error:
            await self.queue.fail(claim, error.code)
        except AnalysisFailed:
            await self.queue.fail(claim, "template_analysis_failed")
        except NotACv:
            await self.queue.fail(claim, "not_a_cv")
        except ExtractionError:
            await self.queue.fail(claim, "invalid_extraction_result")
        except RenderError:
            await self.queue.fail(claim, "report_render_failed")
        except Exception:  # noqa: BLE001
            await self.queue.fail(claim, "internal_error")
        else:
            await self.queue.succeed(claim, outcome)

    async def run_once(self) -> bool:
        claim = await self.queue.claim_next()
        if claim is None:
            return False
        await self.run_claim(claim)
        return True
