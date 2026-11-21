"""Synthetic legacy drafts shared by the Word, API and live browser checks."""

import asyncio
from hashlib import sha256
from io import BytesIO

from docx import Document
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


def field_editor_source(*, authored_role: bool = False) -> tuple[bytes, MappingReview]:
    doc = Document()
    doc.add_heading("Candidate profile", level=1)
    candidate = doc.add_paragraph("Candidate: ")
    candidate.add_run("[NAME]").bold = True
    notes = doc.add_paragraph("Recruiter note: ")
    notes.add_run("[NOTE]").italic = True
    notes.add_run(" (verified)").bold = True
    doc.add_paragraph("Policy: [INTERNAL]")
    doc.add_heading("Career history", level=1)
    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "Experience"
    table.rows[0].cells[1].text = "Details"
    cells = table.rows[1].cells
    cells[0].text = "Job title"
    role = cells[1].paragraphs[0]
    role.style = "Subtitle"
    role_value = "Example engineer" if authored_role else "[ROLE]"
    role.add_run(role_value).bold = True
    cells[1].add_paragraph("Team: [TEAM]")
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
    mapping = TemplateMapping(
        docx_sha256=sha256(source).hexdigest(),
        fields=(
            field("candidate_name", "Candidate name"),
            field("role_title", "Job title", required=None if authored_role else title),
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
                fields=(),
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
) -> tuple[bytes, MappingReview]:
    source, review = field_editor_source()
    payload = review.model_dump(mode="json")
    del payload["mapping"]["cleared_markers"]
    summary = describe_mapping(source, review)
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
                Jsonb(summary.model_dump(mode="json")),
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
    await seed_field_editor_draft(url)


if __name__ == "__main__":
    asyncio.run(browser_fixture())
