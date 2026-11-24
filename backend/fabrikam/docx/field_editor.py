"""Edit field metadata and placement against the saved Word package."""

from copy import deepcopy
from uuid import uuid4

from fabrikam.contracts.word import (
    CVSource,
    Field,
    FieldChange,
    FieldEditError,
    FieldEditorOptions,
    FieldLocation,
    FieldRemoval,
    FieldSection,
    MappingReview,
    RepeatGroup,
    TextTarget,
)

from .document_view import paragraph_anchor, target_anchor
from .identity import candidate_label
from .mapping import (
    MappingCheck,
    Placement,
    _accepted,
    _editable_targets,
    _open_for_mapping,
    refresh_review,
)
from .package import LocatorError, _visible_text
from .render import _replace
from .review_outline import WordOutline
from .slots import is_marker


def _field(check: MappingCheck, field_id: str | None) -> Field:
    if field_id is None:
        return Field(
            id="$new",
            label="New field",
            description="New field",
            source=CVSource(kind="cv"),
            target=None,
            removable_block=None,
        )
    if field_id not in check.fields:
        raise FieldEditError("This field is no longer in the draft.")
    return check.fields[field_id][0]


def _sections(
    groups: tuple[RepeatGroup, ...], parent: tuple[str, ...] = ()
) -> list[tuple[RepeatGroup | None, tuple[str, ...]]]:
    sections = [(None, ("Once per candidate",))] if not parent else []
    for group in groups:
        names = (*parent, group.id.replace("_", " ").capitalize())
        sections.append((group, names))
        sections.extend(_sections(group.groups, names))
    return sections


def _editable_section(
    check: MappingCheck, field: Field, group: RepeatGroup | None
) -> bool:
    return group is None or field.id != check.mapping.candidate_name_field_id


def _cleared_marker(check: MappingCheck, field: Field) -> TextTarget | None:
    if not isinstance(field.target, TextTarget):
        return None
    paragraph = check.package.text_target(field.target)
    return field.target if is_marker(paragraph, field.target) else None


def _removal(check: MappingCheck, review: MappingReview, field: Field) -> FieldRemoval:
    if field.id == check.mapping.candidate_name_field_id:
        return FieldRemoval(
            blocked_reason="This field supplies the candidate name. Edit its Word location, or upload a revised Word template to change how the name is handled."
        )
    if field.required_target is not None or (
        field.target is None
        and any(
            issue.field_id == field.id and issue.code == "unsupported_structure"
            for issue in review.issues
        )
    ):
        return FieldRemoval(
            blocked_reason="This field safeguards a value in the saved Word file. Resolve its location or edit that value in Word and upload a revised template."
        )
    if field.target is None:
        return FieldRemoval()
    try:
        target = field.target
        paragraph = (
            check.package.text_target(target)
            if isinstance(target, TextTarget)
            else check.package.insertion_target(target)
        )
        element = deepcopy(paragraph.element)
        markers = [
            marker
            for marker in check.mapping.cleared_markers
            if marker.paragraph == paragraph.path
        ]
        if (marker := _cleared_marker(check, field)) is not None:
            markers.append(marker)
        for marker in sorted(markers, key=lambda item: -item.start):
            _replace(element, marker, "")
    except LocatorError:
        return FieldRemoval(
            blocked_reason="The saved Word location is unreadable. Choose a valid location before removing the field."
        )
    return FieldRemoval(
        context=paragraph.context,
        excerpt=_visible_text(element),
        paragraph_id=paragraph_anchor(paragraph.path),
    )


def field_editor_options(
    docx_bytes: bytes,
    review: MappingReview,
    *,
    field_id: str | None,
    draft_key: str = "",
) -> FieldEditorOptions:
    check = MappingCheck(_open_for_mapping(docx_bytes), review.mapping)
    field = _field(check, field_id)
    outline = WordOutline(check.package)
    sections = []
    current_choice_id = None
    owner = check.fields[field.id][1] if field_id is not None else None
    offered_sections = [
        (group, names)
        for group, names in _sections(review.mapping.groups)
        if _editable_section(check, field, group)
    ]
    targets = _editable_targets(
        check,
        review,
        scopes_requested=tuple((field, group) for group, _ in offered_sections),
        draft_key=draft_key,
    )
    for (group, names), choices in zip(offered_sections, targets, strict=True):
        locations = []
        for choice in choices.choices:
            path = choice.target.paragraph
            paragraph = check.package.paragraphs[path.part, path.children]
            locations.append(
                FieldLocation(
                    id=choice.id,
                    context=choice.context,
                    excerpt=paragraph.visible,
                    paragraph_id=paragraph_anchor(paragraph.path),
                    target_id=target_anchor(choice.target),
                    headings=outline.headings(path) if group is None else (),
                )
            )
            if group == owner and choice.target == field.target:
                current_choice_id = choice.id
        sections.append(
            FieldSection(
                group_id=group.id if group else None,
                path=names,
                choices=tuple(locations),
            )
        )
    return FieldEditorOptions(
        sections=tuple(sections),
        current_group_id=owner.id if owner else None,
        current_choice_id=current_choice_id,
        removal=_removal(check, review, field) if field_id is not None else None,
    )


def change_mapping_field(
    docx_bytes: bytes,
    review: MappingReview,
    change: FieldChange,
    *,
    draft_key: str = "",
) -> MappingReview:
    package = _open_for_mapping(docx_bytes)
    mapping = review.mapping
    check = MappingCheck(package, mapping)
    field = _field(check, None if change.kind == "add" else change.field_id)
    accepted = _accepted(mapping)
    cleared = list(mapping.cleared_markers)
    destination = None
    replacement = None

    if change.kind == "remove":
        if reason := _removal(check, review, field).blocked_reason:
            raise FieldEditError(reason)
        accepted.pop(field.id, None)
    else:
        destination = change.group_id
        groups = {group.id: group for group, _ in _sections(mapping.groups) if group}
        group = groups.get(destination) if destination is not None else None
        if (destination is not None and group is None) or not _editable_section(
            check, field, group
        ):
            raise FieldEditError("Choose an available section for this field.")
        if field.id == mapping.candidate_name_field_id and not isinstance(
            change.source, CVSource
        ):
            raise FieldEditError("The candidate name must come from the CV.")
        choice = next(
            (
                choice
                for entry in _editable_targets(
                    check,
                    review,
                    scopes_requested=((field, group),),
                    draft_key=draft_key,
                )
                for choice in entry.choices
                if choice.id == change.choice_id
            ),
            None,
        )
        if choice is None:
            raise FieldEditError(
                "Choose an offered Word location for the selected section."
            )
        field_id = f"field_{uuid4().hex}" if change.kind == "add" else field.id
        removal = (
            choice.removable_block if isinstance(change.source, CVSource) else None
        )
        replacement = field.model_copy(
            update={
                "id": field_id,
                "label": change.label,
                "description": change.description,
                "source": change.source,
                "candidate_name_copy": bool(
                    mapping.candidate_name_field_id
                    and field_id != mapping.candidate_name_field_id
                    and group is None
                    and isinstance(change.source, CVSource)
                    and candidate_label(change.label)
                ),
                "target": choice.target,
                "removable_block": removal,
            }
        )
        accepted[field_id] = Placement(choice.target, removal)
        cleared = [marker for marker in cleared if marker != choice.target]

    if replacement is None or replacement.target != field.target:
        try:
            if (marker := _cleared_marker(check, field)) is not None:
                cleared.append(marker)
        except LocatorError:
            # A wrong or unreadable saved location can be replaced with an offered one.
            pass

    def update_fields(
        fields: tuple[Field, ...], group_id: str | None
    ) -> tuple[Field, ...]:
        if replacement is not None and destination == group_id:
            if any(entry.id == field.id for entry in fields):
                return tuple(
                    replacement if entry.id == field.id else entry for entry in fields
                )
            return (*fields, replacement)
        return tuple(entry for entry in fields if entry.id != field.id)

    def update_group(group: RepeatGroup) -> RepeatGroup:
        return group.model_copy(
            update={
                "fields": update_fields(group.fields, group.id),
                "groups": tuple(update_group(child) for child in group.groups),
            }
        )

    updated = mapping.model_copy(
        update={
            "fields": update_fields(mapping.fields, None),
            "groups": tuple(update_group(group) for group in mapping.groups),
            "cleared_markers": tuple(cleared),
        }
    )
    return refresh_review(
        package,
        review,
        updated,
        accepted,
        changed_field=replacement.id if replacement is not None else field.id,
    )
