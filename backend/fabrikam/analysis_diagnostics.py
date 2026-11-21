"""Allowlisted worker diagnostics for template analysis."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from time import monotonic
from typing import Literal

from pydantic import ValidationError

from fabrikam.contracts.word import MappingValidationError

type Stage = Literal[
    "analysis", "word_mapping", "word_summary", "azure", "slot_validation"
]

_trace: ContextVar[str | None] = ContextVar("template_analysis_trace", default=None)
_MAPPING_REASONS = {
    "The Word package could not be opened.": "invalid_word_package",
    "The model returned an invalid Word mapping.": "invalid_model_schema",
    "The model used an unknown Word location.": "unknown_word_location",
    "The model assigned a Word slot more than once.": "duplicate_word_slot",
    "The model did not select a valid repeat block.": "invalid_repeat_block",
    "The model used an invalid fixed sample location.": "invalid_fixed_sample",
    "The Candidate name must refer to a root CV field.": "invalid_candidate_name",
    "The mapping belongs to a different Word package.": "word_package_mismatch",
    "The mapping has invalid field or group metadata.": "invalid_mapping_metadata",
}
_STAGES = frozenset(
    ("analysis", "word_mapping", "word_summary", "azure", "slot_validation")
)
_METRICS = frozenset(
    (
        "status",
        "provider_ms",
        "connect_ms",
        "tls_ms",
        "headers_ms",
        "phase_ms",
        "warnings",
        "blockers",
        "fields",
        "groups",
    )
)
_CODES = frozenset(
    (
        *_MAPPING_REASONS.values(),
        "started",
        "reviewable",
        "validation_error",
        "mapping_validation_error",
        "type_error",
        "value_error",
        "unexpected_error",
        "model_call_failed",
        "model_request_over_budget",
        "model_rate_limited",
        "stop",
        "length",
        "content_filter",
        "tool_calls",
        "function_call",
        "other_finish",
        "empty_content",
        "no_choice",
        "invalid_completion",
        "http_error",
        "connect_error",
        "timeout",
        "transport_error",
        "repeat_cross_story",
        "repeat_reversed",
        "repeat_matches_parent",
        "repeat_unresolved",
        "retry_after_present",
        "retry_after_absent",
        "schema_missing",
        "schema_extra",
        "schema_invalid_json",
        "schema_invalid_value",
    )
)


def active() -> bool:
    return _trace.get() is not None


@contextmanager
def template_trace(job_id: str) -> Iterator[None]:
    trace = sha256(job_id.encode()).hexdigest()[:16]
    token = _trace.set(trace)
    try:
        yield
    finally:
        _trace.reset(token)


def elapsed_ms(start: float) -> int:
    return round((monotonic() - start) * 1000)


def event(stage: Stage, code: str, **metrics: int) -> None:
    trace = _trace.get()
    if (
        trace is not None
        and stage in _STAGES
        and code in _CODES
        and all(
            key in _METRICS and type(value) is int for key, value in metrics.items()
        )
    ):
        print(
            "template_diagnostic "
            + json.dumps({"job": trace, "stage": stage, "code": code, **metrics}),
            file=sys.stderr,
            flush=True,
        )


def word_failure(error: Exception) -> str:
    if isinstance(error, MappingValidationError):
        if len(error.args) == 1 and type(error.args[0]) is str:
            return _MAPPING_REASONS.get(error.args[0], "mapping_validation_error")
        return "mapping_validation_error"
    if isinstance(error, ValidationError):
        return "validation_error"
    if isinstance(error, TypeError):
        return "type_error"
    if isinstance(error, ValueError):
        return "value_error"
    return "unexpected_error"


def schema_failure(error: ValidationError) -> str:
    types = {
        detail["type"]
        for detail in error.errors(
            include_url=False, include_context=False, include_input=False
        )
    }
    if "json_invalid" in types:
        return "schema_invalid_json"
    if "missing" in types:
        return "schema_missing"
    if "extra_forbidden" in types:
        return "schema_extra"
    return "schema_invalid_value"
