from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field as PydanticField

from .base import ContractModel


class RequestedField(ContractModel):
    id: str
    description: str


class RequestedGroup(ContractModel):
    id: str
    fields: tuple[RequestedField, ...]
    groups: tuple[RequestedGroup, ...]


class ExtractionRequest(ContractModel):
    template_version_id: str
    fields: tuple[RequestedField, ...]
    groups: tuple[RequestedGroup, ...]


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


type DocumentKind = Literal["cv", "cover_letter", "other", "unknown"]


class ExtractionResult(ContractModel):
    document_kind: DocumentKind
    root: ResultItem


class ExtractionError(ValueError):
    pass
