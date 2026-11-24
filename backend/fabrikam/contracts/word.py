from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field as PydanticField
from pydantic import StringConstraints, model_validator

from fabrikam.contracts.report_dates import ReportDateStyle

from .base import ContractModel
from .failures import TemplateFailure

type WordRegion = TextTarget | BlockTarget
type InsertionAnchor = Literal["after_tab", "empty_cell"]
type FieldTarget = Annotated[
    TextTarget | InsertionTarget, PydanticField(discriminator="kind")
]
type PositionKey = Literal["job_title", "hiring_company", "report_date"]
type MappingIssueCode = Literal[
    "ambiguous_target",
    "target_not_found",
    "fixed_or_editable",
    "overlapping_targets",
    "unsupported_structure",
    "no_removable_block",
]


class ElementPath(ContractModel):
    part: str
    children: tuple[int, ...]


class TextTarget(ContractModel):
    kind: Literal["text"]
    paragraph: ElementPath
    start: int
    end: int


class InsertionTarget(ContractModel):
    kind: Literal["insert"]
    paragraph: ElementPath
    anchor: InsertionAnchor


class BlockTarget(ContractModel):
    kind: Literal["block"]
    container: ElementPath
    start: int
    end: int


class CVSource(ContractModel):
    kind: Literal["cv"]


class PositionSource(ContractModel):
    kind: Literal["position"]
    key: PositionKey
    date_style: ReportDateStyle | None = PydanticField(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_style_source(self) -> Self:
        if self.date_style is not None and self.key != "report_date":
            raise ValueError("Only a report date can have a calendar format.")
        return self

    def report_date_style(self) -> ReportDateStyle:
        return self.date_style or ReportDateStyle()


class Field(ContractModel):
    id: str
    label: str
    description: str
    source: Annotated[CVSource | PositionSource, PydanticField(discriminator="kind")]
    target: FieldTarget | None
    removable_block: BlockTarget | None
    required_target: FieldTarget | None = None
    candidate_name_copy: bool = False


class RepeatGroup(ContractModel):
    id: str
    block: BlockTarget
    fields: tuple[Field, ...]
    groups: tuple[RepeatGroup, ...]


class ProtectedRegion(ContractModel):
    kind: Literal["fixed_text", "comments"]
    region: Annotated[WordRegion, PydanticField(discriminator="kind")]


class TemplateMapping(ContractModel):
    docx_sha256: str
    fields: tuple[Field, ...]
    groups: tuple[RepeatGroup, ...]
    protected_regions: tuple[ProtectedRegion, ...]
    candidate_name_field_id: str | None
    cleared_markers: tuple[TextTarget, ...] = ()
    report_guidance: tuple[TextTarget, ...] = ()
    omitted_examples: tuple[BlockTarget, ...] = ()


class TargetChoice(ContractModel):
    id: str
    context: str
    target: FieldTarget
    removable_block: BlockTarget | None


class EditableFieldTargets(ContractModel):
    field_id: str
    choices: tuple[TargetChoice, ...]


class MappingIssue(ContractModel):
    code: MappingIssueCode
    message: str
    severity: Literal["warning", "blocking"]
    field_id: str | None
    group_id: str | None
    location: str | None
    choices: tuple[TargetChoice, ...]


class MappingReview(ContractModel):
    mapping: TemplateMapping
    issues: tuple[MappingIssue, ...]


class ReviewField(ContractModel):
    field_id: str
    label: str
    description: str
    source: Annotated[CVSource | PositionSource, PydanticField(discriminator="kind")]
    target_context: str | None
    can_remove_line: bool


class ReviewGroup(ContractModel):
    group_id: str
    context: str
    fields: tuple[ReviewField, ...]
    groups: tuple[ReviewGroup, ...]


class ReviewRegion(ContractModel):
    kind: Literal["fixed_text", "comments"]
    context: str


class ReviewHeading(ContractModel):
    id: str
    label: str
    order: tuple[int, ...]


class ReviewPosition(ContractModel):
    order: tuple[int, ...]
    headings: tuple[ReviewHeading, ...]


class DocumentOutline(ContractModel):
    fields: dict[str, ReviewPosition]
    groups: dict[str, tuple[int, ...]]


class MappingSummary(ContractModel):
    fields: tuple[ReviewField, ...]
    groups: tuple[ReviewGroup, ...]
    protected_regions: tuple[ReviewRegion, ...]
    candidate_name_field_id: str | None
    document_outline: DocumentOutline | None = None


class FieldLocation(ContractModel):
    paragraph_id: str
    target_id: str
    id: str
    context: str
    excerpt: str
    headings: tuple[ReviewHeading, ...] = ()


class FieldSection(ContractModel):
    group_id: str | None
    path: tuple[str, ...]
    choices: tuple[FieldLocation, ...]


class FieldRemoval(ContractModel):
    blocked_reason: str | None = None
    context: str | None = None
    excerpt: str | None = None
    paragraph_id: str | None = None


class FieldEditorOptions(ContractModel):
    sections: tuple[FieldSection, ...]
    current_group_id: str | None
    current_choice_id: str | None
    removal: FieldRemoval | None


type FieldText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$"
    ),
]


class FieldDetails(ContractModel):
    label: FieldText
    description: FieldText
    source: Annotated[CVSource | PositionSource, PydanticField(discriminator="kind")]
    group_id: str | None
    choice_id: str


class AddField(FieldDetails):
    kind: Literal["add"]


class EditField(FieldDetails):
    kind: Literal["edit"]
    field_id: str


class RemoveField(ContractModel):
    kind: Literal["remove"]
    field_id: str


type FieldChange = Annotated[
    AddField | EditField | RemoveField, PydanticField(discriminator="kind")
]


class LocationCorrection(ContractModel):
    kind: Literal["location"] = "location"
    field_id: str
    choice_id: str


class CorrectionSuggestion(ContractModel):
    operation: Annotated[
        LocationCorrection | EditField, PydanticField(discriminator="kind")
    ]
    context: str
    paragraph_id: str


class CorrectionResult(ContractModel):
    suggestion: CorrectionSuggestion | None = None


class InvalidMappingChoice(ValueError):
    pass


class FieldEditError(ValueError):
    pass


class MappingValidationError(ValueError):
    def __init__(
        self, message: str = "", *, code: TemplateFailure | None = None
    ) -> None:
        super().__init__(message)
        self.code = code


class DocumentPage(ContractModel):
    width: Annotated[float, PydanticField(ge=36)]
    height: Annotated[float, PydanticField(ge=36)]
    image: Annotated[str, PydanticField(pattern=r"^[A-Za-z0-9+/]+={0,2}$")]
    text: Annotated[str, PydanticField(max_length=25000)]


class DocumentLocation(ContractModel):
    page: Annotated[int, PydanticField(ge=0, lt=24)]
    top: Annotated[float, PydanticField(ge=0, le=1)]


class DocumentPages(ContractModel):
    pages: Annotated[list[DocumentPage], PydanticField(min_length=1, max_length=24)]
    locations: Annotated[dict[str, DocumentLocation], PydanticField(max_length=5000)]
