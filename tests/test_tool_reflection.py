import json
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.model import ModelRequest, ModelResponse, ModelToolCall
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    Field,
    MappingIssue,
    MappingReview,
    TemplateMapping,
    TextTarget,
)
from fabrikam.docx import validate_approved_mapping
from fabrikam.docx.package import Package
from fabrikam.docx.tool_reflection import run_tool_reflection
from pydantic import JsonValue


def source(*lines: str) -> tuple[bytes, MappingReview]:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    data = BytesIO()
    doc.save(data)
    docx = data.getvalue()
    review = MappingReview(
        mapping=TemplateMapping(
            docx_sha256=sha256(docx).hexdigest(),
            fields=(),
            groups=(),
            protected_regions=(),
            candidate_name_field_id=None,
        ),
        issues=(),
    )
    return docx, review


def call(name: str, **args: JsonValue) -> ModelResponse:
    return ModelResponse(
        tool_calls=(ModelToolCall(name=name, arguments=json.dumps(args)),)
    )


class Script:
    def __init__(self, *steps: Callable[[ModelRequest], ModelResponse]) -> None:
        self.steps = iter(steps)
        self.requests: list[ModelRequest] = []

    async def execute(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return next(self.steps)(request)


def add(quote: str, excerpt: int = 0) -> ModelResponse:
    return call(
        "add_fields",
        fields=[
            {
                "excerpt": excerpt,
                "quote": quote,
                "label": "employer",
                "description": "Employer name",
                "source": "cv",
            }
        ],
    )


async def test_model_edits_exact_quote_after_receiving_rejection() -> None:
    docx, review = source("Client: Société", "Comments", "Private content")

    def fix(request: ModelRequest) -> ModelResponse:
        payload = json.loads(request.input_text)
        assert (
            payload["last_results"][0]["result"]["fields"][0]["error"]
            == "quote_not_found_copy_exact_text"
        )
        assert "Private content" not in request.input_text
        return add("Société")

    script = Script(lambda _: add("Sociéte"), fix, lambda _: call("finish_review"))
    result = await run_tool_reflection(docx, review, script)
    (field,) = result.mapping.fields
    assert isinstance(field.target, TextTarget)
    assert (field.target.start, field.target.end) == (8, 15)
    validate_approved_mapping(docx, result.mapping)
    assert not review.mapping.fields
    for request in script.requests:
        assert {tool.name for tool in request.tools} == {"add_fields", "finish_review"}
        assert not request.images


async def test_drafting_note_is_marked_without_removing_its_label() -> None:
    docx, review = source("Profile (add a brief summary)")
    script = Script(
        lambda _: call(
            "add_fields",
            fields=[
                {"kind": "guidance", "excerpt": 0, "quote": " (add a brief summary)"}
            ],
        ),
        lambda _: call("finish_review"),
    )
    result = await run_tool_reflection(docx, review, script)
    (target,) = result.mapping.report_guidance
    assert (target.start, target.end) == (7, 29)
    validate_approved_mapping(docx, result.mapping)


@pytest.mark.parametrize(
    ("line", "quote", "reason"),
    [
        ("Acme Acme", "Acme", "quote_is_ambiguous"),
        ("FABRIKAM", "FABRIKAM", "overlapping_targets"),
    ],
)
async def test_invalid_or_protected_quotes_leave_draft_unchanged(
    line: str, quote: str, reason: str
) -> None:
    docx, review = source(line)

    def finish(request: ModelRequest) -> ModelResponse:
        assert (
            json.loads(request.input_text)["last_results"][0]["result"]["fields"][0][
                "error"
            ]
            == reason
        )
        return call("finish_review")

    assert (
        await run_tool_reflection(docx, review, Script(lambda _: add(quote), finish))
        == review
    )


async def test_cannot_claim_unresolved_fields_required_text() -> None:
    docx, review = source("Acme")
    p = next(iter(Package(docx).paragraphs.values()))
    field = Field(
        id="employer",
        label="Employer",
        description="Employer",
        source=CVSource(kind="cv"),
        target=None,
        removable_block=None,
        required_target=TextTarget(kind="text", paragraph=p.path, start=0, end=4),
    )
    pending = MappingIssue(
        code="target_not_found",
        severity="blocking",
        field_id=field.id,
        group_id=None,
        location="Acme",
        choices=(),
        message="Select this sample.",
    )
    review = review.model_copy(
        update={
            "mapping": review.mapping.model_copy(update={"fields": (field,)}),
            "issues": (pending,),
        }
    )

    def finish(request: ModelRequest) -> ModelResponse:
        assert (
            json.loads(request.input_text)["last_results"][0]["result"]["fields"][0][
                "error"
            ]
            == "overlapping_targets"
        )
        return call("finish_review")

    assert (
        await run_tool_reflection(docx, review, Script(lambda _: add("Acme"), finish))
        == review
    )


async def test_new_discovery_on_removable_line_can_be_repaired_with_tools() -> None:
    docx, review = source("YYYY Acme")
    p = next(iter(Package(docx).paragraphs.values()))
    employer = Field(
        id="employer",
        label="Employer",
        description="Past employer",
        source=CVSource(kind="cv"),
        target=TextTarget(kind="text", paragraph=p.path, start=5, end=9),
        removable_block=BlockTarget(
            kind="block",
            container=p.path.model_copy(update={"children": p.path.children[:-1]}),
            start=p.path.children[-1],
            end=p.path.children[-1] + 1,
        ),
    )
    review = review.model_copy(
        update={"mapping": review.mapping.model_copy(update={"fields": (employer,)})}
    )
    field_id = "reflected_field_0_0"

    def retain(request: ModelRequest) -> ModelResponse:
        field = json.loads(request.input_text)["last_results"][0]["result"]["fields"][0]
        assert field["status"] == "pending_shared_line"
        assert field["conflicting_removal_fields"] == ["employer"]
        return call(
            "retain_shared_line",
            field_id="employer",
            blocked_field_id=field["field_id"],
        )

    def choose(request: ModelRequest) -> ModelResponse:
        info = json.loads(request.input_text)["last_results"][0]["result"]
        opt = next(
            c
            for c in info["choices"]
            if c.get("action") == "fill" or c["choice_id"] != "keep-fixed"
        )
        return call("choose_field", field_id=field_id, choice_id=opt["choice_id"])

    script = Script(
        lambda _: add("YYYY"),
        retain,
        lambda _: call("inspect_blocker", field_id=field_id),
        choose,
        lambda _: call("finish_review"),
    )
    result = await run_tool_reflection(docx, review, script)
    assert all(
        f.target is not None and f.removable_block is None
        for f in result.mapping.fields
    )
    assert len(result.mapping.fields) == 2
    validate_approved_mapping(docx, result.mapping)


async def test_finish_requires_every_page_and_turn_limit_leaves_warning() -> None:
    docx, review = source(*("A" * 600 for _ in range(20)))

    def finish(request: ModelRequest) -> ModelResponse:
        p = json.loads(request.input_text)
        assert p["pages"] > 1 and p["page"] == 1
        assert "finish_review" not in {tool.name for tool in request.tools}
        if p["last_results"]:
            assert p["last_results"][0]["result"]["error"] == "inspect_remaining_pages"
        return call("finish_review")

    model = Script(*([finish] * 32))
    result = await run_tool_reflection(docx, review, model)
    assert 1 < len(model.requests) <= 32
    assert (
        result.issues[-1].severity == "warning"
        and "page 1 of" in result.issues[-1].message
    )


async def test_word_headings_only_allow_their_explicit_slots() -> None:
    doc = Document()
    doc.add_heading("Placement profile", level=0)
    doc.add_heading("Employment history", level=2)
    doc.add_heading("Profile for [Name]", level=2)
    data = BytesIO()
    doc.save(data)
    docx = data.getvalue()
    _, empty = source()
    review = empty.model_copy(
        update={
            "mapping": empty.mapping.model_copy(
                update={"docx_sha256": sha256(docx).hexdigest()}
            )
        }
    )

    def verify_rejections(request: ModelRequest) -> ModelResponse:
        fields = json.loads(request.input_text)["last_results"][0]["result"]["fields"]
        assert [f.get("error") for f in fields] == [
            "fixed_heading_use_only_editable_quotes",
            "fixed_heading_use_only_editable_quotes",
            "fixed_heading_use_only_editable_quotes",
            None,
        ]
        return call("finish_review")

    proposals = [
        {
            "excerpt": i,
            "quote": value,
            "label": "Name",
            "description": "Name",
            "source": "cv",
        }
        for i, value in [
            (0, "Placement profile"),
            (1, "history"),
            (2, "Profile for"),
            (2, "[Name]"),
        ]
    ]
    script = Script(lambda _: call("add_fields", fields=proposals), verify_rejections)
    result = await run_tool_reflection(docx, review, script)
    (field,) = result.mapping.fields
    assert isinstance(field.target, TextTarget)
    assert (field.target.start, field.target.end) == (12, 18)


async def test_report_date_can_be_found_inside_otherwise_authored_text() -> None:
    docx, review = source("Private & Confidential    March 2025")

    def select_date(request: ModelRequest) -> ModelResponse:
        (excerpt,) = json.loads(request.input_text)["excerpts"]
        assert excerpt["text"] == "Private & Confidential    March 2025"
        return call(
            "add_fields",
            fields=[
                {
                    "excerpt": excerpt["id"],
                    "quote": "March 2025",
                    "source": "report_date",
                    "label": "Issue date",
                    "description": "Issue date of the report",
                    "date_style": {"pattern": "MMMM yyyy", "locale": "en"},
                }
            ],
        )

    result = await run_tool_reflection(
        docx, review, Script(select_date, lambda _: call("finish_review"))
    )
    (field,) = result.mapping.fields
    assert field.source.kind == "position" and field.source.key == "report_date"
    assert field.source.report_date_style().pattern == "MMMM yyyy"
    assert isinstance(field.target, TextTarget) and field.target.start == len(
        "Private & Confidential    "
    )
