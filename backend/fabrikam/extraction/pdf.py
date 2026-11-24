import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby

import pymupdf

from fabrikam.contracts.extraction import PageBox
from fabrikam.contracts.model import ModelImage
from fabrikam.contracts.uploads import PDF_PAGE_LIMIT, UploadFormatError

# MuPDF diagnostics can include strings from the PDF.
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

_CID_PLACEHOLDER = re.compile(r"\(?\bcid\s*:\s*\d+\)?", re.IGNORECASE)
_SOFT_WRAP = re.compile(r"\u00ad[ \t]*\n[ \t]*")
_MAX_IMAGE_SIDE = 1600
_DARK_PIXELS = bytes(int(level < 192) for level in range(256))


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _SOFT_WRAP.sub("", text).replace("\u00ad", "")
    return unicodedata.normalize("NFC", text)


def comparable_text(text: str) -> str:
    return " ".join(normalize_text(text).split())


@dataclass(frozen=True)
class TextBlock:
    box: pymupdf.Rect
    text: str


@dataclass(frozen=True)
class DocumentPages:
    text: dict[int, str]
    images: tuple[ModelImage, ...]
    image_lines: dict[int, tuple[PageBox, ...]]


@contextmanager
def _open_pdf(pdf_bytes: bytes) -> Iterator[pymupdf.Document]:
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise UploadFormatError("pdf_password_required")
            if pdf.page_count == 0:
                raise UploadFormatError("pdf_empty")
            if not pdf.is_pdf:
                raise UploadFormatError("invalid_pdf")
            if pdf.page_count > PDF_PAGE_LIMIT:
                raise UploadFormatError("pdf_page_limit_exceeded")
            yield pdf
    except UploadFormatError:
        raise
    except (RuntimeError, ValueError, OSError):
        raise UploadFormatError("invalid_pdf") from None


def validate_pdf_upload(pdf_bytes: bytes) -> None:
    with _open_pdf(pdf_bytes) as pdf:
        for page in pdf:
            page.get_displaylist()


def read_pages(pdf_bytes: bytes) -> DocumentPages:
    text: dict[int, str] = {}
    images: list[ModelImage] = []
    image_lines: dict[int, tuple[PageBox, ...]] = {}
    with _open_pdf(pdf_bytes) as pdf:
        for number, page in enumerate(pdf, start=1):
            if page_text := _read_text(page):
                text[number] = page_text
            else:
                scale = min(
                    2.0, _MAX_IMAGE_SIDE / max(page.rect.width, page.rect.height)
                )
                pixmap = page.get_pixmap(
                    matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False
                )
                images.append(ModelImage(page=number, png_bytes=pixmap.tobytes("png")))
                image_lines[number] = image_line_boxes(pixmap)
    return DocumentPages(text, tuple(images), image_lines)


def image_line_boxes(
    pixmap: pymupdf.Pixmap, *, page_height: int | None = None
) -> tuple[PageBox, ...]:
    """Find separated rows of ink on the original page raster, without OCR."""
    gray = pymupdf.Pixmap(pymupdf.csGRAY, pixmap)
    samples = gray.samples
    width, height = gray.width, gray.height
    max_line_height = (height if page_height is None else page_height) * 0.06
    rows = (
        samples[offset : offset + width].translate(_DARK_PIXELS)
        for offset in range(0, len(samples), gray.stride)
    )
    bounds = (
        (row.find(b"\x01"), row.rfind(b"\x01") + 1) if row.count(b"\x01") >= 3 else None
        for row in rows
    )
    boxes: list[PageBox] = []
    for has_ink, run in groupby(
        enumerate(bounds), key=lambda pair: pair[1] is not None
    ):
        if not has_ink:
            continue
        band = [(y, span) for y, span in run if span is not None]
        top, bottom = band[0][0], band[-1][0] + 1
        if not 3 <= bottom - top <= max_line_height:
            continue
        left = min(span[0] for _, span in band)
        right = max(span[1] for _, span in band)
        boxes.append((left / width, top / height, right / width, bottom / height))
    # Dense noise offers no useful line references and can inflate the prompt.
    return tuple(boxes) if len(boxes) <= 64 else ()


def _read_text(page: pymupdf.Page) -> str | None:
    flags = pymupdf.TEXTFLAGS_BLOCKS & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    raw = page.get_text("blocks", flags=flags)
    blocks = list(
        dict.fromkeys(
            (tuple(block[:4]), normalized)
            for block in raw
            if block[6] == 0 and (normalized := normalize_text(block[4]).strip())
        )
    )
    text_blocks = [TextBlock(pymupdf.Rect(box), text) for box, text in blocks]
    if _has_overlapping_text(text_blocks):
        return None
    text = "\n".join(block.text for block in _reading_order(text_blocks))
    if (
        not any(character.isalnum() for character in text)
        or "\ufffd" in text
        or _CID_PLACEHOLDER.search(text)
    ):
        return None
    return text


def _has_overlapping_text(blocks: list[TextBlock]) -> bool:
    ordered = sorted(blocks, key=lambda block: block.box.y0)
    for index, block in enumerate(ordered):
        for following in range(index + 1, len(ordered)):
            other = ordered[following]
            if other.box.y0 >= block.box.y1 - 1:
                break
            overlap = block.box & other.box
            if block.text != other.text and overlap.width > 1 and overlap.height > 1:
                return True
    return False


def _reading_order(blocks: list[TextBlock]) -> list[TextBlock]:
    order: list[TextBlock] = []
    pending = [blocks]
    while pending:
        region = pending.pop()
        split = _split_region(region) if len(region) > 1 else None
        if split is None:
            order.extend(sorted(region, key=lambda block: (block.box.y0, block.box.x0)))
        else:
            first, second = split
            pending.extend((second, first))
    return order


def _split_region(
    blocks: list[TextBlock],
) -> tuple[list[TextBlock], list[TextBlock]] | None:
    span = max(block.box.x1 for block in blocks) - min(block.box.x0 for block in blocks)
    for axis in (0, 1):
        ordered = sorted(blocks, key=lambda block: block.box[axis])
        end = ordered[0].box[axis + 2]
        minimum_gap = 8.0 if axis == 0 else 1.0
        best = (False, minimum_gap)
        split = 0
        for index, block in enumerate(ordered[1:], start=1):
            gap = block.box[axis] - end
            # A page-wide heading or footer can hide the column gutter.
            adjacent_to_wide_block = (
                axis == 1
                and max(ordered[index - 1].box.width, block.box.width) >= 0.7 * span
            )
            score = (adjacent_to_wide_block, gap)
            if gap > minimum_gap and score > best:
                split, best = index, score
            end = max(end, block.box[axis + 2])
        if split:
            return ordered[:split], ordered[split:]
    return None
