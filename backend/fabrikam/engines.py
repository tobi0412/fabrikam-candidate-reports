from typing import Protocol

from fabrikam import docx, extraction
from fabrikam.contracts.extraction import ExtractionRequest, ExtractionResult
from fabrikam.contracts.model import ModelExecutor
from fabrikam.contracts.render import KeepLabelField, PositionValues, RenderedReport
from fabrikam.contracts.word import MappingReview, MappingSummary, TemplateMapping


class WordEngine(Protocol):
    def validate_docx_upload(self, docx_bytes: bytes) -> None: ...
    async def analyze_template(
        self, docx_bytes: bytes, *, executor: ModelExecutor
    ) -> MappingReview: ...
    def describe_mapping(
        self, docx_bytes: bytes, review: MappingReview
    ) -> MappingSummary: ...
    def select_mapping_target(
        self, docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
    ) -> MappingReview: ...
    def validate_approved_mapping(
        self, docx_bytes: bytes, mapping: TemplateMapping
    ) -> None: ...
    def keep_label_fields(
        self, mapping: TemplateMapping
    ) -> tuple[KeepLabelField, ...]: ...
    def build_extraction_request(
        self, template_version_id: str, mapping: TemplateMapping
    ) -> ExtractionRequest: ...
    def render_report(
        self,
        docx_bytes: bytes,
        mapping: TemplateMapping,
        position: PositionValues,
        extraction: ExtractionResult,
        keep_label_field_ids: frozenset[str],
    ) -> RenderedReport: ...


class PdfEngine(Protocol):
    def validate_pdf_upload(self, pdf_bytes: bytes) -> None: ...
    async def extract_cv(
        self, pdf_bytes: bytes, request: ExtractionRequest, *, executor: ModelExecutor
    ) -> ExtractionResult: ...


def default_word() -> WordEngine:
    # The document work package supplies this interface after integration.
    return docx  # type: ignore[return-value]


def default_pdf() -> PdfEngine:
    # The extraction work package supplies this interface after integration.
    return extraction  # type: ignore[return-value]
