"""Repair unconfirmed drafts with the old Personal Details/name scope conflict."""

import json

from psycopg.types.json import Jsonb

from fabrikam.contracts.word import MappingReview
from fabrikam.database import Connection
from fabrikam.docx.identity import identity_mapping
from fabrikam.docx.mapping import Placement, _accepted, describe_mapping, refresh_review
from fabrikam.docx.package import Package
from fabrikam.docx.slots import _scan


def repair_review(source: bytes, review: MappingReview) -> MappingReview | None:
    mapping = review.mapping
    primary = mapping.candidate_name_field_id
    if primary is None:
        return None
    issues = [i for i in review.issues if i.severity == "blocking"]
    if len(issues) != 1:
        return None
    issue = issues[0]
    if (
        issue.field_id != primary
        or issue.code != "overlapping_targets"
        or not issue.location
    ):
        return None
    accepted = _accepted(mapping)
    if primary in accepted:
        return None
    package = Package(source)
    slots = _scan(
        package, list(mapping.protected_regions), include_standalone_samples=True
    )
    candidates = [
        slot
        for slot in slots
        if slot.valid and slot.paragraph.context == issue.location
    ]
    if len(candidates) != 1:
        return None
    accepted[primary] = Placement(candidates[0].target, None)
    repaired = identity_mapping(
        package, mapping, {k: (v,) for k, v in accepted.items()}
    )
    if len(repaired.groups) == len(mapping.groups):
        return None
    updated = refresh_review(package, review, repaired, accepted, changed_field=primary)
    if any(i.severity == "blocking" for i in updated.issues):
        return None
    return updated


async def apply(connection: Connection) -> None:
    cursor = await connection.execute(
        """SELECT id FROM template_proposals WHERE state='reviewable'
           AND review->'issues' @> '[{"code":"overlapping_targets"}]'::jsonb"""
    )
    for row in await cursor.fetchall():
        record = await (
            await connection.execute(
                "SELECT docx, review FROM template_proposals WHERE id=%s", (row["id"],)
            )
        ).fetchone()
        if not record or not record["docx"]:
            continue
        source = record["docx"]
        try:
            saved = MappingReview.model_validate_json(json.dumps(record["review"]))
            updated = repair_review(source, saved)
            if updated is None:
                continue
            summary = describe_mapping(source, updated)
        except ValueError:
            # Leave unreadable or ambiguous drafts available for manual review.
            continue
        await connection.execute(
            """UPDATE template_proposals SET review=%s, summary=%s,
               editable_targets=NULL, revision=revision+1 WHERE id=%s""",
            (
                Jsonb(updated.model_dump(mode="json")),
                Jsonb(summary.model_dump(mode="json")),
                row["id"],
            ),
        )
