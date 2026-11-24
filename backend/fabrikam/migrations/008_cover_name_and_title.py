"""Repair the older cover mapping that offered the entire assignment line as a name."""

import json

from psycopg.types.json import Jsonb

from fabrikam.contracts.word import (
    CVSource,
    Field,
    MappingReview,
    PositionSource,
    TextTarget,
)
from fabrikam.database import Connection, fetch
from fabrikam.docx.identity import candidate_name_field
from fabrikam.docx.mapping import (
    Placement,
    _accepted,
    _fields,
    describe_mapping,
    refresh_review,
)
from fabrikam.docx.package import Package
from fabrikam.docx.slots import _scan


def repair_cover(docx: bytes, review: MappingReview) -> MappingReview | None:
    mapping = review.mapping
    package = Package(docx)
    cover = [
        slot
        for slot in _scan(package, list(mapping.protected_regions))
        if slot.valid and slot.cover_field in {"candidate_name", "job_title"}
    ]
    if len(cover) != 2 or [slot.cover_field for slot in cover] != [
        "candidate_name",
        "job_title",
    ]:
        return None
    name, title = cover
    original = next(
        (
            field
            for field in mapping.fields
            if isinstance(field.source, CVSource)
            and field.label.casefold() == "candidate name"
            and field.description == field.label
            and isinstance(target := field.required_target, TextTarget)
            and target.paragraph == title.paragraph.path
            and title.paragraph.text[target.start : target.end]
            .casefold()
            .startswith("for the position of ")
        ),
        None,
    )
    if original is None:
        return None
    primary = mapping.candidate_name_field_id or original.id
    name_field = candidate_name_field(original, primary=primary == original.id)
    name_field = name_field.model_copy(
        update={"required_target": name.target, "removable_block": None}
    )
    ids = {field.id for field, _ in _fields(mapping)}
    title_id = "cover_job_title"
    while title_id in ids:
        title_id += "_cover"
    title_field = Field(
        id=title_id,
        label="Job title",
        description="Position job title",
        source=PositionSource(kind="position", key="job_title"),
        target=None,
        removable_block=None,
        required_target=title.target,
    )
    updated = mapping.model_copy(
        update={
            "candidate_name_field_id": primary,
            "fields": (
                *(
                    name_field if field.id == original.id else field
                    for field in mapping.fields
                ),
                title_field,
            ),
        }
    )
    accepted = _accepted(mapping)
    accepted[original.id] = Placement(name.target, None)
    accepted[title_id] = Placement(title.target, None)
    repaired = refresh_review(
        package, review, updated, accepted, changed_field=original.id
    )
    prior_issues = {
        (issue.code, issue.field_id, issue.group_id)
        for issue in review.issues
        if issue.severity == "blocking" and issue.field_id != original.id
    }
    if any(
        (issue.code, issue.field_id, issue.group_id) not in prior_issues
        for issue in repaired.issues
        if issue.severity == "blocking"
    ):
        return None
    return repaired


async def apply(connection: Connection) -> None:
    cursor = await connection.execute(
        "SELECT id FROM template_proposals WHERE state='reviewable'"
    )
    async for row in cursor:
        record = await fetch(
            connection,
            "SELECT docx, review FROM template_proposals WHERE id=%s",
            (row["id"],),
        )
        if record is None or not record["docx"]:
            continue
        try:
            saved = MappingReview.model_validate_json(json.dumps(record["review"]))
            updated = repair_cover(record["docx"], saved)
            if updated is None:
                continue
            summary = describe_mapping(record["docx"], updated)
        except ValueError:
            continue
        await connection.execute(
            """
            UPDATE template_proposals SET review=%s, summary=%s,
                editable_targets=NULL, revision=revision+1 WHERE id=%s
            """,
            (
                Jsonb(updated.model_dump(mode="json")),
                Jsonb(summary.model_dump(mode="json")),
                row["id"],
            ),
        )
