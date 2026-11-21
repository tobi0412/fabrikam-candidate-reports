from hashlib import sha256

import pytest
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    ElementPath,
    MappingReview,
    RepeatGroup,
    TemplateMapping,
)
from fabrikam.docx import validate_approved_mapping, validate_docx_upload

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
