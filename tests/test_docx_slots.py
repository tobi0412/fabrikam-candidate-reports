import json
from collections.abc import Callable
from io import BytesIO
from typing import Literal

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
from fabrikam.contracts.word import MappingReview, MappingValidationError
from fabrikam.docx import (
    analyze_template,
    render_report,
    select_mapping_target,
    validate_approved_mapping,
)

from evals.template_cases import CASES, Layout, generate_template


class Executor:
    def __init__(self, assign: Callable[[list[int]], dict[str, object]]) -> None:
        self.assign = assign
        self.slot_count = 0

    async def execute(self, request: ModelRequest) -> ModelResponse:
        payload = json.loads(request.input_text)
        assert set(payload) == {"slots"}
        for slot in payload["slots"]:
            assert set(slot) == {"id", "marker", "context", "part"}
        ids = [slot["id"] for slot in payload["slots"]]
        self.slot_count = len(ids)
        return ModelResponse(output_json=json.dumps(self.assign(ids)))


def _case(layout: Layout) -> bytes:
    return generate_template(next(case for case in CASES if case.case_id == layout))


async def test_slot_ids_bind_split_runs_and_keep_comments_out_of_model() -> None:
    source = _case("basic")
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {"label": "Name", "description": "Candidate name"},
                ids[1]: {
                    "label": "Assignment",
                    "description": "Assignment title",
                    "position": "job_title",
                },
                ids[2]: {
                    "label": "Hiring company",
                    "description": "Hiring client",
                    "position": "hiring_company",
                },
            },
            "candidate_name_slot": ids[0],
        }
    )
    review = await analyze_template(source, executor=executor)
    assert executor.slot_count == 3
    target = review.mapping.fields[0].target
    assert target is not None
    assert target.paragraph.children == (0, 2)
    assert (target.start, target.end) == (11, 22)
    assert review.mapping.candidate_name_field_id == "name"
    assert [item.kind for item in review.mapping.protected_regions] == [
        "comments",
    ]
    validate_approved_mapping(source, review.mapping)


async def test_unassigned_slots_cannot_be_approved() -> None:
    source = _case("basic")
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {"label": "Name", "description": "Candidate name"},
            }
        }
    )
    review = await analyze_template(source, executor=executor)
    assert len(review.mapping.fields) == 3
    assert sum(issue.code == "target_not_found" for issue in review.issues) == 2
    with pytest.raises(MappingValidationError):
        validate_approved_mapping(source, review.mapping)


async def test_a_slot_cannot_belong_to_two_fields() -> None:
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {"label": "Name", "description": "Candidate name"},
                ids[1]: {
                    "label": "Assignment",
                    "description": "Assignment",
                    "alternatives": [ids[0]],
                },
            }
        }
    )
    with pytest.raises(MappingValidationError, match="more than once"):
        await analyze_template(_case("basic"), executor=executor)


async def test_blank_after_tab_can_be_mapped_and_filled() -> None:
    source = _case("blank-tab")
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {"label": "Name", "description": "Candidate name"},
                ids[1]: {
                    "label": "Assignment",
                    "description": "Assignment",
                    "position": "job_title",
                },
                ids[2]: {
                    "label": "Company",
                    "description": "Hiring company",
                    "position": "hiring_company",
                },
            },
            "candidate_name_slot": ids[0],
        }
    )
    review = await analyze_template(source, executor=executor)
    assert executor.slot_count == 3
    assert all(issue.severity != "blocking" for issue in review.issues)
    validate_approved_mapping(source, review.mapping)
    result = ExtractionResult(
        is_cv=True,
        root=ResultItem(
            fields={
                "name": SupportedValue(
                    value="Alex Example",
                    evidence=(TextEvidence(kind="text", page=1, quote="Alex Example"),),
                )
            },
            groups={},
        ),
    )
    output = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        result,
    )
    doc = Document(BytesIO(output.docx_bytes))
    assert doc.paragraphs[2].text == "Candidate:\tAlex Example"
    assert doc.paragraphs[2].paragraph_format.tab_stops[0].position == 1143000


async def test_an_unknown_slot_id_is_rejected() -> None:
    executor = Executor(
        lambda ids: {"fields": {max(ids) + 1: {"label": "Name", "description": "Name"}}}
    )
    with pytest.raises(MappingValidationError, match="unknown Word location"):
        await analyze_template(_case("basic"), executor=executor)


async def test_manager_can_choose_an_insertion_target_in_an_empty_cell() -> None:
    doc = Document()
    doc.add_paragraph("Candidate:\t")
    left, right = doc.add_table(rows=1, cols=2).rows[0].cells
    left.text = "Candidate name"
    right.paragraphs[0].add_run().italic = True
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {
                    "label": "Name",
                    "description": "Candidate name",
                    "alternatives": [ids[1]],
                }
            },
            "candidate_name_slot": ids[0],
        }
    )
    review = await analyze_template(source, executor=executor)
    saved = MappingReview.model_validate_json(review.model_dump_json())
    (issue,) = saved.issues
    assert issue.code == "ambiguous_target"
    selected = select_mapping_target(
        source,
        saved,
        field_id="name",
        choice_id=next(
            choice.id for choice in issue.choices if choice.context == "Candidate name"
        ),
    )
    validate_approved_mapping(source, selected.mapping)
    value = SupportedValue(
        value="Alex Example",
        evidence=(TextEvidence(kind="text", page=1, quote="Alex Example"),),
    )
    rendered = render_report(
        source,
        selected.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(
            is_cv=True, root=ResultItem(fields={"name": value}, groups={})
        ),
    )
    result = Document(BytesIO(rendered.docx_bytes))
    assert result.paragraphs[0].text == "Candidate:\t"
    left, right = result.tables[0].rows[0].cells
    assert left.text == "Candidate name"
    assert right.text == "Alex Example"
    assert right.paragraphs[0].runs[0].italic


async def test_nested_role_inside_single_table_row_uses_cell_paragraphs() -> None:
    doc = Document()
    employer, role = doc.add_table(rows=1, cols=2).rows[0].cells
    employer.text = "Employer [EMPLOYER]"
    role.text = "Role [TITLE]"
    role.add_paragraph("Dates [DATES]")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()
    executor = Executor(
        lambda ids: {
            "fields": {
                slot: {"label": label, "description": label}
                for slot, label in zip(ids, ("Employer", "Role", "Dates"), strict=True)
            },
            "groups": [
                {
                    "label": "Employers",
                    "first_slot": ids[0],
                    "last_slot": ids[2],
                    "groups": [
                        {"label": "Roles", "first_slot": ids[1], "last_slot": ids[2]}
                    ],
                }
            ],
        }
    )
    review = await analyze_template(source, executor=executor)
    (employers,) = review.mapping.groups
    (roles,) = employers.groups
    assert [field.label for field in employers.fields] == ["Employer"]
    assert [field.label for field in roles.fields] == ["Role", "Dates"]
    assert len(roles.block.container.children) > len(employers.block.container.children)
    validate_approved_mapping(source, review.mapping)


async def test_comments_protects_nested_table_until_the_next_section() -> None:
    doc = Document()
    doc.add_paragraph("Candidate: [NAME]")
    doc.add_heading("Comments", level=1)
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].style = "Heading 1"
    cell.paragraphs[0].text = "Manager notes"
    nested = cell.add_table(rows=1, cols=1).cell(0, 0)
    nested.paragraphs[0].add_run("[Manager writes here]").italic = True
    doc.add_heading("More comments", level=2)
    doc.add_paragraph("[Further notes]")
    doc.add_heading("Assignment details", level=1)
    doc.add_paragraph("For internal review only.")
    doc.add_paragraph("Assignment: [TITLE]")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    def assign(ids: list[int]) -> dict[str, object]:
        return {
            "fields": {
                id_: {"label": f"Field {id_}", "description": "A field"} for id_ in ids
            }
            | {
                ids[0]: {"label": "Candidate", "description": "Candidate name"},
                ids[-1]: {
                    "label": "Assignment",
                    "description": "Assignment title",
                    "position": "job_title",
                },
            },
            "candidate_name_slot": ids[0],
        }

    executor = Executor(assign)
    review = await analyze_template(source, executor=executor)
    validate_approved_mapping(source, review.mapping)
    assert executor.slot_count == 2
    rendered = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(is_cv=True, root=ResultItem(fields={}, groups={})),
    )
    result = Document(BytesIO(rendered.docx_bytes))
    assert result.tables[0]._tbl.xml == doc.tables[0]._tbl.xml
    assert result.paragraphs[3]._p.xml == doc.paragraphs[3]._p.xml
    assert result.paragraphs[-2].text == "For internal review only."
    assert result.paragraphs[-1].text == "Assignment: Platform Lead"


async def test_unmapped_sample_value_blocks_approval_in_a_mixed_template() -> None:
    doc = Document()
    doc.add_paragraph("Candidate: [NAME]")
    doc.add_paragraph("Professional membership: Example Guild")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class CandidateOnlyExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = json.loads(request.input_text)["slots"]
            candidate = next(slot["id"] for slot in slots if slot["marker"] == "[NAME]")
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            candidate: {
                                "label": "Candidate",
                                "description": "Full name",
                            }
                        },
                        "candidate_name_slot": candidate,
                    }
                )
            )

    review = await analyze_template(source, executor=CandidateOnlyExecutor())
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)
    (issue,) = [issue for issue in review.issues if issue.severity == "blocking"]
    assert issue.location is not None and "Professional membership" in issue.location
    assert "upload" in issue.message.lower()


@pytest.mark.parametrize("layout", ["inline", "tab", "table"])
async def test_mixed_template_renders_sample_value_and_preserves_boilerplate(
    layout: Literal["inline", "tab", "table"],
) -> None:
    doc = Document()
    doc.add_heading("Profile: Candidate details", level=1)
    doc.add_paragraph("Candidate: [NAME]")
    if layout == "table":
        label, value = doc.add_table(rows=1, cols=2).rows[0].cells
        label.text, value.text = "Professional membership", "Example Guild"
    else:
        separator = ": " if layout == "inline" else "\t"
        doc.add_paragraph(f"Professional membership{separator}Example Guild")
    notice = "Confidentiality: For internal review only."
    doc.add_paragraph(notice)
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class MixedExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = {
                slot["marker"]: slot for slot in json.loads(request.input_text)["slots"]
            }
            assert set(slots) == {
                "[NAME]",
                "Example Guild",
                "For internal review only.",
            }
            assert slots["Example Guild"]["sample"]
            candidate = slots["[NAME]"]["id"]
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            candidate: {
                                "label": "Candidate",
                                "description": "Full name",
                            },
                            slots["Example Guild"]["id"]: {
                                "label": "Professional membership",
                                "description": "Name of the candidate's professional association",
                            },
                        },
                        "candidate_name_slot": candidate,
                        "fixed_samples": [slots["For internal review only."]["id"]],
                    }
                )
            )

    review = await analyze_template(source, executor=MixedExecutor())
    saved = MappingReview.model_validate_json(review.model_dump_json())
    validate_approved_mapping(source, saved.mapping)
    assert {field.id for field in saved.mapping.fields} == {
        "candidate",
        "professional_membership",
    }
    output = render_report(
        source,
        saved.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(
            is_cv=True,
            root=ResultItem(
                fields={
                    "professional_membership": SupportedValue(
                        value="Example Association",
                        evidence=(
                            TextEvidence(
                                kind="text", page=1, quote="Example Association"
                            ),
                        ),
                    ),
                },
                groups={},
            ),
        ),
    )
    rendered = Document(BytesIO(output.docx_bytes))
    if layout == "table":
        assert rendered.tables[0].cell(0, 1).text == "Example Association"
    else:
        assert (
            rendered.paragraphs[-2].text
            == f"Professional membership{separator}Example Association"
        )
    assert rendered.paragraphs[-1].text == notice


async def test_inventory_cannot_map_authored_comments_in_a_table() -> None:
    doc = Document()
    doc.add_paragraph("Candidate: Alex Example")
    doc.add_heading("Comments", level=1)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "[Manager writes here]"
    doc.add_heading("Profile", level=1)
    doc.add_paragraph("Professional membership: Example Guild")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class InventoryExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            paragraphs = {
                row["text"]: row["id"]
                for row in json.loads(request.input_text)["paragraphs"]
            }
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": [
                            {
                                "id": "notes",
                                "label": "Notes",
                                "description": "Notes",
                                "candidates": [
                                    {
                                        "target": [
                                            paragraphs["[Manager writes here]"],
                                            0,
                                            21,
                                        ]
                                    }
                                ],
                            },
                            {
                                "id": "membership",
                                "label": "Membership",
                                "description": "Candidate's professional membership",
                                "candidates": [
                                    {
                                        "target": [
                                            paragraphs[
                                                "Professional membership: Example Guild"
                                            ],
                                            25,
                                            38,
                                        ]
                                    },
                                ],
                            },
                        ],
                        "groups": [],
                        "protected_regions": [],
                        "candidate_name_field_id": None,
                    }
                )
            )

    review = await analyze_template(source, executor=InventoryExecutor())
    (issue,) = [issue for issue in review.issues if issue.severity == "blocking"]
    assert (issue.field_id, issue.code) == ("notes", "overlapping_targets")
    assert review.mapping.fields[1].target is not None
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)
