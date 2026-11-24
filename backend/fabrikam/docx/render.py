"""Render approved mappings against a fresh copy of the original Word package."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from itertools import count
from zipfile import BadZipFile

from lxml import etree

from fabrikam.contracts.extraction import (
    ExtractionRequest,
    ExtractionResult,
    RequestedField,
    RequestedGroup,
    RequestedReportDate,
    ResultItem,
    formatted_report_dates,
)
from fabrikam.contracts.failures import ReportFailure
from fabrikam.contracts.render import (
    PositionValues,
    RenderedReport,
    RenderError,
)
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    Field,
    FieldTarget,
    InsertionTarget,
    MappingValidationError,
    PositionSource,
    RepeatGroup,
    TemplateMapping,
    TextTarget,
)

from .mapping import _fields, check_approved, target_owner
from .package import (
    XML_SPACE,
    Element,
    Package,
    W,
    children,
    insertion_run,
    text_slices,
)

_PARAGRAPH_ID = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"
_DRAWING_PROPERTIES = (
    "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"
)


def _unused_ids(used: set[int]) -> Iterator[int]:
    return (id_ for id_ in count(1) if id_ not in used)


def mapped_report_dates(mapping: TemplateMapping) -> tuple[RequestedReportDate, ...]:
    return tuple(
        RequestedReportDate(
            id=field.id,
            description=field.description,
            style=field.source.report_date_style(),
        )
        for field, _ in _fields(mapping)
        if isinstance(field.source, PositionSource)
        and field.source.key == "report_date"
    )


def build_extraction_request(
    template_version_id: str, mapping: TemplateMapping
) -> ExtractionRequest:
    def request_fields(fields: tuple[Field, ...]) -> tuple[RequestedField, ...]:
        return tuple(
            RequestedField(id=field.id, description=field.description)
            for field in fields
            if isinstance(field.source, CVSource) and not field.candidate_name_copy
        )

    def request_group(group: RepeatGroup) -> RequestedGroup:
        return RequestedGroup(
            id=group.id,
            fields=request_fields(group.fields),
            groups=tuple(request_group(child) for child in group.groups),
        )

    return ExtractionRequest(
        template_version_id=template_version_id,
        report_dates=mapped_report_dates(mapping),
        fields=request_fields(mapping.fields),
        groups=tuple(request_group(group) for group in mapping.groups),
    )


def _check_result(
    result: ResultItem,
    fields: tuple[Field, ...],
    groups: tuple[RepeatGroup, ...],
) -> bool:
    cv_ids = {
        field.id
        for field in fields
        if isinstance(field.source, CVSource) and not field.candidate_name_copy
    }
    groups_by_id = {group.id: group for group in groups}
    if result.fields.keys() - cv_ids or result.groups.keys() - groups_by_id.keys():
        raise RenderError(
            "The extraction result contains keys outside their mapped scope.",
            code=ReportFailure.FIELD_SCOPE,
        )
    supported = False
    for value in result.fields.values():
        if value is not None:
            if not value.value.strip() or not value.evidence:
                raise RenderError(
                    "The extraction result contains an unsupported value.",
                    code=ReportFailure.EVIDENCE_MISSING,
                )
            supported = True
    for id_, items in result.groups.items():
        group = groups_by_id[id_]
        for item in items:
            if not _check_result(item, group.fields, group.groups):
                raise RenderError(
                    "The extraction result contains an empty repeat item.",
                    code=ReportFailure.EMPTY_RECORD,
                )
            supported = True
    return supported


def _replace(paragraph: Element, target: TextTarget, value: str) -> None:
    slices, _, _ = text_slices(paragraph)
    for item in slices:
        if max(item.start, target.start) >= min(item.end, target.end):
            continue
        text = item.node.text or ""
        prefix = text[: max(0, target.start - item.start)]
        suffix = text[min(len(text), target.end - item.start) :]
        replacement = prefix + (value if item.start <= target.start else "") + suffix
        item.node.text = replacement
        if replacement != replacement.strip():
            item.node.set(XML_SPACE, "preserve")


def _insert(paragraph: Element, target: InsertionTarget, value: str) -> None:
    if value:
        run = insertion_run(paragraph, target.anchor)
        if run is None:
            run = etree.SubElement(paragraph, W + "r")
        text = etree.SubElement(run, W + "t")
        text.text = value
        if value != value.strip():
            text.set(XML_SPACE, "preserve")


def _remove(elements: tuple[Element, ...]) -> None:
    parent = elements[0].getparent()
    for element in elements:
        parent.remove(element)
    remaining = children(parent)
    if parent.tag == W + "tc" and (not remaining or remaining[-1].tag != W + "p"):
        etree.SubElement(parent, W + "p")


@dataclass
class Renderer:
    package: Package
    position: PositionValues
    report_dates: dict[str, str]
    changed_parts: set[str]
    candidate_name_field_id: str | None

    def _block(self, block: BlockTarget) -> tuple[Element, ...]:
        # Resolve against the original coordinates cached before any rendering.
        return self.blocks[
            (block.container.part, block.container.children, block.start, block.end)
        ]

    def apply(
        self,
        fields: tuple[Field, ...],
        groups: tuple[RepeatGroup, ...],
        result: ResultItem,
        node: Callable[[Element], Element],
        group_id: str | None = None,
    ) -> None:
        edits: list[tuple[FieldTarget, Element, str]] = [
            (
                target,
                node(self.paragraphs[target.paragraph.part, target.paragraph.children]),
                "",
            )
            for target in self.cleared_markers.get(group_id, ())
        ]
        self.changed_parts.update(target.paragraph.part for target, _, _ in edits)
        for field in fields:
            target = field.target
            if target is None:
                raise RenderError(
                    "The mapping has an unresolved target.",
                    code=ReportFailure.MAPPING_INVALID,
                )
            self.changed_parts.add(target.paragraph.part)
            if isinstance(field.source, PositionSource):
                value = (
                    self.report_dates[field.id]
                    if field.source.key == "report_date"
                    else self.position.field_value(field.source.key)
                )
            elif extracted := result.fields.get(
                (self.candidate_name_field_id or "")
                if field.candidate_name_copy
                else field.id
            ):
                value = extracted.value
            elif field.removable_block is not None:
                _remove(
                    tuple(
                        node(element) for element in self._block(field.removable_block)
                    )
                )
                continue
            else:
                value = ""
            edits.append(
                (
                    target,
                    node(
                        self.paragraphs[
                            (target.paragraph.part, target.paragraph.children)
                        ]
                    ),
                    value,
                )
            )

        for target, paragraph, value in sorted(
            edits,
            key=lambda edit: -edit[0].start if isinstance(edit[0], TextTarget) else 1,
        ):
            if isinstance(target, InsertionTarget):
                _insert(paragraph, target, value)
            else:
                _replace(paragraph, target, value)

        for group in groups:
            prototype = self._block(group.block)
            existing = tuple(node(element) for element in prototype)
            self.changed_parts.add(group.block.container.part)
            for item in result.groups.get(group.id, ()):
                copies: dict[Element, Element] = {}
                for original in prototype:
                    clone = deepcopy(original)
                    existing[0].addprevious(clone)
                    copies.update(zip(original.iter(), clone.iter(), strict=True))
                    for element in clone.iter():
                        if _PARAGRAPH_ID in element.attrib:
                            element.set(
                                _PARAGRAPH_ID, f"{next(self.paragraph_ids):08X}"
                            )
                        if element.tag == _DRAWING_PROPERTIES:
                            element.set("id", str(next(self.drawing_ids)))
                self.apply(
                    group.fields, group.groups, item, copies.__getitem__, group.id
                )
            _remove(existing)

    def prepare(self, mapping: TemplateMapping) -> None:
        self.paragraph_ids = _unused_ids(
            {
                int(value, 16)
                for root in self.package.roots.values()
                for element in root.iter()
                if (value := element.get(_PARAGRAPH_ID)) is not None
            }
        )
        self.drawing_ids = _unused_ids(
            {
                int(value)
                for root in self.package.roots.values()
                for element in root.iter(_DRAWING_PROPERTIES)
                if (value := element.get("id")) is not None
            }
        )
        self.paragraphs = {
            path: paragraph.element
            for path, paragraph in self.package.paragraphs.items()
        }
        self.blocks: dict[
            tuple[str, tuple[int, ...], int, int], tuple[Element, ...]
        ] = {}
        self.cleared_markers: dict[str | None, list[TextTarget]] = {}
        for target in mapping.cleared_markers:
            owner = target_owner(mapping.groups, target)
            self.cleared_markers.setdefault(owner, []).append(target)

        def remember(block: BlockTarget) -> None:
            self.blocks[
                block.container.part, block.container.children, block.start, block.end
            ] = self.package.block(block)

        def visit(fields: tuple[Field, ...], groups: tuple[RepeatGroup, ...]) -> None:
            for field in fields:
                if field.removable_block is not None:
                    remember(field.removable_block)
            for group in groups:
                remember(group.block)
                visit(group.fields, group.groups)

        visit(mapping.fields, mapping.groups)


def render_report(
    docx_bytes: bytes,
    mapping: TemplateMapping,
    position: PositionValues,
    extraction: ExtractionResult,
) -> RenderedReport:
    if not extraction.is_cv:
        raise RenderError("A report requires a verified CV.")
    try:
        package = Package(docx_bytes)
        check_approved(package, mapping)
        _check_result(extraction.root, mapping.fields, mapping.groups)
        expected_dates = formatted_report_dates(
            mapped_report_dates(mapping), position.report_date
        )
        if extraction.report_dates != expected_dates:
            raise RenderError(
                "The generated report dates do not match the approved date fields."
            )
        renderer = Renderer(
            package,
            position,
            extraction.report_dates,
            set(),
            mapping.candidate_name_field_id,
        )
        renderer.prepare(mapping)
        renderer.apply(
            mapping.fields, mapping.groups, extraction.root, lambda element: element
        )
        docx_bytes = package.write(renderer.changed_parts)
    except UploadFormatError:
        raise RenderError(
            "The saved Word file could not be opened.",
            code=ReportFailure.WORD_UNREADABLE,
        ) from None
    except MappingValidationError:
        raise RenderError(
            "The approved mapping cannot be applied.",
            code=ReportFailure.MAPPING_INVALID,
        ) from None
    except RenderError:
        raise
    except (
        BadZipFile,
        OSError,
        RuntimeError,
        ValueError,
        etree.LxmlError,
    ):
        raise RenderError(
            "The report could not be rendered from the supplied Word mapping and values.",
            code=ReportFailure.WRITE_FAILED,
        ) from None

    name = extraction.root.fields.get(mapping.candidate_name_field_id or "")
    return RenderedReport(
        docx_bytes=docx_bytes, candidate_name=name.value if name else None
    )
