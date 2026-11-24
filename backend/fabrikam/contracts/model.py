from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import JsonValue

from .base import ContractModel
from .failures import ModelFailure


class ModelImage(ContractModel):
    page: int
    png_bytes: bytes


class ModelTool(ContractModel):
    name: str
    description: str
    parameters: dict[str, JsonValue]


class ModelToolCall(ContractModel):
    name: str
    arguments: str


class ModelRequest(ContractModel):
    purpose: Literal["template_analysis", "cv_extraction"]
    system_prompt: str
    input_text: str
    images: tuple[ModelImage, ...]
    response_schema: dict[str, JsonValue]
    max_output_tokens: int
    tools: tuple[ModelTool, ...] = ()


class ModelResponse(ContractModel):
    output_json: str = ""
    tool_calls: tuple[ModelToolCall, ...] = ()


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
    code: Literal["model_request_over_budget", "model_call_failed"] | ModelFailure

    def __init__(
        self,
        code: Literal["model_request_over_budget", "model_call_failed"] | ModelFailure,
    ) -> None:
        super().__init__(code)
        self.code = code


class ModelOutputTruncated(ModelExecutionError):
    def __init__(self) -> None:
        super().__init__(ModelFailure.OUTPUT_TRUNCATED)


class ModelExecutor(Protocol):
    async def execute(self, request: ModelRequest) -> ModelResponse: ...


class ModelProvider(Protocol):
    def estimate_input_tokens(self, request: ModelRequest) -> int: ...
    async def send(self, request: ModelRequest) -> ModelResponse: ...
