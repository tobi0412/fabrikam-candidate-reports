import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import ModuleType

import pytest
from fabrikam.contracts.extraction import ExtractionResult
from fabrikam.contracts.model import ModelRateLimited, ModelResponse

from evals import run_live
from tests.fixtures.documents import CvVariant
from tests.fixtures.model_responses import (
    ScriptedModelProvider,
    cv_response,
    extraction_response,
    selection_response,
)


@dataclass(frozen=True)
class FixtureCase:
    case_id: str
    variant: CvVariant


CV = FixtureCase("cv", "cv")
LETTER = FixtureCase("letter", "letter")
SCAN = FixtureCase("scan", "scan")
SENTINEL = "private detail"


def score_classification(
    case: FixtureCase, result: ExtractionResult
) -> dict[str, bool]:
    return {"classification": result.is_cv is (case.variant != "letter")}


@dataclass
class FakeTime:
    now: float = 0
    waits: list[float] = field(default_factory=list)

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.waits.append(delay)
        self.now += delay


@pytest.fixture
def case_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    # The runner branch is independently testable before the scorecard branch is merged.
    catalog = ModuleType("evals.cases")
    catalog.CASES = (CV, LETTER, SCAN)
    catalog.score_case = score_classification
    monkeypatch.setitem(sys.modules, catalog.__name__, catalog)


@pytest.mark.parametrize(
    ("arguments", "expected_output", "expected_exit"),
    [
        ([], None, 2),
        (["--live", "--case", SENTINEL], None, 2),
        (["--list"], ["cv", "letter", "scan"], 0),
        (["--list", "--case", "letter", "--case", "letter"], ["letter"], 0),
    ],
)
def test_listing_and_invalid_arguments_never_load_azure(
    arguments: list[str],
    expected_output: list[str] | None,
    expected_exit: int,
    case_catalog: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        run_live, "load_provider", lambda: pytest.fail("unexpected Azure setup")
    )
    if expected_exit:
        with pytest.raises(SystemExit) as error:
            run_live.main(arguments)
        assert error.value.code == expected_exit
    else:
        assert run_live.main(arguments) == 0
    output = capsys.readouterr()
    assert SENTINEL not in output.err
    if expected_output is not None:
        assert json.loads(output.out)["case_ids"] == expected_output


def test_configuration_failure_is_redacted(
    case_catalog: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def bad_configuration() -> None:
        raise ValueError(SENTINEL)

    monkeypatch.delenv("FABRIKAM_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(run_live, "load_provider", bad_configuration)
    assert run_live.main(["--live", "--case", "cv"]) == 2
    report = capsys.readouterr()
    assert json.loads(report.out) == {
        "event": "error",
        "code": "azure_configuration_error",
        "attempted_calls": 0,
        "completed_calls": 0,
    }
    assert not report.err


@pytest.mark.parametrize("configured_provider", [None, "azure"])
def test_live_selection_runs_only_requested_case(
    configured_provider: str | None,
    case_catalog: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = ScriptedModelProvider(selection_response(cv_response("letter")))
    if configured_provider is None:
        monkeypatch.delenv("FABRIKAM_MODEL_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("FABRIKAM_MODEL_PROVIDER", configured_provider)
    monkeypatch.setattr(run_live, "load_provider", lambda: provider)
    assert run_live.main(["--live", "--case", "letter"]) == 0
    case, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert case["case_id"] == "letter"
    assert summary["passed"] == len(provider.requests) == 1


async def test_pass_and_quality_failure_have_distinct_counts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = ScriptedModelProvider(
        selection_response(cv_response()),
        extraction_response(cv_response()),
        selection_response(cv_response("letter")),
    )
    executor = run_live.LiveExecutor(provider)

    def score(case: FixtureCase, result: ExtractionResult) -> dict[str, bool]:
        checks = score_classification(case, result)
        if case is LETTER:
            checks["failed_probe"] = False
        return checks

    assert await run_live.run_cases((CV, LETTER), score, executor) == 1
    cv, letter, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert (cv["case_id"], cv["status"], cv["passed_checks"], cv["code"]) == (
        "cv",
        "passed",
        1,
        None,
    )
    assert (
        letter["case_id"],
        letter["status"],
        letter["failed_checks"],
        letter["code"],
    ) == (
        "letter",
        "quality_failed",
        1,
        "quality_check_failed",
    )
    assert letter["failed_check_codes"] == ["failed_probe"]
    assert summary == {
        "event": "summary",
        "passed": 1,
        "quality_failed": 1,
        "operational_error": 0,
        "attempted_calls": 3,
        "completed_calls": 3,
    }
    assert all(request.purpose == "cv_extraction" for request in provider.requests)
    assert "professional_membership" not in json.dumps(
        provider.requests[0].response_schema
    )
    assert "professional_membership" in json.dumps(provider.requests[1].response_schema)


async def test_provider_output_is_redacted_on_validation_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = ScriptedModelProvider(ModelResponse(output_json=SENTINEL))
    executor = run_live.LiveExecutor(provider)
    assert await run_live.run_cases((CV,), score_classification, executor) == 2
    output = capsys.readouterr()
    case, summary = map(json.loads, output.out.splitlines())
    assert case["code"] == "invalid_extraction_result"
    assert case["attempted_calls"] == case["completed_calls"] == 1
    assert summary["operational_error"] == 1
    assert SENTINEL not in output.out
    assert not output.err


async def test_scan_retries_reserve_budget_and_preserve_both_extraction_phases(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_time = FakeTime()
    provider = ScriptedModelProvider(
        selection_response(cv_response("scan", phase="image")),
        ModelRateLimited(datetime.now(UTC)),
        extraction_response(cv_response("scan", phase="image")),
        estimated_input_tokens=3000,
    )
    executor = run_live.LiveExecutor(
        provider, clock=fake_time.clock, sleep=fake_time.sleep
    )
    assert await run_live.run_cases((SCAN,), score_classification, executor) == 0
    case, _ = map(json.loads, capsys.readouterr().out.splitlines())
    assert case["attempted_calls"] == 3
    assert case["completed_calls"] == 2
    assert fake_time.waits == [60, 60]
    assert [len(request.images) for request in provider.requests] == [1, 1, 1]


async def test_rate_limit_retries_are_bounded_and_back_off(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_time = FakeTime()
    rejected = datetime.now(UTC)
    provider = ScriptedModelProvider(*(ModelRateLimited(rejected) for _ in range(3)))
    executor = run_live.LiveExecutor(
        provider, clock=fake_time.clock, sleep=fake_time.sleep
    )
    assert await run_live.run_cases((CV,), score_classification, executor) == 2
    case, _ = map(json.loads, capsys.readouterr().out.splitlines())
    assert case["code"] == "model_rate_limited"
    assert case["attempted_calls"] == len(provider.requests) == 3
    assert case["completed_calls"] == 0
    assert fake_time.waits == [5, 10]


async def test_retry_after_takes_precedence_over_backoff() -> None:
    fake_time = FakeTime()
    now = datetime.now(UTC)
    provider = ScriptedModelProvider(
        ModelRateLimited(now, now + timedelta(seconds=30)),
        selection_response(cv_response()),
        extraction_response(cv_response()),
    )
    executor = run_live.LiveExecutor(
        provider, clock=fake_time.clock, sleep=fake_time.sleep
    )
    assert await run_live.run_cases((CV,), score_classification, executor) == 0
    assert fake_time.waits == [30]


async def test_excessive_retry_after_stops_further_sends_in_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_time = FakeTime()
    now = datetime.now(UTC)
    provider = ScriptedModelProvider(ModelRateLimited(now, now + timedelta(minutes=5)))
    executor = run_live.LiveExecutor(
        provider, clock=fake_time.clock, sleep=fake_time.sleep
    )
    assert await run_live.run_cases((CV, LETTER), score_classification, executor) == 2
    cv, letter, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert cv["code"] == letter["code"] == "rate_limit_wait_exceeded"
    assert cv["attempted_calls"] == 1
    assert letter["attempted_calls"] == 0
    assert summary["attempted_calls"] == len(provider.requests) == 1
    assert not fake_time.waits


async def test_over_budget_request_never_reaches_provider(
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = ScriptedModelProvider(estimated_input_tokens=9000)
    executor = run_live.LiveExecutor(provider)
    assert await run_live.run_cases((CV,), score_classification, executor) == 2
    case, _ = map(json.loads, capsys.readouterr().out.splitlines())
    assert case["code"] == "model_request_over_budget"
    assert case["attempted_calls"] == 0
    assert not provider.requests
