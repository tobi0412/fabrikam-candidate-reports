from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from datetime import date
from typing import Annotated, Literal

from pydantic import Field as PydanticField

from .base import ContractModel
from .failures import ExtractionFailure
from .report_dates import ReportDateStyle


class RequestedField(ContractModel):
    id: str
    description: str


class RequestedReportDate(RequestedField):
    style: ReportDateStyle


def formatted_report_dates(
    fields: Iterable[RequestedReportDate], as_of: date
) -> dict[str, str]:
    return {field.id: field.style.display(as_of) for field in fields}


class RequestedGroup(ContractModel):
    id: str
    fields: tuple[RequestedField, ...]
    groups: tuple[RequestedGroup, ...]


class ExtractionRequest(ContractModel):
    template_version_id: str
    report_dates: tuple[RequestedReportDate, ...] = ()
    fields: tuple[RequestedField, ...]
    groups: tuple[RequestedGroup, ...]


type PageBox = tuple[float, float, float, float]


class TextRegion(ContractModel):
    kind: Literal["text"]
    page: int
    first_line: int
    last_line: int


class ImageRegion(ContractModel):
    kind: Literal["image"]
    page: int
    bbox: PageBox


type CvRegion = Annotated[TextRegion | ImageRegion, PydanticField(discriminator="kind")]


class CvSelection(ContractModel):
    is_cv: bool
    cv_regions: tuple[CvRegion, ...]


type SaveCvSelection = Callable[[CvSelection], Awaitable[None]]


class TextEvidence(ContractModel):
    kind: Literal["text"]
    page: int
    quote: str


class ImageEvidence(ContractModel):
    kind: Literal["image"]
    page: int
    bbox: tuple[float, float, float, float]
    transcription: str


type Evidence = Annotated[
    TextEvidence | ImageEvidence, PydanticField(discriminator="kind")
]


class SupportedValue(ContractModel):
    value: str
    evidence: tuple[Evidence, ...]


class ResultItem(ContractModel):
    fields: dict[str, SupportedValue | None]
    groups: dict[str, tuple[ResultItem, ...]]


class ExtractionResult(ContractModel):
    is_cv: bool
    root: ResultItem
    report_dates: dict[str, str] = PydanticField(
        default_factory=dict, exclude_if=lambda dates: not dates
    )


class ExtractionError(ValueError):
    def __init__(
        self, message: str = "", *, code: ExtractionFailure | None = None
    ) -> None:
        super().__init__(message)
        self.code = code


type CvRepairReason = Literal["response_shape", "mapping_keys"]


class CvExtractionRepair(ContractModel):
    status: Literal["repair_ready", "repair_started"]
    reason: CvRepairReason
