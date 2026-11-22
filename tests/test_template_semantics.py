"""Checks for semantic subjects and independently validated Word ownership."""

import json
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.word import MappingValidationError
from fabrikam.engines import default_word

from evals.generalization_cases import DEVELOPMENT, Case, generate
from evals.run_generalization import ScriptedExecutor, evaluate


@pytest.mark.parametrize("case", DEVELOPMENT, ids=lambda case: case.case_id)
async def test_development_layouts(case: Case) -> None:
    result = await evaluate(case, ScriptedExecutor(case))
    assert result["passed"], result


@pytest.mark.usefixtures("stub_template_reflection")
async def test_candidate_claim_does_not_flatten_a_repeat() -> None:
    case = DEVELOPMENT[0]
    source = generate(case)

    class ConflictingOwner(ScriptedExecutor):
        async def execute(self, request: ModelRequest) -> ModelResponse:
            original = await super().execute(request)
            proposal = json.loads(original.output_json)
            singleton = next(
                group for group in proposal["groups"] if group.get("repeats") is False
            )
            singleton["repeats"] = True
            return ModelResponse(output_json=json.dumps(proposal))

    word = default_word()
    review = await word.analyze_template(source, executor=ConflictingOwner(case))
    assert len(review.mapping.groups) == 2
    assert any(
        issue.severity == "blocking" and issue.code == "overlapping_targets"
        for issue in review.issues
    )
    with pytest.raises(MappingValidationError):
        word.validate_approved_mapping(source, review.mapping)


@pytest.mark.usefixtures("stub_template_reflection")
async def test_inventory_uses_explicit_subjects_for_authored_samples() -> None:
    doc = Document()
    doc.add_paragraph("Applicant: Jamie Example")
    doc.add_heading("Who vouched for the applicant", level=1)
    doc.add_paragraph("Name: Bailey Example")
    doc.sections[0].header.paragraphs[0].text = "File for: Jamie Example"
    stream = BytesIO()
    doc.save(stream)

    class Inventory:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            fields = []
            for p in json.loads(request.input_text)["paragraphs"]:
                prefix, delimiter, name = p["text"].partition(": ")
                if delimiter:
                    fields.append(
                        {
                            "id": {
                                "Name": "referee",
                                "Applicant": "applicant",
                                "File for": "running_name",
                            }[prefix],
                            "label": "Name",
                            "description": "Full name",
                            "subject": "other"
                            if prefix == "Name"
                            else "candidate_name",
                            "candidates": [
                                {
                                    "target": [
                                        p["id"],
                                        len(prefix) + 2,
                                        len(prefix) + 2 + len(name),
                                    ]
                                }
                            ],
                        }
                    )
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": fields,
                        "candidate_name_field_id": "applicant",
                        "groups": [],
                        "protected_regions": [],
                    }
                )
            )

    word = default_word()
    review = await word.analyze_template(stream.getvalue(), executor=Inventory())
    word.validate_approved_mapping(stream.getvalue(), review.mapping)
    assert {
        field.id for field in review.mapping.fields if field.candidate_name_copy
    } == {"running_name"}
    request = word.build_extraction_request("version", review.mapping)
    assert {field.id for field in request.fields} == {"referee", "applicant"}
