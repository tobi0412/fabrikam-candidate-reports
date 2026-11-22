"""Synthetic legacy drafts shared by the Word, API and live browser checks."""

import asyncio
import struct
import zlib
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, RGBColor
from fabrikam.accounts import seed_account
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    Field,
    MappingReview,
    ProtectedRegion,
    RepeatGroup,
    TemplateMapping,
    TextTarget,
)
from fabrikam.database import connect, database_url, now_utc
from fabrikam.docx import describe_mapping
from fabrikam.docx.mapping import Placement, make_review
from fabrikam.docx.package import Package
from fabrikam.migrations.__main__ import migrate
from psycopg.types.json import Jsonb

BROWSER_MANAGER = "editor-manager"
BROWSER_PASSWORD = "synthetic-field-editor-password"


def studio_mark() -> BytesIO:
    def chunk(name: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + name
            + data
            + struct.pack(">I", zlib.crc32(name + data))
        )

    navy, teal, gold = (
        bytes.fromhex("25365c"),
        bytes.fromhex("167975"),
        bytes.fromhex("daa54b"),
    )
    pixels = b"".join(
        b"\x00"
        + b"".join(
            gold if (x - 24) ** 2 + (y - 24) ** 2 < 14**2 else teal if x > 46 else navy
            for x in range(120)
        )
        for y in range(48)
    )
    return BytesIO(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 120, 48, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def field_editor_source(
    *,
    authored_role: bool = False,
    extra_heading: bool = False,
    role_in_career: bool = False,
) -> tuple[bytes, MappingReview]:
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(7.5), Inches(10.5)
    section.left_margin = section.right_margin = Inches(0.8)
    section.top_margin = section.bottom_margin = Inches(0.95)
    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    header.add_run("SYNTHETIC TALENT STUDIO").bold = True
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("Fabrikam template layout fixture").italic = True
    title_style = doc.styles["Heading 1"]
    title_style.font.name = "Liberation Serif"
    title_style.font.color.rgb = RGBColor.from_string("25365C")
    doc.add_picture(studio_mark(), width=Inches(1.65))
    doc.add_heading("Candidate Details", level=1)
    candidate = doc.add_paragraph("Candidate: ")
    candidate.add_run("[NAME]").bold = True
    notes = doc.add_paragraph("Recruiter note: ")
    notes.add_run("[NOTE]").italic = True
    notes.add_run(" (verified)").bold = True
    doc.add_paragraph("Policy: [INTERNAL]")
    doc.add_heading("Career history", level=1)
    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    for cell in table.rows[0].cells:
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), "C7E3DF")
        cell._tc.get_or_add_tcPr().append(shading)
    table.rows[0].cells[0].text = "Experience"
    table.rows[0].cells[1].text = "Details"
    cells = table.rows[1].cells
    cells[0].text = "Job title"
    role = cells[1].paragraphs[0]
    role.style = "Subtitle"
    role_value = "Example engineer" if authored_role else "[ROLE]"
    role.add_run(role_value).bold = True
    cells[1].add_paragraph("Team: [TEAM]")
    doc.add_page_break()
    if extra_heading:
        doc.add_heading("Recruiting Context", level=1)
        doc.add_paragraph("Interview note: [INTERVIEW]")
    doc.add_heading("Comments", level=1)
    doc.add_paragraph("Keep the authored assessment.").runs[0].italic = True
    buffer = BytesIO()
    doc.save(buffer)
    source = buffer.getvalue()
    package = Package(source)

    def target(marker: str) -> TextTarget:
        paragraph = next(
            para for para in package.paragraphs.values() if marker in para.text
        )
        start = paragraph.text.index(marker)
        return TextTarget(
            kind="text", paragraph=paragraph.path, start=start, end=start + len(marker)
        )

    def field(id_: str, label: str, *, required: TextTarget | None = None) -> Field:
        return Field(
            id=id_,
            label=label,
            description=label,
            source=CVSource(kind="cv"),
            target=None,
            removable_block=None,
            required_target=required,
        )

    name, title = target("[NAME]"), target(role_value)
    row_path = title.paragraph.children[:-2]
    role = field("role_title", "Job title", required=None if authored_role else title)
    mapping = TemplateMapping(
        docx_sha256=sha256(source).hexdigest(),
        fields=(
            field("candidate_name", "Candidate name"),
            *((role,) if not role_in_career else ()),
        ),
        groups=(
            RepeatGroup(
                id="career_history",
                block=BlockTarget(
                    kind="block",
                    container=title.paragraph.model_copy(
                        update={"children": row_path[:-1]}
                    ),
                    start=row_path[-1],
                    end=row_path[-1] + 1,
                ),
                fields=(role,) if role_in_career else (),
                groups=(),
            ),
        ),
        protected_regions=(
            ProtectedRegion(kind="fixed_text", region=target("[INTERNAL]")),
        ),
        candidate_name_field_id="candidate_name",
    )
    return source, make_review(
        package,
        mapping,
        {
            "candidate_name": (Placement(name, None),),
            "role_title": (Placement(title, None),),
        },
    )


async def seed_field_editor_draft(
    url: str,
    proposal_id: str = "legacy-field-draft",
    *,
    extra_heading: bool = False,
    role_in_career: bool = False,
) -> tuple[bytes, MappingReview]:
    source, review = field_editor_source(
        extra_heading=extra_heading, role_in_career=role_in_career
    )
    payload = review.model_dump(mode="json")
    del payload["mapping"]["cleared_markers"]
    summary = describe_mapping(source, review).model_dump(mode="json")
    summary.pop("document_outline", None)
    async with connect(url) as db, db.transaction():
        await db.execute(
            """
            INSERT INTO template_proposals (id, filename, docx, created_at, state, revision, review, summary, editable_targets)
            VALUES (%s, 'Synthetic field editor.docx', %s, %s, 'reviewable', 4, %s, %s, '[]'::jsonb)
            """,
            (
                proposal_id,
                source,
                now_utc(),
                Jsonb(payload),
                Jsonb(summary),
            ),
        )
        await db.execute(
            "INSERT INTO jobs (id, proposal_id, created_at, state) VALUES (%s, %s, %s, 'succeeded')",
            (proposal_id + "-analysis", proposal_id, now_utc()),
        )
    return source, review


async def browser_fixture() -> None:
    url = database_url()
    await migrate(url)
    await seed_account(url, BROWSER_MANAGER, BROWSER_PASSWORD, "Manager")
    await seed_field_editor_draft(url, extra_heading=True, role_in_career=True)


if __name__ == "__main__":
    asyncio.run(browser_fixture())
