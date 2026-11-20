"""Synthetic model-provider scripts shared by extraction and integration tests."""

import json
from collections import deque
from pathlib import Path
from typing import Literal

from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)

type CvVariant = Literal["cv", "revised", "letter", "columns", "scan"]
type ProviderOutcome = ModelResponse | ModelRateLimited | ModelExecutionError


def cv_response(
    variant: CvVariant = "cv",
    *,
    version: Literal["v1", "v2"] = "v2",
    phase: Literal["text", "image"] = "text",
) -> ModelResponse:
    result = json.loads(Path(__file__).with_name("v2-result.json").read_bytes())
    root = result["root"]
    roles = root["groups"]["employment"][0]["groups"]["roles"]
    if variant == "letter":
        result["document_kind"] = "cover_letter"
        root["fields"]["professional_membership"] = None
        root["groups"]["employment"] = []
    elif variant == "columns" or (variant == "scan" and phase == "text"):
        roles.pop()
    elif variant == "revised":
        title = roles[1]["fields"]["title"]
        title["value"] = "Principal Engineer"
        for field in roles[1]["fields"].values():
            field["evidence"][0]["quote"] = "Principal Engineer, Mar 2023–Present"
    elif variant == "scan":
        for field in roles[1]["fields"].values():
            field["evidence"] = [
                {
                    "kind": "image",
                    "page": 2,
                    "bbox": [0.05, 0.05, 0.45, 0.20],
                    "transcription": "Lead Engineer, Mar 2023–Present",
                }
            ]
    if version == "v1":
        for field in ("professional_membership", "location"):
            del root["fields"][field]
    return ModelResponse(output_json=json.dumps(result, ensure_ascii=False))


class ScriptedModelProvider:
    def __init__(
        self, *outcomes: ProviderOutcome, estimated_input_tokens: int = 600
    ) -> None:
        self._outcomes = deque(outcomes)
        self._estimate = estimated_input_tokens
        self.requests: list[ModelRequest] = []

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return self._estimate

    async def send(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        outcome = self._outcomes.popleft()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
