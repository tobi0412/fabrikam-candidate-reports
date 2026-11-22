import json
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.word import MappingValidationError, PositionSource, TextTarget
from fabrikam.docx import (
    analyze_template,
    editable_targets,
    select_mapping_target,
    validate_approved_mapping,
)
from fabrikam.docx.mapping import KEEP_FIXED_CHOICE
from fabrikam.docx.package import Package


def _source(*extra_paragraphs: str) -> bytes:
    document = Document()
    document.add_heading("Candidate Name", level=1)
    document.add_paragraph("For the position of Job Title")
    for text in extra_paragraphs:
        document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


class Reflector:
    def __init__(
        self,
        *omissions: str,
        resolve: bool = False,
        span: tuple[int, int] | None = None,
    ) -> None:
        self.omissions = iter(omissions)
        self.span = span
        self.resolve = resolve
        self.calls: list[str] = []

    async def execute(self, request: ModelRequest) -> ModelResponse:
        if "assignments" in request.response_schema["properties"]:
            self.calls.append("repair")
            (issue,) = json.loads(request.input_text)["issues"]
            assert issue["code"] == "fixed_or_editable"
            assignments = {}
            if self.resolve:
                (choice,) = (
                    choice
                    for choice in issue["choices"]
                    if choice["id"] != KEEP_FIXED_CHOICE
                )
                assignments[issue["field_id"]] = choice["id"]
            return ModelResponse(output_json=json.dumps({"assignments": assignments}))

        self.calls.append("reflect")
        assert "omissions" in request.response_schema["properties"]
        records = json.loads(request.input_text)
        assert all(record["length"] == len(record["text"]) for record in records)
        assert any(record["covered"] for record in records)
        omissions = []
        if (omission := next(self.omissions, None)) is not None:
            line = next(record for record in records if record["text"] == omission)
            start, end = self.span or (0, len(omission))
            omissions.append(
                {
                    "paragraph": line["id"],
                    "start": start,
                    "end": end,
                    "label": omission,
                    "description": "Hiring company",
                    "position": "hiring_company",
                }
            )
        return ModelResponse(output_json=json.dumps({"omissions": omissions}))


async def test_reflection_approves_clean_mapping() -> None:
    model = Reflector()
    source = _source()
    review = await analyze_template(source, executor=model)
    assert model.calls == ["reflect"]
    assert not any(issue.severity == "blocking" for issue in review.issues)
    validate_approved_mapping(source, review.mapping)


async def test_reflection_sends_unrecognized_word_value_to_manager() -> None:
    source = _source("Commissioning Organization", "Private & Confidential")
    model = Reflector("Commissioning Organization")
    review = await analyze_template(source, executor=model)
    assert model.calls == ["reflect", "repair", "reflect"]
    (issue,) = (issue for issue in review.issues if issue.severity == "blocking")
    assert issue.location is not None and "Commissioning Organization" in issue.location
    assert issue.field_id is not None
    field_id = issue.field_id
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)

    choices = next(
        entry.choices
        for entry in editable_targets(source, review)
        if entry.field_id == field_id
    )
    (editable,) = (choice for choice in choices if choice.id != KEEP_FIXED_CHOICE)
    filled = select_mapping_target(
        source, review, field_id=field_id, choice_id=editable.id
    )
    filled_field = next(
        field for field in filled.mapping.fields if field.id == field_id
    )
    assert filled_field.source == PositionSource(kind="position", key="hiring_company")
    validate_approved_mapping(source, filled.mapping)

    fixed = select_mapping_target(
        source, review, field_id=field_id, choice_id=KEEP_FIXED_CHOICE
    )
    assert all(field.id != field_id for field in fixed.mapping.fields)
    validate_approved_mapping(source, fixed.mapping)


async def test_reflection_repairs_an_omitted_value_before_manager_review() -> None:
    source = _source("Commissioning Organization", "Private & Confidential")
    model = Reflector("Commissioning Organization", resolve=True)
    review = await analyze_template(source, executor=model)

    assert model.calls == ["reflect", "repair", "reflect"]
    field = next(
        field
        for field in review.mapping.fields
        if field.label == "Commissioning Organization"
    )
    assert field.target is not None
    assert field.source == PositionSource(kind="position", key="hiring_company")
    assert not any(issue.severity == "blocking" for issue in review.issues)
    validate_approved_mapping(source, review.mapping)


async def test_reflection_stops_at_the_repair_limit_and_keeps_the_best_draft() -> None:
    names = (
        "Commissioning Organization",
        "Hiring Organization",
        "Client on this assignment",
    )
    model = Reflector(*names, resolve=True)
    source = _source(*names)
    review = await analyze_template(source, executor=model)

    assert model.calls == ["reflect", "repair", "reflect", "repair", "reflect"]
    fields = {field.label: field for field in review.mapping.fields}
    assert all(fields[name].target is not None for name in names[:2])
    assert fields[names[2]].target is None
    assert [
        issue.field_id for issue in review.issues if issue.severity == "blocking"
    ] == [fields[names[2]].id]


async def test_model_cannot_replace_fabrikam_branding() -> None:
    source = _source("FABRIKAM")
    model = Reflector("FABRIKAM", resolve=True)
    review = await analyze_template(source, executor=model)
    assert model.calls == ["reflect"]
    validate_approved_mapping(source, review.mapping)

    # A previously saved mapping must also pass today's approval checks.
    paragraph = next(
        p for p in Package(source).paragraphs.values() if p.text == "FABRIKAM"
    )
    field = review.mapping.fields[-1].model_copy(
        update={
            "target": TextTarget(kind="text", paragraph=paragraph.path, start=0, end=8),
            "required_target": None,
        }
    )
    unsafe = review.mapping.model_copy(
        update={"fields": (*review.mapping.fields[:-1], field)}
    )
    with pytest.raises(MappingValidationError, match="protected Word content"):
        validate_approved_mapping(source, unsafe)


async def test_reflection_trims_one_past_excerpt_end() -> None:
    text = "Hiring café"
    model = Reflector(text, resolve=True, span=(7, len(text) + 1))
    source = _source(text)
    review = await analyze_template(source, executor=model)
    target = next(
        field.target for field in review.mapping.fields if field.label == text
    )
    assert isinstance(target, TextTarget)
    assert (target.start, target.end) == (7, len(text))
    validate_approved_mapping(source, review.mapping)


@pytest.mark.parametrize("span", [(0, 13), (11, 12), (-1, 12)])
async def test_reflection_rejects_invalid_excerpt_spans(span: tuple[int, int]) -> None:
    text = "Hiring café"
    with pytest.raises(MappingValidationError, match="invalid Word span"):
        await analyze_template(_source(text), executor=Reflector(text, span=span))
