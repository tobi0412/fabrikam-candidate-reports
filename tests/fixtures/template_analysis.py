"""Template-analysis response builder for synthetic ModelProvider.send stubs."""

import json
from typing import TypedDict, cast

from fabrikam.contracts.model import ModelRequest, ModelResponse
from fabrikam.contracts.word import (
    CVSource,
    PositionKey,
    PositionSource,
)
from fabrikam.docx.analysis import (
    Proposal,
    ProposedField,
    ProposedGroup,
    ProposedProtection,
    ProposedTarget,
    Span,
)
from fabrikam.docx.slot_proposal import SlotField, SlotGroup, SlotProposal


class _Path(TypedDict):
    part: str
    children: list[int]


class _Location(TypedDict):
    id: int
    path: _Path


class _Paragraph(_Location):
    text: str


class TemplateInventory(TypedDict):
    containers: list[_Location]
    paragraphs: list[_Paragraph]


def template_inventory(request: ModelRequest) -> TemplateInventory:
    return cast(TemplateInventory, json.loads(request.input_text))


def _text(record: _Paragraph, start: int, end: int) -> Span:
    return record["id"], start, end


def _block(
    containers: list[_Location], first: _Paragraph, last: _Paragraph, *, trim: int = 1
) -> Span:
    indexes = first["path"]["children"]
    container = next(
        record
        for record in containers
        if record["path"]["part"] == first["path"]["part"]
        and record["path"]["children"] == indexes[:-trim]
    )
    return container["id"], indexes[-trim], last["path"]["children"][-trim] + 1


def template_target(
    request: ModelRequest, token: str, *, removable: bool = False
) -> ProposedTarget:
    inventory = template_inventory(request)
    paragraph = next(p for p in inventory["paragraphs"] if token in p["text"])
    start = paragraph["text"].index(token)
    return ProposedTarget(
        target=_text(paragraph, start, start + len(token)),
        removable_block=_block(inventory["containers"], paragraph, paragraph)
        if removable
        else None,
    )


def template_analysis_proposal(request: ModelRequest) -> Proposal:
    """Build the proposal from the actual inventory of a shared synthetic template."""
    assert request.purpose == "template_analysis"
    inventory = template_inventory(request)
    paragraphs = inventory["paragraphs"]
    containers = inventory["containers"]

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
                        removable_block=_block(containers, paragraph, paragraph)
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
    comment_container, comment_start, comment_end = _block(
        containers, comment_heading, comment_heading
    )
    return Proposal(
        fields=tuple(fields),
        groups=(
            ProposedGroup(
                id="employment",
                block=_block(containers, employer, role, trim=trim),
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
                        block=_block(containers, role, role, trim=trim),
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
                ProposedProtection(
                    kind="fixed_text",
                    span_kind="text",
                    span=_text(p, 0, len(p["text"])),
                )
                for text in (
                    "Candidate report",
                    "Career",
                    "Fabrikam Search",
                    "Confidential",
                )
                for p in paragraphs
                if p["text"] == text
            ),
            ProposedProtection(
                kind="fixed_text",
                span_kind="text",
                span=_text(notice, 0, notice["text"].index("[")),
            ),
            ProposedProtection(
                kind="fixed_text",
                span_kind="text",
                span=_text(notice, len(notice["text"]) - 1, len(notice["text"])),
            ),
            ProposedProtection(
                kind="comments",
                span_kind="block",
                span=(comment_container, comment_start, comment_end + 1),
            ),
        ),
        candidate_name_field_id="candidate_name",
    )


def _slot_response(request: ModelRequest) -> ModelResponse:
    source = cast(list[dict[str, str | int]], json.loads(request.input_text)["slots"])
    fields = {}

    def find(marker: str) -> tuple[int, ...]:
        return tuple(
            cast(int, slot["id"]) for slot in source if slot["marker"] == marker
        )

    def assign(
        marker: str,
        key: str,
        label: str,
        description: str,
        *,
        position: PositionKey | None = None,
        removable: bool = False,
    ) -> int:
        slot, *alternatives = find(marker)
        fields[slot] = SlotField(
            alternatives=tuple(alternatives),
            key=key,
            label=label,
            description=description,
            position=position,
            remove_if_missing=removable,
        )
        return slot

    candidate = assign("[NAME]", "candidate_name", "Candidate", "Full name on the CV")
    assign(
        "[TITLE]",
        "assignment_title",
        "Assignment",
        "Title of this Position",
        position="job_title",
    )
    assign(
        "[COMPANY]",
        "client_name",
        "Confidential for",
        "Company hiring for this Position",
        position="hiring_company",
    )
    if find("[MEMBERSHIP]"):
        assign(
            "[MEMBERSHIP]",
            "professional_membership",
            "Membership",
            "Name of the professional organization the candidate belongs to",
        )
    if find("[LOCATION]"):
        assign(
            "[LOCATION]",
            "location",
            "Location",
            "Candidate's stated location",
            removable=True,
        )
    employer = assign(
        "[EMPLOYER]", "employer", "Employer", "Employer name for this career entry"
    )
    role = assign("[ROLE]", "title", "Role", "Title of this role at the employer")
    dates = assign(
        "[DATES]", "dates", "Dates", "Date range for this role as written in the CV"
    )
    return ModelResponse(
        output_json=SlotProposal(
            fields=fields,
            groups=(
                SlotGroup(
                    label="employment",
                    first_slot=employer,
                    last_slot=dates,
                    groups=(
                        SlotGroup(label="roles", first_slot=role, last_slot=dates),
                    ),
                ),
            ),
            candidate_name_slot=candidate,
        ).model_dump_json(exclude_defaults=True)
    )


def template_analysis_response(request: ModelRequest) -> ModelResponse:
    """Return a response suitable for the template-analysis branch of a stub provider."""
    if "omissions" in request.response_schema.get("properties", {}):
        return ModelResponse(output_json='{"omissions":[]}')
    if "slots" in json.loads(request.input_text):
        return _slot_response(request)
    return ModelResponse(
        output_json=template_analysis_proposal(request).model_dump_json(
            exclude_defaults=True
        )
    )
