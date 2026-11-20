from __future__ import annotations

from .base import ContractModel


class PositionValues(ContractModel):
    job_title: str
    hiring_company: str


class RenderedReport(ContractModel):
    docx_bytes: bytes
    candidate_name: str | None


class KeepLabelField(ContractModel):
    field_id: str
    label: str
    group_path: tuple[str, ...]


class RenderError(ValueError):
    pass
