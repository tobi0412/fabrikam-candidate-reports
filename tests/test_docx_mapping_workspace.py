from hashlib import sha256
from io import BytesIO
from typing import Literal

import pytest
from docx import Document
from docx.document import Document as WordDocument
from fabrikam.contracts.render import RenderError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    Field,
    FieldTarget,
    InvalidMappingChoice,
    MappingIssue,
    MappingReview,
    MappingValidationError,
    PositionSource,
    ProtectedRegion,
    RepeatGroup,
    TargetChoice,
    TemplateMapping,
    TextTarget,
)
from fabrikam.docx import (
    editable_targets,
    render_mapping_preview,
    select_mapping_target,
    validate_approved_mapping,
)
from fabrikam.docx.mapping import Placement, make_review
from fabrikam.docx.package import Package


def _package(document: WordDocument) -> Package:
    output = BytesIO()
    document.save(output)
    return Package(output.getvalue())


def _text(package: Package, value: str) -> TextTarget:
    paragraph = next(para for para in package.paragraphs.values() if value in para.text)
    start = paragraph.text.index(value)
    return TextTarget(
        kind="text", paragraph=paragraph.path, start=start, end=start + len(value)
    )


def _field(
    id_: str,
    source: Literal["cv", "position"] = "cv",
    *,
    required_target: FieldTarget | None = None,
) -> Field:
    return Field(
        id=id_,
        label=id_.replace("_", " ").capitalize(),
        description=f"Supplies {id_}",
        source=(
            CVSource(kind="cv")
            if source == "cv"
            else PositionSource(kind="position", key="job_title")
        ),
        target=None,
        removable_block=None,
        required_target=required_target,
    )


def _choices(
    package: Package, review: MappingReview, field_id: str
) -> tuple[TargetChoice, ...]:
    return next(
        (
            item.choices
            for item in editable_targets(package.original, review)
            if item.field_id == field_id
        ),
        (),
    )


def _select(
    package: Package, review: MappingReview, field_id: str, label: str
) -> MappingReview:
    choice = next(
        c for c in _choices(package, review, field_id) if c.context.endswith(label)
    )
    return select_mapping_target(
        package.original, review, field_id=field_id, choice_id=choice.id
    )


@pytest.fixture
def duplicate_review() -> tuple[Package, MappingReview]:
    document = Document()
    document.add_heading("Profile", level=1)
    document.add_paragraph("Candidate: [NAME]")
    document.add_paragraph("Assignment:").add_run().add_tab()
    document.add_paragraph("Sector: [SECTOR]")
    document.add_paragraph("Policy: [FIXED]")
    document.add_heading("History", level=1)
    document.add_paragraph("Employer: [EMPLOYER]")
    document.add_paragraph("Title: [TITLE]")
    document.add_paragraph("Earlier title: [ALTERNATE]")
    document.add_heading("Comments", level=1)
    document.add_paragraph("Authored notes: [COMMENT]").runs[0].italic = True
    package = _package(document)

    def block(first: str, last: str) -> BlockTarget:
        a, b = _text(package, first).paragraph, _text(package, last).paragraph
        return BlockTarget(
            kind="block",
            container=a.model_copy(update={"children": a.children[:-1]}),
            start=a.children[-1],
            end=b.children[-1] + 1,
        )

    mapping = TemplateMapping(
        docx_sha256=sha256(package.original).hexdigest(),
        fields=(
            _field("candidate_name"),
            _field("assignment", "position"),
            _field("sector"),
        ),
        groups=(
            RepeatGroup(
                id="employment",
                block=block("[EMPLOYER]", "[ALTERNATE]"),
                fields=(_field("employer"),),
                groups=(
                    RepeatGroup(
                        id="roles",
                        block=block("[TITLE]", "[ALTERNATE]"),
                        fields=(_field("role_title"),),
                        groups=(),
                    ),
                ),
            ),
        ),
        protected_regions=(
            ProtectedRegion(kind="fixed_text", region=_text(package, "[FIXED]")),
        ),
        candidate_name_field_id="candidate_name",
    )
    proposals = {
        id_: (Placement(_text(package, value), None),)
        for id_, value in (
            ("candidate_name", "[NAME]"),
            ("assignment", "[NAME]"),
            ("sector", "[SECTOR]"),
            ("employer", "[EMPLOYER]"),
            ("role_title", "[TITLE]"),
        )
    }
    return package, make_review(package, mapping, proposals)


def test_duplicate_correction_and_real_preview(
    duplicate_review: tuple[Package, MappingReview],
) -> None:
    package, review = duplicate_review
    assert {
        issue.field_id for issue in review.issues if issue.code == "overlapping_targets"
    } == {"candidate_name", "assignment"}
    with pytest.raises(MappingValidationError, match="blocking"):
        render_mapping_preview(package.original, review)

    assert [c.context for c in _choices(package, review, "assignment")] == [
        "Profile / Candidate",
        "Profile / Assignment",
    ]
    persisted = MappingReview.model_validate_json(review.model_dump_json())
    assert editable_targets(package.original, persisted) == editable_targets(
        package.original, review
    )
    previous = _choices(package, review, "assignment")[-1].id
    saved = _select(package, review, "candidate_name", "Candidate")
    assert {i.field_id for i in saved.issues if i.severity == "blocking"} == {
        "assignment"
    }
    with pytest.raises(MappingValidationError, match="unresolved"):
        validate_approved_mapping(package.original, saved.mapping)
    with pytest.raises(InvalidMappingChoice):
        select_mapping_target(
            package.original, saved, field_id="assignment", choice_id=previous
        )
    saved = _select(package, saved, "assignment", "Assignment")
    assert saved.mapping.fields[2] == review.mapping.fields[2]

    (choice,) = _choices(package, saved, "role_title")
    assert choice.context == "Employment / Roles / History / Earlier title"
    saved = _select(package, saved, "role_title", "Earlier title")
    assert saved.mapping.groups[0].fields == review.mapping.groups[0].fields
    validate_approved_mapping(package.original, saved.mapping)

    original = Document(BytesIO(package.original))
    preview = Document(BytesIO(render_mapping_preview(package.original, saved)))
    assert [p.text for p in preview.paragraphs] == [
        "Profile",
        "Candidate: Sample Candidate",
        "Assignment:\tSample Job Title",
        "Sector: Sample Sector",
        "Policy: [FIXED]",
        "History",
        "Employer: Sample Employer 1",
        "Title: [TITLE]",
        "Earlier title: Sample Role title 1",
        "Employer: Sample Employer 2",
        "Title: [TITLE]",
        "Earlier title: Sample Role title 2",
        "Comments",
        "Authored notes: [COMMENT]",
    ]
    assert [p._p.xml for p in preview.paragraphs[-2:]] == [
        p._p.xml for p in original.paragraphs[-2:]
    ]
    with pytest.raises(RenderError):
        render_mapping_preview(_package(Document()).original, saved)


def test_saved_forged_choices_and_cross_field_ids_are_rejected(
    duplicate_review: tuple[Package, MappingReview],
) -> None:
    package, review = duplicate_review
    candidate_choice = _choices(package, review, "candidate_name")[0]
    with pytest.raises(InvalidMappingChoice):
        select_mapping_target(
            package.original,
            review,
            field_id="assignment",
            choice_id=candidate_choice.id,
        )

    for marker in ("[FIXED]", "[COMMENT]", "[ALTERNATE]", "[SECTOR]"):
        issue = next(
            issue for issue in review.issues if issue.field_id == "candidate_name"
        )
        forged = TargetChoice(
            id="forged",
            context="Forged",
            target=_text(package, marker),
            removable_block=None,
        )
        with_choice = issue.model_copy(update={"choices": (forged,)})
        malformed = review.model_copy(
            update={
                "issues": tuple(
                    with_choice if item == issue else item for item in review.issues
                )
            }
        )
        with pytest.raises(InvalidMappingChoice):
            select_mapping_target(
                package.original,
                malformed,
                field_id="candidate_name",
                choice_id=forged.id,
            )


def test_pinned_slot_survives_unrelated_edit_and_final_validation() -> None:
    document = Document()
    document.add_paragraph("Department: Engineering")
    document.add_paragraph("Office: Stockholm")
    document.add_paragraph("Site: Ottawa")
    package = _package(document)
    department = _text(package, "Engineering")
    office = _text(package, "Stockholm")
    mapping = TemplateMapping(
        docx_sha256=sha256(package.original).hexdigest(),
        fields=(_field("department", required_target=department), _field("office")),
        groups=(),
        protected_regions=(),
        candidate_name_field_id=None,
    )
    review = make_review(package, mapping, {"office": (Placement(office, None),)})
    assert [c.target for c in _choices(package, review, "department")] == [department]
    assert [c.context for c in _choices(package, review, "office")] == ["Site"]

    blocker = MappingIssue(
        code="unsupported_structure",
        message="Some source location still requires Word review.",
        severity="blocking",
        field_id=None,
        group_id=None,
        location="Other section",
        choices=(),
    )
    with_blocker = review.model_copy(update={"issues": (*review.issues, blocker)})
    saved = _select(package, with_blocker, "office", "Site")
    assert blocker in saved.issues
    assert any(
        i.field_id == "department" and i.severity == "blocking" for i in saved.issues
    )
    saved = _select(package, saved, "department", "Department")
    assert [i for i in saved.issues if i.severity == "blocking"] == [blocker]
    with pytest.raises(MappingValidationError, match="blocking"):
        render_mapping_preview(package.original, saved)

    resolved = _select(package, review, "department", "Department")
    assert not _choices(package, resolved, "department")
    valid = resolved.mapping
    validate_approved_mapping(package.original, valid)
    moved = valid.fields[0].model_copy(update={"target": _text(package, "Ottawa")})
    with pytest.raises(MappingValidationError, match="original Word location"):
        validate_approved_mapping(
            package.original,
            valid.model_copy(update={"fields": (moved, valid.fields[1])}),
        )
