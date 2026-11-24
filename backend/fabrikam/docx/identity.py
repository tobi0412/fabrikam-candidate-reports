"""Map independently located candidate names to one CV fact."""

import re
from typing import Literal

from fabrikam.contracts.word import CVSource, Field, RepeatGroup, TemplateMapping

from .mapping import Placement, _child_index, _contains
from .package import Package

_PERSONAL = {
    "personal details",
    "candidate details",
    "personal information",
    "candidate information",
}
_NAME = re.compile(
    r"(?:(?:header|footer|cover) )?candidate(?: full)? name(?: (?:in |on )?(?:the )?(?:header|footer|cover))?"
)


def _words(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def candidate_label(label: str) -> bool:
    return _NAME.fullmatch(_words(label)) is not None


type FieldSubject = Literal["candidate_name", "other", "ambiguous"]


def candidate_name_field(field: Field, *, primary: bool) -> Field:
    return field.model_copy(
        update={
            "label": field.label if primary else "Candidate name",
            "description": "Candidate name",
            "candidate_name_copy": not primary,
        }
    )


# Used by migration 006 for drafts from the older analysis contract.
def identity_mapping(
    package: Package,
    mapping: TemplateMapping,
    proposals: dict[str, tuple[Placement, ...]],
) -> TemplateMapping:
    primary = mapping.candidate_name_field_id
    if not primary:
        return mapping
    fields = list(mapping.fields)
    groups: list[RepeatGroup] = []
    for group in mapping.groups:
        # A section title alone is insufficient. Require a located name and a
        # complete block within an authored personal-details section.
        identity_here = any(
            len(options := proposals.get(field.id, ())) == 1
            and _contains(group.block, options[0].target)
            for field in (*mapping.fields, *group.fields)
            if isinstance(field.source, CVSource)
            and (field.id == primary or candidate_label(field.label))
        )
        if (
            identity_here
            and _words(group.id) in _PERSONAL
            and not group.groups
            and all(
                _words(p.section or "") in _PERSONAL
                for p in package.paragraphs.values()
                if (index := _child_index(group.block.container, p.path)) is not None
                and group.block.start <= index < group.block.end
            )
        ):
            fields.extend(group.fields)
        else:
            groups.append(group)

    def normalized(field: Field) -> Field:
        if not isinstance(field.source, CVSource) or (
            field.id != primary and not candidate_label(field.label)
        ):
            return field
        return field.model_copy(
            update={
                "label": field.label
                if field.id == primary
                and _words(field.label) in {"candidate", "name", "full name"}
                else "Candidate name",
                "description": "Candidate name",
                "candidate_name_copy": field.id != primary,
            }
        )

    return mapping.model_copy(
        update={"fields": tuple(normalized(f) for f in fields), "groups": tuple(groups)}
    )
