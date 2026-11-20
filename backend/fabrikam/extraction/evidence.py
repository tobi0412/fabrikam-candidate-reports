from __future__ import annotations

import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate
from json import dumps
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from fabrikam.contracts.base import ContractModel
from fabrikam.contracts.extraction import (
    DocumentKind,
    Evidence,
    ExtractionError,
    ExtractionRequest,
    ExtractionResult,
    RequestedGroup,
    ResultItem,
    SupportedValue,
    TextEvidence,
)

from .pdf import comparable_text


class _RawValue(ContractModel):
    value: str
    evidence: tuple[JsonValue, ...]


class _RawItem(ContractModel):
    fields: dict[str, _RawValue | None]
    groups: dict[str, tuple[_RawItem, ...]]


class _TextRegion(ContractModel):
    kind: Literal["text"]
    page: int
    first_line: int
    last_line: int


class _ImageRegion(ContractModel):
    kind: Literal["image"]
    page: int
    bbox: tuple[float, float, float, float]


type _Region = Annotated[_TextRegion | _ImageRegion, Field(discriminator="kind")]


class _SourceSelection(ContractModel):
    document_kind: DocumentKind
    cv_regions: tuple[_Region, ...]


class _RawResult(_SourceSelection):
    root: _RawItem


type _Scope = ExtractionRequest | RequestedGroup
type _Position = tuple[int, float, float]

_evidence_adapter = TypeAdapter(Evidence)


def model_response_schema() -> dict[str, JsonValue]:
    schema = ExtractionResult.model_json_schema()
    selection = _SourceSelection.model_json_schema()
    schema["properties"].update(selection["properties"])
    schema["required"].append("cv_regions")
    schema["$defs"].update(selection["$defs"])
    return schema


@dataclass(frozen=True)
class _PageText:
    text: str
    line_ends: tuple[int, ...]

    @classmethod
    def from_lines(cls, source: str) -> _PageText:
        lines = [line for raw in source.splitlines() if (line := comparable_text(raw))]
        return cls(" ".join(lines), tuple(accumulate(len(line) + 1 for line in lines)))

    def line_at(self, offset: int) -> int:
        return bisect_right(self.line_ends, offset) + 1


@dataclass(frozen=True)
class _LocatedEvidence:
    evidence: Evidence
    positions: tuple[_Position, ...]


@dataclass(frozen=True)
class _LocatedValue:
    value: str
    evidence: tuple[_LocatedEvidence, ...]


@dataclass(frozen=True)
class _LocatedItem:
    fields: dict[str, _LocatedValue | None]
    groups: dict[str, tuple[_LocatedItem, ...]]

    def anchor(
        self, lower: _Position | None, upper: _Position | None
    ) -> _Position | None:
        for value in self.fields.values():
            if value:
                positions = {
                    position
                    for entry in value.evidence
                    for position in entry.positions
                    if _within(position, lower, upper)
                }
                if len(positions) == 1:
                    return min(positions)
        return min(
            (
                anchor
                for items in self.groups.values()
                for item in items
                if (anchor := item.anchor(lower, upper)) is not None
            ),
            default=None,
        )


def validate_result(
    output_json: str,
    request: ExtractionRequest,
    text: dict[int, str],
    image_pages: frozenset[int],
) -> ExtractionResult:
    try:
        draft = _RawResult.model_validate_json(output_json)
    except ValidationError:
        raise ExtractionError("invalid_extraction_result") from None

    comparable_pages = {
        page: _PageText.from_lines(source) for page, source in text.items()
    }
    if (draft.document_kind == "cv") != bool(draft.cv_regions) or any(
        not _valid_region(region, comparable_pages, image_pages)
        for region in draft.cv_regions
    ):
        raise ExtractionError("invalid_extraction_result")
    regions = draft.cv_regions if draft.document_kind == "cv" else None
    located = _locate_item(draft.root, request, comparable_pages, image_pages, regions)
    return ExtractionResult(
        document_kind=draft.document_kind, root=_in_context(located)
    )


def _valid_bbox(box: tuple[float, float, float, float]) -> bool:
    left, top, right, bottom = box
    return (
        all(math.isfinite(coordinate) for coordinate in box)
        and 0 <= left < right <= 1
        and 0 <= top < bottom <= 1
    )


def _valid_region(
    region: _Region, text: dict[int, _PageText], image_pages: frozenset[int]
) -> bool:
    if isinstance(region, _TextRegion):
        source = text.get(region.page)
        return source is not None and (
            1 <= region.first_line <= region.last_line <= len(source.line_ends)
        )
    return region.page in image_pages and _valid_bbox(region.bbox)


def _locate_item(
    draft: _RawItem,
    scope: _Scope,
    text: dict[int, _PageText],
    image_pages: frozenset[int],
    regions: tuple[_Region, ...] | None,
) -> _LocatedItem:
    if draft.fields.keys() - {field.id for field in scope.fields} or (
        draft.groups.keys() - {group.id for group in scope.groups}
    ):
        raise ExtractionError("invalid_extraction_result")
    return _LocatedItem(
        fields={
            field.id: _locate_value(
                draft.fields.get(field.id), text, image_pages, regions
            )
            for field in scope.fields
        },
        groups={
            group.id: tuple(
                _locate_item(item, group, text, image_pages, regions)
                for item in draft.groups.get(group.id, ())
            )
            for group in scope.groups
        },
    )


def _locate_value(
    draft: _RawValue | None,
    text: dict[int, _PageText],
    image_pages: frozenset[int],
    regions: tuple[_Region, ...] | None,
) -> _LocatedValue | None:
    if draft is None or not (value := comparable_text(draft.value)):
        return None
    value_pattern = re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)")
    entries: list[_LocatedEvidence] = []
    for raw in draft.evidence:
        try:
            entry = _evidence_adapter.validate_json(dumps(raw), strict=True)
        except ValidationError:
            continue
        positions = _locate_evidence(entry, value_pattern, text, image_pages, regions)
        if positions and all(known.evidence != entry for known in entries):
            entries.append(_LocatedEvidence(entry, positions))
    if not entries:
        return None
    return _LocatedValue(draft.value.strip(), tuple(entries))


def _locate_evidence(
    entry: Evidence,
    value_pattern: re.Pattern[str],
    text: dict[int, _PageText],
    image_pages: frozenset[int],
    regions: tuple[_Region, ...] | None,
) -> tuple[_Position, ...]:
    if isinstance(entry, TextEvidence):
        quote = comparable_text(entry.quote)
        source = text.get(entry.page)
        if source is None or not quote:
            return ()
        offsets = tuple(value.start() for value in value_pattern.finditer(quote))
        return tuple(
            (entry.page, float(source.line_at(position)), 0.0)
            for occurrence in re.finditer(re.escape(quote), source.text)
            if regions is None
            or any(
                isinstance(region, _TextRegion)
                and region.page == entry.page
                and region.first_line <= source.line_at(occurrence.start())
                and source.line_at(occurrence.end() - 1) <= region.last_line
                for region in regions
            )
            for offset in offsets
            if value_pattern.match(source.text, position := occurrence.start() + offset)
        )

    left, top, right, bottom = entry.bbox
    if (
        entry.page in image_pages
        and _valid_bbox(entry.bbox)
        and (
            regions is None
            or any(
                isinstance(region, _ImageRegion)
                and region.page == entry.page
                and region.bbox[0] <= left < right <= region.bbox[2]
                and region.bbox[1] <= top < bottom <= region.bbox[3]
                for region in regions
            )
        )
        and value_pattern.search(comparable_text(entry.transcription))
    ):
        return ((entry.page, top, left),)
    return ()


def _within(
    position: _Position, lower: _Position | None, upper: _Position | None
) -> bool:
    return (lower is None or lower <= position) and (upper is None or position < upper)


def _in_context(
    item: _LocatedItem,
    lower: _Position | None = None,
    upper: _Position | None = None,
) -> ResultItem:
    fields: dict[str, SupportedValue | None] = {}
    for field, value in item.fields.items():
        evidence = (
            tuple(
                entry.evidence
                for entry in value.evidence
                if any(_within(position, lower, upper) for position in entry.positions)
            )
            if value
            else ()
        )
        fields[field] = (
            SupportedValue(value=value.value, evidence=evidence)
            if value and evidence
            else None
        )

    groups: dict[str, tuple[ResultItem, ...]] = {}
    for group, children in item.groups.items():
        located = [(child.anchor(lower, upper), child) for child in children]
        # Preserve model order for items with no unique source anchor.
        if all(anchor is not None for anchor, _ in located):
            located.sort(key=lambda pair: pair[0] or (0, 0.0, 0.0))
        for_group: list[ResultItem] = []
        for index, (anchor, child) in enumerate(located):
            child_lower = lower
            child_upper = upper
            if anchor is not None:
                if index:
                    child_lower = anchor
                child_upper = next(
                    (
                        following
                        for following, _ in located[index + 1 :]
                        if following is not None
                        and following > anchor
                        and (upper is None or following < upper)
                    ),
                    upper,
                )
            result = _in_context(child, child_lower, child_upper)
            if any(result.fields.values()) or any(result.groups.values()):
                for_group.append(result)
        groups[group] = tuple(for_group)
    return ResultItem(fields=fields, groups=groups)


def preserves_text(text: ResultItem, complete: ResultItem) -> bool:
    for field, previous in text.fields.items():
        if previous is None:
            continue
        current = complete.fields[field]
        if current is None or comparable_text(previous.value) != comparable_text(
            current.value
        ):
            return False
        current_quotes = {
            (entry.page, comparable_text(entry.quote))
            for entry in current.evidence
            if isinstance(entry, TextEvidence)
        }
        if any(
            (entry.page, comparable_text(entry.quote)) not in current_quotes
            for entry in previous.evidence
            if isinstance(entry, TextEvidence)
        ):
            return False
    for group, items in text.groups.items():
        candidates = iter(complete.groups[group])
        if not all(
            any(preserves_text(item, candidate) for candidate in candidates)
            for item in items
        ):
            return False
    return True
