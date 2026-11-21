"""Deterministic engine doubles for exercising the real portal and queue."""

import hashlib
from datetime import UTC, datetime, timedelta
from io import BytesIO
from zipfile import BadZipFile, ZipFile

import pymupdf
from docx import Document
from fabrikam.contracts.extraction import (
    CvSelection,
    ExtractionRequest,
    ExtractionResult,
    RequestedField,
    ResultItem,
    SaveCvSelection,
    SupportedValue,
    TextEvidence,
    TextRegion,
)
from fabrikam.contracts.model import ModelExecutor, ModelRequest, ModelResponse
from fabrikam.contracts.render import PositionValues, RenderedReport
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    CVSource,
    ElementPath,
    Field,
    InvalidMappingChoice,
    MappingIssue,
    MappingReview,
    MappingSummary,
    MappingValidationError,
    ReviewField,
    TargetChoice,
    TemplateMapping,
    TextTarget,
)

MEMBER = "professional_membership"


def model_request(purpose: str) -> ModelRequest:
    return ModelRequest.model_validate(
        {
            "purpose": purpose,
            "system_prompt": "Synthetic test",
            "input_text": "",
            "images": (),
            "response_schema": {},
            "max_output_tokens": 10,
        }
    )


class Clock:
    def __init__(self) -> None:
        self.time = datetime(2026, 11, 20, 12, tzinfo=UTC)
        self.waits: list[float] = []

    def __call__(self) -> datetime:
        return self.time

    def advance(self, seconds: float) -> None:
        self.time += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.advance(seconds)


class Provider:
    def __init__(self) -> None:
        self.calls: list[ModelRequest] = []
        self.outcomes: list[ModelResponse | Exception] = []
        self.estimate = 100

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return self.estimate

    async def send(self, request: ModelRequest) -> ModelResponse:
        self.calls.append(request)
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return ModelResponse(output_json="{}")


class Word:
    def __init__(self) -> None:
        self.render_calls = 0

    def validate_docx_upload(self, docx_bytes: bytes) -> None:
        try:
            with ZipFile(BytesIO(docx_bytes)) as archive:
                archive.getinfo("word/document.xml")
            Document(BytesIO(docx_bytes))
        except (BadZipFile, KeyError, ValueError):
            raise UploadFormatError("invalid_docx") from None

    async def analyze_template(
        self, docx_bytes: bytes, *, executor: ModelExecutor
    ) -> MappingReview:
        await executor.execute(model_request("template_analysis"))
        doc = Document(BytesIO(docx_bytes))
        locations = [
            i for i, p in enumerate(doc.paragraphs) if p.text.startswith("Membership:")
        ]
        fields: tuple[Field, ...] = ()
        issues: tuple[MappingIssue, ...] = ()
        if locations:
            choices = tuple(
                TargetChoice(
                    id=f"choice-{i}",
                    context=f"Membership in section {i}",
                    target=TextTarget(
                        kind="text",
                        paragraph=ElementPath(part="/word/document.xml", children=(i,)),
                        start=12,
                        end=24,
                    ),
                    removable_block=None,
                )
                for i in range(1, len(locations) + 1)
            )
            fields = (
                Field(
                    id=MEMBER,
                    label="Membership",
                    description="Professional membership",
                    source=CVSource(kind="cv"),
                    target=choices[0].target if len(choices) == 1 else None,
                    removable_block=None,
                ),
            )
            if len(choices) > 1:
                issues = (
                    MappingIssue(
                        code="ambiguous_target",
                        severity="blocking",
                        message="Choose a membership location.",
                        field_id=MEMBER,
                        group_id=None,
                        location=None,
                        choices=choices,
                    ),
                )
        return MappingReview(
            mapping=TemplateMapping(
                docx_sha256=hashlib.sha256(docx_bytes).hexdigest(),
                fields=fields,
                groups=(),
                protected_regions=(),
                candidate_name_field_id=None,
            ),
            issues=issues,
        )

    def describe_mapping(
        self, docx_bytes: bytes, review: MappingReview
    ) -> MappingSummary:
        return MappingSummary(
            fields=tuple(
                ReviewField(
                    field_id=field.id,
                    label=field.label,
                    description=field.description,
                    source=field.source,
                    target_context="Membership" if field.target else None,
                    can_remove_line=False,
                )
                for field in review.mapping.fields
            ),
            groups=(),
            protected_regions=(),
            candidate_name_field_id=None,
        )

    def select_mapping_target(
        self, docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
    ) -> MappingReview:
        for issue in review.issues:
            if issue.field_id != field_id:
                continue
            for choice in issue.choices:
                if choice.id == choice_id:
                    fields = tuple(
                        field.model_copy(update={"target": choice.target})
                        if field.id == field_id
                        else field
                        for field in review.mapping.fields
                    )
                    return MappingReview(
                        mapping=review.mapping.model_copy(update={"fields": fields}),
                        issues=(),
                    )
        raise InvalidMappingChoice()

    def validate_approved_mapping(
        self, docx_bytes: bytes, mapping: TemplateMapping
    ) -> None:
        if any(field.target is None for field in mapping.fields):
            raise MappingValidationError()

    def build_extraction_request(
        self, template_version_id: str, mapping: TemplateMapping
    ) -> ExtractionRequest:
        return ExtractionRequest(
            template_version_id=template_version_id,
            fields=tuple(
                RequestedField(id=field.id, description=field.description)
                for field in mapping.fields
            ),
            groups=(),
        )

    def render_report(
        self,
        docx_bytes: bytes,
        mapping: TemplateMapping,
        position: PositionValues,
        extraction: ExtractionResult,
    ) -> RenderedReport:
        self.render_calls += 1
        doc = Document()
        doc.add_paragraph(position.job_title)
        for value in extraction.root.fields.values():
            if value:
                doc.add_paragraph(value.value)
        output = BytesIO()
        doc.save(output)
        return RenderedReport(
            docx_bytes=output.getvalue(), candidate_name="Alex Example"
        )


class Pdf:
    def validate_pdf_upload(self, pdf_bytes: bytes) -> None:
        try:
            with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
                if not doc.is_pdf or not doc.page_count or doc.is_encrypted:
                    raise ValueError
                doc[0]
        except (RuntimeError, ValueError):
            raise UploadFormatError("invalid_pdf") from None

    async def extract_cv(
        self,
        pdf_bytes: bytes,
        request: ExtractionRequest,
        *,
        executor: ModelExecutor,
        selection: CvSelection | None = None,
        save_selection: SaveCvSelection | None = None,
    ) -> ExtractionResult:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
            text = [page.get_text() for page in document]
        if selection is None:
            await executor.execute(model_request("cv_extraction"))
            is_cv = not text[0].startswith("Application letter")
            selection = CvSelection(
                is_cv=is_cv,
                cv_regions=(
                    (TextRegion(kind="text", page=1, first_line=1, last_line=1),)
                    if is_cv
                    else ()
                ),
            )
            if save_selection is not None:
                await save_selection(selection)
        if not selection.is_cv:
            return ExtractionResult(is_cv=False, root=ResultItem(fields={}, groups={}))
        await executor.execute(model_request("cv_extraction"))
        fields: dict[str, SupportedValue | None] = {}
        for page, content in enumerate(text, start=1):
            for role in ("Principal Engineer", "Lead Engineer"):
                if role in content:
                    fields["role"] = SupportedValue(
                        value=role,
                        evidence=(TextEvidence(kind="text", page=page, quote=role),),
                    )
        if any(field.id == MEMBER for field in request.fields):
            fields[MEMBER] = SupportedValue(
                value="Synthetic Engineering Guild",
                evidence=(
                    TextEvidence(
                        kind="text", page=1, quote="Synthetic Engineering Guild"
                    ),
                ),
            )
        return ExtractionResult(is_cv=True, root=ResultItem(fields=fields, groups={}))
