from hashlib import sha256
from io import BytesIO

from docx import Document
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    Field,
    MappingIssue,
    MappingReview,
    ProtectedRegion,
    RepeatGroup,
    TargetChoice,
    TemplateMapping,
    TextTarget,
)
from fabrikam.docx.draft_tools import DraftTools
from fabrikam.docx.mapping import (
    KEEP_FIXED_CHOICE,
    MappingCheck,
    validate_approved_mapping,
)
from fabrikam.docx.package import Package


def document(*lines: str) -> tuple[bytes, list[TextTarget]]:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = BytesIO()
    doc.save(buf)
    source = buf.getvalue()
    paragraphs = list(Package(source).paragraphs.values())
    return source, [
        TextTarget(kind="text", paragraph=p.path, start=0, end=len(p.text))
        for p in paragraphs
        if p.text
    ]


def block(target: TextTarget, count: int = 1) -> BlockTarget:
    children = target.paragraph.children
    return BlockTarget(
        kind="block",
        container=target.paragraph.model_copy(update={"children": children[:-1]}),
        start=children[-1],
        end=children[-1] + count,
    )


def field(id_: str, target: TextTarget, *, accepted: bool = False) -> Field:
    return Field(
        id=id_,
        label=id_,
        description=id_,
        source=CVSource(kind="cv"),
        target=target if accepted else None,
        required_target=target,
        removable_block=None,
    )


def unresolved(f: Field, group: RepeatGroup | None = None) -> MappingIssue:
    assert isinstance(f.required_target, TextTarget)
    return MappingIssue(
        code="fixed_or_editable",
        message="Confirm this sample.",
        severity="blocking",
        field_id=f.id,
        group_id=group.id if group else None,
        location=f.label,
        choices=(
            TargetChoice(
                id=KEEP_FIXED_CHOICE,
                target=f.required_target,
                context=f.label,
                removable_block=None,
            ),
        ),
    )


def mapping(
    doc: bytes, fields: tuple[Field, ...], groups: tuple[RepeatGroup, ...] = ()
) -> TemplateMapping:
    return TemplateMapping(
        docx_sha256=sha256(doc).hexdigest(),
        fields=fields,
        groups=groups,
        protected_regions=(),
        candidate_name_field_id=None,
    )


def test_expand_repeat_restores_choices_and_preserves_accepted_values() -> None:
    doc, (employer, role, note) = document("Company", "Role", "Department")
    assigned = field("role", role, accepted=True)
    f = field("note", note)
    child = RepeatGroup(id="roles", block=block(role, 2), fields=(), groups=())
    parent = RepeatGroup(
        id="employers", block=block(employer), fields=(), groups=(child,)
    )
    m = mapping(doc, (assigned, f), (parent,))
    issues = MappingCheck(Package(doc), m).structure_issues()
    tools = DraftTools(doc, MappingReview(mapping=m, issues=(*issues, unresolved(f))))
    status = tools.status()
    assert status["blocker_count"] == 2
    assert status["next_action"] == {
        "name": "expand_repeat",
        "arguments": {"parent_id": "employers", "child_id": "roles"},
    }
    assert tools.apply("inspect_blocker", {"field_id": "note"})["choices"] == []

    result = tools.apply(
        "expand_repeat", {"parent_id": "employers", "child_id": "roles"}
    )
    assert result == {"ok": True, "blocker_count": 1}
    repaired = tools.review.mapping.groups[0]
    assert repaired.block == block(employer, 3)
    assert repaired.groups[0].fields == (assigned, f)
    assert tools.review.mapping.fields == ()
    assert [
        (i.field_id, i.group_id)
        for i in tools.review.issues
        if i.severity == "blocking"
    ] == [("note", "roles")]
    assert len(tools.apply("inspect_blocker", {"field_id": "note"})["choices"]) == 2


def test_reject_expansion_over_sibling_without_mutation() -> None:
    doc, (first, second, third) = document("Employer", "Unrelated record", "Role")
    child = RepeatGroup(id="roles", block=block(third), fields=(), groups=())
    parent = RepeatGroup(id="employers", block=block(first), fields=(), groups=(child,))
    sibling = RepeatGroup(id="others", block=block(second), fields=(), groups=())
    m = mapping(doc, (), (parent, sibling))
    review = MappingReview(
        mapping=m, issues=tuple(MappingCheck(Package(doc), m).structure_issues())
    )
    tools = DraftTools(doc, review)
    assert (
        tools.apply("expand_repeat", {"parent_id": "employers", "child_id": "roles"})[
            "ok"
        ]
        is False
    )
    assert tools.review == review
    assert "next_action" not in tools.status()


def test_retain_shared_line_makes_year_editable_without_moving_employer() -> None:
    doc, (line,) = document("YYYY Employer")
    year = field("year", line.model_copy(update={"end": 4}))
    employer = field(
        "employer", line.model_copy(update={"start": 5}), accepted=True
    ).model_copy(update={"removable_block": block(line)})
    m = mapping(doc, (year, employer))
    tools = DraftTools(doc, MappingReview(mapping=m, issues=(unresolved(year),)))
    info = tools.apply("inspect_blocker", {"field_id": "year"})
    assert info["choices"] == []
    assert info["conflicting_removal_fields"] == ["employer"]
    assert tools.status()["next_action"] == {
        "name": "retain_shared_line",
        "arguments": {"field_id": "employer", "blocked_field_id": "year"},
    }
    assert tools.apply(
        "retain_shared_line", {"field_id": "employer", "blocked_field_id": "year"}
    )["ok"]
    info = tools.apply("inspect_blocker", {"field_id": "year"})
    fill = next(c for c in info["choices"] if c["action"] == "fill")
    assert (
        tools.apply(
            "choose_field", {"field_id": "year", "choice_id": fill["choice_id"]}
        )["blocker_count"]
        == 0
    )
    y, e = tools.review.mapping.fields
    assert y.target == year.required_target and e.target == employer.target
    assert e.removable_block is None
    validate_approved_mapping(doc, tools.review.mapping)


def test_choice_handles_survive_unrelated_changes_and_reload() -> None:
    doc, (a, b) = document("Alpha", "Beta")
    first, second = field("first", a), field("second", b)
    review = MappingReview(
        mapping=mapping(doc, (first, second)),
        issues=(unresolved(first), unresolved(second)),
    )
    tools = DraftTools(doc, review)
    choices = {}
    for name in ("first", "second"):
        info = tools.apply("inspect_blocker", {"field_id": name})
        choices[name] = next(
            x["choice_id"] for x in info["choices"] if x["action"] == "keep_fixed"
        )
    assert not tools.apply(
        "choose_field", {"field_id": "first", "choice_id": choices["second"]}
    )["ok"]
    assert tools.review == review
    assert (
        tools.apply(
            "choose_field", {"field_id": "first", "choice_id": choices["first"]}
        )["blocker_count"]
        == 1
    )
    tools = DraftTools(
        doc, MappingReview.model_validate_json(tools.review.model_dump_json())
    )
    assert (
        tools.apply(
            "choose_field", {"field_id": "second", "choice_id": choices["second"]}
        )["blocker_count"]
        == 0
    )
    assert {
        r.region.model_dump_json() for r in tools.review.mapping.protected_regions
    } == {a.model_dump_json(), b.model_dump_json()}
    assert not tools.apply("draft_status", {"offset": -1})["ok"]
    assert not tools.apply(
        "choose_field", {"field_id": "first", "choice_id": choices["first"]}
    )["ok"]


def test_inspect_excludes_protected_comments_in_an_unresolved_draft() -> None:
    doc, (target,) = document("Confidential manager notes")
    f = field("protected_sample", target)
    region = ProtectedRegion(kind="comments", region=block(target))
    m = mapping(doc, (f,)).model_copy(update={"protected_regions": (region,)})
    review = MappingReview(mapping=m, issues=(unresolved(f),))
    tools = DraftTools(doc, review)
    assert tools.apply("inspect_blocker", {"field_id": f.id}) == {
        "ok": False,
        "error": "protected_location",
    }
    assert tools.review == review


def test_resolve_samples_applies_only_currently_offered_dispositions_atomically() -> (
    None
):
    doc, (a, b) = document("Education", "Acme")
    heading, employer = field("heading", a), field("employer", b)
    review = MappingReview(
        mapping=mapping(doc, (heading, employer)),
        issues=(unresolved(heading), unresolved(employer)),
    )
    tools = DraftTools(doc, review)
    status = tools.status()
    assert [
        (i["field_id"], i["sample"], i["dispositions"]) for i in status["blockers"]
    ] == [
        ("heading", "Education", ["fill_this_sample", "keep_fixed"]),
        ("employer", "Acme", ["fill_this_sample", "keep_fixed"]),
    ]
    keep = {"field_id": "heading", "disposition": "keep_fixed"}
    fill = {"field_id": "employer", "disposition": "fill_this_sample"}
    assert not tools.apply("resolve_samples", {"selections": [keep, keep]})["ok"]
    assert tools.review == review
    assert (
        tools.apply("resolve_samples", {"selections": [keep, fill]})["blocker_count"]
        == 0
    )
    assert tools.review.mapping.fields[0].target == employer.required_target
    assert tools.review.mapping.protected_regions[0].region == heading.required_target
    validate_approved_mapping(doc, tools.review.mapping)
