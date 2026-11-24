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

from .mapping import (
    MappingCheck,
    _contains,
    _fields,
    _intersects,
    check_approved,
    target_owner,
)
from .package import (
    XML_SPACE,
    Element,
    LocatorError,
    Package,
    Paragraph,
    W,
    children,
    insertion_run,
    plain_text_line,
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
        clear_targets = self.clear_targets.get(group_id, ())
        edits: list[tuple[FieldTarget, Element, str]] = [
            (
                target,
                node(self.paragraphs[target.paragraph.part, target.paragraph.children]),
                "",
            )
            for target in clear_targets
        ]
        self.changed_parts.update(target.paragraph.part for target, _, _ in edits)
        missing: set[str] = set()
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
            else:
                missing.add(field.id)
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

        for original, field_ids in self.optional_lines.get(group_id, {}).items():
            if field_ids <= missing:
                element = node(original)
                if element.getparent() is not None:
                    _remove((element,))

        for original in {
            self.paragraphs[target.paragraph.part, target.paragraph.children]
            for target in clear_targets
        }:
            paragraph = node(original)
            if (
                paragraph.getparent() is not None
                and plain_text_line(paragraph)
                and not any(text.strip() for text in paragraph.itertext(W + "t"))
            ):
                _remove((paragraph,))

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

    def _optional_table_row(
        self,
        paragraph: Paragraph,
        owner: RepeatGroup | None,
        check: MappingCheck,
    ) -> Element | None:
        cell = paragraph.element.getparent()
        if cell.tag != W + "tc" or cell.getparent().tag != W + "tr":
            return None
        row = cell.getparent()
        if row.getparent().tag != W + "tbl":
            return None
        path = paragraph.path
        block = BlockTarget(
            kind="block",
            container=path.model_copy(update={"children": path.children[:-3]}),
            start=path.children[-3],
            end=path.children[-3] + 1,
        )
        if owner and not _contains(owner.block, block):
            return None
        groups = owner.groups if owner else check.mapping.groups
        if any(_intersects(group.block, block) for group in groups) or any(
            _intersects(region.region, block) for region in check.protected_regions
        ):
            return None
        try:
            self.package.block(block)
        except LocatorError:
            return None
        return row

    def prepare(self, check: MappingCheck) -> None:
        mapping = check.mapping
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
        self.clear_targets: dict[str | None, list[TextTarget]] = {}
        for target in (*mapping.cleared_markers, *mapping.report_guidance):
            owner_id = target_owner(mapping.groups, target)
            self.clear_targets.setdefault(owner_id, []).append(target)

        def remember(block: BlockTarget) -> None:
            self.blocks[
                block.container.part, block.container.children, block.start, block.end
            ] = self.package.block(block)

        self.optional_lines: dict[str | None, dict[Element, set[str]]] = {}
        table_rows: dict[Element, str | None] = {}
        for field, owner in check.fields.values():
            target = field.target
            assert target is not None  # check_approved resolved every target.
            paragraph = self.package.paragraphs[
                target.paragraph.part, target.paragraph.children
            ]
            lines = self.optional_lines.setdefault(owner.id if owner else None, {})
            row = self._optional_table_row(paragraph, owner, check)
            if row is not None:
                table_rows[row] = owner.id if owner else None
            if field.removable_block is not None:
                (element,) = self.package.block(field.removable_block)
                lines.setdefault(element, set()).add(field.id)
            else:
                whole_heading = (
                    isinstance(target, TextTarget)
                    and target.start == 0
                    and target.end == len(paragraph.text)
                )
                if plain_text_line(
                    paragraph.element, allow_heading=whole_heading
                ) and not any(
                    _intersects(region.region, paragraph.block)
                    for region in check.protected_regions
                ):
                    lines.setdefault(paragraph.element, set()).add(field.id)

        # A simple form row can have one label cell followed by its value cell.
        # For other rows, every cell must itself be an optional field line.
        for row, owner_id in table_rows.items():
            lines = self.optional_lines[owner_id]
            if any(child.tag not in (W + "trPr", W + "tc") for child in row):
                continue
            cells = row.findall(W + "tc")
            paragraphs = [p for cell in cells for p in cell if p.tag != W + "tcPr"]
            if any(len(cell.findall(W + "p")) != 1 for cell in cells) or any(
                p.tag != W + "p" or not plain_text_line(p) for p in paragraphs
            ):
                continue
            if len(paragraphs) == 2 and paragraphs[0] not in lines:
                label, value = paragraphs
                label_text = (
                    "".join(label.itertext(W + "t")).strip().rstrip(":").casefold()
                )
                value_fields = (check.fields[id_][0] for id_ in lines.get(value, ()))
                if any(
                    field.label.casefold() == label_text
                    or (
                        isinstance(field.target, InsertionTarget)
                        and field.target.anchor == "empty_cell"
                    )
                    for field in value_fields
                ):
                    paragraphs = [value]
            if paragraphs and all(p in lines for p in paragraphs):
                lines[row] = {id_ for p in paragraphs for id_ in lines[p]}

        def visit(groups: tuple[RepeatGroup, ...]) -> None:
            for group in groups:
                remember(group.block)
                visit(group.groups)

        visit(mapping.groups)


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
        check = check_approved(package, mapping)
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
        renderer.prepare(check)
        examples = tuple(package.block(example) for example in mapping.omitted_examples)
        renderer.apply(
            mapping.fields, mapping.groups, extraction.root, lambda element: element
        )
        for example, elements in zip(mapping.omitted_examples, examples, strict=True):
            _remove(elements)
            renderer.changed_parts.add(example.container.part)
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
