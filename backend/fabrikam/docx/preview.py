"""Render a reviewable mapping with synthetic report values."""

from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.word import (
    CVSource,
    Field,
    MappingReview,
    MappingValidationError,
    RepeatGroup,
)

from .render import render_report


def render_mapping_preview(docx_bytes: bytes, review: MappingReview) -> bytes:
    if any(issue.severity == "blocking" for issue in review.issues):
        raise MappingValidationError(
            "Resolve the blocking mapping issues before preview."
        )
    mapping = review.mapping

    def sample_value(field: Field) -> SupportedValue:
        value = (
            "Sample Candidate"
            if field.id == mapping.candidate_name_field_id
            else f"Sample {field.id.replace('_', ' ')}"
        )
        return SupportedValue(
            value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
        )

    def sample_item(
        fields: tuple[Field, ...], groups: tuple[RepeatGroup, ...]
    ) -> ResultItem:
        return ResultItem(
            fields={
                field.id: sample_value(field)
                for field in fields
                if isinstance(field.source, CVSource)
            },
            groups={
                group.id: (item,)
                for group in groups
                if (item := sample_item(group.fields, group.groups)).fields
                or item.groups
            },
        )

    return render_report(
        docx_bytes,
        mapping,
        PositionValues(
            job_title="Sample Job Title", hiring_company="Sample Hiring Company"
        ),
        ExtractionResult(is_cv=True, root=sample_item(mapping.fields, mapping.groups)),
    ).docx_bytes
