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

from .documents import CvVariant

type ProviderOutcome = ModelResponse | ModelRateLimited | ModelExecutionError


def _text_region(page: int, last_line: int) -> dict[str, object]:
    return {"kind": "text", "page": page, "first_line": 1, "last_line": last_line}


def selection_response(response: ModelResponse) -> ModelResponse:
    raw = json.loads(response.output_json)
    return ModelResponse(
        output_json=json.dumps({key: raw[key] for key in ("is_cv", "cv_regions")})
    )


def extraction_response(response: ModelResponse) -> ModelResponse:
    raw = json.loads(response.output_json)
    return ModelResponse(output_json=json.dumps({"root": raw["root"]}))


def cv_response(
    variant: CvVariant = "cv",
    *,
    version: Literal["v1", "v2"] = "v2",
    phase: Literal["text", "image"] = "text",
) -> ModelResponse:
    if variant in {"letter", "invoice", "unverified"} or (
        variant == "combined-scan" and phase == "text"
    ):
        return ModelResponse(
            output_json='{"is_cv":false,"cv_regions":[],"root":{"fields":{},"groups":{}}}'
        )

    result = json.loads(Path(__file__).with_name("v2-result.json").read_bytes())
    root = result["root"]
    fields = root["fields"]
    employer = root["groups"]["employment"][0]
    roles = employer["groups"]["roles"]
    regions: list[dict[str, object]] = [_text_region(1, 4), _text_region(2, 1)]
    if variant in {"sparse", "combined-scan"}:
        fields["professional_membership"] = None
        root["groups"]["employment"] = []
        if variant == "sparse":
            regions = [_text_region(1, 4)]
        else:
            regions = [{"kind": "image", "page": 2, "bbox": [0, 0, 1, 1]}]
            fields["candidate_name"]["evidence"] = [
                {
                    "kind": "image",
                    "page": 2,
                    "bbox": [0.06, 0.09, 0.20, 0.12],
                    "transcription": "Alex Example",
                }
            ]
    elif variant == "columns" or (variant == "scan" and phase == "text"):
        roles.pop()
        regions.pop()
    elif variant == "missing":
        fields["professional_membership"] = None
        regions[0] = _text_region(1, 3)
    elif variant == "combined":
        regions = [_text_region(2, 4), _text_region(3, 1)]
        for scope in (fields, employer["fields"], *(role["fields"] for role in roles)):
            for value in scope.values():
                if value:
                    value["evidence"][0]["page"] += 1
    elif variant == "revised":
        title = roles[1]["fields"]["title"]
        title["value"] = "Principal Engineer"
        for field in roles[1]["fields"].values():
            field["evidence"][0]["quote"] = "Principal Engineer, Mar 2023–Present"
    elif variant == "scan":
        regions[1] = {"kind": "image", "page": 2, "bbox": [0, 0, 1, 1]}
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
            del fields[field]
    result["cv_regions"] = regions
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
