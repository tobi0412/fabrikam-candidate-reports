"""Template-analysis response builder for synthetic ModelProvider.send stubs."""

import json
from typing import TypedDict, cast

from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    ElementPath,
    PositionSource,
    ProtectedRegion,
    TextTarget,
)
from fabrikam.docx.analysis import (
    Proposal,
    ProposedField,
    ProposedGroup,
    ProposedTarget,
)


class _Path(TypedDict):
    part: str
    children: list[int]


class _Paragraph(TypedDict):
    path: _Path
    text: str


def _path(record: _Paragraph, *, trim: int = 0) -> ElementPath:
    indexes = tuple(record["path"]["children"])
    return ElementPath(
        part=record["path"]["part"], children=indexes[:-trim] if trim else indexes
    )


def _text(record: _Paragraph, start: int, end: int) -> TextTarget:
    return TextTarget(kind="text", paragraph=_path(record), start=start, end=end)


def _block(first: _Paragraph, last: _Paragraph, *, trim: int = 1) -> BlockTarget:
    return BlockTarget(
        kind="block",
        container=_path(first, trim=trim),
        start=first["path"]["children"][-trim],
        end=last["path"]["children"][-trim] + 1,
    )


def template_analysis_proposal(request: ModelRequest) -> Proposal:
    """Build the proposal from the actual inventory of a shared synthetic template."""
    assert request.purpose == "template_analysis"
    paragraphs = cast(list[_Paragraph], json.loads(request.input_text)["paragraphs"])

    def find(text: str) -> _Paragraph:
        return next(paragraph for paragraph in paragraphs if text in paragraph["text"])

    def field(
        field_id: str,
        label: str,
        description: str,
        token: str,
        source: CVSource | PositionSource | None = None,
        *,
        removable: bool = False,
    ) -> ProposedField:
        candidates = []
        for paragraph in paragraphs:
            if token in paragraph["text"]:
                start = paragraph["text"].index(token)
                candidates.append(
                    ProposedTarget(
                        target=_text(paragraph, start, start + len(token)),
                        removable_block=_block(paragraph, paragraph)
                        if removable
                        else None,
                    )
                )
        return ProposedField(
            id=field_id,
            label=label,
            description=description,
            source=source or CVSource(kind="cv"),
            candidates=tuple(candidates),
        )

    fields = [
        field(
            "candidate_name", "Candidate", "Full name shown on the document", "[NAME]"
        ),
        field(
            "assignment_title",
            "Assignment",
            "Title of this Position",
            "[TITLE]",
            PositionSource(kind="position", key="job_title"),
        ),
        field(
            "client_name",
            "Confidential for",
            "Company hiring for this Position",
            "[COMPANY]",
            PositionSource(kind="position", key="hiring_company"),
        ),
    ]
    if any("[MEMBERSHIP]" in paragraph["text"] for paragraph in paragraphs):
        fields.extend(
            (
                field(
                    "professional_membership",
                    "Membership",
                    "Name of the professional organization the Candidate belongs to",
                    "[MEMBERSHIP]",
                ),
                field(
                    "location",
                    "Location",
                    "Candidate's stated location",
                    "[LOCATION]",
                    removable=True,
                ),
            )
        )
    employer = find("[EMPLOYER]")
    role = find("[ROLE]")
    trim = 3 if len(role["path"]["children"]) > 2 else 1
    notice = find("Confidential for")
    comment_heading = find("Comments")
    return Proposal(
        fields=tuple(fields),
        groups=(
            ProposedGroup(
                id="employment",
                block=_block(employer, role, trim=trim),
                fields=(
                    field(
                        "employer",
                        "Employer",
                        "Employer name for this career entry",
                        "[EMPLOYER]",
                    ),
                ),
                groups=(
                    ProposedGroup(
                        id="roles",
                        block=_block(role, role, trim=trim),
                        groups=(),
                        fields=(
                            field(
                                "title",
                                "Role",
                                "Title of this role at the employer",
                                "[ROLE]",
                            ),
                            field(
                                "dates",
                                "Dates",
                                "Date range for this role as written in the CV",
                                "[DATES]",
                            ),
                        ),
                    ),
                ),
            ),
        ),
        protected_regions=(
            *(
                ProtectedRegion(kind="fixed_text", region=_text(p, 0, len(p["text"])))
                for text in (
                    "Candidate report",
                    "Career",
                    "Fabrikam Search",
                    "Confidential",
                )
                for p in paragraphs
                if p["text"] == text
            ),
            ProtectedRegion(
                kind="fixed_text", region=_text(notice, 0, notice["text"].index("["))
            ),
            ProtectedRegion(
                kind="fixed_text",
                region=_text(notice, len(notice["text"]) - 1, len(notice["text"])),
            ),
            ProtectedRegion(
                kind="comments",
                region=BlockTarget(
                    kind="block",
                    container=_path(comment_heading, trim=1),
                    start=comment_heading["path"]["children"][-1],
                    end=comment_heading["path"]["children"][-1] + 2,
                ),
            ),
        ),
        candidate_name_field_id="candidate_name",
    )


def template_analysis_response(request: ModelRequest) -> ModelResponse:
    """Return a response suitable for the template-analysis branch of a stub provider."""
    return ModelResponse(
        output_json=template_analysis_proposal(request).model_dump_json()
    )
