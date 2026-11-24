from datetime import date
from typing import Protocol

from fabrikam import docx
from fabrikam.contracts.extraction import (
    CvSelection,
    ExtractionRequest,
    ExtractionResult,
    SaveCvSelection,
)
from fabrikam.contracts.model import ModelExecutor
from fabrikam.contracts.render import PositionValues, RenderedReport
from fabrikam.contracts.word import (
    EditableFieldTargets,
    FieldChange,
    FieldEditorOptions,
    MappingReview,
    MappingSummary,
    TemplateMapping,
)
from fabrikam.extraction import two_stage


class WordEngine(Protocol):
    def validate_docx_upload(self, docx_bytes: bytes) -> None: ...
    async def analyze_template(
        self, docx_bytes: bytes, *, executor: ModelExecutor
    ) -> MappingReview: ...
    def describe_mapping(
        self, docx_bytes: bytes, review: MappingReview
    ) -> MappingSummary: ...
    def editable_targets(
        self, docx_bytes: bytes, review: MappingReview
    ) -> tuple[EditableFieldTargets, ...]: ...
    def select_mapping_target(
        self, docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
    ) -> MappingReview: ...
    def field_editor_options(
        self,
        docx_bytes: bytes,
        review: MappingReview,
        *,
        field_id: str | None,
        draft_key: str,
    ) -> FieldEditorOptions: ...
    def change_mapping_field(
        self,
        docx_bytes: bytes,
        review: MappingReview,
        change: FieldChange,
        *,
        draft_key: str,
    ) -> MappingReview: ...
    def validate_approved_mapping(
        self, docx_bytes: bytes, mapping: TemplateMapping
    ) -> None: ...
    def render_mapping_preview(
        self, docx_bytes: bytes, review: MappingReview
    ) -> bytes: ...
    def build_extraction_request(
        self, template_version_id: str, mapping: TemplateMapping
    ) -> ExtractionRequest: ...
    def render_report(
        self,
        docx_bytes: bytes,
        mapping: TemplateMapping,
        position: PositionValues,
        extraction: ExtractionResult,
    ) -> RenderedReport: ...


class PdfEngine(Protocol):
    def validate_pdf_upload(self, pdf_bytes: bytes) -> None: ...
    async def extract_cv(
        self,
        pdf_bytes: bytes,
        request: ExtractionRequest,
        *,
        executor: ModelExecutor,
        position: PositionValues | None = None,
        report_date: date | None = None,
        selection: CvSelection | None = None,
        save_selection: SaveCvSelection | None = None,
    ) -> ExtractionResult: ...


def default_word() -> WordEngine:
    # The document work package supplies this interface after integration.
    return docx  # type: ignore[return-value]


def default_pdf() -> PdfEngine:
    return two_stage
