from __future__ import annotations
from datetime import datetime
from typing import Literal, Protocol
from pydantic import JsonValue
from .base import ContractModel


class ModelImage(ContractModel):
    page: int
    png_bytes: bytes


class ModelRequest(ContractModel):
    purpose: Literal["template_analysis", "cv_extraction"]
    system_prompt: str
    input_text: str
    images: tuple[ModelImage, ...]
    response_schema: dict[str, JsonValue]
    max_output_tokens: int


class ModelResponse(ContractModel):
    output_json: str


class ModelRateLimited(Exception):
    rejected_at: datetime
    retry_not_before: datetime | None

    def __init__(
        self, rejected_at: datetime, retry_not_before: datetime | None = None
    ) -> None:
        super().__init__("model_rate_limited")
        self.rejected_at = rejected_at
        self.retry_not_before = retry_not_before


class ModelExecutionError(Exception):
    code: Literal["model_request_over_budget", "model_call_failed"]

    def __init__(
        self, code: Literal["model_request_over_budget", "model_call_failed"]
    ) -> None:
        super().__init__(code)
        self.code = code


class ModelExecutor(Protocol):
    async def execute(self, request: ModelRequest) -> ModelResponse: ...


class ModelProvider(Protocol):
    def estimate_input_tokens(self, request: ModelRequest) -> int: ...
    async def send(self, request: ModelRequest) -> ModelResponse: ...
