"""Prepare a disposable Word copy for the paginated Manager viewer."""

import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from signal import SIGKILL
from subprocess import DEVNULL, Popen, TimeoutExpired
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from zipfile import BadZipFile, ZipFile

from lxml import etree

from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    DocumentPages,
    ElementPath,
    FieldTarget,
    MappingReview,
    TextTarget,
)

from .mapping import _fields
from .package import Element, LocatorError, Package, W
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
    source: bytes, review: MappingReview, *, original: bool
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
    for field, _ in _fields(review.mapping):
        if target := field.target or field.required_target:
            anchors["field-" + field.id] = paragraph_anchor(target.paragraph)
        if field.target is not None and field.id not in blocked:
            value = (
                {
                    "job_title": "Sample Job Title",
                    "hiring_company": "Sample Hiring Company",
                }[field.source.key]
                if field.source.kind == "position"
                else f"Sample {field.label}"
            )
            edit_targets.append((field.target, value))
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

    # Invisible bookmarks let Writer report the true location even when an edit
    # reflows content. Leave pre-existing bookmarks and IDs intact.
    used_ids = {
        value
        for root in package.roots.values()
        for node in root.iter(W + "bookmarkStart")
        if (value := node.get(W + "id")) is not None
    }
    next_id = 1
    for paragraph in package.paragraphs.values():
        if paragraph.unsupported:
            continue
        while str(next_id) in used_ids:
            next_id += 1
        mark_id = {W + "id": str(next_id)}
        name = "FabrikamP" + paragraph_anchor(paragraph.path).removeprefix("p-")
        element = paragraph.element
        index = int(element.find(W + "pPr") is not None)
        start: Element = etree.Element(
            W + "bookmarkStart", mark_id | {W + "name": name}
        )
        element.insert(index, start)
        element.insert(index + 1, etree.Element(W + "bookmarkEnd", mark_id))
        next_id += 1
    return package.write(set(package.roots)), anchors


def render_document_view(
    source: bytes, review: MappingReview, *, original: bool
) -> DocumentPages:
    """Run the isolated renderer and read back a bounded raster document."""
    if not _RENDER_SLOTS.acquire(blocking=False):
        raise DocumentViewBusy("Document render capacity reached")
    try:
        return _render_document(source, review, original=original)
    finally:
        _RENDER_SLOTS.release()


def _render_document(
    source: bytes, review: MappingReview, *, original: bool
) -> DocumentPages:
    try:
        docx, anchors = _prepare(source, review, original=original)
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
    return view
