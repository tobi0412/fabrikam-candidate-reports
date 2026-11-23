"""Prepare a disposable Word copy for the paginated Manager viewer."""

import os
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from signal import SIGKILL
from subprocess import DEVNULL, Popen, TimeoutExpired
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from zipfile import BadZipFile, ZipFile

from docx.oxml import OxmlElement
from lxml import etree

from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    DocumentPages,
    ElementPath,
    FieldTarget,
    InsertionTarget,
    MappingReview,
    TextTarget,
)

from .mapping import _fields
from .package import XML_SPACE, Element, LocatorError, Package, W, text_slices
from .preview import SAMPLE_POSITION
from .render import _insert, _replace

_RENDER_SLOTS = BoundedSemaphore(2)
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_BLOCKED_RELATIONSHIPS = {
    "afchunk",
    "activexcontrol",
    "control",
    "oleobject",
    "package",
    "vbaproject",
}
_MAX_PARAGRAPHS = 2500


class DocumentViewError(ValueError):
    pass


class DocumentViewBusy(DocumentViewError):
    pass


def paragraph_anchor(path: ElementPath) -> str:
    return "p-" + sha256(path.model_dump_json().encode()).hexdigest()[:24]


def target_anchor(target: FieldTarget) -> str:
    return "target-" + sha256(target.model_dump_json().encode()).hexdigest()[:24]


def _selection_bookmark(selected: str) -> str:
    return "p-" + sha256(selected.encode()).hexdigest()[:24]


def _highlight_run(node: Element, start: int, end: int) -> Element:
    run = node.getparent()
    text = node.text or ""
    properties = run.find(W + "rPr")

    def copy_run() -> Element:
        copy = run.makeelement(run.tag, attrib=dict(run.attrib))
        if properties is not None:
            copy.append(deepcopy(properties))
        return copy

    def copy_text(value: str) -> Element:
        copy = node.makeelement(node.tag, attrib=dict(node.attrib))
        copy.text = value
        if value != value.strip():
            copy.set(XML_SPACE, "preserve")
        return copy

    highlighted = run.makeelement(run.tag, attrib=dict(run.attrib))
    highlight_properties = OxmlElement("w:rPr")
    if properties is not None:
        highlight_properties.attrib.update(properties.attrib)
        highlight_properties.extend(deepcopy(child) for child in properties)
    highlight_properties.get_or_add_highlight().set(W + "val", "yellow")
    highlighted.append(highlight_properties)
    highlighted.append(copy_text(text[start:end]))

    suffix = text[end:]
    following = tuple(node.itersiblings())
    if suffix or following:
        trailing = copy_run()
        if suffix:
            trailing.append(copy_text(suffix))
        trailing.extend(following)
        run.addnext(trailing)
    run.addnext(highlighted)
    if start:
        node.text = text[:start]
        if node.text != node.text.strip():
            node.set(XML_SPACE, "preserve")
    else:
        run.remove(node)
        if len(run) == int(properties is not None):
            run.getparent().remove(run)
    return highlighted


def _highlight_text(paragraph: Element, start: int, end: int) -> Element | None:
    first = None
    for item in text_slices(paragraph)[0]:
        left, right = max(start, item.start), min(end, item.end)
        if left < right:
            run = _highlight_run(item.node, left - item.start, right - item.start)
            if first is None:
                first = run
    return first


def _original_highlight(text: str, start: int, end: int) -> tuple[int, int]:
    value = text[start:end]
    start += len(value) - len(value.lstrip())
    end -= len(value) - len(value.rstrip())
    for opening, closing in (("[", "]"), ("{{", "}}")):
        if text[start:end].startswith(opening) and text[start:end].endswith(closing):
            start += len(opening)
            end -= len(closing)
            value = text[start:end]
            start += len(value) - len(value.lstrip())
            end -= len(value) - len(value.rstrip())
            break
    return start, end


def _safe_copy(source: bytes) -> bytes:
    # The package preflight runs before any XML parser or python-docx opens the file.
    from .package import check_package_bounds

    check_package_bounds(source)
    output = BytesIO()
    try:
        with ZipFile(BytesIO(source)) as archive, ZipFile(output, "w") as clean:
            for part in archive.infolist():
                name = part.filename.lower()
                if (
                    "/embeddings/" in name
                    or "/activex/" in name
                    or name.endswith("vbaproject.bin")
                ):
                    continue
                data = archive.read(part)
                if name.endswith((".xml", ".rels")):
                    parser = etree.XMLParser(resolve_entities=False, no_network=True)
                    root = etree.fromstring(data, parser=parser)
                    if root.getroottree().docinfo.doctype:
                        raise DocumentViewError("Unexpected document type declaration")
                    if name.endswith(".rels"):
                        for rel in root.findall(_REL + "Relationship"):
                            mode = rel.get("TargetMode", "Internal").casefold()
                            rel_type = rel.get("Type", "").rsplit("/", 1)[-1].casefold()
                            if mode != "internal" or rel_type in _BLOCKED_RELATIONSHIPS:
                                root.remove(rel)
                        data = etree.tostring(root, encoding="UTF-8")
                clean.writestr(part, data)
    except (OSError, KeyError, RuntimeError, BadZipFile, etree.LxmlError) as exc:
        raise DocumentViewError("Invalid Word package") from exc
    return output.getvalue()


def _prepare(
    source: bytes, review: MappingReview, *, original: bool, selected: str | None = None
) -> tuple[bytes, dict[str, str]]:
    package = Package(_safe_copy(source))
    if len(package.paragraphs) > _MAX_PARAGRAPHS:
        raise DocumentViewError("Too many Word paragraphs")

    edits: list[tuple[FieldTarget, str]] = []
    edit_targets: list[tuple[FieldTarget, str]] = [
        (target, "") for target in review.mapping.cleared_markers
    ]
    blocked = {
        issue.field_id for issue in review.issues if issue.severity == "blocking"
    }
    anchors = {}
    selected_target: FieldTarget | None = None
    for field, _ in _fields(review.mapping):
        if target := field.target or field.required_target:
            field_id = "field-" + field.id
            paragraph_id = paragraph_anchor(target.paragraph)
            anchors[field_id] = paragraph_id
            if selected is not None and (
                selected == field_id
                or (
                    selected.startswith("target-") and selected == target_anchor(target)
                )
            ):
                anchors[selected] = paragraph_id
                if field.id not in blocked:
                    selected_target = field.target
        if field.target is not None and field.id not in blocked:
            if field.source.kind == "cv":
                value = f"Sample {field.label}"
            elif field.source.key == "report_date":
                value = field.source.report_date_style().display(
                    SAMPLE_POSITION.report_date
                )
            else:
                value = SAMPLE_POSITION.field_value(field.source.key)
            edit_targets.append((field.target, value))
    highlighted = None
    if original and isinstance(selected_target, TextTarget):
        try:
            paragraph = package.text_target(selected_target)
        except LocatorError:
            pass
        else:
            start, end = _original_highlight(
                paragraph.text, selected_target.start, selected_target.end
            )
            highlighted = _highlight_text(paragraph.element, start, end)
    if not original:
        seen: dict[tuple[str, tuple[int, ...]], list[FieldTarget]] = {}
        for target, value in edit_targets:
            try:
                if isinstance(target, TextTarget):
                    package.text_target(target)
                else:
                    package.insertion_target(target)
            except LocatorError:
                continue
            previous = seen.setdefault(
                (target.paragraph.part, target.paragraph.children), []
            )
            if any(
                not isinstance(other, TextTarget)
                or not isinstance(target, TextTarget)
                or max(other.start, target.start) < min(other.end, target.end)
                for other in previous
            ):
                continue
            previous.append(target)
            edits.append((target, value))
        for target, value in sorted(
            edits,
            key=lambda edit: -edit[0].start if isinstance(edit[0], TextTarget) else 1,
        ):
            para = package.paragraphs[
                target.paragraph.part, target.paragraph.children
            ].element
            if isinstance(target, TextTarget):
                _replace(para, target, value)
            else:
                _insert(para, target, value)

        if selected_target is not None:
            value = next(
                (value for target, value in edits if target == selected_target), ""
            )
            if value:
                path = selected_target.paragraph
                paragraph = package.paragraphs[path.part, path.children]
                if isinstance(selected_target, InsertionTarget):
                    start = len(paragraph.text)
                else:
                    start = selected_target.start + sum(
                        len(replacement) - (target.end - target.start)
                        for target, replacement in edits
                        if isinstance(target, TextTarget)
                        and target.paragraph == path
                        and target.end <= selected_target.start
                    )
                highlighted = _highlight_text(
                    paragraph.element, start, start + len(value)
                )

    # Invisible bookmarks let Writer report the true location even when an edit
    # reflows content. Leave pre-existing bookmarks and IDs intact.
    used_ids = {
        value
        for root in package.roots.values()
        for node in root.iter(W + "bookmarkStart")
        if (value := node.get(W + "id")) is not None
    }
    next_id = 1

    def bookmark(anchor: str) -> tuple[Element, Element]:
        nonlocal next_id
        while str(next_id) in used_ids:
            next_id += 1
        mark_id = {W + "id": str(next_id)}
        next_id += 1
        name = "FabrikamP" + anchor.removeprefix("p-")
        start: Element = etree.Element(
            W + "bookmarkStart", mark_id | {W + "name": name}
        )
        return start, etree.Element(W + "bookmarkEnd", mark_id)

    if selected is not None and highlighted is not None:
        start, end = bookmark(_selection_bookmark(selected))
        highlighted.addprevious(start)
        highlighted.addprevious(end)
    for paragraph in package.paragraphs.values():
        if paragraph.unsupported:
            continue
        element = paragraph.element
        index = int(element.find(W + "pPr") is not None)
        start, end = bookmark(paragraph_anchor(paragraph.path))
        element.insert(index, start)
        element.insert(index + 1, end)
    return package.write(set(package.roots)), anchors


def render_document_view(
    source: bytes, review: MappingReview, *, original: bool, selected: str | None = None
) -> DocumentPages:
    """Run the isolated renderer and read back a bounded raster document."""
    if not _RENDER_SLOTS.acquire(blocking=False):
        raise DocumentViewBusy("Document render capacity reached")
    try:
        return _render_document(source, review, original=original, selected=selected)
    finally:
        _RENDER_SLOTS.release()


def _render_document(
    source: bytes, review: MappingReview, *, original: bool, selected: str | None
) -> DocumentPages:
    try:
        docx, anchors = _prepare(source, review, original=original, selected=selected)
        with TemporaryDirectory(prefix="fabrikam-word-") as work:
            folder = Path(work)
            (folder / "template.docx").write_bytes(docx)
            worker = Path(__file__).with_name("page_worker.py").resolve()
            with Popen(
                ["/usr/local/bin/preview-sandbox", work, str(worker)],
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": work,
                    "TMPDIR": work,
                    "LANG": "C.UTF-8",
                },
                stdin=DEVNULL,
                stdout=DEVNULL,
                stderr=DEVNULL,
                start_new_session=True,
            ) as process:
                try:
                    if process.wait(timeout=15):
                        raise DocumentViewError("Word conversion failed")
                except TimeoutExpired:
                    os.killpg(process.pid, SIGKILL)
                    raise DocumentViewError("Word conversion timed out") from None
            with (folder / "pages.json").open("rb") as result:
                view = DocumentPages.model_validate_json(
                    result.read(24 * 1024 * 1024 + 1)
                )
    except (OSError, ValueError, UploadFormatError) as exc:
        raise DocumentViewError("Word layout is unavailable") from exc
    for field, paragraph in anchors.items():
        if paragraph in view.locations:
            view.locations[field] = view.locations[paragraph]
    if (
        selected is not None
        and selected in anchors
        and (location := view.locations.get(_selection_bookmark(selected))) is not None
    ):
        view.locations[selected] = location
    return view
