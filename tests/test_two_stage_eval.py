import json
from datetime import UTC, date, datetime
from math import ceil, floor

import pymupdf
import pytest
from fabrikam.contracts.extraction import (
    CvSelection,
    ExtractionError,
    ImageEvidence,
    RequestedReportDate,
    TextEvidence,
)
from fabrikam.contracts.model import (
    ModelOutputTruncated,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.report_dates import ReportDateStyle
from fabrikam.extraction import two_stage
from fabrikam.model import AzureOpenAIProvider

from evals import run_live
from evals.cases import CASES, score_case
from tests.fixtures.documents import pdf_bytes
from tests.fixtures.model_responses import (
    ScriptedModelProvider,
    cv_response,
    extraction_response,
    selection_response,
)


def _response(body: dict[str, object]) -> ModelResponse:
    return ModelResponse(output_json=json.dumps(body))


def test_live_selector_uses_frozen_scorecards_and_short_circuits_non_cv(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = ScriptedModelProvider(_response({"is_cv": False, "cv_regions": []}))
    monkeypatch.delenv("FABRIKAM_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(run_live, "load_provider", lambda: provider)
    assert run_live.main(["--list", "--extractor", "refined-two-stage"]) == 0
    listing = json.loads(capsys.readouterr().out)
    assert listing["case_ids"] == [case.case_id for case in CASES]
    assert len(listing["case_ids"]) == 9

    assert (
        run_live.main(
            ["--live", "--extractor", "refined-two-stage", "--case", "letter"]
        )
        == 0
    )
    case, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert (case["case_id"], case["passed_checks"], summary["passed"]) == (
        "letter",
        2,
        1,
    )
    (classification,) = provider.requests
    assert "Application letter" in classification.input_text
    assert set(classification.response_schema["properties"]) == {"is_cv", "cv_regions"}
    assert classification.max_output_tokens < 1000


async def test_mixed_text_preserves_line_numbers_and_rejects_unselected_quotes() -> (
    None
):
    with pymupdf.open() as document:
        letter = document.new_page()
        letter.insert_text((40, 70), "Application letter\nAlex Example")
        mixed = document.new_page()
        mixed.insert_text(
            (40, 70),
            "I am applying from London\nCurriculum Vitae\nAlex Example\n"
            "Private appendix\nEducation",
        )
        document.new_page()
        pdf = document.tobytes()

    selection = _response(
        {
            "is_cv": True,
            "cv_regions": [
                {"kind": "text", "page": 2, "first_line": 2, "last_line": 3},
                {"kind": "text", "page": 2, "first_line": 5, "last_line": 5},
            ],
        }
    )
    extracted = _response(
        {
            "root": {
                "fields": {
                    "candidate_name": {
                        "value": "Alex Example",
                        "evidence": [
                            {"kind": "text", "page": 1, "quote": "Alex Example"},
                            {
                                "kind": "text",
                                "page": 2,
                                "quote": "London Curriculum Vitae Alex Example",
                            },
                            {
                                "kind": "text",
                                "page": 2,
                                "quote": "Alex Example Private appendix Education",
                            },
                            {
                                "kind": "text",
                                "page": 2,
                                "quote": "Alex Example Education",
                            },
                            {
                                "kind": "text_lines",
                                "page": 2,
                                "first_line": 2,
                                "last_line": 5,
                            },
                            {
                                "kind": "text_lines",
                                "page": 2,
                                "first_line": 2,
                                "last_line": 3,
                            },
                        ],
                    },
                    "location": {
                        "value": "London",
                        "evidence": [
                            {
                                "kind": "text",
                                "page": 2,
                                "quote": "I am applying from London",
                            }
                        ],
                    },
                },
                "groups": {},
            }
        }
    )
    provider = ScriptedModelProvider(selection, extracted)
    result = await two_stage.extract_cv(
        pdf, await run_live.build_request(), executor=run_live.LiveExecutor(provider)
    )
    first, second = provider.requests
    assert "Application letter" in first.input_text
    assert "1 | I am applying from London" in first.input_text
    assert [image.page for image in first.images] == [3]
    assert not second.images
    cv_text, metadata_header, metadata = second.input_text.rpartition(
        "\n\n--- Report assignment metadata ---\n"
    )
    assert metadata_header
    assert cv_text.splitlines() == [
        "--- PDF page 2 (text) ---",
        "2 | Curriculum Vitae",
        "3 | Alex Example",
        "5 | Education",
    ]
    position, template_version, report_date = metadata.splitlines()
    assert position == "position: null"
    assert template_version == "template_version_id: synthetic-v2"
    assert date.fromisoformat(report_date.removeprefix("report_date: ")) == date.today()
    assert result.is_cv
    assert result.root.fields["location"] is None
    name = result.root.fields["candidate_name"]
    assert name is not None
    assert name.evidence == (
        TextEvidence(kind="text", page=2, quote="Curriculum Vitae Alex Example"),
    )


@pytest.mark.parametrize(
    "region",
    [
        {"kind": "text", "page": 99, "first_line": 1, "last_line": 1},
        {"kind": "text", "page": 1, "first_line": 1, "last_line": 999},
        {"kind": "image", "page": 2, "bbox": [0, 0, 2, 1]},
        {"kind": "image", "page": 2, "bbox": [0, 0, 0.0001, 0.0001]},
    ],
)
async def test_invalid_selection_cannot_reach_extraction(
    region: dict[str, object],
) -> None:
    provider = ScriptedModelProvider(_response({"is_cv": True, "cv_regions": [region]}))

    async def remember(selection: CvSelection) -> None:
        pytest.fail("An invalid selection reached persistence")

    with pytest.raises(ExtractionError, match="^invalid_extraction_result$"):
        await two_stage.extract_cv(
            pdf_bytes("scan"),
            await run_live.build_request(),
            executor=run_live.LiveExecutor(provider),
            save_selection=remember,
        )
    assert len(provider.requests) == 1


async def test_saved_selection_survives_extraction_failure() -> None:
    source = pdf_bytes()
    mapping = await run_live.build_request()
    scripted = cv_response()
    provider = ScriptedModelProvider(
        selection_response(scripted),
        ModelRateLimited(datetime.now(UTC)),
        extraction_response(scripted),
    )
    saved: list[CvSelection] = []

    async def remember(selection: CvSelection) -> None:
        saved.append(selection)

    class OnceExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            return await provider.send(request)

    executor = OnceExecutor()
    with pytest.raises(ModelRateLimited):
        await two_stage.extract_cv(
            source, mapping, executor=executor, save_selection=remember
        )

    (selection,) = saved
    result = await two_stage.extract_cv(
        source, mapping, executor=executor, selection=selection, save_selection=remember
    )
    assert result.is_cv
    assert len(saved) == 1
    assert [set(call.response_schema["properties"]) for call in provider.requests] == [
        {"is_cv", "cv_regions"},
        {"root"},
        {"root"},
    ]


@pytest.mark.parametrize("invalid", ["selection", "unmapped_field", "wrong_scope"])
async def test_extraction_rejects_output_outside_the_mapping_and_scope(
    invalid: str,
) -> None:
    raw = json.loads(cv_response("sparse").output_json)
    if invalid != "selection":
        raw = {"root": raw["root"]}
    if invalid == "unmapped_field":
        raw["root"]["fields"]["education"] = None
    elif invalid == "wrong_scope":
        raw["root"]["groups"]["roles"] = []
    provider = ScriptedModelProvider(
        _response(
            {
                "is_cv": True,
                "cv_regions": [
                    {"kind": "text", "page": 1, "first_line": 1, "last_line": 2}
                ],
            }
        ),
        _response(raw),
        _response(raw),
    )
    with pytest.raises(ExtractionError, match="^invalid_extraction_result$"):
        await two_stage.extract_cv(
            pdf_bytes("sparse"),
            await run_live.build_request(),
            executor=run_live.LiveExecutor(provider),
        )
    assert len(provider.requests) == 3


@pytest.mark.parametrize(
    ("invalid", "hint"),
    [
        ({"root": {"fields": {}}}, "include both fields and groups"),
        (
            {"root": {"fields": {"unmapped": None}, "groups": {}}},
            "use only the exact field and group keys",
        ),
    ],
)
async def test_invalid_extraction_recovers_with_a_targeted_repair(
    invalid: dict[str, object], hint: str
) -> None:
    scripted = cv_response("sparse")
    provider = ScriptedModelProvider(
        selection_response(scripted), _response(invalid), extraction_response(scripted)
    )
    result = await two_stage.extract_cv(
        pdf_bytes("sparse"),
        await run_live.build_request(),
        executor=run_live.LiveExecutor(provider),
    )

    assert result.is_cv
    assert result.root.fields["candidate_name"] is not None
    _, first, repair = provider.requests
    assert hint in repair.system_prompt.lower()
    assert repair.input_text == first.input_text
    assert repair.response_schema == first.response_schema
    assert repair.max_output_tokens == first.max_output_tokens
    assert len(repair.system_prompt.encode()) <= len(first.system_prompt.encode())


async def test_repair_returns_the_approved_date_in_its_template_format() -> None:
    request = await run_live.build_request()
    date_field = RequestedReportDate(
        id="issued",
        description="Report issue date",
        style=ReportDateStyle(pattern="dd/MM/yyyy", locale="en_GB"),
    )
    request = request.model_copy(update={"report_dates": (date_field,)})
    scripted = cv_response("sparse")
    valid = json.loads(extraction_response(scripted).output_json)
    valid["report_dates"] = {"issued": "03/02/2027"}
    provider = ScriptedModelProvider(
        selection_response(scripted), _response({"root": {}}), _response(valid)
    )
    result = await two_stage.extract_cv(
        pdf_bytes("sparse"),
        request,
        executor=run_live.LiveExecutor(provider),
        report_date=date(2027, 2, 3),
    )

    _, first, repair = provider.requests
    assert repair.response_schema == first.response_schema
    assert "the top-level keys root and report_dates" in repair.system_prompt
    assert "report_date: 2027-02-03" in repair.input_text
    assert result.report_dates == {"issued": "03/02/2027"}


async def test_scan_crops_are_scoped_and_boxes_return_to_original_page() -> None:
    # The second rectangle contains the role and gets a distinct attachment label.
    selection = _response(
        {
            "is_cv": True,
            "cv_regions": [
                {"kind": "text", "page": 1, "first_line": 1, "last_line": 4},
                {"kind": "image", "page": 2, "bbox": [0.04, 0.05, 0.4, 0.07]},
                {"kind": "image", "page": 2, "bbox": [0.04, 0.07, 0.4, 0.15]},
            ],
        }
    )
    root = json.loads(cv_response("scan", phase="image").output_json)["root"]
    role = root["groups"]["employment"][0]["groups"]["roles"][1]["fields"]
    for field, bbox in (
        ("title", [0.05, 0.1, 0.4, 0.32]),
        ("dates", [0.41, 0.1, 0.85, 0.32]),
    ):
        (citation,) = role[field]["evidence"]
        role[field]["evidence"] = [
            {**citation, "page": 99, "bbox": bbox},
            {**citation, "page": 3, "bbox": [-0.1, 0.1, 0.9, 0.32]},
            {**citation, "page": 3, "bbox": bbox},
        ]
    provider = ScriptedModelProvider(selection, _response({"root": root}))
    result = await two_stage.extract_cv(
        pdf_bytes("scan"),
        await run_live.build_request(),
        executor=run_live.LiveExecutor(provider),
    )
    first, second = provider.requests
    assert [image.page for image in second.images] == [2, 3]
    assert "PDF page 3 (image) is from original PDF page 2" in second.input_text
    assert "Example Systems" in second.input_text

    original = pymupdf.Pixmap(first.images[0].png_bytes)
    crop = pymupdf.Pixmap(second.images[1].png_bytes)
    x0, y0 = ceil(0.04 * original.width), ceil(0.07 * original.height)
    x1, y1 = floor(0.4 * original.width), floor(0.15 * original.height)
    assert (crop.width, crop.height) == (x1 - x0, y1 - y0)
    # Compare every PNG pixel with its corresponding full-page pixel.
    start = x0 * original.n
    stop = x1 * original.n
    rows = original.samples
    expected_samples = b"".join(
        rows[y * original.stride + start : y * original.stride + stop]
        for y in range(y0, y1)
    )
    assert crop.samples == expected_samples

    (employer,) = result.root.groups["employment"]
    _, scanned = employer.groups["roles"]
    title = scanned.fields["title"]
    assert title is not None
    (evidence,) = title.evidence
    assert isinstance(evidence, ImageEvidence)
    assert evidence.page == 2
    assert evidence.bbox == pytest.approx(
        (
            (x0 + 0.05 * crop.width) / original.width,
            (y0 + 0.1 * crop.height) / original.height,
            (x0 + 0.4 * crop.width) / original.width,
            (y0 + 0.32 * crop.height) / original.height,
        )
    )
    scan = next(case for case in CASES if case.variant == "scan")
    assert all(score_case(scan, result).values())

    estimator = AzureOpenAIProvider(
        endpoint="https://example.invalid",
        deployment="offline-estimator",
        api_key="unused",
    )
    reserved = sum(
        estimator.estimate_input_tokens(call) + call.max_output_tokens
        for call in provider.requests
    )
    assert reserved <= run_live.BUDGET


async def test_scanned_cv_after_text_letter_can_use_only_image_input() -> None:
    root = json.loads(cv_response("combined-scan", phase="image").output_json)["root"]
    root["fields"]["candidate_name"]["evidence"] = [
        {"kind": "image_line", "page": 1, "line": 1, "transcription": "Alex Example"},
        {"kind": "image_line", "page": 2, "line": 9, "transcription": "Alex Example"},
        {"kind": "image_line", "page": 2, "line": 1, "transcription": "Alex Example"},
    ]
    provider = ScriptedModelProvider(
        _response(
            {
                "is_cv": True,
                "cv_regions": [
                    {"kind": "image", "page": 2, "bbox": [0.05, 0.095, 0.21, 0.115]}
                ],
            }
        ),
        _response({"root": root}),
    )
    result = await two_stage.extract_cv(
        pdf_bytes("combined-scan"),
        await run_live.build_request(),
        executor=run_live.LiveExecutor(provider),
        position=PositionValues(
            job_title="Platform Lead", hiring_company="Example Hiring"
        ),
    )
    first, second = provider.requests
    assert "Application letter" in first.input_text
    assert "Available original PDF page IDs by kind: text=[1] image=[2]" in (
        first.system_prompt
    )
    assert second.input_text.splitlines()[0] == (
        "Image label PDF page 2 (image) is from original PDF page 2."
    )
    assert "image line 1 |" in second.input_text
    assert "Application letter" not in second.input_text
    assert "Example Hiring" not in first.input_text
    assert "Example Hiring" not in second.system_prompt
    metadata = second.input_text.rsplit("--- Report assignment metadata ---\n", 1)[1]
    assert json.loads(metadata.splitlines()[0].removeprefix("position: ")) == {
        "job_title": "Platform Lead",
        "hiring_company": "Example Hiring",
    }
    assert "candidate_name" not in first.system_prompt
    assert "Treat an application letter as a letter" in first.system_prompt
    assert "Copy the organization name alone" in second.system_prompt
    assert "For each employment entry" in second.system_prompt
    assert "A responsibility describes the candidate's work" in second.system_prompt
    assert "transcribe the whole line exactly" in second.system_prompt
    assert '"candidate_name":null' in second.system_prompt
    assert '"employment":[]' in second.system_prompt
    assert "is_cv" not in second.response_schema["properties"]
    assert [image.page for image in second.images] == [2]
    case = next(case for case in CASES if case.variant == "combined-scan")
    assert all(score_case(case, result).values())


async def test_assignment_title_cannot_supply_a_candidate_role() -> None:
    response = cv_response()
    root = json.loads(response.output_json)["root"]
    titles = root["groups"]["employment"][0]["groups"]["roles"]
    titles[1]["fields"]["title"]["value"] = "Platform Lead"
    provider = ScriptedModelProvider(
        selection_response(response), _response({"root": root})
    )
    result = await two_stage.extract_cv(
        pdf_bytes(),
        await run_live.build_request(),
        executor=run_live.LiveExecutor(provider),
        position=PositionValues(
            job_title="Platform Lead", hiring_company="Example Hiring"
        ),
    )
    roles = result.root.groups["employment"][0].groups["roles"]
    assert roles[0].fields["title"] is not None
    assert roles[1].fields["title"] is None


@pytest.mark.parametrize("truncates_again", [False, True])
async def test_retry_truncated_extraction_once_with_the_same_selection(
    truncates_again: bool,
) -> None:
    response = cv_response()
    provider = ScriptedModelProvider(
        selection_response(response),
        ModelOutputTruncated(),
        ModelOutputTruncated() if truncates_again else extraction_response(response),
    )
    attempt = two_stage.extract_cv(
        pdf_bytes(),
        await run_live.build_request(),
        executor=run_live.LiveExecutor(provider),
    )
    if truncates_again:
        with pytest.raises(ModelOutputTruncated):
            await attempt
    else:
        assert (await attempt).is_cv
    _, first, second = provider.requests
    assert "Return compact JSON" not in first.system_prompt
    assert "Return compact JSON" in second.system_prompt
    assert second.model_copy(update={"system_prompt": first.system_prompt}) == first
