"""Resolve saved conflicting claims on independently recognized Word value slots."""

import json

from psycopg.types.json import Jsonb

from fabrikam.contracts.word import InvalidMappingChoice, MappingReview
from fabrikam.database import Connection, fetch
from fabrikam.docx.mapping import (
    _fields,
    describe_mapping,
    editable_targets,
    select_mapping_target,
)
from fabrikam.docx.package import Package
from fabrikam.docx.slots import _DISPUTED_SAMPLE_MESSAGE, _known_editable_sample, _scan


def repair_saved_samples(docx: bytes, review: MappingReview) -> MappingReview:
    package = Package(docx)
    known_samples = {
        slot.target.model_dump_json(): slot
        for slot in _scan(package, list(review.mapping.protected_regions))
        if _known_editable_sample(slot)
    }
    disputed = {
        issue.field_id
        for issue in review.issues
        if issue.severity == "blocking" and issue.message == _DISPUTED_SAMPLE_MESSAGE
    }
    updated = review
    for field, _ in _fields(review.mapping):
        if (
            field.id not in disputed
            or field.target is not None
            or field.required_target is None
        ):
            continue
        sample = known_samples.get(field.required_target.model_dump_json())
        if sample is None or (
            not sample.x_column_line
            and field.id != review.mapping.candidate_name_field_id
            and not field.candidate_name_copy
        ):
            continue
        choices = next(
            (
                item.choices
                for item in editable_targets(docx, updated)
                if item.field_id == field.id
            ),
            (),
        )
        if len(choices) != 1 or choices[0].target != field.required_target:
            continue
        try:
            updated = select_mapping_target(
                docx, updated, field_id=field.id, choice_id=choices[0].id
            )
        except InvalidMappingChoice:
            continue
    return updated


async def apply(connection: Connection) -> None:
    cursor = await connection.execute(
        """
        SELECT id FROM template_proposals
        WHERE state = 'reviewable' AND review->'issues' @> %s
        """,
        (Jsonb([{"severity": "blocking", "message": _DISPUTED_SAMPLE_MESSAGE}]),),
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
            updated = repair_saved_samples(record["docx"], saved)
            if updated is saved:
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
