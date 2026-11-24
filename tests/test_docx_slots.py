import json
from collections.abc import Callable
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from typing import Literal

import pytest
from docx import Document
from docx.shared import Inches
from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.word import (
    CVSource,
    Field,
    MappingIssue,
    MappingReview,
    MappingValidationError,
    TemplateMapping,
    TextTarget,
)
from fabrikam.docx import (
    analyze_template,
    build_extraction_request,
    editable_targets,
    render_mapping_preview,
    render_report,
    select_mapping_target,
    validate_approved_mapping,
)
from fabrikam.docx.package import Package
from fabrikam.docx.slots import _DISPUTED_SAMPLE_MESSAGE, unmapped_placeholder_message

from evals.template_cases import CASES, Layout, generate_template

pytestmark = pytest.mark.usefixtures("stub_template_reflection")


@pytest.mark.parametrize("bookended", [False, True])
async def test_repeat_uses_standalone_prose_and_omits_alternate_examples(
    bookended: bool,
) -> None:
    doc = Document()
    doc.add_heading("Employment history", level=1)

    def add_example() -> None:
        doc.add_paragraph("XXXX\tName of organization")
        doc.add_paragraph().add_run("Explain the organization's business").italic = True
        doc.add_paragraph("XXXX\tPosition held")
        doc.add_paragraph().add_run("Describe duties and results").italic = True

    add_example()
    doc.add_paragraph("XXX\tOrganization and role")
    doc.add_paragraph().add_run("Another way to present the duties").italic = True
    if bookended:
        add_example()
    doc.add_heading("Comments", level=1)
    doc.add_paragraph("Add the interview notes.")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            payload = json.loads(request.input_text)
            if isinstance(payload, list):
                assert all(
                    slot["text"] != "Another way to present the duties"
                    for slot in payload
                )
                return ModelResponse(output_json='{"omissions":[]}')
            slots = payload["slots"]
            ids = {s["marker"]: s["id"] for s in slots}
            labels = {
                "Name of organization": "Employer",
                "Explain the organization's business": "Business",
                "Position held": "Title",
                "Describe duties and results": "Details",
            }
            fields = {
                ids[marker]: {
                    "label": label,
                    "description": label,
                    "remove_if_missing": label in {"Business", "Details"},
                }
                for marker, label in labels.items()
            }
            first, second = [s["id"] for s in slots if s["marker"] == "XXXX"]
            fields[first] = {"label": "Period", "description": "Job period"}
            last = ids["Describe duties and results"]
            if bookended:
                assert payload["whole_repeats"] == [[first, last]]
                assert "XXX" not in ids
            else:
                assert "whole_repeats" not in payload
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": fields,
                        "groups": [
                            {
                                "label": "Jobs",
                                "first_slot": first,
                                "last_slot": last,
                                "alternate_examples": (
                                    []
                                    if bookended
                                    else [
                                        [
                                            ids["XXX"],
                                            ids["Another way to present the duties"],
                                        ]
                                    ]
                                ),
                            }
                        ],
                        "unused_slots": [second],
                    }
                )
            )

    mapping = (await analyze_template(source, executor=Model())).mapping
    validate_approved_mapping(source, mapping)
    assert unmapped_placeholder_message(source, mapping) is None
    (example,) = mapping.omitted_examples
    unsafe = mapping.model_copy(
        update={
            "omitted_examples": (example.model_copy(update={"end": example.end + 1}),),
        }
    )
    with pytest.raises(MappingValidationError, match="omitted example"):
        validate_approved_mapping(source, unsafe)

    def item(
        title: str, employer: str, period: str, *, details: str | None = None
    ) -> ResultItem:
        fields = {
            "title": title,
            "employer": employer,
            "period": period,
            **({"details": details} if details else {}),
        }
        return ResultItem(
            fields={
                field: SupportedValue(
                    value=value,
                    evidence=(TextEvidence(kind="text", page=1, quote=value),),
                )
                for field, value in fields.items()
            },
            groups={},
        )

    result = render_report(
        source,
        mapping,
        PositionValues(job_title="Engineer", hiring_company="Example"),
        ExtractionResult(
            is_cv=True,
            root=ResultItem(
                fields={},
                groups={
                    "jobs": (
                        item(
                            "First role",
                            "Example Works",
                            "2022–2024",
                            details="Led the migration.",
                        ),
                        item("Second role", "Example Labs", "2020–2022"),
                    )
                },
            ),
        ),
    )
    paragraphs = [
        p.text.strip() for p in Document(BytesIO(result.docx_bytes)).paragraphs
    ]
    assert paragraphs == [
        "Employment history",
        "2022–2024\tExample Works",
        "First role",
        "Led the migration.",
        "2020–2022\tExample Labs",
        "Second role",
        "Comments",
        "Add the interview notes.",
    ]


async def test_cover_selects_the_name_and_replaces_only_the_position_placeholder() -> (
    None
):
    doc = Document()
    heading = doc.add_heading("", level=1)
    heading.add_run("Candidate ").bold = True
    heading.add_run("Name").bold = True
    title = doc.add_paragraph("For the position of ")
    title.add_run("Job Title").italic = True
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    def unexpected_call(_slots: list[int]) -> dict[str, object]:
        pytest.fail("The authored cover placeholders have known sources.")

    fresh = await analyze_template(source, executor=Executor(unexpected_call))
    package = Package(source)
    assignment = next(p for p in package.paragraphs.values() if p.text == title.text)
    old_target = TextTarget(
        kind="text", paragraph=assignment.path, start=0, end=len(assignment.text)
    )
    legacy = MappingReview(
        mapping=TemplateMapping(
            docx_sha256=sha256(source).hexdigest(),
            fields=(
                Field(
                    id="candidate_name",
                    label="Candidate Name",
                    description="Candidate Name",
                    source=CVSource(kind="cv"),
                    target=None,
                    removable_block=None,
                    required_target=old_target,
                ),
            ),
            groups=(),
            protected_regions=(),
            candidate_name_field_id=None,
        ),
        issues=(
            MappingIssue(
                severity="blocking",
                code="target_not_found",
                message="Select this sample location.",
                field_id="candidate_name",
                group_id=None,
                location="Candidate Name",
                choices=(),
            ),
        ),
    )
    repair = import_module("fabrikam.migrations.008_cover_name_and_title").repair_cover
    repaired = repair(source, legacy)
    assert repaired is not None
    assert repair(source, repaired) is None
    for review in (fresh, repaired):
        assert not any(issue.severity == "blocking" for issue in review.issues)
        assert review.mapping.candidate_name_field_id == "candidate_name"
        output = Document(BytesIO(render_mapping_preview(source, review)))
        assert [p.text for p in output.paragraphs] == [
            "Sample Candidate",
            "For the position of Sample Job Title",
        ]
        assert output.paragraphs[0].style.name == "Heading 1"
        assert output.paragraphs[1].runs[1].italic


async def test_cover_client_uses_the_hiring_company_and_preserves_the_client_heading() -> (
    None
):
    doc = Document()
    doc.add_heading("Candidate Name", level=1)
    doc.add_paragraph("For the position of Job Title")
    client = doc.add_paragraph()
    client.add_run("Cli").bold = True
    client.add_run("ent").bold = True
    doc.add_paragraph("Private & Confidential")
    doc.add_paragraph("Prepared for [Client Name].")
    doc.add_heading("Client", level=1)
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            (notice,) = json.loads(request.input_text)["slots"]
            assert notice["marker"] == "[Client Name]"
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            notice["id"]: {
                                "label": "Client",
                                "description": "Hiring company in the notice",
                                "position": "hiring_company",
                            }
                        }
                    }
                )
            )

    review = await analyze_template(source, executor=Model())
    request = build_extraction_request("version", review.mapping)
    assert [field.id for field in request.fields] == ["candidate_name"]
    assert unmapped_placeholder_message(source, review.mapping) is None
    legacy = review.mapping.model_copy(
        update={
            "fields": tuple(
                f for f in review.mapping.fields if f.id != "hiring_company"
            )
        }
    )
    assert "cover Client" in (unmapped_placeholder_message(source, legacy) or "")
    preview = render_mapping_preview(source, review)
    paragraphs = Document(BytesIO(preview)).paragraphs
    assert [paragraph.text for paragraph in paragraphs] == [
        "Sample Candidate",
        "For the position of Sample Job Title",
        "Sample Hiring Company",
        "Private & Confidential",
        "Prepared for Sample Hiring Company.",
        "Client",
    ]
    assert paragraphs[2].runs[0].bold


async def test_invalid_fixed_claims_yield_a_review_with_only_safe_fixed_text() -> None:
    doc = Document()
    doc.add_paragraph("Assignment: [TITLE]")
    doc.add_paragraph("Level: [LEVEL]")
    doc.add_paragraph("Classification: Example sector")
    doc.add_paragraph("Policy: Keep this wording.")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            payload = json.loads(request.input_text)
            if "issues" in payload:
                return ModelResponse(output_json='{"assignments":{}}')
            slots = {slot["marker"]: slot["id"] for slot in payload["slots"]}
            title = slots["[TITLE]"]
            disputed = slots["Example sector"]
            fixed = slots["Keep this wording."]
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            title: {
                                "label": "Assignment",
                                "description": "Position job title",
                                "position": "job_title",
                            },
                            disputed: {"label": "Sector", "description": "Sector"},
                        },
                        "fixed_samples": [
                            title,
                            slots["[LEVEL]"],
                            disputed,
                            fixed,
                            fixed,
                            10000,
                        ],
                    }
                )
            )

    review = await analyze_template(source, executor=Model())
    assert review.mapping.fields[0].target is not None
    assert len(review.mapping.protected_regions) == 1
    assert {
        issue.field_id for issue in review.issues if issue.severity == "blocking"
    } == {"sector", "level"}
    sector = next(field for field in review.mapping.fields if field.id == "sector")
    assert sector.target is None and sector.required_target is not None


async def test_known_word_values_bypass_fixed_claims_and_repair_saved_drafts() -> None:
    doc = Document()
    doc.add_paragraph("Candidate: [NAME]")
    doc.add_heading("Professional Career", level=1)
    doc.add_paragraph("XXXX\tExample Company")
    header = doc.sections[0].header.add_table(rows=1, cols=2, width=Inches(5))
    header.cell(0, 0).text = "CANDIDATE REPORT"
    header.cell(0, 1).text = "Sample Candidate name"
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = {
                slot["marker"]: slot["id"]
                for slot in json.loads(request.input_text)["slots"]
            }
            name = slots["[NAME]"]
            header_name = slots["Sample Candidate name"]
            employer = slots["Example Company"]
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "candidate_name_slot": name,
                        "fields": {
                            name: {
                                "label": "Candidate",
                                "description": "Candidate name",
                            },
                            header_name: {
                                "label": "Header name",
                                "description": "Candidate name",
                                "subject": "candidate_name",
                            },
                            slots["XXXX"]: {"label": "Period", "description": "Period"},
                            employer: {"label": "Employer", "description": "Employer"},
                        },
                        "fixed_samples": [header_name, employer],
                    }
                )
            )

    fresh = await analyze_template(source, executor=Model())
    assert not any(issue.severity == "blocking" for issue in fresh.issues)
    assert fresh.mapping.protected_regions == ()
    disputed = {"header_name", "employer"}
    saved = fresh.model_copy(
        update={
            "mapping": fresh.mapping.model_copy(
                update={
                    "fields": tuple(
                        field.model_copy(
                            update={"target": None, "required_target": field.target}
                        )
                        if field.id in disputed
                        else field
                        for field in fresh.mapping.fields
                    )
                }
            ),
            "issues": tuple(
                MappingIssue(
                    severity="blocking",
                    code="target_not_found",
                    message=_DISPUTED_SAMPLE_MESSAGE,
                    field_id=field_id,
                    group_id=None,
                    location=None,
                    choices=(),
                )
                for field_id in sorted(disputed)
            ),
        }
    )
    repair = import_module(
        "fabrikam.migrations.009_resolve_known_sample_conflicts"
    ).repair_saved_samples
    repaired = repair(source, saved)
    assert repair(source, repaired) is repaired
    assert not any(issue.severity == "blocking" for issue in repaired.issues)
    assert {field.id: field.target for field in repaired.mapping.fields} == {
        field.id: field.target for field in fresh.mapping.fields
    }


class Executor:
    def __init__(
        self,
        assign: Callable[[list[int]], dict[str, object]],
        *,
        exhaust_repair: bool = False,
    ) -> None:
        self.assign = assign
        self.slot_count = 0
        self.exhaust_repair = exhaust_repair
        self.repairs = 0

    async def execute(self, request: ModelRequest) -> ModelResponse:
        payload = json.loads(request.input_text)
        if self.exhaust_repair and "issues" in payload:
            self.repairs += 1
            return ModelResponse(output_json='{"assignments":{}}')
        assert set(payload) == {"slots"}
        for slot in payload["slots"]:
            assert set(slot) == {"id", "marker", "context", "part"}
        ids = [slot["id"] for slot in payload["slots"]]
        self.slot_count = len(ids)
        return ModelResponse(output_json=json.dumps(self.assign(ids)))


def _case(layout: Layout) -> bytes:
    return generate_template(next(case for case in CASES if case.case_id == layout))


@pytest.mark.parametrize("valid_attempt", [1, 2, 3, None])
async def test_slot_retries_use_the_latest_validation_feedback(
    valid_attempt: int | None,
) -> None:
    source = _case("basic")
    proposals: list[ModelRequest] = []

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            proposals.append(request)
            attempt = len(proposals)
            payload = json.loads(request.input_text)
            assert payload["slots"] == json.loads(proposals[0].input_text)["slots"]
            if attempt == 1:
                assert "validation_feedback" not in payload
            else:
                feedback = payload["validation_feedback"]
                assert feedback["rejected_attempt"] == attempt - 1
                assert "private-value" not in request.input_text
                if attempt == 2:
                    assert feedback["code"] == "template_schema_extra"
                    assert feedback["issues"][0]["path"] == [
                        "fields",
                        "0",
                        "unexpected",
                    ]
                    assert feedback["issues"][0]["rule"] == "extra_forbidden"
                else:
                    assert feedback["code"] == "template_location_unknown"
                    assert "999" in feedback["issues"][0]["message"]
                    assert "extra_forbidden" not in request.input_text

            fields = {
                slot["id"]: {"label": slot["marker"], "description": "Report value"}
                for slot in payload["slots"]
            }
            proposal: dict[str, object] = {"fields": fields}
            if attempt != valid_attempt:
                if attempt == 1:
                    fields[0]["unexpected"] = "private-value"
                elif attempt == 2:
                    proposal["groups"] = [
                        {"label": "Records", "first_slot": 999, "last_slot": 999}
                    ]
                else:
                    del fields[0]["description"]
            return ModelResponse(output_json=json.dumps(proposal))

    if valid_attempt is None:
        with pytest.raises(MappingValidationError) as failure:
            await analyze_template(source, executor=Model())
        assert failure.value.code == "template_schema_missing"
    else:
        review = await analyze_template(source, executor=Model())
        validate_approved_mapping(source, review.mapping)
    assert len(proposals) == (valid_attempt or 3)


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
    source = _case("basic")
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
        },
        exhaust_repair=True,
    )
    review = await analyze_template(source, executor=executor)
    assert executor.repairs == 1
    assert {
        issue.field_id for issue in review.issues if issue.code == "overlapping_targets"
    } == {"name", "assignment"}
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)


@pytest.mark.parametrize("decision", ["editable", "fixed", "unclear"])
async def test_ordinary_sample_conflict_gets_a_classification_repair(
    decision: str,
) -> None:
    doc = Document()
    doc.add_paragraph("Candidate: [NAME]")
    doc.add_paragraph("Employer: Example Logistics")
    stream = BytesIO()
    doc.save(stream)

    class ConflictingExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            payload = json.loads(request.input_text)
            if "issues" in payload:
                (issue,) = payload["issues"]
                assert issue["code"] == "fixed_or_editable"
                assert issue["sample"] == "Example Logistics"
                assert issue["paragraph"] == "Employer: Example Logistics"
                editable, fixed = issue["choices"]
                assert fixed["id"] == "keep-fixed"
                assignments = {
                    "editable": {"employer": editable["id"]},
                    "fixed": {"employer": fixed["id"]},
                    "unclear": {},
                }
                return ModelResponse(
                    output_json=json.dumps({"assignments": assignments[decision]})
                )
            _, sample = payload["slots"]
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            sample["id"]: {
                                "label": "Employer",
                                "description": "Candidate's employer",
                            }
                        },
                        "fixed_samples": [sample["id"]],
                    }
                )
            )

    review = await analyze_template(stream.getvalue(), executor=ConflictingExecutor())
    employer = next(
        (field for field in review.mapping.fields if field.id == "employer"), None
    )
    if decision == "fixed":
        assert employer is None
        assert len(review.mapping.protected_regions) == 1
    elif decision == "editable":
        assert employer is not None and employer.target is not None
        assert not review.mapping.protected_regions
    else:
        assert employer is not None and employer.target is None
        assert any(
            issue.field_id == employer.id and issue.code == "fixed_or_editable"
            for issue in review.issues
        )
        choices = next(
            entry.choices
            for entry in editable_targets(stream.getvalue(), review)
            if entry.field_id == employer.id
        )
        assert len(choices) == 2
        saved = select_mapping_target(
            stream.getvalue(), review, field_id=employer.id, choice_id=choices[1].id
        )
        assert len(saved.mapping.protected_regions) == 1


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
    source = _case("basic")
    executor = Executor(
        lambda ids: {
            "fields": {
                ids[0]: {
                    "label": "Name",
                    "description": "Name",
                    "alternatives": [max(ids) + 1],
                },
                ids[2]: {"label": "Company", "description": "Company"},
            }
        },
        exhaust_repair=True,
    )
    review = await analyze_template(source, executor=executor)
    assert executor.repairs == 1
    assert any(
        issue.field_id == "name" and issue.code == "target_not_found"
        for issue in review.issues
    )
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)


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

    missing = render_report(
        source,
        selected.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(is_cv=True, root=ResultItem(fields={}, groups={})),
    )
    assert not Document(BytesIO(missing.docx_bytes)).tables[0].rows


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
    assert result.paragraphs[2]._p.xml == doc.paragraphs[3]._p.xml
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


async def test_mixed_repeat_slots_are_presented_in_word_order() -> None:
    doc = Document()
    doc.add_paragraph("Candidate: [NAME]")
    doc.add_heading("Career history", level=1)
    doc.add_paragraph("Employer: Example Logistics")
    doc.add_paragraph("Role title:\t")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class MixedExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = json.loads(request.input_text)["slots"]
            root, employer, role = slots
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            slot["id"]: {"label": label, "description": label}
                            for slot, label in zip(
                                slots, ("Name", "Employer", "Role title"), strict=True
                            )
                        },
                        "candidate_name_slot": root["id"],
                        "groups": [
                            {
                                "label": "Employment",
                                "first_slot": employer["id"],
                                "last_slot": role["id"],
                            }
                        ],
                    }
                )
            )

    review = await analyze_template(source, executor=MixedExecutor())
    (employment,) = review.mapping.groups
    employer, role = employment.fields
    assert employer.target is not None and employer.target.kind == "text"
    assert role.target is not None and role.target.kind == "insert"
    validate_approved_mapping(source, review.mapping)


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


@pytest.mark.parametrize("inventory", [False, True])
async def test_comments_cell_protects_authored_notes_in_neighboring_cells(
    inventory: bool,
) -> None:
    doc = Document()
    doc.add_paragraph(
        "Assignment: Sample assignment" if inventory else "Assignment: [TITLE]"
    )
    table = doc.add_table(rows=2 if inventory else 1, cols=2)
    heading, notes = table.rows[0].cells
    heading.paragraphs[0].style = "Heading 1"
    heading.paragraphs[0].text = "Comments"
    notes.paragraphs[0].add_run(
        "Manager notes: Add your assessment here"
        if inventory
        else "Manager notes: [Add your assessment here]"
    ).italic = True
    if inventory:
        table.cell(1, 0).text = "Private discussion"
        table.cell(1, 1).text = "Keep this author guidance."
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class CommentsExecutor:
        def __init__(self, *, conflict: bool = False) -> None:
            self.conflict = conflict

        async def execute(self, request: ModelRequest) -> ModelResponse:
            payload = json.loads(request.input_text)
            if not inventory:
                (slot,) = payload["slots"]
                assert slot["marker"] == "[TITLE]"
                return ModelResponse(
                    output_json=json.dumps(
                        {
                            "fields": {
                                slot["id"]: {
                                    "label": "Assignment",
                                    "description": "Position title",
                                    "position": "job_title",
                                }
                            }
                        }
                    )
                )
            paragraphs = {p["text"]: p["id"] for p in payload["paragraphs"]}
            table_id = next(
                c["id"] for c in payload["containers"] if c["kind"] == "table"
            )
            assignment = {
                "id": "assignment",
                "label": "Assignment",
                "description": "Position title",
                "source": {"kind": "position", "key": "job_title"},
                "candidates": [
                    {"target": [paragraphs[doc.paragraphs[0].text], 12, 29]}
                ],
            }
            fields = [assignment]
            if self.conflict:
                for field_id, note in (
                    ("notes", notes.text),
                    ("guidance", table.cell(1, 1).text),
                ):
                    fields.append(
                        {
                            "id": field_id,
                            "label": field_id,
                            "description": "Manager notes",
                            "candidates": [
                                {"target": [paragraphs[note], 0, len(note)]}
                            ],
                        }
                    )
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": fields,
                        "groups": [],
                        "candidate_name_field_id": None,
                        "protected_regions": [
                            {
                                "kind": "comments",
                                "span_kind": "block",
                                "span": [table_id, 2, 4],
                            }
                        ],
                    }
                )
            )

    if inventory:
        blocked = await analyze_template(
            source, executor=CommentsExecutor(conflict=True)
        )
        assert {
            (i.field_id, i.code) for i in blocked.issues if i.severity == "blocking"
        } == {("notes", "overlapping_targets"), ("guidance", "overlapping_targets")}
        with pytest.raises(MappingValidationError, match="unresolved target"):
            validate_approved_mapping(source, blocked.mapping)
    review = await analyze_template(source, executor=CommentsExecutor())
    validate_approved_mapping(source, review.mapping)
    rendered = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(is_cv=True, root=ResultItem(fields={}, groups={})),
    )
    reopened = Document(BytesIO(rendered.docx_bytes))
    assert reopened.paragraphs[0].text == "Assignment: Platform Lead"
    assert reopened.tables[0]._tbl.xml == table._tbl.xml

    # Simulate a conflicting edit submitted with concrete locators at approval.
    package = Package(source)
    paragraph = next(p for p in package.paragraphs.values() if p.text == notes.text)
    (assignment_field,) = review.mapping.fields
    conflicting_target = TextTarget(
        kind="text", paragraph=paragraph.path, start=0, end=len(paragraph.text)
    )
    conflict = review.mapping.model_copy(
        update={
            "fields": (
                assignment_field.model_copy(update={"target": conflicting_target}),
            )
        }
    )
    with pytest.raises(MappingValidationError, match="overlaps protected Word content"):
        validate_approved_mapping(source, conflict)


@pytest.mark.parametrize(
    "resolution",
    ["populated", "missing", "unresolved", "fixed_identity", "alternate_identity"],
)
async def test_mixed_template_reviews_standalone_candidate_and_blank_tab(
    resolution: str,
) -> None:
    doc = Document()
    doc.add_paragraph("Candidate")
    doc.add_paragraph().add_run("Sample Person").bold = True
    doc.add_paragraph("Assignment: [TITLE]")
    blank = doc.add_paragraph("Membership")
    blank.add_run("\t").italic = True
    blank.paragraph_format.tab_stops.add_tab_stop(1143000)
    notice = doc.add_paragraph("Confidentiality: For internal review only.")
    stream = BytesIO()
    doc.save(stream)
    source = stream.getvalue()

    class MixedExecutor:
        calls = 0

        async def execute(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            slots = {
                slot["marker"]: slot for slot in json.loads(request.input_text)["slots"]
            }
            assert set(slots) == {
                "[TITLE]",
                "Sample Person",
                "",
                "For internal review only.",
            }
            identity = slots["Sample Person"]
            membership = slots[""]
            assert identity["sample"] and identity["context"] == "Candidate"
            assert "Membership" in membership["context"]
            fields = {
                slots["[TITLE]"]["id"]: {
                    "label": "Assignment",
                    "description": "Position title",
                    "position": "job_title",
                },
            }
            fixed = [slots["For internal review only."]["id"]]
            proposal = {"fields": fields, "fixed_samples": fixed}
            if resolution == "alternate_identity":
                fields[identity["id"]] = {
                    "label": "Candidate",
                    "description": "Full name",
                    "alternatives": [membership["id"]],
                }
                proposal["candidate_name_slot"] = identity["id"]
            elif resolution != "unresolved":
                fields[membership["id"]] = {
                    "label": "Membership",
                    "description": "Professional affiliation",
                }
                if resolution == "fixed_identity":
                    fixed.append(identity["id"])
                else:
                    fields[identity["id"]] = {
                        "label": "Candidate",
                        "description": "Full name",
                    }
                    proposal["candidate_name_slot"] = identity["id"]
            return ModelResponse(output_json=json.dumps(proposal))

    executor = MixedExecutor()
    review = await analyze_template(source, executor=executor)
    assert executor.calls == 1
    if resolution == "alternate_identity":
        blockers = [issue for issue in review.issues if issue.severity == "blocking"]
        assert any(
            issue.location == "Candidate" and not issue.choices for issue in blockers
        )
        with pytest.raises(MappingValidationError, match="unresolved target"):
            validate_approved_mapping(source, review.mapping)
        return
    if resolution in ("unresolved", "fixed_identity"):
        blockers = [issue for issue in review.issues if issue.severity == "blocking"]
        assert len(blockers) == (2 if resolution == "unresolved" else 1)
        assert any(issue.location == "Candidate" for issue in blockers)
        with pytest.raises(MappingValidationError, match="unresolved target"):
            validate_approved_mapping(source, review.mapping)
        return
    validate_approved_mapping(source, review.mapping)
    fields = {
        key: SupportedValue(
            value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
        )
        for key, value in (
            {"candidate": "Alex Example", "membership": "Example Guild"}
            if resolution == "populated"
            else {}
        ).items()
    }
    output = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Platform Lead", hiring_company="Example Hiring"),
        ExtractionResult(is_cv=True, root=ResultItem(fields=fields, groups={})),
    )
    assert output.candidate_name == ("Alex Example" if fields else None)
    reopened = Document(BytesIO(output.docx_bytes))
    assert reopened.paragraphs[0]._p.xml == doc.paragraphs[0]._p.xml
    if not fields:
        assert [p.text for p in reopened.paragraphs] == [
            "Candidate",
            "Assignment: Platform Lead",
            notice.text,
        ]
        return
    assert reopened.paragraphs[1].text == "Alex Example"
    assert reopened.paragraphs[1].runs[0].bold
    assert reopened.paragraphs[2].text == "Assignment: Platform Lead"
    membership = reopened.paragraphs[3]
    assert membership.text == "Membership\tExample Guild"
    assert membership.runs[1].italic
    assert membership.paragraph_format.tab_stops[0].position == 1143000
    assert reopened.paragraphs[4]._p.xml == notice._p.xml


async def test_one_candidate_name_in_header_cover_and_personal_details() -> None:
    from importlib import import_module

    document = Document()
    document.sections[0].header.paragraphs[0].text = "[HEADER]"
    document.add_paragraph("[COVER]")
    document.add_heading("Personal Details", level=1)
    document.add_paragraph("Name: [NAME]")
    document.add_paragraph("City: [CITY]")
    document.add_heading("Education", level=1)
    document.add_paragraph("Degree: [DEGREE]")
    stream = BytesIO()
    document.save(stream)
    source = stream.getvalue()

    class NameExecutor:
        def __init__(self, *, legacy: bool = False) -> None:
            self.legacy = legacy

        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = {
                s["marker"]: s["id"] for s in json.loads(request.input_text)["slots"]
            }
            fields = {
                slots[marker]: {"key": key, "label": label, "description": desc}
                for marker, key, label, desc in [
                    (
                        "[HEADER]",
                        "header_name",
                        "Header Candidate Name",
                        "Put the candidate name in the header",
                    ),
                    (
                        "[COVER]",
                        "cover_name",
                        "Candidate Name",
                        "Candidate name on the cover",
                    ),
                    (
                        "[NAME]",
                        "candidate_name",
                        "Candidate Name",
                        "Name of the candidate",
                    ),
                    ("[CITY]", "city", "City", "Home city"),
                    ("[DEGREE]", "degree", "Degree", "Degree awarded"),
                ]
            }
            if not self.legacy:
                for marker in ("[HEADER]", "[COVER]", "[NAME]"):
                    fields[slots[marker]]["subject"] = "candidate_name"
                fields[slots["[NAME]"]]["label"] = "Candidate name"
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "candidate_name_slot": slots["[NAME]"],
                        "fields": fields,
                        "groups": [
                            {
                                "label": "Personal Details",
                                "first_slot": slots["[NAME]"],
                                "last_slot": slots["[CITY]"],
                                "repeats": self.legacy,
                            },
                            {
                                "label": "Education",
                                "first_slot": slots["[DEGREE]"],
                                "last_slot": slots["[DEGREE]"],
                            },
                        ],
                    }
                )
            )

    review = await analyze_template(source, executor=NameExecutor())
    legacy = await analyze_template(source, executor=NameExecutor(legacy=True))
    assert any(
        i.code == "overlapping_targets" and i.field_id == "candidate_name"
        for i in legacy.issues
    )
    repair = import_module(
        "fabrikam.migrations.006_candidate_name_locations"
    ).repair_review
    upgraded = repair(source, legacy)
    assert upgraded is not None
    assert (
        upgraded.mapping.candidate_name_field_id
        == review.mapping.candidate_name_field_id
    )
    assert upgraded.mapping.groups == review.mapping.groups
    assert {field.id: field for field in upgraded.mapping.fields} == {
        field.id: field for field in review.mapping.fields
    }
    validate_approved_mapping(source, upgraded.mapping)
    assert repair(source, upgraded) is None
    # A genuine career repeat must keep its scope and require correction.
    personal, education = legacy.mapping.groups
    conflicting = legacy.model_copy(
        update={
            "mapping": legacy.mapping.model_copy(
                update={
                    "groups": (
                        personal.model_copy(update={"id": "employment"}),
                        education,
                    )
                }
            )
        }
    )
    assert repair(source, conflicting) is None
    assert all(
        i.field_id not in {"candidate_name", "cover_name", "header_name"}
        for i in review.issues
    )
    validate_approved_mapping(source, review.mapping)
    request = build_extraction_request("version", review.mapping)
    assert {f.id for f in request.fields} == {"candidate_name", "city"}
    assert [g.id for g in request.groups] == ["education"]
    assert all(
        f.description == "Candidate name" and f.label == "Candidate name"
        for f in review.mapping.fields
        if f.id.endswith("name")
    )
    name = SupportedValue(
        value="Jo Example",
        evidence=(TextEvidence(kind="text", page=1, quote="Jo Example"),),
    )
    report = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Tester", hiring_company="Test"),
        ExtractionResult(
            is_cv=True, root=ResultItem(fields={"candidate_name": name}, groups={})
        ),
    )
    saved = Document(BytesIO(report.docx_bytes))
    assert saved.sections[0].header.paragraphs[0].text == "Jo Example"
    assert {"Jo Example", "Name: Jo Example"} <= {p.text for p in saved.paragraphs}
    assert report.candidate_name == "Jo Example"


async def test_recognizes_and_renders_the_x_tab_column_in_repeated_records() -> None:
    doc = Document()
    doc.add_heading("Courses", level=1)
    course = doc.add_paragraph()
    course.add_run("XX").bold = True
    course.add_run("XX").italic = True
    course.add_run("\t")
    doc.add_heading("Projects", level=1)
    project = doc.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0]
    project.add_run("XXXX\tExample title, (draft).")
    doc.add_heading("Notes", level=1)
    for literal in ("AXXXXZ", "XXXXAdjacent", "XX/XX/XXXX", "XXXX, followed by text"):
        doc.add_paragraph(literal)
    doc.add_heading("Comments", level=1)
    doc.add_paragraph("XXXX\t[Retain this prompt]")
    saved = BytesIO()
    doc.save(saved)
    source = saved.getvalue()

    class TabExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = json.loads(request.input_text)["slots"]
            assert [s["marker"] for s in slots] == [
                "XXXX",
                "",
                "XXXX",
                "Example title, (draft).",
            ]
            assert all(s["context"].startswith("Courses") for s in slots[:2])
            assert "Example title, (draft)." in slots[2]["context"]
            assert slots[3]["sample"]
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            0: {"label": "Course year", "description": "Course year"},
                            1: {"label": "Course title", "description": "Course title"},
                            2: {
                                "label": "Project dates",
                                "description": "Project dates",
                            },
                            3: {
                                "label": "Project title",
                                "description": "Project title",
                            },
                        },
                        "groups": [
                            {"label": "Courses", "first_slot": 0, "last_slot": 1},
                            {"label": "Projects", "first_slot": 2, "last_slot": 3},
                        ],
                    }
                )
            )

    review = await analyze_template(source, executor=TabExecutor())
    validate_approved_mapping(source, review.mapping)

    def record(**values: str) -> ResultItem:
        return ResultItem(
            fields={
                key: SupportedValue(
                    value=value,
                    evidence=(TextEvidence(kind="text", quote=value, page=1),),
                )
                for key, value in values.items()
            },
            groups={},
        )

    report = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Tester", hiring_company="Test"),
        ExtractionResult(
            is_cv=True,
            root=ResultItem(
                fields={},
                groups={
                    "courses": (
                        record(course_year="2018", course_title="Drafting"),
                        record(course_title="Site safety"),
                    ),
                    "projects": (
                        record(project_dates="2020–2022", project_title="Civic works"),
                        record(project_title="Station renewal"),
                    ),
                },
            ),
        ),
    )
    rendered = Document(BytesIO(report.docx_bytes))
    assert [p.text for p in rendered.paragraphs] == [
        "Courses",
        "2018\tDrafting",
        "\tSite safety",
        "Projects",
        "Notes",
        "AXXXXZ",
        "XXXXAdjacent",
        "XX/XX/XXXX",
        "XXXX, followed by text",
        "Comments",
        "XXXX\t[Retain this prompt]",
    ]
    assert rendered.paragraphs[1].runs[0].bold
    assert [row.cells[0].text for row in rendered.tables[0].rows] == [
        "2020–2022\tCivic works",
        "\tStation renewal",
    ]


async def test_x_tab_column_is_not_covered_by_a_right_hand_alternative() -> None:
    doc = Document()
    doc.add_heading("Qualifications", level=1)
    doc.add_paragraph("XXXX\tExample course")
    saved = BytesIO()
    doc.save(saved)

    class MergedSlotExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            slots = json.loads(request.input_text)["slots"]
            date, course = (slot["id"] for slot in slots)
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            course: {
                                "label": "Course",
                                "description": "Course title",
                                "alternatives": [date],
                            }
                        }
                    }
                )
            )

    review = await analyze_template(saved.getvalue(), executor=MergedSlotExecutor())
    assert any(issue.severity == "blocking" for issue in review.issues)
    assert isinstance(review.mapping.fields[0].target, TextTarget)
    assert review.mapping.fields[0].target.start == 4
    with pytest.raises(MappingValidationError):
        validate_approved_mapping(saved.getvalue(), review.mapping)


async def test_blank_education_examples_map_institution_and_credential_separately() -> (
    None
):
    doc = Document()
    doc.add_heading("Education", level=1)
    doc.add_paragraph("XXXX\t")
    doc.add_paragraph("XXXX\t")
    saved = BytesIO()
    doc.save(saved)
    source = saved.getvalue()

    class Model:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            rows = json.loads(request.input_text)["paired_rows"]
            assert {row["section"] for row in rows} == {"Education"}
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": {
                            slot: {"label": label, "description": label}
                            for row in rows
                            for slot, label in (
                                (row["left_slot"], "Dates"),
                                (
                                    row["right_slots"][0],
                                    "Combined institution and qualification",
                                ),
                            )
                        }
                    }
                )
            )

    mapping = (await analyze_template(source, executor=Model())).mapping
    validate_approved_mapping(source, mapping)
    assert unmapped_placeholder_message(source, mapping) is None
    (group,) = mapping.groups
    assert [field.id for field in group.fields] == ["institution", "qualification"]

    def education(institution: str, qualification: str) -> ResultItem:
        return ResultItem(
            fields={
                key: SupportedValue(
                    value=value,
                    evidence=(TextEvidence(kind="text", page=1, quote=value),),
                )
                for key, value in {
                    "institution": institution,
                    "qualification": qualification,
                }.items()
            },
            groups={},
        )

    report = render_report(
        source,
        mapping,
        PositionValues(job_title="Engineer", hiring_company="Example"),
        ExtractionResult(
            is_cv=True,
            root=ResultItem(
                fields={},
                groups={
                    group.id: (
                        education("North College", "BSc Mathematics"),
                        education("South University", "MSc Data Science"),
                    ),
                },
            ),
        ),
    )
    assert [p.text for p in Document(BytesIO(report.docx_bytes)).paragraphs] == [
        "Education",
        "North College\tBSc Mathematics",
        "South University\tMSc Data Science",
    ]


async def test_paired_entry_columns_preserve_the_facts_of_each_record() -> None:
    doc = Document()
    doc.add_heading("Education", level=1)
    doc.add_paragraph("XXX\tSoftware Engineering course")
    doc.add_heading("Licenses", level=1)
    doc.add_paragraph("Year\tLicense")
    doc.add_paragraph("XXXX\tForklift certification")
    doc.add_heading("Comments", level=1)
    doc.add_paragraph("XXX\tKeep this prompt")
    saved = BytesIO()
    doc.save(saved)
    source = saved.getvalue()

    class RecordExecutor:
        async def execute(self, request: ModelRequest) -> ModelResponse:
            payload = json.loads(request.input_text)
            rows = payload["paired_rows"]
            slots = {s["id"]: s for s in payload["slots"]}
            course, license_row = rows
            assert course["section"] == "Education"
            assert slots[course["left_slot"]]["marker"] == "XXX"
            assert [slots[id_]["marker"] for id_ in course["right_slots"]] == [
                "Software Engineering course"
            ]
            assert "preceding_columns" not in course
            assert license_row["preceding_columns"] == ["Year", "License"]
            (header,) = license_row["preceding_sample_slots"]
            assert slots[header]["marker"] == "License"
            fields = {}
            groups = []
            for row, label, names in [
                (course, "education", ("Institution", "Course")),
                (license_row, "licenses", ("Year", "License")),
            ]:
                left = row["left_slot"]
                (right,) = row["right_slots"]
                fields[left] = {"label": names[0], "description": names[0]}
                fields[right] = {"label": names[1], "description": names[1]}
                groups.append({"label": label, "first_slot": left, "last_slot": right})
            return ModelResponse(
                output_json=json.dumps(
                    {
                        "fields": fields,
                        "groups": groups,
                        "fixed_samples": [
                            s["id"] for s in slots.values() if s["id"] not in fields
                        ],
                    }
                )
            )

    review = await analyze_template(source, executor=RecordExecutor())
    validate_approved_mapping(source, review.mapping)

    def entry(**facts: str) -> ResultItem:
        return ResultItem(
            fields={
                k: SupportedValue(
                    value=v, evidence=(TextEvidence(kind="text", page=1, quote=v),)
                )
                for k, v in facts.items()
            },
            groups={},
        )

    result = ExtractionResult(
        is_cv=True,
        root=ResultItem(
            fields={},
            groups={
                "education": (
                    entry(
                        institution="Berkeley University", course="Software Engineering"
                    ),
                    entry(institution="Redwood College", course="Applied Mathematics"),
                    entry(course="Independent Study"),
                ),
                "licenses": (entry(year="2022", license="First Aid"),),
            },
        ),
    )
    rendered = render_report(
        source,
        review.mapping,
        PositionValues(job_title="Test", hiring_company="Example"),
        result,
    )
    assert [p.text for p in Document(BytesIO(rendered.docx_bytes)).paragraphs] == [
        "Education",
        "Berkeley University\tSoftware Engineering",
        "Redwood College\tApplied Mathematics",
        "\tIndependent Study",
        "Licenses",
        "Year\tLicense",
        "2022\tFirst Aid",
        "Comments",
        "XXX\tKeep this prompt",
    ]
