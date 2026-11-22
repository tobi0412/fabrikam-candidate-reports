import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from io import BytesIO

import pytest
import pytest_asyncio
from docx import Document
from fabrikam.contracts.model import ModelRateLimited, ModelRequest, ModelResponse
from fabrikam.contracts.word import MappingReview, MappingValidationError
from fabrikam.database import connect, fetch, new_id, rows
from fabrikam.docx import (
    analyze_template,
    editable_targets,
    select_mapping_target,
    validate_approved_mapping,
)
from fabrikam.engines import default_pdf, default_word
from fabrikam.migrations.__main__ import migrate
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Executor, Queue, worker_lease
from langsmith.utils import tracing_is_enabled
from psycopg import sql
from psycopg.conninfo import make_conninfo

from tests.fixtures.portal import Clock


def _source(
    *,
    extra_slot: bool = False,
    inventory: bool = False,
    missed_value: str | None = None,
) -> bytes:
    document = Document()
    document.add_paragraph(
        "Candidate: Sample Person" if inventory else "Candidate: [NAME]"
    )
    document.add_paragraph(
        "Assignment: Sample Role" if inventory else "Assignment: [TITLE]"
    )
    document.add_paragraph(
        "Company: Sample Company" if inventory else "Company: [CLIENT]"
    )
    if extra_slot:
        document.add_paragraph("Membership: [AFFILIATION]")
    if missed_value is not None:
        document.add_paragraph(missed_value)
    document.add_heading("Comments", level=1)
    document.add_paragraph("Keep this authored prompt: [PRIVATE]")
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _initial(request: ModelRequest, *, mode: str) -> ModelResponse:
    name, assignment, company, *_ = json.loads(request.input_text)["slots"]
    fields = {
        name["id"]: {"label": "Candidate", "description": "Candidate name"},
        company["id"]: {
            "label": "Company",
            "description": "Hiring company",
            "position": "hiring_company",
        },
    }
    if mode in {"duplicate", "ambiguous"}:
        fields[name["id"]]["alternatives"] = [assignment["id"]]
    if mode != "ambiguous":
        fields[assignment["id"]] = {
            "label": "Assignment",
            "description": "Assignment title",
            "position": "job_title",
        }
    return ModelResponse(
        output_json=json.dumps({"fields": fields, "candidate_name_slot": name["id"]})
    )


def _repair(request: ModelRequest) -> ModelResponse:
    assert request.purpose == "template_analysis"
    assert "authored prompt" not in request.input_text
    issues = json.loads(request.input_text)["issues"]
    assert {issue["field_id"] for issue in issues} == {"candidate", "assignment"}
    assert all(issue["location_ids"] for issue in issues)
    assert all(
        "Company" not in choice["context"]
        for issue in issues
        for choice in issue["choices"]
    )
    return ModelResponse(
        output_json=json.dumps(
            {
                "assignments": {
                    issue["field_id"]: next(
                        choice["id"]
                        for choice in issue["choices"]
                        if choice["context"] == issue["label"]
                    )
                    for issue in issues
                }
            }
        )
    )


class Script:
    def __init__(
        self, *steps: Callable[[ModelRequest], ModelResponse | Awaitable[ModelResponse]]
    ) -> None:
        self.steps = list(steps)
        self.calls: list[ModelRequest] = []

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return 100

    async def send(self, request: ModelRequest) -> ModelResponse:
        self.calls.append(request)
        assert tracing_is_enabled() is False
        result = self.steps.pop(0)(request)
        return result if isinstance(result, ModelResponse) else await result

    execute = send


def _duplicate(request: ModelRequest) -> ModelResponse:
    return _initial(request, mode="duplicate")


def _blockers(review: MappingReview) -> set[tuple[str | None, str]]:
    return {
        (issue.field_id, issue.code)
        for issue in review.issues
        if issue.severity == "blocking"
    }


def _approve_reflection(request: ModelRequest) -> ModelResponse:
    assert "omissions" in request.response_schema["properties"]
    assert "authored prompt" not in request.input_text
    return ModelResponse(output_json='{"omissions":[]}')


@pytest.mark.parametrize("mode", ["valid", "ambiguous"])
async def test_reflection_runs_for_valid_assignments_and_genuine_ambiguity(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    source = _source()
    model = Script(lambda request: _initial(request, mode=mode), _approve_reflection)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 2
    assert _blockers(review) == (
        {("candidate", "ambiguous_target")} if mode == "ambiguous" else set()
    )
    if mode == "valid":
        validate_approved_mapping(source, review.mapping)


async def test_reflects_after_repairing_duplicates_using_only_affected_fields() -> None:
    source = _source()
    model = Script(_duplicate, _repair, _approve_reflection)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 3
    assert _blockers(review) == set()
    validate_approved_mapping(source, review.mapping)
    assert review.mapping.candidate_name_field_id == "candidate"
    assert [
        (field.id, field.target.paragraph.children) for field in review.mapping.fields
    ] == [
        ("candidate", (0, 0)),
        ("assignment", (0, 1)),
        ("company", (0, 2)),
    ]


def _repeat_source(*, table: bool = False, single_paragraph: bool = False) -> bytes:
    document = Document()
    document.add_paragraph("Candidate: [NAME]")
    document.add_heading("Employment", level=1)
    if table:
        row = document.add_table(rows=1, cols=2).rows[0]
        row.cells[0].text = "Employer: [EMPLOYER]"
        row.cells[1].text = "Role: [ROLE]"
        row.cells[1].add_paragraph("Dates: [DATES]")
    elif single_paragraph:
        document.add_paragraph("Employer: [EMPLOYER] / Role: [ROLE] / Dates: [DATES]")
    else:
        document.add_paragraph("Employer: [EMPLOYER]")
        document.add_paragraph("Role: [ROLE]")
        document.add_paragraph("Dates: [DATES]")
    document.add_heading("Comments", level=1)
    document.add_paragraph("Keep [PRIVATE] as written.")
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _colliding_repeat(request: ModelRequest) -> ModelResponse:
    slots = {
        slot["marker"]: slot["id"] for slot in json.loads(request.input_text)["slots"]
    }
    first, last = slots["[EMPLOYER]"], slots["[DATES]"]
    return ModelResponse(
        output_json=json.dumps(
            {
                "fields": {
                    slot: {"label": marker[1:-1].title(), "description": marker[1:-1]}
                    for marker, slot in slots.items()
                },
                "candidate_name_slot": slots["[NAME]"],
                "groups": [
                    {
                        "label": "Employers",
                        "first_slot": first,
                        "last_slot": last,
                        "groups": [
                            {"label": "Roles", "first_slot": first, "last_slot": last}
                        ],
                    }
                ],
            }
        )
    )


def _choose_roles(request: ModelRequest) -> ModelResponse:
    assert request.purpose == "template_analysis"
    assert "[PRIVATE]" not in request.input_text
    (issue,) = json.loads(request.input_text)["repeat_issues"]
    assert issue["group_id"] == "roles"
    choice = next(
        choice
        for choice in issue["choices"]
        if "Role" in choice["first_context"] and "Dates" in choice["last_context"]
    )
    return ModelResponse(
        output_json=json.dumps({"assignments": {"roles": choice["id"]}})
    )


@pytest.mark.parametrize("table", [False, True])
@pytest.mark.usefixtures("stub_template_reflection")
async def test_repairs_child_repeat_with_same_word_block_as_parent(table: bool) -> None:
    source = _repeat_source(table=table)
    model = Script(_colliding_repeat, _choose_roles)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 2
    assert _blockers(review) == set()
    validate_approved_mapping(source, review.mapping)
    (employers,) = review.mapping.groups
    (roles,) = employers.groups
    assert {field.id for field in employers.fields} == {"employer"}
    assert {field.id for field in roles.fields} == {"role", "dates"}
    assert roles.block != employers.block


@pytest.mark.parametrize("single_paragraph", [False, True])
@pytest.mark.usefixtures("stub_template_reflection")
async def test_unrepaired_repeat_is_a_named_blocker(single_paragraph: bool) -> None:
    source = _repeat_source(single_paragraph=single_paragraph)
    steps = [_colliding_repeat]
    if not single_paragraph:
        steps.append(
            lambda _: ModelResponse(output_json='{"assignments":{"roles":"unoffered"}}')
        )
    model = Script(*steps)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == (1 if single_paragraph else 2)
    assert any(
        issue.severity == "blocking"
        and issue.group_id == "roles"
        and "same Word block as its parent" in issue.message
        for issue in review.issues
    )
    with pytest.raises(MappingValidationError, match="same Word block as its parent"):
        validate_approved_mapping(source, review.mapping)


@pytest.mark.usefixtures("stub_template_reflection")
async def test_repeat_repair_rejects_a_choice_overlapping_a_sibling() -> None:
    def colliding_siblings(request: ModelRequest) -> ModelResponse:
        proposal = json.loads(_colliding_repeat(request).output_json)
        employer = proposal["groups"][0]
        dates = employer["last_slot"]
        employer["groups"].append(
            {"label": "Other roles", "first_slot": dates, "last_slot": dates}
        )
        return ModelResponse(output_json=json.dumps(proposal))

    source = _repeat_source()
    model = Script(colliding_siblings, _choose_roles)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 2
    assert any(
        issue.severity == "blocking" and issue.group_id == "roles"
        for issue in review.issues
    )
    with pytest.raises(MappingValidationError, match="same Word block as its parent"):
        validate_approved_mapping(source, review.mapping)


@pytest.mark.usefixtures("stub_template_reflection")
async def test_recovers_unknown_primary_slot_without_creating_an_extra_field() -> None:
    def unknown(request: ModelRequest) -> ModelResponse:
        proposal = json.loads(_initial(request, mode="valid").output_json)
        slot = proposal["candidate_name_slot"]
        proposal["candidate_name_slot"] = 999
        proposal["fields"]["999"] = proposal["fields"].pop(str(slot))
        return ModelResponse(output_json=json.dumps(proposal))

    def repair(request: ModelRequest) -> ModelResponse:
        (issue,) = json.loads(request.input_text)["issues"]
        assert issue["code"] == "unknown_word_location" and issue["location_ids"] == [
            999
        ]
        (choice,) = issue["choices"]
        assert choice["context"] == "Candidate"
        return ModelResponse(
            output_json=json.dumps({"assignments": {"candidate": choice["id"]}})
        )

    source = _source()
    review = await analyze_template(source, executor=Script(unknown, repair))
    assert {field.id for field in review.mapping.fields} == {
        "assignment",
        "company",
        "candidate",
    }
    assert review.mapping.candidate_name_field_id == "candidate"
    validate_approved_mapping(source, review.mapping)


@pytest.mark.usefixtures("stub_template_reflection")
async def test_exhausted_repair_retains_draft_with_manual_corrections_and_pins() -> (
    None
):
    source = _source(extra_slot=True)
    model = Script(
        _duplicate,
        lambda _: ModelResponse(output_json='{"assignments":{"candidate":"forged"}}'),
    )
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 2
    assert _blockers(review) == {
        ("candidate", "overlapping_targets"),
        ("assignment", "overlapping_targets"),
        ("affiliation", "target_not_found"),
    }
    with pytest.raises(MappingValidationError, match="unresolved target"):
        validate_approved_mapping(source, review.mapping)
    original = {field.id: field for field in review.mapping.fields}
    for field_id, context in [
        ("assignment", "Assignment"),
        ("candidate", "Candidate"),
        ("affiliation", "Membership"),
    ]:
        entry = next(
            item
            for item in editable_targets(source, review)
            if item.field_id == field_id
        )
        assert all(choice.context != "Comments" for choice in entry.choices)
        choice = next(choice for choice in entry.choices if choice.context == context)
        review = select_mapping_target(
            source, review, field_id=field_id, choice_id=choice.id
        )
    validate_approved_mapping(source, review.mapping)
    updated = {field.id: field for field in review.mapping.fields}
    assert updated["company"] == original["company"]
    assert updated["affiliation"].target == original["affiliation"].required_target
    assert updated["affiliation"].required_target is not None
    assert len(model.calls) == 2


@pytest.mark.usefixtures("stub_template_reflection")
async def test_repairs_inventory_span_collision() -> None:
    def collide(request: ModelRequest) -> ModelResponse:
        paragraphs = json.loads(request.input_text)["paragraphs"]
        name = [paragraphs[0]["id"], 11, len(paragraphs[0]["text"])]
        company = [paragraphs[2]["id"], 9, len(paragraphs[2]["text"])]
        return ModelResponse(
            output_json=json.dumps(
                {
                    "fields": [
                        {
                            "id": field_id,
                            "label": field_id.title(),
                            "description": field_id.title(),
                            "candidates": [{"target": span}],
                        }
                        for field_id, span in [
                            ("candidate", name),
                            ("assignment", name),
                            ("company", company),
                        ]
                    ],
                    "groups": [],
                    "protected_regions": [],
                    "candidate_name_field_id": "candidate",
                }
            )
        )

    source = _source(inventory=True)
    model = Script(collide, _repair)
    review = await analyze_template(source, executor=model)
    assert len(model.calls) == 2
    assert _blockers(review) == set()
    validate_approved_mapping(source, review.mapping)


@pytest_asyncio.fixture
async def analysis_db() -> AsyncIterator[tuple[str, Clock, bytes]]:
    url = os.environ.get("PORTAL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set PORTAL_TEST_DATABASE_URL to an isolated PostgreSQL database.")
    schema_name = "analysis_test_" + new_id()
    schema = sql.Identifier(schema_name)
    async with connect(url) as connection:
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    scoped = make_conninfo(url, options=f"-c search_path={schema_name}")
    try:
        await migrate(scoped)
        clock, source = Clock(), _source(extra_slot=True)
        async with connect(scoped) as connection, connection.transaction():
            await connection.execute(
                """
                INSERT INTO template_proposals (id, filename, docx, created_at, revision)
                VALUES ('proposal', 'synthetic.docx', %s, %s, 1)
                """,
                (source, clock()),
            )
            await connection.execute(
                """
                INSERT INTO jobs (id, proposal_id, created_at)
                VALUES ('analysis', 'proposal', %s)
                """,
                (clock(),),
            )
        yield scoped, clock, source
    finally:
        async with connect(url) as connection:
            await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.mark.parametrize("interruption", ["rate_limit", "worker_exit"])
async def test_durable_repair_across_worker_takeover(
    analysis_db: tuple[str, Clock, bytes], interruption: str
) -> None:
    url, clock, source = analysis_db
    start = clock()
    dispatched = asyncio.Event()

    async def interrupt(_: ModelRequest) -> ModelResponse:
        if interruption == "rate_limit":
            raise ModelRateLimited(clock(), start.replace(second=30))
        dispatched.set()
        await asyncio.Future()
        raise AssertionError("The first worker should exit during repair.")

    def invalid_repair(_: ModelRequest) -> ModelResponse:
        return ModelResponse(output_json='{"INVALID-PAYLOAD-SENTINEL":true}')

    model = Script(
        _duplicate,
        interrupt,
        *((invalid_repair,) if interruption == "rate_limit" else ()),
        _approve_reflection,
    )
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        if interruption == "rate_limit":
            assert await worker.run_once()
        else:
            async with asyncio.TaskGroup() as tasks:
                task = tasks.create_task(worker.run_once())
                await asyncio.wait_for(dispatched.wait(), timeout=5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        job = await fetch(connection, "SELECT * FROM jobs")
        assert job is not None
        saved = job["template_analysis_progress"]
        assert saved["status"] == (
            "repair_ready" if interruption == "rate_limit" else "repair_started"
        )
        assert len(await rows(connection, "SELECT * FROM model_reservations")) == 2
        if interruption == "rate_limit":
            assert job["state"] == "retry_wait"
            assert not await worker.run_once()
            assert (
                await fetch(connection, "SELECT model_pause_until FROM portal_state")
            )["model_pause_until"] == start.replace(second=30)
            clock.advance(40)

    async with worker_lease(url) as connection:
        assert connection is not None
        queue = Queue(connection, clock, clock.sleep)
        worker = Worker(queue, default_word(), default_pdf(), model)
        claim = await queue.claim_next()
        assert claim is not None
        outcome = await worker.analyze(
            await queue.inputs(claim), Executor(queue, claim, model)
        )
        saved = (await queue.current(claim))["template_analysis_progress"]
        assert "INVALID-PAYLOAD-SENTINEL" not in json.dumps(saved)
        assert len(model.calls) == (4 if interruption == "rate_limit" else 3)
        assert saved["status"] == "reflected"
        assert saved["draft"]["review"] == outcome.review.model_dump(mode="json")
        assert len(_blockers(outcome.review)) == 3
        assert (
            next(
                field
                for field in outcome.review.mapping.fields
                if field.id == "affiliation"
            ).required_target
            is not None
        )
        with pytest.raises(MappingValidationError, match="unresolved target"):
            validate_approved_mapping(source, outcome.review.mapping)
        await queue.succeed(claim, outcome)
        proposal = await fetch(connection, "SELECT * FROM template_proposals")
        assert proposal["state"] == "reviewable" and proposal["revision"] == 2
        assert proposal["editable_targets"] == outcome.editable_targets
        assert (await fetch(connection, "SELECT * FROM jobs"))[
            "template_analysis_progress"
        ] is None


@pytest.mark.usefixtures("stub_template_reflection")
async def test_repeat_repair_resumes_after_rate_limit(
    analysis_db: tuple[str, Clock, bytes],
) -> None:
    url, clock, _ = analysis_db
    source = _repeat_source(table=True)

    def rate_limited(_: ModelRequest) -> ModelResponse:
        raise ModelRateLimited(clock())

    model = Script(_colliding_repeat, rate_limited, _choose_roles)
    async with worker_lease(url) as connection:
        assert connection is not None
        await connection.execute("UPDATE template_proposals SET docx = %s", (source,))
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        assert (await fetch(connection, "SELECT state FROM jobs"))[
            "state"
        ] == "retry_wait"

    clock.advance(10)
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        assert (await fetch(connection, "SELECT state FROM jobs"))[
            "state"
        ] == "succeeded"
        proposal = await fetch(
            connection, "SELECT state, review FROM template_proposals"
        )
        assert proposal["state"] == "reviewable"
        review = MappingReview.model_validate_json(json.dumps(proposal["review"]))
        validate_approved_mapping(source, review.mapping)
    assert len(model.calls) == 3
    assert model.calls[1] == model.calls[2]


async def test_reflection_retry_keeps_the_repaired_mapping(
    analysis_db: tuple[str, Clock, bytes],
) -> None:
    url, clock, _ = analysis_db
    source = _source()

    def rate_limited(request: ModelRequest) -> ModelResponse:
        _approve_reflection(request)
        raise ModelRateLimited(clock())

    model = Script(_duplicate, _repair, rate_limited, _approve_reflection)
    async with worker_lease(url) as connection:
        assert connection is not None
        await connection.execute("UPDATE template_proposals SET docx = %s", (source,))
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        job = await fetch(connection, "SELECT * FROM jobs")
        assert job["state"] == "retry_wait"
        assert job["template_analysis_progress"]["status"] == "reflection_ready"
        assert (await fetch(connection, "SELECT state FROM template_proposals"))[
            "state"
        ] == "pending"

    clock.advance(10)
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        proposal = await fetch(
            connection, "SELECT state, review FROM template_proposals"
        )
        assert proposal["state"] == "reviewable"
        review = MappingReview.model_validate_json(json.dumps(proposal["review"]))
        assert not _blockers(review)
        validate_approved_mapping(source, review.mapping)
    assert len(model.calls) == 4
    assert model.calls[2] == model.calls[3]


async def test_reflection_driven_repair_retries_the_same_round(
    analysis_db: tuple[str, Clock, bytes],
) -> None:
    url, clock, _ = analysis_db
    missed = "Commissioning Organization"
    source = _source(missed_value=missed)

    def find_omission(request: ModelRequest) -> ModelResponse:
        line = next(
            record
            for record in json.loads(request.input_text)
            if record["text"] == missed
        )
        return ModelResponse(
            output_json=json.dumps(
                {
                    "omissions": [
                        {
                            "paragraph": line["id"],
                            "start": 0,
                            "end": len(missed),
                            "label": missed,
                            "description": "Hiring company",
                            "position": "hiring_company",
                        }
                    ]
                }
            )
        )

    def rate_limited(request: ModelRequest) -> ModelResponse:
        fix_omission(request)
        raise ModelRateLimited(clock())

    def fix_omission(request: ModelRequest) -> ModelResponse:
        (issue,) = json.loads(request.input_text)["issues"]
        assert issue["sample"] == missed
        assert issue["previous"] == "Company: [CLIENT]"
        assert "authored prompt" not in request.input_text
        choice = next(
            choice for choice in issue["choices"] if choice["id"] != "keep-fixed"
        )
        return ModelResponse(
            output_json=json.dumps({"assignments": {issue["field_id"]: choice["id"]}})
        )

    model = Script(
        lambda request: _initial(request, mode="valid"),
        find_omission,
        rate_limited,
        fix_omission,
        _approve_reflection,
    )
    async with worker_lease(url) as connection:
        assert connection is not None
        await connection.execute("UPDATE template_proposals SET docx = %s", (source,))
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        job = await fetch(connection, "SELECT * FROM jobs")
        assert job["state"] == "retry_wait"
        assert job["template_analysis_progress"]["status"] == "repair_ready"
        assert job["template_analysis_progress"]["reflection_repairs"] == 1

    clock.advance(10)
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        proposal = await fetch(
            connection, "SELECT state, review FROM template_proposals"
        )
        assert proposal["state"] == "reviewable"
        review = MappingReview.model_validate_json(json.dumps(proposal["review"]))
        assert not _blockers(review)
        assert any(
            field.label == missed and field.target is not None
            for field in review.mapping.fields
        )
    assert len(model.calls) == 5
    assert model.calls[2] == model.calls[3]


async def test_late_reflection_rate_limit_preserves_first_batch_findings(
    analysis_db: tuple[str, Clock, bytes],
) -> None:
    url, clock, _ = analysis_db
    missed = "Commissioning Organization"
    doc = Document(BytesIO(_source(missed_value=missed)))
    comments = next(p for p in doc.paragraphs if p.text == "Comments")
    for i in range(10):
        comments.insert_paragraph_before(f"{i} " + "ordinary text " * 38)
    stream = BytesIO()
    doc.save(stream)

    def first_batch(request: ModelRequest) -> ModelResponse:
        record = next(r for r in json.loads(request.input_text) if r["text"] == missed)
        return ModelResponse(
            output_json=json.dumps(
                {
                    "omissions": [
                        {
                            "paragraph": record["id"],
                            "start": 0,
                            "end": len(missed),
                            "label": "Client",
                            "description": "Hiring company",
                            "position": "hiring_company",
                        }
                    ]
                }
            )
        )

    def limit_second_batch(request: ModelRequest) -> ModelResponse:
        assert all(r["text"] != missed for r in json.loads(request.input_text))
        raise ModelRateLimited(clock())

    def defer_to_manager(request: ModelRequest) -> ModelResponse:
        (issue,) = json.loads(request.input_text)["issues"]
        assert issue["sample"] == missed
        return ModelResponse(output_json='{"assignments":{}}')

    model = Script(
        lambda request: _initial(request, mode="valid"),
        first_batch,
        limit_second_batch,
        _approve_reflection,
        defer_to_manager,
        _approve_reflection,
        _approve_reflection,
    )
    async with worker_lease(url) as connection:
        assert connection is not None
        await connection.execute(
            "UPDATE template_proposals SET docx = %s", (stream.getvalue(),)
        )
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        job = await fetch(connection, "SELECT state FROM jobs")
        assert job["state"] == "retry_wait"

    clock.advance(10)
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep), default_word(), default_pdf(), model
        )
        assert await worker.run_once()
        proposal = await fetch(
            connection, "SELECT state, review FROM template_proposals"
        )
        assert proposal["state"] == "reviewable"
        review = MappingReview.model_validate_json(json.dumps(proposal["review"]))
        (field,) = (f for f in review.mapping.fields if f.label == "Client")
        assert (field.id, "fixed_or_editable") in _blockers(review)
    assert model.calls[2] == model.calls[3]
    assert not model.steps
