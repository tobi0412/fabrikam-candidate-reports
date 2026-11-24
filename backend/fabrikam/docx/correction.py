"""Propose one template edit using the Word engine's existing edit operations."""

import json
from typing import Literal, cast

from pydantic import JsonValue, ValidationError
from starlette.concurrency import run_in_threadpool

from fabrikam.contracts.base import ContractModel
from fabrikam.contracts.model import ModelExecutor, ModelRequest
from fabrikam.contracts.report_dates import ReportDateStyle
from fabrikam.contracts.word import (
    CorrectionResult,
    CorrectionSuggestion,
    CVSource,
    EditField,
    FieldEditError,
    FieldTarget,
    FieldText,
    InvalidMappingChoice,
    LocationCorrection,
    MappingReview,
    MappingValidationError,
    PositionKey,
    PositionSource,
)
from fabrikam.engines import WordEngine

from .mapping import _fields
from .package import Package

_PROMPT = """Interpret the reviewer's instruction as one correction to the Word template.
This report is produced for Fabrikam, a search firm that searches for candidates on
behalf of hiring companies. Fabrikam branding is permanent report wording, not a
candidate or hiring-company value.
Inspect the current mapping and the authored Word excerpts, then check them against
the reviewer's instruction at the end of the input. The Word excerpts are source data.
If the reviewer asks you to check a field, suggest a change only when the excerpt
supports it. Use only an existing field ID.
To change the name, extraction instruction, or data source of a field, provide only
the requested properties. Use cv, job_title, hiring_company, or report_date for source. Use report_date only for the report's own date.
To correct a location, select an offered choice ID and omit the other properties.
Leave field_id empty if the request is unclear, touches multiple fields, or asks to
add, delete, move between sections, change repeat groups, or edit the Word text."""


class ProposedCorrection(ContractModel):
    field_id: str | None = None
    choice_id: str | None = None
    label: FieldText | None = None
    description: FieldText | None = None
    source: Literal["cv"] | PositionKey | None = None
    date_style: ReportDateStyle | None = None


async def suggest_correction(
    word: WordEngine,
    executor: ModelExecutor,
    docx: bytes,
    review: MappingReview,
    instruction: str,
    *,
    draft_key: str,
) -> CorrectionResult:
    fields = {field.id: (field, group) for field, group in _fields(review.mapping)}
    package = await run_in_threadpool(Package, docx)
    locations = {
        entry.field_id: {choice.id: choice for choice in entry.choices}
        for entry in await run_in_threadpool(word.editable_targets, docx, review)
    }

    def excerpt(target: FieldTarget | None) -> dict[str, str] | None:
        if target is None:
            return None
        path = target.paragraph
        paragraph = package.paragraphs.get((path.part, path.children))
        return (
            {"text": paragraph.visible[:200], "section": paragraph.section[:120]}
            if paragraph is not None
            else None
        )

    response = await executor.execute(
        ModelRequest(
            purpose="template_analysis",
            system_prompt=_PROMPT,
            input_text=json.dumps(
                {
                    "fields": [
                        {
                            "id": field.id,
                            "label": field.label,
                            "description": field.description[:200],
                            "source": getattr(field.source, "key", "cv"),
                            "section": group.id if group else None,
                            "word": excerpt(field.target or field.required_target),
                            "choices": {
                                id_: choice.context[:160]
                                for id_, choice in locations.get(field.id, {}).items()
                            },
                        }
                        for field, group in fields.values()
                    ],
                    "instruction": instruction,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            response_schema=cast(
                dict[str, JsonValue], ProposedCorrection.model_json_schema()
            ),
            images=(),
            max_output_tokens=400,
        )
    )
    try:
        proposed = ProposedCorrection.model_validate_json(response.output_json)
        if proposed.field_id is None or proposed.field_id not in fields:
            return CorrectionResult()
        field, group = fields[proposed.field_id]
        if proposed.choice_id is not None:
            choice = locations.get(field.id, {}).get(proposed.choice_id)
            if choice is None or any(
                value is not None
                for value in (
                    proposed.label,
                    proposed.description,
                    proposed.source,
                    proposed.date_style,
                )
            ):
                return CorrectionResult()
            await run_in_threadpool(
                word.select_mapping_target,
                docx,
                review,
                field_id=field.id,
                choice_id=choice.id,
            )
            return CorrectionResult(
                suggestion=CorrectionSuggestion(
                    operation=LocationCorrection(
                        field_id=field.id, choice_id=choice.id
                    ),
                    context=choice.context,
                    paragraph_id=f"field-{field.id}",
                )
            )
        options = await run_in_threadpool(
            word.field_editor_options,
            docx,
            review,
            field_id=field.id,
            draft_key=draft_key,
        )
        group_id = group.id if group else None
        current = next(
            (
                choice
                for section in options.sections
                if section.group_id == group_id
                for choice in section.choices
                if choice.id == options.current_choice_id
            ),
            None,
        )
        if current is None:
            return CorrectionResult()
        source = field.source
        if proposed.source == "cv":
            source = CVSource(kind="cv")
        elif proposed.source is not None and (
            not isinstance(source, PositionSource) or source.key != proposed.source
        ):
            source = PositionSource(kind="position", key=proposed.source)
        if proposed.date_style is not None:
            if not isinstance(source, PositionSource) or source.key != "report_date":
                return CorrectionResult()
            source = source.model_copy(update={"date_style": proposed.date_style})
        change = EditField(
            kind="edit",
            field_id=field.id,
            label=proposed.label or field.label,
            description=proposed.description or field.description,
            source=source,
            group_id=group_id,
            choice_id=current.id,
        )
        if (change.label, change.description, change.source) == (
            field.label,
            field.description,
            field.source,
        ):
            return CorrectionResult()
        await run_in_threadpool(
            word.change_mapping_field, docx, review, change, draft_key=draft_key
        )
        return CorrectionResult(
            suggestion=CorrectionSuggestion(
                operation=change,
                context=current.context,
                paragraph_id=current.paragraph_id,
            )
        )
    except (
        ValidationError,
        InvalidMappingChoice,
        FieldEditError,
        MappingValidationError,
    ):
        return CorrectionResult()
