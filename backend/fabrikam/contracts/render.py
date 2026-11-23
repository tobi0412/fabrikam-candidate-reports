from __future__ import annotations

from datetime import UTC, date, datetime

from pydantic import Field

from .base import ContractModel
from .word import PositionKey


class PositionValues(ContractModel):
    job_title: str
    hiring_company: str
    report_date: date = Field(default_factory=lambda: datetime.now(UTC).date())

    def field_value(self, key: PositionKey) -> str:
        if key == "report_date":
            return self.report_date.isoformat()
        return getattr(self, key)


class RenderedReport(ContractModel):
    docx_bytes: bytes
    candidate_name: str | None


class RenderError(ValueError):
    pass
