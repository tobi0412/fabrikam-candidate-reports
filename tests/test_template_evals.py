import json
from hashlib import sha256
from pathlib import Path

import pytest
from fabrikam import docx
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.render import RenderedReport, RenderError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    ElementPath,
    MappingReview,
    RepeatGroup,
    TemplateMapping,
)
from fabrikam.docx import validate_approved_mapping, validate_docx_upload
from fabrikam.docx.slot_proposal import SlotField, SlotGroup, SlotProposal

from evals import run_templates
from evals.run_live import CallCounts
from evals.run_templates import reference_control_mapping, score_review
from evals.template_cases import CASES, TemplateCase, generate_template


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.case_id)
def test_generated_template_is_valid_and_answers_have_locations(
    case: TemplateCase,
) -> None:
    source = generate_template(case)
    validate_docx_upload(source)
    empty = TemplateMapping(
        docx_sha256=sha256(source).hexdigest(),
        fields=(),
        groups=(),
        protected_regions=(),
        candidate_name_field_id=None,
    )
    scores = score_review(case, source, MappingReview(mapping=empty, issues=()))
    assert scores["fields_correct"] == 0
    assert scores["fields_expected"] == len(case.fields)
    assert scores["groups_expected"] == len(case.groups)
    assert scores["comments_protected"] is False


def test_scoring_checks_location_source_and_comments() -> None:
    case = CASES[0]
    source = generate_template(case)
    reference = reference_control_mapping(source)
    validate_approved_mapping(source, reference)
    review = MappingReview(mapping=reference, issues=())
    score = score_review(case, source, review)
    assert score["fields_correct"] == 3
    assert score["comments_protected"] is True
    assert score["candidate_name_correct"] is True

    candidate, assignment, company = reference.fields
    assert candidate.target is not None
    wrong_range = candidate.target.model_copy(update={"end": candidate.target.end - 1})
    wrong_fields = (
        candidate.model_copy(update={"target": wrong_range}),
        assignment.model_copy(update={"source": CVSource(kind="cv")}),
        company,
    )
    wrong = reference.model_copy(
        update={"fields": wrong_fields, "protected_regions": ()}
    )
    scores = score_review(case, source, MappingReview(mapping=wrong, issues=()))
    assert scores["fields_correct"] == 1
    assert scores["wrong_source"] == ["[ASSIGNMENT TITLE]"]
    assert scores["comments_protected"] is False
    assert scores["candidate_name_correct"] is False


def test_scoring_requires_nested_role_repeat() -> None:
    case = next(case for case in CASES if case.case_id == "nested-career")
    source = generate_template(case)
    body = ElementPath(part="word/document.xml", children=(0,))
    roles = RepeatGroup(
        id="positions",
        block=BlockTarget(kind="block", container=body, start=7, end=9),
        fields=(),
        groups=(),
    )
    employers = RepeatGroup(
        id="companies",
        block=BlockTarget(kind="block", container=body, start=6, end=9),
        fields=(),
        groups=(roles,),
    )
    mapping = TemplateMapping(
        docx_sha256=sha256(source).hexdigest(),
        fields=(),
        groups=(employers,),
        protected_regions=(),
        candidate_name_field_id=None,
    )
    assert (
        score_review(case, source, MappingReview(mapping=mapping, issues=()))[
            "groups_correct"
        ]
        == 2
    )
    flattened = mapping.model_copy(
        update={"groups": (employers.model_copy(update={"groups": ()}), roles)}
    )
    assert (
        score_review(case, source, MappingReview(mapping=flattened, issues=()))[
            "groups_correct"
        ]
        == 1
    )


@pytest.mark.parametrize(
    ("case", "render_failure"),
    [
        *((case, None) for case in CASES if case.case_id != "basic"),
        (CASES[1], "error"),
        (CASES[1], "unchanged"),
    ],
    ids=["table-header", "nested-career", "blank-tab", "dense", "error", "unchanged"],
)
@pytest.mark.usefixtures("stub_template_reflection")
async def test_nonbasic_only_run_checks_rendered_report(
    case: TemplateCase,
    render_failure: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = generate_template(case)
    (tmp_path / f"{case.case_id}.docx").write_bytes(source)
    monkeypatch.setattr(run_templates, "FIXTURES", tmp_path)
    for key in (
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_DEPLOYMENT",
        "AZURE_OPENAI_API_KEY",
    ):
        monkeypatch.setenv(key, "unused-test-value")
    monkeypatch.setattr(run_templates, "AzureOpenAIProvider", lambda **kwargs: None)
    requests: list[str] = []

    class StubExecutor:
        def __init__(self, provider: object) -> None:
            self.counts = CallCounts()

        async def execute(self, request: ModelRequest) -> ModelResponse:
            requests.append(request.purpose)
            self.counts.attempted_calls += 1
            slots = {
                slot["marker"]: slot["id"]
                for slot in json.loads(request.input_text)["slots"]
            }
            groups = ()
            if case.groups:
                groups = (
                    SlotGroup(
                        label="Employment",
                        first_slot=slots["[EMPLOYER NAME]"],
                        last_slot=slots["[ROLE DATES]"],
                        groups=(
                            SlotGroup(
                                label="Roles",
                                first_slot=slots["[ROLE TITLE]"],
                                last_slot=slots["[ROLE DATES]"],
                            ),
                        ),
                    ),
                )
            proposal = SlotProposal(
                fields={
                    slots["" if field.blank else field.marker]: SlotField(
                        label=field.marker.strip("[]:"),
                        description=field.marker,
                        position=field.position_key,
                    )
                    for field in case.fields
                },
                groups=groups,
                candidate_name_slot=slots[
                    "" if case.case_id == "blank-tab" else "[FULL NAME]"
                ],
            )
            return ModelResponse(output_json=proposal.model_dump_json())

    monkeypatch.setattr(run_templates, "LiveExecutor", StubExecutor)

    def broken_render(*args: object) -> RenderedReport:
        if render_failure == "error":
            raise RenderError("synthetic renderer failure")
        return RenderedReport(docx_bytes=source, candidate_name="Alex Example")

    if render_failure:
        monkeypatch.setattr(docx, "render_report", broken_render)
    passed = render_failure is None
    assert await run_templates.run((case,)) == int(not passed)
    assert requests == ["template_analysis"]
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert not any(event["event"] == "report" for event in events)
    attempt = next(event for event in events if event["event"] == "template")
    assert attempt["approval"] is True
    assert attempt["passed"] is passed
    assert attempt["render_input"] == "fixture"
    assert attempt["render_passed"] is passed
    if render_failure == "unchanged":
        assert attempt["render_checks"]["table"] is False
        assert attempt["render_checks"]["header"] is False
    elif render_failure == "error":
        assert attempt["render_code"] == "RenderError"
    else:
        assert all(attempt["render_checks"].values())
