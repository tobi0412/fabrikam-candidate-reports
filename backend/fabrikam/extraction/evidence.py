from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from itertools import accumulate
from json import dumps
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from fabrikam.contracts.base import ContractModel
from fabrikam.contracts.extraction import (
    CvRegion,
    CvRepairReason,
    CvSelection,
    Evidence,
    ExtractionError,
    ExtractionRequest,
    ExtractionResult,
    ImageEvidence,
    ImageRegion,
    PageBox,
    RequestedGroup,
    ResultItem,
    SupportedValue,
    TextEvidence,
    TextRegion,
    formatted_report_dates,
)
from fabrikam.contracts.failures import ExtractionFailure

from .pdf import comparable_text


class _TextLineEvidence(ContractModel):
    kind: Literal["text_lines"]
    page: int
    first_line: int
    last_line: int


class _ImageLineEvidence(ContractModel):
    kind: Literal["image_line"]
    page: int
    line: int
    transcription: str


type _ModelEvidence = Annotated[
    TextEvidence | ImageEvidence | _TextLineEvidence | _ImageLineEvidence,
    Field(discriminator="kind"),
]


class _ModelValue(ContractModel):
    value: str
    evidence: tuple[_ModelEvidence, ...]


class _RawValue(ContractModel):
    value: str
    evidence: tuple[JsonValue, ...]


class _RawItem(ContractModel):
    fields: dict[str, _RawValue | None]
    groups: dict[str, tuple[_RawItem, ...]]


class _RawRoot(ContractModel):
    root: _RawItem
    report_dates: dict[str, str] = Field(default_factory=dict)


class _RawResult(CvSelection, _RawRoot):
    pass


type _Scope = ExtractionRequest | RequestedGroup
type _Position = tuple[int, float, float]
type _MapImage = Callable[[ImageEvidence | _ImageLineEvidence], ImageEvidence | None]

_evidence_adapter = TypeAdapter(_ModelEvidence)


class InvalidModelExtraction(ExtractionError):
    def __init__(self, reason: CvRepairReason) -> None:
        self.reason = reason
        super().__init__(
            "invalid_extraction_result",
            code=ExtractionFailure.RESULT_SCHEMA
            if reason == "response_shape"
            else ExtractionFailure.UNKNOWN_FIELD,
        )


def model_response_schema(*, include_selection: bool = True) -> dict[str, JsonValue]:
    schema = (
        CvSelection.model_json_schema()
        if include_selection
        else {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
            "required": [],
            "$defs": {},
        }
    )
    supported_value = _ModelValue.model_json_schema()
    schema["$defs"].update(supported_value.pop("$defs"))
    schema["$defs"]["SupportedValue"] = supported_value
    schema["required"].append("root")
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

    def line_span(self, first: int, last: int) -> tuple[int, int] | None:
        if not 1 <= first <= last <= len(self.line_ends):
            return None
        return (
            self.line_ends[first - 2] if first > 1 else 0,
            self.line_ends[last - 1] - 1,
        )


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

    def anchor_candidates(
        self, lower: _Position | None, upper: _Position | None
    ) -> set[_Position]:
        anchors: set[_Position] = set()
        for value in self.fields.values():
            if value:
                positions = {
                    position
                    for entry in value.evidence
                    for position in entry.positions
                    if _within(position, lower, upper)
                }
                if len(positions) == 1:
                    anchors.update(positions)
        return anchors | {
            position
            for items in self.groups.values()
            for item in items
            if (position := min(item.anchor_candidates(lower, upper), default=None))
            is not None
        }


def validate_result(
    output_json: str,
    request: ExtractionRequest,
    text: dict[int, str],
    image_lines: dict[int, tuple[PageBox, ...]],
    *,
    selection: CvSelection | None = None,
    report_date: date | None = None,
    map_image: _MapImage | None = None,
) -> ExtractionResult:
    try:
        if selection is None:
            draft = _RawResult.model_validate_json(output_json)
            selection = draft
        else:
            draft = _RawRoot.model_validate_json(output_json)
    except ValidationError:
        raise InvalidModelExtraction("response_shape") from None

    comparable_pages = _validate_selection(selection, text, image_lines)
    if not selection.is_cv:
        return ExtractionResult(is_cv=False, root=ResultItem(fields={}, groups={}))

    located = _locate_item(
        draft.root,
        request,
        comparable_pages,
        image_lines,
        selection.cv_regions,
        map_image,
    )
    if request.report_dates and report_date is None:
        raise ExtractionError("invalid_report_date")
    expected_dates = (
        formatted_report_dates(request.report_dates, report_date)
        if report_date is not None
        else {}
    )
    if draft.report_dates != expected_dates:
        raise ExtractionError("invalid_report_date")
    return ExtractionResult(
        is_cv=True, root=_in_context(located), report_dates=draft.report_dates
    )


def parse_selection(
    output_json: str, text: dict[int, str], image_lines: dict[int, tuple[PageBox, ...]]
) -> CvSelection:
    try:
        selection = CvSelection.model_validate_json(output_json)
    except ValidationError:
        raise ExtractionError(
            "invalid_extraction_result", code=ExtractionFailure.SELECTION_SCHEMA
        ) from None
    _validate_selection(selection, text, image_lines)
    return selection


def _validate_selection(
    selection: CvSelection,
    text: dict[int, str],
    image_lines: dict[int, tuple[PageBox, ...]],
) -> dict[int, _PageText]:
    if selection.is_cv != bool(selection.cv_regions):
        raise ExtractionError(
            "invalid_extraction_result", code=ExtractionFailure.SELECTION_INCONSISTENT
        )
    if not selection.is_cv:
        return {}
    comparable_pages = {
        page: _PageText.from_lines(source) for page, source in text.items()
    }
    if any(
        not _valid_region(region, comparable_pages, image_lines)
        for region in selection.cv_regions
    ):
        raise ExtractionError(
            "invalid_extraction_result", code=ExtractionFailure.REGION_INVALID
        )
    return comparable_pages


def _valid_bbox(box: PageBox) -> bool:
    left, top, right, bottom = box
    return (
        all(math.isfinite(coordinate) for coordinate in box)
        and 0 <= left < right <= 1
        and 0 <= top < bottom <= 1
    )


def _valid_region(
    region: CvRegion,
    text: dict[int, _PageText],
    image_lines: dict[int, tuple[PageBox, ...]],
) -> bool:
    if isinstance(region, TextRegion):
        source = text.get(region.page)
        return source is not None and (
            1 <= region.first_line <= region.last_line <= len(source.line_ends)
        )
    return region.page in image_lines and _valid_bbox(region.bbox)


def _locate_item(
    draft: _RawItem,
    scope: _Scope,
    text: dict[int, _PageText],
    image_lines: dict[int, tuple[PageBox, ...]],
    regions: tuple[CvRegion, ...],
    map_image: _MapImage | None,
) -> _LocatedItem:
    if draft.fields.keys() - {field.id for field in scope.fields} or (
        draft.groups.keys() - {group.id for group in scope.groups}
    ):
        raise InvalidModelExtraction("mapping_keys")
    return _LocatedItem(
        fields={
            field.id: _locate_value(
                draft.fields.get(field.id), text, image_lines, regions, map_image
            )
            for field in scope.fields
        },
        groups={
            group.id: tuple(
                _locate_item(item, group, text, image_lines, regions, map_image)
                for item in draft.groups.get(group.id, ())
            )
            for group in scope.groups
        },
    )


def _locate_value(
    draft: _RawValue | None,
    text: dict[int, _PageText],
    image_lines: dict[int, tuple[PageBox, ...]],
    regions: tuple[CvRegion, ...],
    map_image: _MapImage | None,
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
        located = _locate_evidence(
            entry, value_pattern, text, image_lines, regions, map_image
        )
        if located is not None:
            entries.append(located)
    if not entries:
        return None
    return _LocatedValue(draft.value.strip(), tuple(entries))


def _locate_evidence(
    entry: _ModelEvidence,
    value_pattern: re.Pattern[str],
    text: dict[int, _PageText],
    image_lines: dict[int, tuple[PageBox, ...]],
    regions: tuple[CvRegion, ...],
    map_image: _MapImage | None,
) -> _LocatedEvidence | None:
    if isinstance(entry, (TextEvidence, _TextLineEvidence)):
        source = text.get(entry.page)
        if source is None:
            return None
        if isinstance(entry, _TextLineEvidence):
            span = source.line_span(entry.first_line, entry.last_line)
            if span is None:
                return None
            start, end = span
            quote = source.text[start:end]
            entry = TextEvidence(kind="text", page=entry.page, quote=quote)
            occurrences = (span,)
        else:
            quote = comparable_text(entry.quote)
            if not quote:
                return None
            occurrences = tuple(
                match.span() for match in re.finditer(re.escape(quote), source.text)
            )
        offsets = tuple(value.start() for value in value_pattern.finditer(quote))
        positions = tuple(
            (entry.page, float(source.line_at(position)), 0.0)
            for start, end in occurrences
            if any(
                isinstance(region, TextRegion)
                and region.page == entry.page
                and region.first_line <= source.line_at(start)
                and source.line_at(end - 1) <= region.last_line
                for region in regions
            )
            for offset in offsets
            if value_pattern.match(source.text, position := start + offset)
        )
        return _LocatedEvidence(entry, positions) if positions else None

    if map_image is not None:
        entry = map_image(entry)
    elif isinstance(entry, _ImageLineEvidence):
        entry = resolve_image_line(entry, image_lines.get(entry.page, ()))
    if entry is None:
        return None

    left, top, right, bottom = entry.bbox
    if (
        entry.page in image_lines
        and _valid_bbox(entry.bbox)
        and any(
            isinstance(region, ImageRegion)
            and region.page == entry.page
            and region.bbox[0] <= left < right <= region.bbox[2]
            and region.bbox[1] <= top < bottom <= region.bbox[3]
            for region in regions
        )
        and value_pattern.search(comparable_text(entry.transcription))
    ):
        return _LocatedEvidence(entry, ((entry.page, top, left),))
    return None


def resolve_image_line(
    entry: _ImageLineEvidence, boxes: tuple[PageBox, ...]
) -> ImageEvidence | None:
    if not 1 <= entry.line <= len(boxes):
        return None
    return ImageEvidence(
        kind="image",
        page=entry.page,
        bbox=boxes[entry.line - 1],
        transcription=entry.transcription,
    )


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
        evidence: list[Evidence] = []
        if value:
            for entry in value.evidence:
                if entry.evidence not in evidence and any(
                    _within(position, lower, upper) for position in entry.positions
                ):
                    evidence.append(entry.evidence)
        fields[field] = (
            SupportedValue(value=value.value, evidence=tuple(evidence))
            if value and evidence
            else None
        )

    groups: dict[str, tuple[ResultItem, ...]] = {}
    for group, children in item.groups.items():
        candidates = [child.anchor_candidates(lower, upper) for child in children]
        counts = Counter(position for positions in candidates for position in positions)
        # Use the earliest unshared evidence in the CV, independent of Word field order.
        located = [
            (min((p for p in positions if counts[p] == 1), default=None), child)
            for positions, child in zip(candidates, children, strict=True)
        ]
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
