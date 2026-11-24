import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from fabrikam.accounts import seed_account
from fabrikam.api.app import create_app
from fabrikam.contracts.model import ModelRateLimited, ModelResponse
from fabrikam.contracts.word import (
    AddField,
    CVSource,
    DocumentPage,
    DocumentPages,
    EditField,
    Field,
    FieldEditError,
    MappingReview,
    RemoveField,
    TemplateMapping,
    TextTarget,
)
from fabrikam.database import connect, fetch
from fabrikam.docx import (
    change_mapping_field,
    describe_mapping,
    editable_targets,
    field_editor_options,
    render_mapping_preview,
)
from fabrikam.docx.document_view import _prepare
from fabrikam.docx.package import Package
from fabrikam.engines import default_pdf, default_word
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Queue, worker_lease
from httpx import ASGITransport, AsyncClient

from tests.fixtures.documents import pdf_bytes
from tests.fixtures.field_editor import field_editor_source, seed_field_editor_draft
from tests.fixtures.model_responses import (
    ScriptedModelProvider,
    cv_response,
    selection_response,
)
from tests.fixtures.portal import Clock, Provider
from tests.test_portal import (
    AUTH,
    ORIGIN,
    USER_PASSWORD,
    batch,
    confirm,
    database,
    download,
    file_part,
    position,
    sign_in,
)

__all__ = ["database"]


async def test_correction_suggests_one_valid_edit_and_waits_for_manager_apply(
    database: str,
) -> None:
    await seed_account(database, "manager", USER_PASSWORD, "Manager")
    await seed_account(database, "consultant", USER_PASSWORD, "Consultant")
    await seed_field_editor_draft(database)
    clock, provider = Clock(), Provider()
    word, pdf = default_word(), default_pdf()
    api = create_app(url=database, origin=ORIGIN, clock=clock, word=word, pdf=pdf)
    path = "/templates/legacy-field-draft"
    request = {
        "expected_revision": 4,
        "instruction": "Use the full professional name shown on the CV for Candidate name.",
    }
    provider.outcomes.extend(
        [
            ModelRateLimited(clock()),
            ModelResponse(
                output_json=json.dumps(
                    {
                        "field_id": "candidate_name",
                        "description": "Full professional name",
                    }
                )
            ),
        ]
    )
    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api), base_url=ORIGIN + "/api/v1", headers=AUTH
        ) as client,
    ):
        await sign_in(client, "consultant")
        assert (
            await client.post(path + "/corrections", json=request)
        ).status_code == 403
        await sign_in(client, "manager")
        original = (await client.get(path)).json()
        queued = await client.post(path + "/corrections", json=request)
        assert queued.status_code == 202
        assert queued.json()["next_attempt_at"] is None
        job = queued.json()["job_id"]
        status = f"{path}/corrections/{job}"
        assert (await client.post(path + "/corrections", json=request)).json()[
            "job_id"
        ] == job
        async with worker_lease(database) as connection:
            assert connection is not None
            worker = Worker(
                Queue(connection, clock, clock.sleep, lambda: 0), word, pdf, provider
            )
            assert await worker.run_once()
            waiting = (await client.get(status)).json()
            assert waiting["state"] == "retry_wait"
            assert waiting["next_attempt_at"] == "2026-11-20T12:00:05Z"
            assert (
                await client.post(path + "/corrections", json=request)
            ).json() == waiting
            clock.advance(5)
            assert await worker.run_once()
        suggested = (await client.get(status)).json()
        assert suggested["state"] == "succeeded"
        assert suggested["next_attempt_at"] is None
        assert (await client.get(path)).json() == original
        model_input = json.loads(provider.calls[-1].input_text)
        assert list(model_input)[-1] == "instruction"
        assert model_input["instruction"] == request["instruction"]
        assert (
            next(
                f["word"] for f in model_input["fields"] if f["id"] == "candidate_name"
            )["text"]
            == "Candidate: [NAME]"
        )
        operation = suggested["suggestion"]["operation"]
        assert operation["description"] == "Full professional name"
        assert operation["group_id"] is None
        applied = await client.patch(
            path + "/fields", json={"expected_revision": 4, "change": operation}
        )
        assert applied.status_code == 200
        assert (
            applied.json()["mapping"]["fields"][0]["description"]
            == operation["description"]
        )
        assert (await client.get(status)).status_code == 409


def assert_word_parts_equal(before: bytes, after: bytes) -> None:
    with ZipFile(BytesIO(before)) as old, ZipFile(BytesIO(after)) as new:
        assert old.namelist() == new.namelist()
        assert all(old.read(part) == new.read(part) for part in old.namelist())


def inspect_preview(source: bytes, preview: bytes) -> None:
    original = Document(BytesIO(source))
    report = Document(BytesIO(preview))
    assert [p.text for p in report.paragraphs].count("Candidate: Sample Candidate") == 1
    assert (
        next(p for p in report.paragraphs if p.text.startswith("Candidate:"))
        .runs[1]
        .bold
        is True
    )
    assert len(report.tables) == 1
    (table,) = report.tables
    assert table.style.name == original.tables[0].style.name == "Table Grid"
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Experience", "Details"],
        ["Job title", "Sample Job title 1\nTeam: [TEAM]"],
        ["Job title", "Sample Job title 2\nTeam: [TEAM]"],
    ]
    for row in table.rows[1:]:
        paragraph = row.cells[1].paragraphs[0]
        assert paragraph.style.name == "Subtitle"
        assert paragraph.runs[0].bold is True
    assert [p._p.xml for p in report.paragraphs[-2:]] == [
        p._p.xml for p in original.paragraphs[-2:]
    ]
    with ZipFile(BytesIO(source)) as saved, ZipFile(BytesIO(preview)) as rendered:
        assert saved.read("word/styles.xml") == rendered.read("word/styles.xml")


def test_document_view_keeps_layout_xml_and_strips_external_relationships() -> None:
    source, review = field_editor_source()
    doc = Document(BytesIO(source))
    literal = '<a href="https://example.test/">Membership</a>'
    doc.add_paragraph(literal)
    doc.part.relate_to(
        "https://example.test/artwork.png",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
        is_external=True,
    )
    buffer = BytesIO()
    doc.save(buffer)

    original, anchors = _prepare(buffer.getvalue(), review, original=True)
    draft, _ = _prepare(buffer.getvalue(), review, original=False)
    with ZipFile(buffer) as stored, ZipFile(BytesIO(original)) as viewer:
        assert b"example.test" in stored.read("word/_rels/document.xml.rels")
        assert b"example.test" not in viewer.read("word/_rels/document.xml.rels")
        assert stored.read("word/media/image1.png") == viewer.read(
            "word/media/image1.png"
        )
        assert b"[NAME]" in viewer.read("word/document.xml")
        assert b"SYNTHETIC TALENT STUDIO" in viewer.read("word/header1.xml")
        assert b"FabrikamP" in viewer.read("word/document.xml")
    rendered = Document(BytesIO(draft))
    assert literal in [p.text for p in rendered.paragraphs]
    assert "Candidate: Sample Candidate name" in [p.text for p in rendered.paragraphs]
    assert rendered.tables[0].rows[1].cells[1].text.startswith("[ROLE]")
    assert rendered.sections[0].page_width == 7.5 * 914400
    assert anchors["field-role_title"].startswith("p-")


@pytest.mark.parametrize(
    ("original", "selected", "text", "highlighted"),
    [
        (
            True,
            "field-client",
            "This is done for [Client name] as [ROLE].",
            "Client name",
        ),
        (
            False,
            "field-client",
            "This is done for Sample Client as Sample Role.",
            "Sample Client",
        ),
        (
            False,
            "field-role",
            "This is done for Sample Client as Sample Role.",
            "Sample Role",
        ),
    ],
)
def test_document_view_highlights_only_the_selected_word_value(
    original: bool, selected: str, text: str, highlighted: str
) -> None:
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run("This is done for [Client ").bold = True
    paragraph.add_run("name] as [ROLE].").italic = True
    source = BytesIO()
    doc.save(source)
    package = Package(source.getvalue())
    (paragraph,) = package.paragraphs.values()
    fields = tuple(
        Field(
            id=label.lower(),
            label=label,
            description=label,
            source=CVSource(kind="cv"),
            target=TextTarget(
                kind="text",
                paragraph=paragraph.path,
                start=paragraph.text.index(marker),
                end=paragraph.text.index(marker) + len(marker),
            ),
            removable_block=None,
        )
        for label, marker in (("Client", "[Client name]"), ("Role", "[ROLE]"))
    )
    review = MappingReview(
        mapping=TemplateMapping(
            docx_sha256=sha256(source.getvalue()).hexdigest(),
            fields=fields,
            groups=(),
            protected_regions=(),
            candidate_name_field_id=None,
        ),
        issues=(),
    )

    prepared, anchors = _prepare(
        source.getvalue(), review, original=original, selected=selected
    )
    (rendered,) = Document(BytesIO(prepared)).paragraphs
    assert rendered.text == text
    assert (
        "".join(
            run.text
            for run in rendered.runs
            if run.font.highlight_color == WD_COLOR_INDEX.YELLOW
        )
        == highlighted
    )
    assert rendered.runs[0].bold is True
    assert rendered.runs[-1].italic is True
    assert selected in anchors


def test_scope_options_and_required_fields() -> None:
    source, review = field_editor_source()
    assert not any(
        entry.field_id == "role_title" for entry in editable_targets(source, review)
    )
    options = field_editor_options(source, review, field_id="role_title")
    root, career = options.sections
    assert root.group_id is None and not root.choices
    assert career.path == ("Career history",)
    (choice,) = career.choices
    assert choice.excerpt == "[ROLE]"
    assert options.removal is not None and options.removal.blocked_reason
    for field in ("candidate_name", "role_title"):
        with pytest.raises(FieldEditError, match="supplies|safeguards"):
            change_mapping_field(
                source, review, RemoveField(kind="remove", field_id=field)
            )
    updated = change_mapping_field(
        source,
        review,
        EditField(
            kind="edit",
            field_id="role_title",
            label="Role held",
            description="Verbatim role held",
            group_id=career.group_id,
            choice_id=choice.id,
            source=CVSource(kind="cv"),
        ),
    )
    assert [field.id for field in updated.mapping.fields] == ["candidate_name"]
    (moved,) = updated.mapping.groups[0].fields
    assert moved.id == "role_title"
    assert moved.target == moved.required_target
    assert all(issue.severity == "warning" for issue in updated.issues)


def test_outline_uses_saved_named_headings_without_changing_render() -> None:
    source, review = field_editor_source()
    before, anchors = _prepare(source, review, original=False)
    summary = describe_mapping(source, review)
    outline = summary.document_outline
    assert outline is not None
    assert [heading.label for heading in outline.fields["candidate_name"].headings] == [
        "Candidate Details"
    ]
    assert "role_title" not in outline.fields
    assert outline.fields["candidate_name"].order < outline.groups["career_history"]
    options = field_editor_options(source, review, field_id="candidate_name")
    selected = next(
        choice
        for choice in options.sections[0].choices
        if choice.id == options.current_choice_id
    )
    assert selected.headings == outline.fields["candidate_name"].headings
    after, updated_anchors = _prepare(source, review, original=False)
    assert anchors == updated_anchors
    assert_word_parts_equal(before, after)


def test_outline_preserves_nested_and_repeated_heading_names() -> None:
    doc = Document()
    doc.add_paragraph("Candidate Details").runs[0].bold = True
    doc.add_paragraph("[UNHEADED]")
    doc.add_heading("Candidate Details", level=1)
    doc.add_paragraph("[NAME]")
    doc.add_heading("Contact", level=2)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "[PHONE]"
    doc.add_heading("Candidate Details", level=1)
    doc.add_paragraph("[SECOND]")
    doc.add_heading("", level=1)
    doc.add_paragraph("[UNNAMED]")
    buffer = BytesIO()
    doc.save(buffer)
    source = buffer.getvalue()
    paragraphs = {p.visible: p for p in Package(source).paragraphs.values()}
    _, review = field_editor_source()
    prototype = review.mapping.fields[0]

    def field(id_: str, marker: str):
        return prototype.model_copy(
            update={
                "id": id_,
                "description": "Candidate Details",
                "target": TextTarget(
                    kind="text",
                    paragraph=paragraphs[marker].path,
                    start=0,
                    end=len(marker),
                ),
            }
        )

    fields = (
        field("second", "[SECOND]"),
        field("phone", "[PHONE]"),
        field("name", "[NAME]"),
        field("unnamed", "[UNNAMED]"),
        field("unheaded", "[UNHEADED]"),
        prototype.model_copy(update={"id": "ambiguous", "target": None}),
    )
    mapping = review.mapping.model_copy(
        update={
            "docx_sha256": sha256(source).hexdigest(),
            "fields": fields,
            "groups": (),
            "protected_regions": (),
            "candidate_name_field_id": "name",
        }
    )
    outline = describe_mapping(
        source, MappingReview(mapping=mapping, issues=())
    ).document_outline
    assert outline is not None
    assert "ambiguous" not in outline.fields
    assert not outline.fields["unheaded"].headings
    assert not outline.fields["unnamed"].headings
    (first,) = outline.fields["name"].headings
    (second,) = outline.fields["second"].headings
    assert first.label == second.label == "Candidate Details"
    assert first.id != second.id
    assert outline.fields["phone"].headings[0] == first
    assert outline.fields["phone"].headings[1].label == "Contact"
    assert sorted(outline.fields, key=lambda id_: outline.fields[id_].order) == [
        "unheaded",
        "name",
        "phone",
        "second",
        "unnamed",
    ]


def test_removed_marker_is_cleared_in_each_copy_and_can_be_reused() -> None:
    source, review = field_editor_source()
    career = field_editor_options(source, review, field_id="role_title").sections[1]
    review = change_mapping_field(
        source,
        review,
        EditField(
            kind="edit",
            field_id="role_title",
            label="Job title",
            description="Verbatim job title",
            source=CVSource(kind="cv"),
            choice_id=career.choices[0].id,
            group_id=career.group_id,
        ),
    )

    def add_team():
        section = field_editor_options(source, review, field_id=None).sections[1]
        (choice,) = section.choices
        return change_mapping_field(
            source,
            review,
            AddField(
                kind="add",
                label="Team",
                description="Team name",
                source=CVSource(kind="cv"),
                choice_id=choice.id,
                group_id=section.group_id,
            ),
        )

    review = add_team()
    team = review.mapping.groups[0].fields[1]
    removal = field_editor_options(source, review, field_id=team.id).removal
    assert removal is not None and removal.excerpt == "Team: "
    review = change_mapping_field(
        source, review, RemoveField(kind="remove", field_id=team.id)
    )
    report = Document(BytesIO(render_mapping_preview(source, review)))
    assert [row.cells[1].paragraphs[1].text for row in report.tables[0].rows[1:]] == [
        "Team: ",
        "Team: ",
    ]
    assert len(review.mapping.cleared_markers) == 1
    assert not add_team().mapping.cleared_markers


def test_edit_recovers_a_reported_sample_and_removal_restores_its_wording() -> None:
    source, review = field_editor_source(authored_role=True)
    career = field_editor_options(source, review, field_id="role_title").sections[1]
    sample = next(
        choice for choice in career.choices if choice.excerpt == "Example engineer"
    )
    review = change_mapping_field(
        source,
        review,
        EditField(
            kind="edit",
            field_id="role_title",
            label="Job title",
            description="Verbatim job title",
            source=CVSource(kind="cv"),
            group_id=career.group_id,
            choice_id=sample.id,
        ),
    )
    team = field_editor_options(source, review, field_id=None).sections[1]
    review = change_mapping_field(
        source,
        review,
        AddField(
            kind="add",
            label="Team",
            description="Team name",
            source=CVSource(kind="cv"),
            group_id=team.group_id,
            choice_id=team.choices[0].id,
        ),
    )
    removal = field_editor_options(source, review, field_id="role_title").removal
    assert removal is not None and removal.excerpt == "Example engineer"
    review = change_mapping_field(
        source, review, RemoveField(kind="remove", field_id="role_title")
    )
    assert not review.mapping.cleared_markers
    report = Document(BytesIO(render_mapping_preview(source, review)))
    for row in report.tables[0].rows[1:]:
        sample_text = row.cells[1].paragraphs[0]
        assert sample_text.text == "Example engineer"
        assert sample_text.runs[0].bold is True


async def test_fields_edit_real_queued_report_snapshots(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The platform-independent HTTP check replaces only the sandbox boundary.
    def render(
        docx: bytes, review: MappingReview, *, original: bool, selected: str | None
    ) -> DocumentPages:
        prepared, _ = _prepare(docx, review, original=original, selected=selected)
        doc = Document(BytesIO(prepared))
        return DocumentPages(
            pages=[
                DocumentPage(
                    width=540,
                    height=756,
                    image="AQ==",
                    text="\n".join(p.text for p in doc.paragraphs),
                )
            ],
            locations={},
        )

    monkeypatch.setattr("fabrikam.api.templates.render_document_view", render)
    source, _ = await seed_field_editor_draft(database)
    for username, role in (("manager", "Manager"), ("consultant", "Consultant")):
        await seed_account(database, username, USER_PASSWORD, role)
    clock = Clock()
    api = create_app(url=database, origin=ORIGIN, secure_cookie=True, clock=clock)
    resource = "/templates/legacy-field-draft"

    def extraction() -> ModelResponse:
        def value(text: str, line: str) -> dict[str, object]:
            return {
                "value": text,
                "evidence": [{"kind": "text", "page": 1, "quote": line}],
            }

        return ModelResponse(
            output_json=json.dumps(
                {
                    "root": {
                        "fields": {
                            "candidate_name": value("Alex Example", "Alex Example")
                        },
                        "groups": {
                            "career_history": [
                                {
                                    "fields": {
                                        "role_title": value(
                                            "Engineer", "Engineer, 2021–Present"
                                        ),
                                    },
                                    "groups": {},
                                }
                            ]
                        },
                    }
                }
            )
        )

    provider = ScriptedModelProvider(
        selection_response(cv_response()),
        extraction(),
        selection_response(cv_response()),
        extraction(),
    )
    async with (
        api.router.lifespan_context(api),
        AsyncClient(
            transport=ASGITransport(app=api), base_url=ORIGIN + "/api/v1", headers=AUTH
        ) as client,
        worker_lease(database) as connection,
    ):
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep, lambda: 0),
            default_word(),
            default_pdf(),
            provider,
        )

        async def options(
            path: str, revision: int, field_id: str | None = None
        ) -> dict:
            response = await client.post(
                path + "/field-editor",
                json={"expected_revision": revision, "field_id": field_id},
            )
            assert response.status_code == 200, response.text
            return response.json()

        async def patch(path: str, revision: int, **change: object):
            return await client.patch(
                path + "/fields", json={"expected_revision": revision, "change": change}
            )

        await sign_in(client, "consultant")
        assert (
            await client.post(resource + "/field-editor", json={"expected_revision": 4})
        ).status_code == 403
        assert (
            await patch(resource, 4, kind="remove", field_id="role_title")
        ).status_code == 403
        assert (
            await client.post(
                resource + "/document-view",
                json={"expected_revision": 4, "mode": "draft"},
            )
        ).status_code == 403
        await sign_in(client, "manager")
        legacy = await fetch(
            connection,
            "SELECT review, summary FROM template_proposals WHERE id = %s",
            ("legacy-field-draft",),
        )
        assert legacy is not None and "document_outline" not in legacy["summary"]
        listing = (await client.get("/templates")).json()
        blocked = (await client.get(resource)).json()
        assert listing["proposals"] == [blocked]
        assert blocked["revision"] == 4
        named = blocked["mapping"]["document_outline"]["fields"]["candidate_name"][
            "headings"
        ]
        assert [heading["label"] for heading in named] == ["Candidate Details"]
        cached = await fetch(
            connection,
            "SELECT review, summary FROM template_proposals WHERE id = %s",
            ("legacy-field-draft",),
        )
        assert cached == {"review": legacy["review"], "summary": blocked["mapping"]}
        assert blocked["editable_targets"] == []
        current, destination = (await options(resource, 4, "role_title"))["sections"]
        view = await client.post(
            resource + "/document-view",
            json={"expected_revision": 4, "mode": "original"},
        )
        assert view.status_code == 200
        assert "no-store" in view.headers["cache-control"]
        assert "[NAME]" in view.json()["pages"][0]["text"]
        stale = await client.post(
            resource + "/document-view",
            json={"expected_revision": 3, "mode": "draft"},
        )
        assert stale.status_code == 409
        assert current["choices"] == []
        move = {
            "kind": "edit",
            "field_id": "role_title",
            "label": "Job title",
            "description": "Verbatim job title",
            "source": {"kind": "cv"},
            "choice_id": destination["choices"][0]["id"],
        }
        assert (await patch(resource, 4, **move, group_id=None)).status_code == 422
        assert (
            await patch(resource, 4, kind="remove", field_id="candidate_name")
        ).status_code == 422
        assert (
            await patch(resource, 4, kind="remove", field_id="role_title")
        ).status_code == 422
        result = await patch(resource, 4, **move, group_id="career_history")
        assert result.status_code == 200, result.text
        assert (
            await patch(resource, 4, **move, group_id="career_history")
        ).status_code == 409
        assert (
            await client.post(resource + "/field-editor", json={"expected_revision": 4})
        ).status_code == 409
        reloaded = (await client.get(resource)).json()
        assert reloaded["mapping"]["groups"][0]["fields"][0]["field_id"] == "role_title"
        await connection.execute(
            "UPDATE template_proposals SET summary = summary - 'document_outline' WHERE id = %s",
            ("legacy-field-draft",),
        )
        legacy_preview = await client.post(
            resource + "/preview", json={"expected_revision": 5}
        )
        assert legacy_preview.status_code == 200
        assert (await client.get(resource)).json() == reloaded
        preview = await client.post(
            resource + "/preview", json={"expected_revision": 5}
        )
        assert preview.status_code == 200
        assert_word_parts_equal(legacy_preview.content, preview.content)
        inspect_preview(source, preview.content)
        confirmed = await confirm(client, "legacy-field-draft", 5)
        assert confirmed.status_code == 200, confirmed.text
        old_version = confirmed.json()["template_version_id"]
        assert (
            await client.post(f"/templates/{old_version}/activate")
        ).status_code == 200

        await sign_in(client, "consultant")
        assert (await client.post(f"/templates/{old_version}/draft")).status_code == 403
        pos = (await position(client))["position_id"]

        async def enqueue(name: str) -> tuple[str, str]:
            response = await batch(
                client, pos, [file_part("files", name + ".pdf", pdf_bytes())], name
            )
            assert response.status_code == 201
            item = response.json()["accepted"][0]
            return item["candidate_id"], item["job_id"]

        old_candidate, old_job = await enqueue("before")
        await sign_in(client, "manager")
        clone_response = await client.post(f"/templates/{old_version}/draft")
        assert clone_response.status_code == 201, clone_response.text
        clone = clone_response.json()
        assert clone["proposal_id"] != "legacy-field-draft"
        assert clone["revision"] == 0 and clone["review_state"] == "reviewable"
        draft = "/templates/" + clone["proposal_id"]
        library = (await client.get("/templates")).json()
        assert library["active_version_id"] == old_version
        assert (
            await patch(resource, 5, kind="remove", field_id="role_title")
        ).status_code == 409

        root, _ = (await options(draft, 0))["sections"]
        (note,) = root["choices"]
        assert note["excerpt"] == "Recruiter note: [NOTE] (verified)"
        add = {
            "kind": "add",
            "label": "Recruiter note",
            "description": "Find the recruiter note",
            "source": {"kind": "cv"},
            "group_id": None,
        }
        assert (
            await patch(draft, 0, **add, choice_id="protected-or-forged")
        ).status_code == 422
        reply = await patch(draft, 0, **add, choice_id=note["id"])
        assert reply.status_code == 200, reply.text
        _, added = reply.json()["mapping"]["fields"]
        field_id = added["field_id"]
        edit_options = await options(draft, 1, field_id)
        current_id = edit_options["current_choice_id"]
        assert edit_options["removal"]["excerpt"] == "Recruiter note:  (verified)"
        response = await patch(
            draft,
            1,
            kind="edit",
            field_id=field_id,
            choice_id=current_id,
            group_id=None,
            label="Hiring diary",
            description="Insert the hiring company",
            source={"kind": "position", "key": "hiring_company"},
        )
        assert response.status_code == 200, response.text
        _, edited = response.json()["mapping"]["fields"]
        assert edited["field_id"] == field_id and edited["label"] == "Hiring diary"
        assert edited["source"] == {"kind": "position", "key": "hiring_company"}

        old_role = await options(draft, 2, "role_title")
        response = await patch(
            draft,
            2,
            kind="edit",
            field_id="role_title",
            choice_id=old_role["current_choice_id"],
            group_id="career_history",
            label="Role held",
            description="Verbatim role held by the candidate",
            source={"kind": "cv"},
        )
        assert response.status_code == 200, response.text

        second_clone = await client.post(f"/templates/{old_version}/draft")
        remove_path = "/templates/" + second_clone.json()["proposal_id"]
        (removal_choice,) = (await options(remove_path, 0))["sections"][0]["choices"]
        assert (
            await patch(remove_path, 0, **add, choice_id=note["id"])
        ).status_code == 422
        remove_added = await patch(
            remove_path, 0, **add, choice_id=removal_choice["id"]
        )
        remove_field = remove_added.json()["mapping"]["fields"][1]["field_id"]
        removed = await patch(remove_path, 1, kind="remove", field_id=remove_field)
        assert removed.status_code == 200, removed.text
        clean_preview = await client.post(
            remove_path + "/preview", json={"expected_revision": 2}
        )
        assert clean_preview.status_code == 200
        cleaned_note = next(
            p
            for p in Document(BytesIO(clean_preview.content)).paragraphs
            if p.text.startswith("Recruiter note:")
        )
        assert cleaned_note.text == "Recruiter note:  (verified)"
        assert cleaned_note.runs[-1].bold is True

        assert provider.requests == []
        new_version = (await confirm(client, clone["proposal_id"], 3)).json()[
            "template_version_id"
        ]
        assert (await client.get("/templates")).json()[
            "active_version_id"
        ] == old_version
        assert (
            await client.post(f"/templates/{new_version}/activate")
        ).status_code == 200
        await sign_in(client, "consultant")
        clock.advance(1)
        new_candidate, new_job = await enqueue("after")
        async with connect(database) as db:
            for job_id, version_id in ((old_job, old_version), (new_job, new_version)):
                job = await fetch(
                    db, "SELECT version_id FROM jobs WHERE id = %s", (job_id,)
                )
                assert job == {"version_id": version_id}
            saved = await fetch(
                db,
                "SELECT docx FROM template_proposals WHERE id = %s",
                (clone["proposal_id"],),
            )
            assert saved == {"docx": source}

        for candidate, expected_note in (
            (old_candidate, "Recruiter note: [NOTE] (verified)"),
            (new_candidate, "Recruiter note: Example Hiring (verified)"),
        ):
            assert await worker.run_once()
            attempt = (await client.get(f"/candidates/{candidate}")).json()[
                "latest_attempt"
            ]
            assert attempt["state"] == "succeeded", attempt
            attachment = await download(client, candidate)
            assert attachment.status_code == 200, attachment.text
            rendered = Document(BytesIO(attachment.content))
            assert expected_note in [p.text for p in rendered.paragraphs]
            assert rendered.tables[0].rows[1].cells[1].paragraphs[0].text == "Engineer"
        before, after = provider.requests[1::2]
        assert "Verbatim job title" in json.dumps(before.response_schema)
        assert "Verbatim role held by the candidate" in json.dumps(
            after.response_schema
        )
        assert field_id not in json.dumps(after.response_schema)
