"""Read source locators without reserializing unrelated OPC parts."""

import re
from collections.abc import Iterator
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from lxml import etree

from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    BlockTarget,
    ElementPath,
    InsertionAnchor,
    InsertionTarget,
    MappingIssueCode,
    ProtectedRegion,
    TextTarget,
)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
type Element = etree._Element

_UNSUPPORTED = {
    W + "txbxContent": "text box",
    W + "fldSimple": "field code",
    W + "ins": "tracked revision",
    W + "del": "tracked revision",
    W + "moveFrom": "tracked revision",
    W + "moveTo": "tracked revision",
}
_PARAGRAPH_CONTAINERS = {W + name for name in ("body", "tc", "hdr", "ftr")}
_BLOCK_CHILDREN = dict.fromkeys(_PARAGRAPH_CONTAINERS, W + "p") | {W + "tbl": W + "tr"}
_CLONE_UNSAFE = {
    W + name
    for name in (
        "sectPr",
        "bookmarkStart",
        "bookmarkEnd",
        "commentRangeStart",
        "commentRangeEnd",
        "commentReference",
        "fldChar",
        "instrText",
    )
} | _UNSUPPORTED.keys()


class LocatorError(ValueError):
    def __init__(self, code: MappingIssueCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def children(element: Element) -> tuple[Element, ...]:
    return tuple(child for child in element if isinstance(child.tag, str))


def check_package_bounds(docx_bytes: bytes) -> None:
    try:
        if len(docx_bytes) > 15 * 1024 * 1024:
            raise ValueError
        with ZipFile(BytesIO(docx_bytes)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 1024
                or len({entry.filename for entry in entries}) != len(entries)
                or sum(entry.file_size for entry in entries) > 64 * 1024 * 1024
                or any(
                    entry.file_size > 16 * 1024 * 1024
                    or entry.flag_bits & 1
                    or entry.filename.startswith("/")
                    or "\\" in entry.filename
                    or ".." in entry.filename.split("/")
                    for entry in entries
                )
            ):
                raise UploadFormatError("docx_package_unsupported")
    except UploadFormatError:
        raise
    except (OSError, ValueError, BadZipFile):
        raise UploadFormatError("invalid_docx") from None


def _open_document(docx_bytes: bytes) -> tuple[str, tuple[str, ...]]:
    check_package_bounds(docx_bytes)
    try:
        document = Document(BytesIO(docx_bytes))
        if (
            document.element.tag != W + "document"
            or document.element.find(W + "body") is None
            or document.element.getroottree().docinfo.doctype
        ):
            raise ValueError("invalid main Word part")
        main = str(document.part.partname).lstrip("/")
        stories = tuple(
            str(rel.target_part.partname).lstrip("/")
            for rel in document.part.rels.values()
            if not rel.is_external
            and rel.reltype in (RELATIONSHIP_TYPE.HEADER, RELATIONSHIP_TYPE.FOOTER)
        )
        return main, tuple(dict.fromkeys((main, *stories)))
    except Exception:  # noqa: BLE001 - translate errors from the untrusted OPC parser
        # The parser's exceptions can contain source fragments and part names.
        raise UploadFormatError("invalid_docx") from None


def validate_docx_upload(docx_bytes: bytes) -> None:
    _open_document(docx_bytes)


@dataclass(frozen=True)
class TextSlice:
    node: Element
    start: int
    end: int
    editable: bool


def _inline(element: Element) -> Iterator[Element]:
    for child in children(element):
        if child.tag in (W + "p", W + "rPr", W + "pPr"):
            continue
        if child.tag not in (W + "r", W + "hyperlink"):
            yield child
        yield from _inline(child)


def _ordinary_run(node: Element, paragraph: Element) -> bool:
    run = node.getparent()
    if run.tag != W + "r":
        return False
    parent = run.getparent()
    return parent is paragraph or (
        parent.tag == W + "hyperlink" and parent.getparent() is paragraph
    )


def text_slices(
    paragraph: Element, field_depth: int = 0
) -> tuple[list[TextSlice], set[int], int]:
    offset = 0
    slices: list[TextSlice] = []
    barriers: set[int] = set()
    for node in _inline(paragraph):
        if node.tag == W + "t":
            end = offset + len(node.text or "")
            if end > offset:
                slices.append(
                    TextSlice(
                        node,
                        offset,
                        end,
                        field_depth == 0 and _ordinary_run(node, paragraph),
                    )
                )
            offset = end
            continue
        barriers.add(offset)
        if node.tag == W + "fldChar":
            kind = node.get(W + "fldCharType")
            if kind == "begin":
                field_depth += 1
            elif kind == "end":
                field_depth = max(0, field_depth - 1)
    return slices, barriers, field_depth


def _visible_text(paragraph: Element) -> str:
    separators = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n"}
    return "".join(
        (node.text or "") if node.tag == W + "t" else separators.get(node.tag, "")
        for node in _inline(paragraph)
    )


def _unsupported_location(paragraph: Element) -> str | None:
    return next(
        (
            _UNSUPPORTED[parent.tag]
            for parent in paragraph.iterancestors()
            if parent.tag in _UNSUPPORTED
        ),
        None,
    )


@dataclass(frozen=True)
class Paragraph:
    element: Element
    path: ElementPath
    text: str
    visible: str
    section: str
    unsupported: str | None
    field_depth: int

    @property
    def block(self) -> BlockTarget:
        index = self.path.children[-1]
        return BlockTarget(
            kind="block",
            container=self.path.model_copy(
                update={"children": self.path.children[:-1]}
            ),
            start=index,
            end=index + 1,
        )

    @property
    def context(self) -> str:
        label = self.visible.strip()
        cell = self.element.getparent()
        if (
            cell.tag == W + "tc"
            and (left := cell.getprevious()) is not None
            and left.tag == W + "tc"
        ):
            label = " ".join(_visible_text(p) for p in left.findall(W + "p"))
        label = label.split("\t", 1)[0].split(":", 1)[0].strip()
        return (
            " / ".join(
                dict.fromkeys(
                    part for part in (self.section, self.unsupported, label) if part
                )
            )
            or "Blank paragraph"
        )


def heading_level(element: Element) -> int | None:
    properties = element.find(W + "pPr")
    if properties is not None:
        outline = properties.find(W + "outlineLvl")
        if outline is not None:
            value = outline.get(W + "val", "")
            return int(value) + 1 if re.fullmatch(r"[0-8]", value) else None
        style = properties.find(W + "pStyle")
        if style is not None and (
            match := re.fullmatch(r"Heading([1-9])", style.get(W + "val", ""))
        ):
            return int(match[1])
    return None


_TEXT_RUN_CHILDREN = {W + name for name in ("rPr", "t", "tab")}


def plain_text_line(paragraph: Element, *, allow_heading: bool = False) -> bool:
    return (
        (allow_heading or heading_level(paragraph) is None)
        and not any(
            paragraph.find(f"{W}pPr/{W}{name}") is not None
            for name in ("sectPr", "pageBreakBefore", "framePr")
        )
        and all(
            child.tag == W + "pPr"
            or (
                child.tag == W + "r"
                and all(node.tag in _TEXT_RUN_CHILDREN for node in children(child))
            )
            for child in children(paragraph)
        )
    )


def _is_heading(paragraph: Paragraph) -> bool:
    properties = paragraph.element.find(W + "pPr")
    if properties is not None:
        style = properties.find(W + "pStyle")
        if properties.find(W + "outlineLvl") is not None or (
            style is not None and style.get(W + "val", "").startswith("Heading")
        ):
            return True
    value = paragraph.visible.strip()
    return (
        paragraph.element.getparent().tag == W + "body"
        and 0 < len(value) <= 80
        and not any(char in paragraph.visible for char in ":.\t\n[]{}")
    )


def blank_anchor(paragraph: Paragraph) -> InsertionAnchor | None:
    if paragraph.visible.endswith("\t"):
        label = paragraph.visible.rstrip("\t").strip()
        if paragraph.text.rstrip().endswith(":") or (
            re.fullmatch(r"[^:\t\n.!?\[\]{}]+", label)
            and any(char.isalpha() for char in label)
        ):
            return "after_tab"
    node = paragraph.element
    cell = node.getparent()
    left = cell.getprevious()
    if (
        cell.tag == W + "tc"
        and not paragraph.visible.strip()
        and left is not None
        and left.tag == W + "tc"
        and any(text.strip() for text in left.itertext(tag=W + "t"))
        and not any(text.strip() for text in cell.itertext(tag=W + "t"))
        and cell.find(W + "p") is node
    ):
        return "empty_cell"
    return None


def insertion_run(paragraph: Element, anchor: InsertionAnchor) -> Element | None:
    runs = paragraph.findall(W + "r")
    if anchor == "after_tab":
        return next(run for run in reversed(runs) if run.find(W + "tab") is not None)
    return runs[-1] if runs else None


class Package:
    def __init__(self, docx_bytes: bytes) -> None:
        main, stories = _open_document(docx_bytes)
        self.original = docx_bytes
        self.roots: dict[str, Element] = {}
        self.paragraphs: dict[tuple[str, tuple[int, ...]], Paragraph] = {}
        self.order: dict[str, int] = {}
        try:
            with ZipFile(BytesIO(docx_bytes)) as archive:
                self.entries = frozenset(archive.namelist())
                if len(self.entries) != len(archive.infolist()):
                    raise ValueError("duplicate OPC part")
                for index, part in enumerate(stories):
                    self.order[part] = index
                    root = etree.fromstring(
                        archive.read(part),
                        parser=etree.XMLParser(resolve_entities=False, no_network=True),
                    )
                    if root.getroottree().docinfo.doctype:
                        raise ValueError("unexpected document type declaration")
                    expected = (
                        {W + "document"} if part == main else {W + "hdr", W + "ftr"}
                    )
                    if root.tag not in expected or (
                        part == main and root.find(W + "body") is None
                    ):
                        raise ValueError("invalid Word story")
                    self.roots[part] = root
                    self._index_paragraphs(root, part)
        except (OSError, KeyError, ValueError, etree.LxmlError):
            raise UploadFormatError("invalid_docx") from None

    def _index_paragraphs(self, root: Element, part: str) -> None:
        section = {W + "hdr": "Header", W + "ftr": "Footer"}.get(root.tag, "")
        field_depth = 0

        def visit(element: Element, path: tuple[int, ...]) -> None:
            nonlocal section, field_depth
            if element.tag == W + "p":
                unsupported = _unsupported_location(element)
                slices, _, next_depth = text_slices(element, field_depth)
                paragraph = Paragraph(
                    element,
                    ElementPath(part=part, children=path),
                    "".join(item.node.text or "" for item in slices),
                    _visible_text(element),
                    section,
                    unsupported,
                    field_depth,
                )
                self.paragraphs[part, path] = paragraph
                if unsupported is None:
                    field_depth = next_depth
                    if _is_heading(paragraph):
                        section = paragraph.visible.strip()
            for index, child in enumerate(children(element)):
                if child.tag not in (W + "pPr", W + "rPr"):
                    visit(child, (*path, index))

        visit(root, ())

    def branding_regions(self) -> Iterator[ProtectedRegion]:
        for paragraph in self.paragraphs.values():
            for match in re.finditer(r"\bFabrikam\b", paragraph.text, re.IGNORECASE):
                yield ProtectedRegion(
                    kind="fixed_text",
                    region=TextTarget(
                        kind="text",
                        paragraph=paragraph.path,
                        start=match.start(),
                        end=match.end(),
                    ),
                )

    def comments_regions(self) -> tuple[ProtectedRegion, ...]:
        regions: list[ProtectedRegion] = []
        for paragraph in self.paragraphs.values():
            if (
                paragraph.visible.strip().removesuffix(":").rstrip().casefold()
                != "comments"
            ):
                continue
            path = paragraph.path
            container = path.model_copy(update={"children": path.children[:-1]})
            start = path.children[-1]
            level = heading_level(paragraph.element)
            siblings = children(paragraph.element.getparent())
            end = start
            for sibling in siblings[start:]:
                if sibling.tag == W + "sectPr":
                    break
                if end > start and sibling.tag == W + "p":
                    next_level = heading_level(sibling)
                    if next_level is not None and (
                        level is None or next_level <= level
                    ):
                        break
                end += 1
                if sibling.find(f"{W}pPr/{W}sectPr") is not None:
                    break
            regions.append(
                ProtectedRegion(
                    kind="comments",
                    region=BlockTarget(
                        kind="block", container=container, start=start, end=end
                    ),
                )
            )
            cell = paragraph.element.getparent()
            row = cell.getparent()
            if cell.tag == W + "tc" and row is not None and row.tag == W + "tr":
                first = path.children[-2] + 1
                row_children = children(row)
                if any(child.tag == W + "tc" for child in row_children[first:]):
                    regions.append(
                        ProtectedRegion(
                            kind="comments",
                            region=BlockTarget(
                                kind="block",
                                container=container.model_copy(
                                    update={"children": path.children[:-2]}
                                ),
                                start=first,
                                end=len(row_children),
                            ),
                        )
                    )
        return tuple(regions)

    def resolve(self, path: ElementPath) -> Element:
        if path.part not in self.roots:
            if path.part in self.entries:
                raise LocatorError(
                    "unsupported_structure",
                    "The target is outside a supported Word story.",
                )
            raise LocatorError("target_not_found", "The Word part could not be found.")
        element = self.roots[path.part]
        for index in path.children:
            siblings = children(element)
            if not 0 <= index < len(siblings):
                raise LocatorError(
                    "target_not_found", "The Word element could not be found."
                )
            element = siblings[index]
        return element

    def text_target(self, target: TextTarget, *, editable: bool = True) -> Paragraph:
        path = target.paragraph
        self.resolve(path)
        paragraph = self.paragraphs.get((path.part, path.children))
        if paragraph is None:
            raise LocatorError(
                "target_not_found", "The locator does not identify a paragraph."
            )
        if not 0 <= target.start < target.end <= len(paragraph.text):
            raise LocatorError(
                "target_not_found", "The text range is outside the paragraph."
            )
        if editable:
            slices, barriers, _ = text_slices(paragraph.element, paragraph.field_depth)
            affected = [
                item
                for item in slices
                if max(item.start, target.start) < min(item.end, target.end)
            ]
            if (
                paragraph.unsupported
                or paragraph.element.getparent().tag not in _PARAGRAPH_CONTAINERS
                or any(target.start < point < target.end for point in barriers)
                or any(not item.editable for item in affected)
                or len({item.node.getparent().getparent() for item in affected}) > 1
            ):
                raise LocatorError(
                    "unsupported_structure", "The target uses unsupported Word content."
                )
        return paragraph

    def insertion_target(self, target: InsertionTarget) -> Paragraph:
        path = target.paragraph
        self.resolve(path)
        paragraph = self.paragraphs.get((path.part, path.children))
        if paragraph is None or blank_anchor(paragraph) != target.anchor:
            raise LocatorError(
                "target_not_found", "The blank value slot could not be found."
            )
        if (
            paragraph.unsupported
            or paragraph.field_depth
            or paragraph.element.getparent().tag not in _PARAGRAPH_CONTAINERS
            or any(
                child.tag not in (W + "pPr", W + "r")
                or (
                    child.tag == W + "r"
                    and any(
                        run_child.tag not in (W + "rPr", W + "t", W + "tab")
                        for run_child in children(child)
                    )
                )
                for child in children(paragraph.element)
            )
        ):
            raise LocatorError(
                "unsupported_structure", "The blank slot uses unsupported Word content."
            )
        return paragraph

    def block(
        self, target: BlockTarget, *, editable: bool = True
    ) -> tuple[Element, ...]:
        container = self.resolve(target.container)
        siblings = children(container)
        if not 0 <= target.start < target.end <= len(siblings):
            raise LocatorError(
                "target_not_found", "The block range is outside its container."
            )
        selected = siblings[target.start : target.end]
        if not editable:
            return selected
        expected = _BLOCK_CHILDREN.get(container.tag)
        merged = (element for element in container.iterancestors(W + "tc"))
        if container.tag == W + "tc":
            merged = iter((container, *merged))
        if (
            expected is None
            or _unsupported_location(container)
            or any(child.tag != expected for child in selected)
            or any(_merged_cell(cell) for cell in merged)
            or any(
                node.tag in _CLONE_UNSAFE
                or (node.tag == W + "tc" and _merged_cell(node))
                for child in selected
                for node in child.iter()
            )
        ):
            raise LocatorError(
                "unsupported_structure",
                "Use complete paragraphs or rows outside unsupported structures.",
            )
        return selected

    def write(self, changed_parts: set[str]) -> bytes:
        if not changed_parts:
            return self.original
        output = BytesIO()
        with ZipFile(BytesIO(self.original)) as source, ZipFile(output, "w") as result:
            result.comment = source.comment
            for entry in source.infolist():
                if entry.filename in changed_parts:
                    data = etree.tostring(
                        self.roots[entry.filename],
                        encoding="UTF-8",
                        xml_declaration=True,
                    )
                else:
                    data = source.read(entry)
                result.writestr(copy(entry), data)
        return output.getvalue()


def _merged_cell(cell: Element) -> bool:
    properties = cell.find(W + "tcPr")
    if properties is None:
        return False
    span = properties.find(W + "gridSpan")
    return (
        properties.find(W + "vMerge") is not None
        or properties.find(W + "hMerge") is not None
        or (span is not None and span.get(W + "val") != "1")
    )
