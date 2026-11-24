import json
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.word import (
    MappingReview,
    MappingValidationError,
    PositionKey,
    PositionSource,
    TextTarget,
)
from fabrikam.docx import (
    analyze_template,
    editable_targets,
    render_report,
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
        position: PositionKey | None = "hiring_company",
    ) -> None:
        self.omissions = iter(omissions)
        self.span = span
        self.position = position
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
                    "position": self.position,
                }
            )
        return ModelResponse(output_json=json.dumps({"omissions": omissions}))


@pytest.mark.parametrize("tools", [None, "Python"])
async def test_model_notes_do_not_appear_in_any_report_section(
    tools: str | None,
) -> None:
    education_note = "Consult the CV for any education relevant to the role."
    skills_note = "(Only report tools the candidate has used.)"
    comments_note = "Add your recommendation before sharing."
    source = _source(
        "Education",
        "[DEGREE]",
        education_note,
        "[INSTITUTION]",
        "Technical Skills",
        f"Skills summary: [TOOLS] {skills_note}",
        "Comments",
        comments_note,
    )

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            records = json.loads(request.input_text)
            if "fields" in request.response_schema["properties"]:
                ids = {slot["marker"]: slot["id"] for slot in records["slots"]}
                return ModelResponse(
                    output_json=json.dumps(
                        {
                            "fields": {
                                ids[marker]: {"label": label, "description": label}
                                for marker, label in {
                                    "[DEGREE]": "Degree",
                                    "[INSTITUTION]": "Institution",
                                    "[TOOLS]": "Tools",
                                }.items()
                            },
                            "groups": [
                                {
                                    "label": "Qualifications",
                                    "first_slot": ids["[DEGREE]"],
                                    "last_slot": ids["[INSTITUTION]"],
                                }
                            ],
                        }
                    )
                )
            assert all(record["text"] != comments_note for record in records)
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "omissions": [
                            {
                                "kind": "guidance",
                                "paragraph": record["id"],
                                "start": start,
                                "end": len(record["text"]),
                            }
                            for record in records
                            for note in (education_note, " " + skills_note)
                            if (start := record["text"].find(note)) >= 0
                        ]
                    }
                )
            )

    review = await analyze_template(source, executor=Model())
    mapping = MappingReview.model_validate_json(review.model_dump_json()).mapping

    def supported(value: str) -> SupportedValue:
        return SupportedValue(
            value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
        )

    groups = {
        "qualifications": tuple(
            ResultItem(
                fields={"degree": supported(degree), "institution": supported(school)},
                groups={},
            )
            for degree, school in (
                ("BSc", "Example College"),
                ("MSc", "Example University"),
            )
        )
    }
    output = render_report(
        source,
        mapping,
        PositionValues(job_title="Engineer", hiring_company="Example Company"),
        ExtractionResult(
            is_cv=True,
            root=ResultItem(
                fields={"tools": supported(tools)} if tools else {}, groups=groups
            ),
        ),
    )
    assert [
        p.text.rstrip() for p in Document(BytesIO(output.docx_bytes)).paragraphs
    ] == [
        "For the position of Engineer",
        "Education",
        "BSc",
        "Example College",
        "MSc",
        "Example University",
        "Technical Skills",
        *([f"Skills summary: {tools}"] if tools else []),
        "Comments",
        comments_note,
    ]


async def test_reflection_approves_clean_mapping() -> None:
    model = Reflector()
    source = _source()
    review = await analyze_template(source, executor=model)
    assert model.calls == ["reflect"]
    assert not any(issue.severity == "blocking" for issue in review.issues)
    validate_approved_mapping(source, review.mapping)


async def test_optional_free_text_slot_renders_only_evidence_backed_details() -> None:
    prompt = "Free text, including reporting line, achievements, etc."
    source = _source("Professional Experience", prompt, "Comments", "Add review.")
    model = Reflector(prompt, resolve=True, position=None)
    mapping = (await analyze_template(source, executor=model)).mapping
    field = next(field for field in mapping.fields if field.label == prompt)
    assert field.removable_block is not None
    details = "Led a team of four."
    fact = SupportedValue(
        value=details, evidence=(TextEvidence(kind="text", page=1, quote=details),)
    )
    for fields, expected in (({}, []), ({field.id: fact}, [details])):
        output = render_report(
            source,
            mapping,
            PositionValues(job_title="Engineer", hiring_company="Example Company"),
            ExtractionResult(is_cv=True, root=ResultItem(fields=fields, groups={})),
        )
        assert [p.text for p in Document(BytesIO(output.docx_bytes)).paragraphs] == [
            "For the position of Engineer",
            "Professional Experience",
            *expected,
            "Comments",
            "Add review.",
        ]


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
