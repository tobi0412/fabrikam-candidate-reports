from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import Field

from .base import ContractModel


class PositionValues(ContractModel):
    job_title: str
    hiring_company: str
    report_date: date = Field(default_factory=lambda: datetime.now(UTC).date())

    def field_value(self, key: Literal["job_title", "hiring_company"]) -> str:
        return getattr(self, key)


class RenderedReport(ContractModel):
    docx_bytes: bytes
    candidate_name: str | None


class RenderError(ValueError):
    pass
