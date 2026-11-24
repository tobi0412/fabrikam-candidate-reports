import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import ZipFile

import pytest
from docx import Document
from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.render import PositionValues, RenderError
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    InvalidMappingChoice,
    MappingValidationError,
    PositionSource,
    ProtectedRegion,
    TextTarget,
)
from fabrikam.docx import (
    analyze_template,
    build_extraction_request,
    describe_mapping,
    render_report,
    select_mapping_target,
    validate_approved_mapping,
    validate_docx_upload,
)
from fabrikam.docx.analysis import (
    Proposal,
    ProposedField,
    ProposedTarget,
    analyze_inventory,
)
from fabrikam.docx.package import Package
from pydantic import ValidationError

from tests.fixtures.documents import template_bytes
from tests.fixtures.template_analysis import (
    template_analysis_proposal,
    template_analysis_response,
    template_target,
)

pytestmark = pytest.mark.usefixtures("stub_template_reflection")


POSITION = PositionValues(job_title="Platform Lead", hiring_company="Example Hiring")


class StubExecutor:
    def __init__(
        self,
        respond: Callable[[ModelRequest], ModelResponse] = template_analysis_response,
    ) -> None:
        self.requests: list[ModelRequest] = []
        self.respond = respond

    async def execute(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.respond(request)


def _with_proposal(
    change: Callable[[Proposal, ModelRequest], Proposal],
) -> StubExecutor:
    def respond(request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            output_json=change(
                template_analysis_proposal(request), request
            ).model_dump_json()
        )

    return StubExecutor(respond)


def _result(*, v2: bool = True) -> ExtractionResult:
    source = Path(__file__).parent / "fixtures" / "v2-result.json"
    result = ExtractionResult.model_validate_json(source.read_bytes())
    if not v2:
        del result.root.fields["professional_membership"]
        del result.root.fields["location"]
    return result


def _value(value: str) -> SupportedValue:
    return SupportedValue(
        value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
    )


def _save(document: WordDocument) -> bytes:
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _part(docx_bytes: bytes, path: str) -> bytes:
    with ZipFile(BytesIO(docx_bytes)) as archive:
        return archive.read(path)


async def test_v2_formats_split_runs_and_protects_comments() -> None:
    source = template_bytes("v2")
    executor = StubExecutor()
    review = await analyze_template(source, executor=executor)
    mapping = review.mapping
    assert len(executor.requests) == 1
    assert not executor.requests[0].images
    assert review.issues == ()

    request = build_extraction_request("template-v2", mapping)
    assert request.template_version_id == "template-v2"
    assert [field.id for field in request.fields] == [
        "candidate_name",
        "professional_membership",
        "location",
    ]
    assert request.groups[0].id == "employment"
    assert [field.id for field in request.groups[0].groups[0].fields] == [
        "title",
        "dates",
    ]
    summary = describe_mapping(source, review)
    assert summary.candidate_name_field_id == "candidate_name"
    assert summary.fields[-1].can_remove_line
    assert summary.groups[0].groups[0].group_id == "roles"
    assert any(
        region.context.endswith("Comments / [Add your assessment in Word]")
        for region in summary.protected_regions
    )

    result = _result()
    rendered = render_report(source, mapping, POSITION, result)
    assert rendered.candidate_name == "Alex Example"
    doc = Document(BytesIO(rendered.docx_bytes))
    original = Document(BytesIO(source))
    assert [p.text for p in doc.paragraphs] == [
        "Candidate report",
        "Candidate: Alex Example",
        "Assignment: Platform Lead",
        "Confidential for Example Hiring.",
        "Career",
        "Employer\tExample Systems",
        "Role\tEngineer — 2021–Present",
        "Role\tLead Engineer — Mar 2023–Present",
        "Membership: Synthetic Engineering Guild",
        "Comments",
        "[Add your assessment in Word]",
    ]
    for path in ("word/header1.xml", "word/footer1.xml", "word/styles.xml"):
        assert _part(source, path) == _part(rendered.docx_bytes, path)
    assert doc._element.body.sectPr.xml == original._element.body.sectPr.xml
    assert doc.paragraphs[0]._p.xml == original.paragraphs[0]._p.xml
    for role in doc.paragraphs[6:8]:
        assert role._p.pPr.xml == original.paragraphs[6]._p.pPr.xml
        assert role.runs[0]._r.find(qn("w:tab")) is not None
    original_membership = original.paragraphs[7]
    membership = doc.paragraphs[8]
    assert membership.runs[0]._r.xml == original_membership.runs[0]._r.xml
    assert membership.runs[1].bold and membership.runs[1].font.name == "Calibri"
    assert membership.runs[2].italic and membership.runs[2].text == ""
    assert doc.paragraphs[-1]._p.xml == original.paragraphs[-1]._p.xml


async def test_missing_values_follow_the_same_mapping_across_positions() -> None:
    source = template_bytes("v2")
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    result = _result()
    result.root.fields["professional_membership"] = None
    original = Document(BytesIO(source))
    for position in (
        POSITION,
        PositionValues(job_title="Architect", hiring_company="Another Company"),
    ):
        rendered = render_report(source, mapping, position, result)
        output = Document(BytesIO(rendered.docx_bytes))
        lines = [paragraph.text for paragraph in output.paragraphs]
        assert not any(line.startswith("Membership:") for line in lines)
        assert not any(line.startswith("Location:") for line in lines)
        assert f"Assignment: {position.job_title}" in lines
        assert output.paragraphs[-1]._p.xml == original.paragraphs[-1]._p.xml


async def test_missing_field_preserves_protected_text_on_its_line() -> None:
    source = template_bytes("v2")
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    membership = next(f for f in mapping.fields if f.id == "professional_membership")
    assert isinstance(membership.target, TextTarget)
    label = membership.target.model_copy(
        update={"start": 0, "end": membership.target.start}
    )
    mapping = mapping.model_copy(
        update={
            "protected_regions": (
                *mapping.protected_regions,
                ProtectedRegion(kind="fixed_text", region=label),
            ),
        }
    )
    result = _result()
    result.root.fields.pop(membership.id)
    rendered = render_report(source, mapping, POSITION, result)
    output = Document(BytesIO(rendered.docx_bytes))
    assert "Membership: " in [p.text for p in output.paragraphs]


@pytest.mark.parametrize("variant", ["v1", "v1-table"])
async def test_multiple_employers_keep_roles_and_prototype_properties(
    variant: Literal["v1", "v1-table", "v2"],
) -> None:
    source = template_bytes(variant)
    original = Document(BytesIO(source))
    paragraph_id = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"
    original.paragraphs[0]._p.set(paragraph_id, "00000001")
    if variant == "v1-table":
        original.tables[0].cell(1, 1).paragraphs[0]._p.set(paragraph_id, "00000002")
        row_properties = original.tables[0].rows[1]._tr.get_or_add_trPr()
        row_properties.append(OxmlElement("w:cantSplit"))
        original.tables[0].rows[1].cells[1].width = 123456
    else:
        original.paragraphs[6]._p.set(paragraph_id, "00000002")
    source = _save(original)
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    result = _result(v2=False)
    employment = result.root.groups["employment"][0]
    result.root.groups["employment"] = (
        employment,
        ResultItem(
            fields={"employer": _value("Synthetic Studio")},
            groups={
                "roles": (ResultItem(fields={"title": _value("Architect")}, groups={}),)
            },
        ),
        ResultItem(fields={"employer": _value("Independent")}, groups={}),
    )
    rendered = render_report(source, mapping, POSITION, result)
    output = Document(BytesIO(rendered.docx_bytes))
    expected = [
        "Employer\tExample Systems",
        "Role\tEngineer — 2021–Present",
        "Role\tLead Engineer — Mar 2023–Present",
        "Employer\tSynthetic Studio",
        "Role\tArchitect — ",
        "Employer\tIndependent",
    ]
    if variant == "v1-table":
        rows = output.tables[0].rows
        assert ["\t".join(cell.text for cell in row.cells) for row in rows] == expected
        for row in (rows[1], rows[2], rows[4]):
            assert row._tr.trPr.xml == original.tables[0].rows[1]._tr.trPr.xml
            assert (
                row.cells[1]._tc.tcPr.xml
                == original.tables[0].rows[1].cells[1]._tc.tcPr.xml
            )
    else:
        assert [p.text for p in output.paragraphs[5:-2]] == expected
    ids = [
        node.get(paragraph_id)
        for node in output._element.iter(qn("w:p"))
        if paragraph_id in node.attrib
    ]
    assert len(ids) == len(set(ids)) == 4
    assert output.paragraphs[0]._p.get(paragraph_id) == "00000001"
    assert output.paragraphs[-2].text == "Comments"
    assert output.paragraphs[-1]._p.xml == original.paragraphs[-1]._p.xml


@pytest.mark.parametrize("variant", ["v2", "v1-table"])
async def test_partial_report_drops_the_empty_career_prototype(
    variant: Literal["v1", "v1-table", "v2"],
) -> None:
    source = template_bytes(variant)
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    partial = ExtractionResult(is_cv=True, root=ResultItem(fields={}, groups={}))
    rendered = render_report(source, mapping, POSITION, partial)
    assert rendered.candidate_name is None
    output = Document(BytesIO(rendered.docx_bytes))
    lines = [p.text for p in output.paragraphs]
    assert "Assignment: Platform Lead" in lines
    assert "Confidential for Example Hiring." in lines
    assert not any(line.startswith("Candidate:") for line in lines)
    assert not any(line.startswith(("Employer", "Role", "Location")) for line in lines)
    if variant == "v2":
        assert not any(line.startswith("Membership:") for line in lines)
    else:
        assert not output.tables[0].rows


async def test_ambiguous_mapping_selection_renders_only_the_chosen_location() -> None:
    source = template_bytes("v2-ambiguous")

    def reverse_choice_order(proposal: Proposal, _request: ModelRequest) -> Proposal:
        field = proposal.fields[3]
        membership = field.model_copy(update={"candidates": field.candidates[::-1]})
        return proposal.model_copy(
            update={"fields": (*proposal.fields[:3], membership, proposal.fields[4])}
        )

    executor = _with_proposal(reverse_choice_order)
    review = await analyze_inventory(Package(source), executor=executor)
    (issue,) = (issue for issue in review.issues if issue.severity == "blocking")
    assert issue.code == "ambiguous_target"
    assert issue.field_id == "professional_membership"
    assert [(choice.id, choice.context) for choice in issue.choices] == [
        ("choice-1", "Qualifications / Membership"),
        ("choice-2", "Career summary / Membership"),
    ]
    assert describe_mapping(source, review).fields[3].target_context is None
    with pytest.raises(MappingValidationError):
        validate_approved_mapping(source, review.mapping)
    with pytest.raises(InvalidMappingChoice):
        select_mapping_target(
            source, review, field_id="candidate_name", choice_id="choice-1"
        )
    with pytest.raises(MappingValidationError):
        select_mapping_target(
            template_bytes("v2"), review, field_id=issue.field_id, choice_id="choice-1"
        )

    resolved = select_mapping_target(
        source, review, field_id=issue.field_id, choice_id="choice-1"
    )
    assert len(executor.requests) == 1
    assert not any(issue.severity == "blocking" for issue in resolved.issues)
    assert (
        describe_mapping(source, resolved).fields[3].target_context
        == "Qualifications / Membership"
    )
    validate_approved_mapping(source, resolved.mapping)
    artifact = render_report(source, resolved.mapping, POSITION, _result())
    lines = [p.text for p in Document(BytesIO(artifact.docx_bytes)).paragraphs]
    assert [line for line in lines if line.startswith("Membership")] == [
        "Membership: Synthetic Engineering Guild",
        "Membership: [MEMBERSHIP]",
    ]


async def test_unsupported_target_opens_but_blocks_confirmation() -> None:
    source = template_bytes("v2-unsupported")
    validate_docx_upload(source)
    review = await analyze_template(source, executor=StubExecutor())
    (issue,) = (issue for issue in review.issues if issue.severity == "blocking")
    assert issue.code == "unsupported_structure"
    assert issue.field_id == "membership"
    assert issue.location is not None and "text box" in issue.location
    assert not issue.choices
    with pytest.raises(MappingValidationError):
        validate_approved_mapping(source, review.mapping)
    with pytest.raises(UploadFormatError, match="invalid_docx"):
        validate_docx_upload(b"broken")


async def test_digest_and_overlapping_targets_block_approval() -> None:
    source = template_bytes("v2")

    def overlap(proposal: Proposal, _request: ModelRequest) -> Proposal:
        field = proposal.fields[3].model_copy(
            update={"candidates": proposal.fields[0].candidates}
        )
        return proposal.model_copy(
            update={"fields": (*proposal.fields[:3], field, proposal.fields[4])}
        )

    review = await analyze_inventory(Package(source), executor=_with_proposal(overlap))
    assert {
        (issue.field_id, issue.code)
        for issue in review.issues
        if issue.severity == "blocking"
    } == {
        ("candidate_name", "overlapping_targets"),
        ("professional_membership", "overlapping_targets"),
    }
    valid = (await analyze_template(source, executor=StubExecutor())).mapping
    invalid = valid.model_copy(
        update={
            "fields": (
                *valid.fields[:3],
                valid.fields[3].model_copy(update={"target": valid.fields[0].target}),
                valid.fields[4],
            )
        }
    )
    with pytest.raises(MappingValidationError, match="overlaps"):
        validate_approved_mapping(source, invalid)
    with pytest.raises(MappingValidationError, match="different Word package"):
        validate_approved_mapping(template_bytes("v1"), valid)


async def test_only_safe_alternatives_are_offered() -> None:
    source = template_bytes("v2-ambiguous")

    def add_invalid(proposal: Proposal, _request: ModelRequest) -> Proposal:
        field = proposal.fields[3]
        first = field.candidates[0]
        paragraph, _, end = proposal.groups[0].fields[0].candidates[0].target
        tab_spanning = (paragraph, 0, end)
        paragraph, start, _ = first.target
        invalid = ProposedTarget(target=(paragraph, start, 999))
        membership = field.model_copy(
            update={
                "candidates": (
                    invalid,
                    *proposal.fields[0].candidates,
                    ProposedTarget(target=tab_spanning, removable_block=None),
                    *field.candidates,
                    first,
                )
            }
        )
        return proposal.model_copy(
            update={"fields": (*proposal.fields[:3], membership, proposal.fields[4])}
        )

    review = await analyze_inventory(
        Package(source), executor=_with_proposal(add_invalid)
    )
    (issue,) = (issue for issue in review.issues if issue.severity == "blocking")
    assert [choice.context for choice in issue.choices] == [
        "Qualifications / Membership",
        "Career summary / Membership",
    ]


async def test_model_locations_resolve_to_the_original_word_paths() -> None:
    def respond(request: ModelRequest) -> ModelResponse:
        paragraphs = json.loads(request.input_text)["paragraphs"]
        paragraph = next(row for row in paragraphs if "[NAME]" in row["text"])
        start = paragraph["text"].index("[NAME]")
        return ModelResponse(
            output_json=json.dumps(
                {
                    "fields": [
                        {
                            "id": "candidate_name",
                            "label": "Candidate",
                            "description": "Full name",
                            "candidates": [
                                {
                                    "target": [
                                        paragraph["id"],
                                        start,
                                        start + len("[NAME]"),
                                    ],
                                }
                            ],
                        }
                    ],
                    "groups": [],
                    "protected_regions": [],
                    "candidate_name_field_id": "candidate_name",
                }
            )
        )

    source = template_bytes()
    review = await analyze_inventory(Package(source), executor=StubExecutor(respond))
    (field,) = review.mapping.fields
    assert field.target is not None
    assert field.target.paragraph.part == "word/document.xml"
    assert field.target.paragraph.children == (0, 1)
    assert (
        describe_mapping(source, review).fields[0].target_context
        == "Candidate report / Candidate"
    )


async def test_invalid_model_payload_is_a_failed_analysis() -> None:
    stub = StubExecutor(lambda _: ModelResponse(output_json='{"fields": "not a list"}'))
    with pytest.raises(MappingValidationError) as raised:
        await analyze_template(template_bytes(), executor=stub)
    assert "not a list" not in str(raised.value)
    assert isinstance(raised.value.__context__, ValidationError)


async def test_renderer_rejects_non_cv_with_supported_values() -> None:
    source = template_bytes("v2")
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    result = ExtractionResult(is_cv=False, root=_result().root)
    with pytest.raises(RenderError, match="requires a verified CV"):
        render_report(source, mapping, POSITION, result)


async def test_renderer_rejects_wrong_scopes_and_empty_items() -> None:
    source = template_bytes("v2")
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    for field_id in ("employer", "assignment_title", "invented"):
        result = _result()
        result.root.fields[field_id] = None
        with pytest.raises(RenderError, match="outside their mapped scope") as error:
            render_report(source, mapping, POSITION, result)
        assert error.value.code == "report_field_scope"

    result = _result()
    result.root.groups["employment"] = (ResultItem(fields={}, groups={}),)
    with pytest.raises(RenderError, match="empty repeat item") as error:
        render_report(source, mapping, POSITION, result)
    assert error.value.code == "report_empty_record"


async def test_word_text_is_literal_and_preserves_surrounding_formatting() -> None:
    source = template_bytes("v2")
    mapping = (await analyze_template(source, executor=StubExecutor())).mapping
    result = _result()
    value = "  A & B <Research> ${example} 🧪  "
    result.root.fields["professional_membership"] = _value(value)
    rendered = render_report(source, mapping, POSITION, result)
    output = Document(BytesIO(rendered.docx_bytes))
    membership = next(p for p in output.paragraphs if p.text.startswith("Membership:"))
    assert membership.text == "Membership: " + value
    assert membership.runs[1]._r.find(qn("w:t")).get(qn("xml:space")) == "preserve"
    assert b"&lt;Research&gt;" in _part(rendered.docx_bytes, "word/document.xml")


@pytest.mark.parametrize("invalid", ["tab", "field-code", "revision", "merged-row"])
async def test_unsupported_word_structures_block_approval(
    invalid: Literal["tab", "field-code", "revision", "merged-row"],
) -> None:
    variant = "v1-table" if invalid == "merged-row" else "v2"
    doc = Document(BytesIO(template_bytes(variant)))
    if invalid == "merged-row":
        doc.tables[0].cell(1, 0).merge(doc.tables[0].cell(1, 1))
    else:
        membership = doc.paragraphs[7]
        first, last = membership.runs[1:]
        if invalid == "tab":
            first.add_tab()
        elif invalid == "field-code":
            begin = OxmlElement("w:fldChar")
            begin.set(qn("w:fldCharType"), "begin")
            first._r.insert(1, begin)
            end = OxmlElement("w:fldChar")
            end.set(qn("w:fldCharType"), "end")
            last._r.append(end)
        else:
            revision = OxmlElement("w:ins")
            revision.set(qn("w:id"), "1")
            first._r.addprevious(revision)
            revision.extend((first._r, last._r))
    source = _save(doc)
    review = await analyze_template(source, executor=StubExecutor())
    assert any(
        issue.code == "unsupported_structure"
        and (
            issue.group_id == "roles"
            if invalid == "merged-row"
            else issue.field_id == "membership"
        )
        for issue in review.issues
    )
    with pytest.raises(MappingValidationError):
        validate_approved_mapping(source, review.mapping)


async def test_nested_missing_value_removes_only_the_mapped_line() -> None:
    doc = Document(BytesIO(template_bytes("v1-table")))
    doc.tables[0].cell(1, 1).add_paragraph("Level: [LEVEL]")
    source = _save(doc)

    def add_level(proposal: Proposal, request: ModelRequest) -> Proposal:
        employer = proposal.groups[0]
        role = employer.groups[0]
        title = role.fields[0]
        level = ProposedField(
            id="level",
            label="Level",
            description="The level stated for this role",
            source=title.source,
            candidates=(template_target(request, "[LEVEL]", removable=True),),
        )
        role = role.model_copy(update={"fields": (*role.fields, level)})
        employer = employer.model_copy(update={"groups": (role,)})
        return proposal.model_copy(update={"groups": (employer,)})

    mapping = (
        await analyze_inventory(Package(source), executor=_with_proposal(add_level))
    ).mapping
    result = _result(v2=False)
    result.root.groups["employment"][0].groups["roles"][0].fields["level"] = _value(
        "Senior"
    )
    employment = result.root.groups["employment"][0]
    employment.groups["roles"] += (
        ResultItem(fields={"level": _value("Junior")}, groups={}),
    )
    rendered = render_report(source, mapping, POSITION, result)
    rows = Document(BytesIO(rendered.docx_bytes)).tables[0].rows
    assert [p.text for p in rows[3].cells[1].paragraphs] == ["Level: Junior"]
    assert rows[1].cells[1].paragraphs[-1].text == "Level: Senior"
    assert [p.text for p in rows[2].cells[1].paragraphs] == [
        "Lead Engineer — Mar 2023–Present",
    ]


async def test_position_target_in_header_preserves_other_parts() -> None:
    doc = Document(BytesIO(template_bytes("v1")))
    header = doc.sections[0].header.paragraphs[0]
    header.add_run(" [CLIENT]").bold = True
    source = _save(doc)

    def add_header_field(proposal: Proposal, request: ModelRequest) -> Proposal:
        field = ProposedField(
            id="header_client",
            label="Header client",
            description="Hiring company in the header",
            source=PositionSource(kind="position", key="hiring_company"),
            candidates=(template_target(request, "[CLIENT]"),),
        )
        return proposal.model_copy(update={"fields": (*proposal.fields, field)})

    review = await analyze_inventory(
        Package(source), executor=_with_proposal(add_header_field)
    )
    rendered = render_report(source, review.mapping, POSITION, _result(v2=False))
    header = Document(BytesIO(rendered.docx_bytes)).sections[0].header.paragraphs[0]
    assert header.text == "Fabrikam Search Example Hiring"
    assert header.runs[1].bold
    assert _part(source, "word/footer1.xml") == _part(
        rendered.docx_bytes, "word/footer1.xml"
    )


async def test_selection_recomputes_other_ambiguous_fields() -> None:
    source = template_bytes("v2-ambiguous")

    def add_field_with_shared_choices(
        proposal: Proposal, _request: ModelRequest
    ) -> Proposal:
        membership = proposal.fields[3]
        other = membership.model_copy(update={"id": "other_membership"})
        return proposal.model_copy(update={"fields": (*proposal.fields, other)})

    review = await analyze_inventory(
        Package(source), executor=_with_proposal(add_field_with_shared_choices)
    )
    membership, other = (
        issue for issue in review.issues if issue.code == "ambiguous_target"
    )
    assert {choice.id for choice in membership.choices}.isdisjoint(
        choice.id for choice in other.choices
    )
    with pytest.raises(InvalidMappingChoice):
        select_mapping_target(
            source,
            review,
            field_id="professional_membership",
            choice_id=other.choices[0].id,
        )
    selected = select_mapping_target(
        source,
        review,
        field_id="professional_membership",
        choice_id=membership.choices[0].id,
    )
    validate_approved_mapping(source, selected.mapping)
    assert not any(issue.code == "ambiguous_target" for issue in selected.issues)
    assert (
        describe_mapping(source, selected).fields[-1].target_context
        == "Career summary / Membership"
    )
