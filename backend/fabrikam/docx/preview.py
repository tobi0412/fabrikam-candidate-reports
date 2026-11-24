"""Render a reviewable mapping with synthetic report values."""

from datetime import date

from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
    formatted_report_dates,
)
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.word import (
    CVSource,
    Field,
    MappingReview,
    MappingValidationError,
    RepeatGroup,
)

from .render import mapped_report_dates, render_report

SAMPLE_POSITION = PositionValues(
    job_title="Sample Job Title",
    hiring_company="Sample Hiring Company",
    report_date=date(2030, 1, 15),
)


def render_mapping_preview(docx_bytes: bytes, review: MappingReview) -> bytes:
    if any(issue.severity == "blocking" for issue in review.issues):
        raise MappingValidationError(
            "Resolve the blocking mapping issues before preview."
        )
    mapping = review.mapping

    def sample_value(field: Field, record: int | None) -> SupportedValue:
        value = (
            "Sample Candidate"
            if field.id == mapping.candidate_name_field_id
            else f"Sample {field.label}"
        )
        if record is not None:
            value = f"{value} {record}"
        return SupportedValue(
            value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
        )

    def sample_item(
        fields: tuple[Field, ...],
        groups: tuple[RepeatGroup, ...],
        record: int | None = None,
    ) -> ResultItem:
        samples: dict[str, tuple[ResultItem, ...]] = {}
        for group in groups:
            records = (1, 2) if record is None else (record,)
            items = tuple(
                item
                for index in records
                if (item := sample_item(group.fields, group.groups, index)).fields
                or item.groups
            )
            if items:
                samples[group.id] = items
        return ResultItem(
            fields={
                field.id: sample_value(field, record)
                for field in fields
                if isinstance(field.source, CVSource) and not field.candidate_name_copy
            },
            groups=samples,
        )

    return render_report(
        docx_bytes,
        mapping,
        SAMPLE_POSITION,
        ExtractionResult(
            is_cv=True,
            root=sample_item(mapping.fields, mapping.groups),
            report_dates=formatted_report_dates(
                mapped_report_dates(mapping), SAMPLE_POSITION.report_date
            ),
        ),
    ).docx_bytes
