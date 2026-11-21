from dataclasses import dataclass

import pytest
import pytest_asyncio
from fabrikam.contracts.extraction import (
    ExtractionRequest,
    ExtractionResult,
    ImageEvidence,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.docx import (
    analyze_template,
    build_extraction_request,
    validate_approved_mapping,
)
from fabrikam.extraction import extract_cv

from evals.cases import CASES, EvalCase, score_case
from tests.fixtures.documents import CvVariant, pdf_bytes, template_bytes
from tests.fixtures.model_responses import cv_response
from tests.fixtures.template_analysis import template_analysis_response

_CASES = {case.variant: case for case in CASES}


@dataclass
class _FixtureExecutor:
    variant: CvVariant = "cv"

    async def execute(self, request: ModelRequest) -> ModelResponse:
        if request.purpose == "template_analysis":
            return template_analysis_response(request)
        return cv_response(self.variant, phase="image" if request.images else "text")


@pytest_asyncio.fixture(scope="module")
async def extraction_request() -> ExtractionRequest:
    template = template_bytes("v2")
    review = await analyze_template(template, executor=_FixtureExecutor())
    validate_approved_mapping(template, review.mapping)
    return build_extraction_request("eval-v2", review.mapping)


async def _reference(
    variant: CvVariant, request: ExtractionRequest
) -> ExtractionResult:
    return await extract_cv(
        pdf_bytes(variant), request, executor=_FixtureExecutor(variant)
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.case_id)
async def test_fixture_result_passes_each_score(
    case: EvalCase, extraction_request: ExtractionRequest
) -> None:
    assert case.case_id == case.variant
    result = await _reference(case.variant, extraction_request)
    scores = score_case(case, result)
    assert scores and all(scores.values()), scores
    flipped = result.model_copy(update={"is_cv": not result.is_cv})
    assert score_case(case, flipped) == {**scores, "classification": False}


def _text_fact(value: str, page: int, quote: str | None = None) -> SupportedValue:
    return SupportedValue(
        value=value,
        evidence=(TextEvidence(kind="text", page=page, quote=quote or value),),
    )


def test_non_cv_must_have_an_empty_result() -> None:
    result = ExtractionResult(
        is_cv=False,
        root=ResultItem(
            fields={"candidate_name": _text_fact("Alex Example", 1)}, groups={}
        ),
    )
    assert score_case(_CASES["letter"], result) == {
        "classification": True,
        "empty_result": False,
    }


async def test_combined_rejects_letter_only_values_and_citations(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("combined", extraction_request)
    fields = result.root.fields
    fields["location"] = _text_fact("London", 1, "I am applying from London.")
    fields["candidate_name"] = SupportedValue(
        value="Alex Example",
        evidence=(
            TextEvidence(kind="text", page=2, quote="Alex Example"),
            TextEvidence(kind="text", page=1, quote="Alex Example"),
        ),
    )
    scores = score_case(_CASES["combined"], result)
    assert {name for name, passed in scores.items() if not passed} == {
        "candidate_evidence",
        "location_absent",
    }


@pytest.mark.parametrize(
    "membership",
    [
        None,
        _text_fact("Other Guild", 1),
        _text_fact("Synthetic Engineering Guild", 1, "Example Systems"),
        _text_fact(
            "Synthetic Engineering Guild", 1, "Member at Synthetic Engineering Guild"
        ),
        SupportedValue(value="Synthetic Engineering Guild", evidence=()),
    ],
)
async def test_membership_requires_both_the_organization_and_a_supporting_quote(
    membership: SupportedValue | None, extraction_request: ExtractionRequest
) -> None:
    result = await _reference("cv", extraction_request)
    result.root.fields["professional_membership"] = membership
    scores = score_case(_CASES["cv"], result)
    assert scores["membership"] == (
        membership is not None and membership.value == "Synthetic Engineering Guild"
    )
    assert scores["membership_evidence"] is False


async def test_mapped_fields_missing_from_the_cv_must_stay_empty(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("missing", extraction_request)
    del result.root.fields["location"]
    del result.root.fields["professional_membership"]
    assert all(score_case(_CASES["missing"], result).values())
    result.root.fields["professional_membership"] = _text_fact("Other Guild", 1)
    result.root.fields["client_name"] = None
    scores = score_case(_CASES["missing"], result)
    assert not scores["membership_absent"]
    assert not scores["mapped_structure"]


async def test_sparse_cv_education_must_not_become_employment(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("sparse", extraction_request)
    result.root.groups["employment"] = (
        ResultItem(
            fields={"employer": _text_fact("Example Technical School", 1)}, groups={}
        ),
    )
    scores = score_case(_CASES["sparse"], result)
    assert scores["classification"]
    assert scores["candidate_evidence"]
    assert not scores["employment_absent"]


async def test_roles_must_remain_in_order_under_one_employer(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("cv", extraction_request)
    (employer,) = result.root.groups["employment"]
    first, last = employer.groups["roles"]
    employer.groups["roles"] = (last, first)
    scores = score_case(_CASES["cv"], result)
    assert scores["employer"]
    assert not scores["roles"]
    assert not scores["role_evidence"]
    result.root.groups["employment"] = (employer, employer)
    assert not score_case(_CASES["cv"], result)["employer"]


async def test_date_must_stay_with_its_role(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("cv", extraction_request)
    (employer,) = result.root.groups["employment"]
    first, last = employer.groups["roles"]
    first.fields["dates"], last.fields["dates"] = (
        last.fields["dates"],
        first.fields["dates"],
    )
    scores = score_case(_CASES["cv"], result)
    assert not scores["roles"]
    assert not scores["role_evidence"]


@pytest.mark.parametrize(
    "evidence",
    [
        TextEvidence(kind="text", page=2, quote="Lead Engineer"),
        ImageEvidence(
            kind="image",
            page=1,
            bbox=(0.05, 0.05, 0.45, 0.20),
            transcription="Lead Engineer",
        ),
        ImageEvidence(
            kind="image",
            page=2,
            bbox=(0.19, 0.08, 0.34, 0.10),
            transcription="Lead Engineer",
        ),
        ImageEvidence(
            kind="image",
            page=2,
            bbox=(0, 0, 1, 1),
            transcription="Lead Engineer",
        ),
        ImageEvidence(
            kind="image",
            page=2,
            bbox=(0.06, 0.08, 0.18, 0.10),
            transcription="Lead Engineer at Example Systems",
        ),
    ],
)
async def test_scan_needs_traceable_image_evidence(
    evidence: TextEvidence | ImageEvidence, extraction_request: ExtractionRequest
) -> None:
    result = await _reference("scan", extraction_request)
    (employer,) = result.root.groups["employment"]
    _, last = employer.groups["roles"]
    last.fields["title"] = SupportedValue(value="Lead Engineer", evidence=(evidence,))
    scores = score_case(_CASES["scan"], result)
    assert scores["roles"]
    assert not scores["role_evidence"]


async def test_scores_accept_alternate_supported_value_and_citation_formats(
    extraction_request: ExtractionRequest,
) -> None:
    result = await _reference("scan", extraction_request)
    result.root.fields["professional_membership"] = _text_fact(
        "Member of the Synthetic Engineering Guild", 1
    )
    (employer,) = result.root.groups["employment"]
    first, last = employer.groups["roles"]
    first.fields["title"] = _text_fact(
        "Engineer", 1, "Example Systems\nEngineer, 2021–Present"
    )
    last.fields["dates"] = SupportedValue(
        value="Mar 2023 - Present",
        evidence=(
            ImageEvidence(
                kind="image",
                page=2,
                bbox=(0.19, 0.08, 0.34, 0.10),
                transcription="Mar 2023 - Present",
            ),
        ),
    )
    assert all(score_case(_CASES["scan"], result).values())
