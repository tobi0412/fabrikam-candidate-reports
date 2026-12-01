"""Run synthetic Azure extraction evals with python -m evals.run_live."""

import argparse
import asyncio
import json
import logging
import os
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, replace
from time import monotonic
from typing import Literal, NoReturn, Protocol

from fabrikam.contracts.extraction import (
    ExtractionError,
    ExtractionRequest,
    ExtractionResult,
)
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelProvider,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.engines import default_pdf, default_word
from fabrikam.extraction import extract_cv as extract_combined
from fabrikam.worker.__main__ import load_provider
from fabrikam.worker.queue import BUDGET, WINDOW

from tests.fixtures.documents import CvVariant, pdf_bytes, template_bytes
from tests.fixtures.template_analysis import template_analysis_response

_WINDOW_SECONDS = WINDOW.total_seconds()
_MAX_ATTEMPTS = 3
_CALL_TIMEOUT_SECONDS = 90

type Extractor = Literal["production", "refined-two-stage", "refined-combined"]


class SyntheticCase(Protocol):
    @property
    def case_id(self) -> str: ...

    @property
    def variant(self) -> CvVariant: ...


class RateLimitWaitExceeded(Exception):
    pass


@dataclass
class CallCounts:
    attempted_calls: int = 0
    completed_calls: int = 0


class LiveExecutor:
    """Run one request at a time with the worker's rolling reservation budget."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        clock: Callable[[], float] = monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.provider = provider
        self.counts = CallCounts()
        self._clock = clock
        self._sleep = sleep
        self._reservations: deque[tuple[float, int]] = deque()
        self._retry_at = 0.0

    @property
    def supports_tool_calls(self) -> bool:
        return getattr(self.provider, "supports_tool_calls", False) is True

    async def _reserve(self, tokens: int) -> None:
        while True:
            now = self._clock()
            while self._reservations and self._reservations[0][0] <= now:
                self._reservations.popleft()
            excess = tokens + sum(cost for _, cost in self._reservations) - BUDGET
            due = max(now, self._retry_at)
            for expires, cost in self._reservations:
                if excess <= 0:
                    break
                due = max(due, expires)
                excess -= cost
            if due == now:
                self._reservations.append((now + _WINDOW_SECONDS, tokens))
                return
            if due - now > _WINDOW_SECONDS:
                raise RateLimitWaitExceeded
            await self._sleep(due - now)

    async def execute(self, request: ModelRequest) -> ModelResponse:
        estimated_input = self.provider.estimate_input_tokens(request)
        if type(estimated_input) is not int or estimated_input < 0:
            raise ModelExecutionError("model_call_failed")
        tokens = estimated_input + request.max_output_tokens
        if tokens > BUDGET:
            raise ModelExecutionError("model_request_over_budget")
        for attempt in range(_MAX_ATTEMPTS):
            await self._reserve(tokens)
            self.counts.attempted_calls += 1
            try:
                async with asyncio.timeout(_CALL_TIMEOUT_SECONDS):
                    response = await self.provider.send(request)
            except ModelRateLimited as error:
                delay = 5 * 2**attempt
                if error.retry_not_before is not None:
                    delay = max(
                        delay,
                        (error.retry_not_before - error.rejected_at).total_seconds(),
                    )
                self._retry_at = self._clock() + delay
                if delay > _WINDOW_SECONDS:
                    raise RateLimitWaitExceeded from None
                if attempt == _MAX_ATTEMPTS - 1:
                    raise
            else:
                self.counts.completed_calls += 1
                return response
        raise AssertionError


class SyntheticTemplateExecutor:
    async def execute(self, request: ModelRequest) -> ModelResponse:
        return template_analysis_response(request)


async def build_request() -> ExtractionRequest:
    word = default_word()
    template = template_bytes("v2")
    review = await word.analyze_template(template, executor=SyntheticTemplateExecutor())
    word.validate_approved_mapping(template, review.mapping)
    return word.build_extraction_request("synthetic-v2", review.mapping)


def _emit(**record: object) -> None:
    print(json.dumps(record), flush=True)


async def run_cases[CaseT: SyntheticCase](
    cases: Sequence[CaseT],
    score_case: Callable[[CaseT, ExtractionResult], dict[str, bool]],
    executor: LiveExecutor,
    *,
    extractor: Extractor = "production",
) -> int:
    request = await build_request()
    extract_cv = (
        extract_combined
        if extractor == "refined-combined"
        else default_pdf().extract_cv
    )
    totals = {"passed": 0, "quality_failed": 0, "operational_error": 0}
    for case in cases:
        before = replace(executor.counts)
        passed_checks = 0
        failed_check_codes: list[str] = []
        code = None
        try:
            result = await extract_cv(
                pdf_bytes(case.variant), request, executor=executor
            )
            checks = score_case(case, result)
            if not checks:
                raise ValueError
            failed_check_codes = [code for code, passed in checks.items() if not passed]
            passed_checks = len(checks) - len(failed_check_codes)
        except ModelExecutionError as error:
            code = error.code
        except ModelRateLimited:
            code = "model_rate_limited"
        except RateLimitWaitExceeded:
            code = "rate_limit_wait_exceeded"
        except TimeoutError:
            code = "model_call_timeout"
        except ExtractionError:
            code = "invalid_extraction_result"
        except Exception:  # noqa: BLE001
            code = "internal_error"
        status = "passed"
        if code is not None:
            status = "operational_error"
        elif failed_check_codes:
            status = "quality_failed"
            code = "quality_check_failed"
        totals[status] += 1
        _emit(
            event="case",
            case_id=case.case_id,
            status=status,
            code=code,
            passed_checks=passed_checks,
            failed_checks=len(failed_check_codes),
            failed_check_codes=failed_check_codes,
            attempted_calls=executor.counts.attempted_calls - before.attempted_calls,
            completed_calls=executor.counts.completed_calls - before.completed_calls,
        )
    _emit(event="summary", **totals, **asdict(executor.counts))
    if totals["operational_error"]:
        return 2
    return int(totals["quality_failed"] > 0)


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(2, "invalid_arguments: use --help for usage\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = SafeArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="list synthetic case IDs")
    mode.add_argument("--live", action="store_true", help="send requests to Azure")
    parser.add_argument("--case", action="append", help="select a case ID (repeatable)")
    parser.add_argument(
        "--extractor",
        choices=("production", "refined-two-stage", "refined-combined"),
        default="production",
        help="select the production two-stage extractor or the refined combined variant",
    )
    args = parser.parse_args(argv)

    try:
        from evals.cases import CASES, score_case

        by_id = {case.case_id: case for case in CASES}
        requested = dict.fromkeys(args.case or by_id)
        if not requested or requested.keys() - by_id.keys():
            parser.error("unknown case")
        if args.list:
            _emit(event="cases", case_ids=list(requested))
            return 0
    except Exception:  # noqa: BLE001
        _emit(event="error", code="case_setup_failed", **asdict(CallCounts()))
        return 2

    try:
        if os.environ.get("FABRIKAM_MODEL_PROVIDER") not in (None, "azure"):
            raise ValueError
        executor = LiveExecutor(load_provider())
    except Exception:  # noqa: BLE001
        _emit(event="error", code="azure_configuration_error", **asdict(CallCounts()))
        return 2

    # HTTPX log records can include request URLs.
    previous_log_threshold = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(
            run_cases(
                [by_id[case_id] for case_id in requested],
                score_case,
                executor,
                extractor=args.extractor,
            )
        )
    except KeyboardInterrupt:
        _emit(event="error", code="interrupted", **asdict(executor.counts))
        return 130
    except Exception:  # noqa: BLE001
        _emit(event="error", code="eval_setup_failed", **asdict(executor.counts))
        return 2
    finally:
        logging.disable(previous_log_threshold)


if __name__ == "__main__":
    raise SystemExit(main())
