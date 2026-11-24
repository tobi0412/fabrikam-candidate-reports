"""Validate mappings and project review choices against source coordinates."""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256

from fabrikam.contracts.failures import TemplateFailure
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    EditableFieldTargets,
    ElementPath,
    Field,
    FieldTarget,
    InsertionTarget,
    InvalidMappingChoice,
    MappingIssue,
    MappingIssueCode,
    MappingReview,
    MappingSummary,
    MappingValidationError,
    ProtectedRegion,
    RepeatGroup,
    ReviewField,
    ReviewGroup,
    ReviewRegion,
    TargetChoice,
    TemplateMapping,
    TextTarget,
    WordRegion,
)

from .package import LocatorError, Package, heading_level, plain_text_line
from .review_outline import WordOutline

_ID = re.compile(r"[a-z][a-z0-9_]*")
KEEP_FIXED_CHOICE = "keep-fixed"
type FieldOwner = tuple[Field, RepeatGroup | None]
type PlacementRegion = FieldTarget | BlockTarget


@dataclass(frozen=True)
class Placement:
    target: FieldTarget
    removable_block: BlockTarget | None

    @property
    def footprint(self) -> PlacementRegion:
        return self.removable_block or self.target


def _child_index(container: ElementPath, descendant: ElementPath) -> int | None:
    depth = len(container.children)
    if (
        container.part == descendant.part
        and len(descendant.children) > depth
        and descendant.children[:depth] == container.children
    ):
        return descendant.children[depth]
    return None


def _contains(outer: BlockTarget, inner: PlacementRegion) -> bool:
    if isinstance(inner, BlockTarget) and outer.container == inner.container:
        return outer.start <= inner.start < inner.end <= outer.end
    path = inner.container if isinstance(inner, BlockTarget) else inner.paragraph
    index = _child_index(outer.container, path)
    return index is not None and outer.start <= index < outer.end


def _intersects(left: PlacementRegion, right: PlacementRegion) -> bool:
    if isinstance(left, InsertionTarget) and isinstance(right, InsertionTarget):
        return left.paragraph == right.paragraph
    if isinstance(left, TextTarget) and isinstance(right, TextTarget):
        return left.paragraph == right.paragraph and max(left.start, right.start) < min(
            left.end, right.end
        )
    if (
        isinstance(left, BlockTarget)
        and isinstance(right, BlockTarget)
        and left.container == right.container
    ):
        return max(left.start, right.start) < min(left.end, right.end)
    return (isinstance(left, BlockTarget) and _contains(left, right)) or (
        isinstance(right, BlockTarget) and _contains(right, left)
    )


def _items(groups: tuple[RepeatGroup, ...]) -> Iterator[RepeatGroup]:
    for group in groups:
        yield group
        yield from _items(group.groups)


def _fields(mapping: TemplateMapping) -> Iterator[FieldOwner]:
    yield from ((field, None) for field in mapping.fields)
    for group in _items(mapping.groups):
        yield from ((field, group) for field in group.fields)


def target_owner(groups: tuple[RepeatGroup, ...], target: FieldTarget) -> str | None:
    for group in groups:
        if _contains(group.block, target):
            return target_owner(group.groups, target) or group.id
    return None


def _issue(
    code: MappingIssueCode,
    message: str,
    *,
    field: Field | None = None,
    group: RepeatGroup | None = None,
    location: str | None = None,
    choices: tuple[TargetChoice, ...] = (),
) -> MappingIssue:
    return MappingIssue(
        code=code,
        message=message,
        severity="blocking",
        field_id=field.id if field else None,
        group_id=group.id if group else None,
        location=location,
        choices=choices,
    )


class MappingCheck:
    def __init__(self, package: Package, mapping: TemplateMapping) -> None:
        if mapping.docx_sha256 != sha256(package.original).hexdigest():
            raise MappingValidationError(
                "The mapping belongs to a different Word package.",
                code=TemplateFailure.SOURCE_MISMATCH,
            )
        self.package = package
        self.mapping = mapping
        owners = list(_fields(mapping))
        identifiers = [field.id for field, _ in owners]
        identifiers.extend(group.id for group in _items(mapping.groups))
        if (
            len(set(identifiers)) != len(identifiers)
            or any(not _ID.fullmatch(id_) for id_ in identifiers)
            or any(
                not field.label.strip() or not field.description.strip()
                for field, _ in owners
            )
        ):
            raise MappingValidationError(
                "The mapping has invalid field or group metadata.",
                code=TemplateFailure.METADATA_INVALID,
            )
        self.fields = {field.id: (field, group) for field, group in owners}
        self.required_targets = {
            field.id: field.required_target
            for field, _ in owners
            if field.required_target is not None
        }
        self.protected_regions = (
            *mapping.protected_regions,
            *(
                region
                for region in (*package.comments_regions(), *package.branding_regions())
                if region not in mapping.protected_regions
            ),
        )
        if mapping.candidate_name_field_id is not None and not any(
            field.id == mapping.candidate_name_field_id
            and isinstance(field.source, CVSource)
            for field in mapping.fields
        ):
            raise MappingValidationError(
                "The Candidate name must refer to a root CV field.",
                code=TemplateFailure.NAME_INVALID,
            )

        if any(
            field.candidate_name_copy
            and (
                group is not None
                or not isinstance(field.source, CVSource)
                or mapping.candidate_name_field_id in (None, field.id)
            )
            for field, group in owners
        ):
            raise MappingValidationError(
                "A candidate name copy requires a primary CV name and its own report location.",
                code=TemplateFailure.NAME_INVALID,
            )

    def structure_issues(self) -> list[MappingIssue]:
        issues: list[MappingIssue] = []

        def check_groups(
            groups: tuple[RepeatGroup, ...], parent: RepeatGroup | None = None
        ) -> None:
            for index, group in enumerate(groups):
                location = self.context(group.block)
                try:
                    self.package.block(group.block)
                    if parent is not None and group.block == parent.block:
                        label = group.id.replace("_", " ")
                        raise LocatorError(
                            "overlapping_targets",
                            f"The {label} repeat uses the same Word block as its parent.",
                        )
                    if parent is not None and not _contains(parent.block, group.block):
                        raise LocatorError(
                            "overlapping_targets",
                            "The repeat block must be inside its parent.",
                        )
                    if any(
                        _intersects(group.block, sibling.block)
                        for sibling in groups[:index]
                    ):
                        raise LocatorError(
                            "overlapping_targets", "Sibling repeat blocks overlap."
                        )
                except LocatorError as error:
                    issues.append(
                        _issue(error.code, str(error), group=group, location=location)
                    )
                check_groups(group.groups, group)

        check_groups(self.mapping.groups)
        for protected in self.protected_regions:
            region = protected.region
            try:
                if isinstance(region, BlockTarget):
                    self.package.block(region, editable=False)
                else:
                    self.package.text_target(region, editable=False)
                for group in _items(self.mapping.groups):
                    if _intersects(group.block, region) and (
                        protected.kind == "comments"
                        or not _contains(group.block, region)
                    ):
                        raise LocatorError(
                            "overlapping_targets",
                            "A repeat block overlaps protected Word content.",
                        )
            except LocatorError as error:
                issues.append(
                    _issue(error.code, str(error), location=self.context(region))
                )
        if self.mapping.cleared_markers:
            from .slots import is_marker

            markers: list[TextTarget] = []
            for target in self.mapping.cleared_markers:
                try:
                    paragraph = self.package.text_target(target)
                    if (
                        not is_marker(paragraph, target)
                        or any(_intersects(target, marker) for marker in markers)
                        or any(
                            _intersects(target, protected.region)
                            for protected in self.protected_regions
                        )
                        or any(
                            _intersects(target, field_target)
                            for field, _ in self.fields.values()
                            for field_target in (field.target, field.required_target)
                            if field_target is not None
                        )
                    ):
                        raise LocatorError(
                            "overlapping_targets",
                            "A cleared Word placeholder conflicts with the mapping.",
                        )
                    markers.append(target)
                except LocatorError as error:
                    issues.append(
                        _issue(error.code, str(error), location=self.context(target))
                    )
        reserved = [
            *(region.region for region in self.protected_regions),
            *self.mapping.cleared_markers,
        ]
        for target in self.mapping.report_guidance:
            try:
                paragraph = self.package.text_target(target)
                if heading_level(paragraph.element) is not None or any(
                    _intersects(target, region) for region in reserved
                ):
                    raise LocatorError(
                        "overlapping_targets",
                        "Report guidance overlaps a heading or reserved Word content.",
                    )
                reserved.append(target)
            except LocatorError as error:
                issues.append(
                    _issue(error.code, str(error), location=self.context(target))
                )
        reserved.extend(group.block for group in _items(self.mapping.groups))
        for example in self.mapping.omitted_examples:
            try:
                if not all(
                    plain_text_line(element) for element in self.package.block(example)
                ) or any(_intersects(example, region) for region in reserved):
                    raise LocatorError(
                        "overlapping_targets",
                        "An omitted example overlaps a repeat or reserved Word content.",
                    )
                reserved.append(example)
            except LocatorError as error:
                issues.append(
                    _issue(error.code, str(error), location=self.context(example))
                )
        return issues

    def placement_issue(
        self, field_id: str, placement: Placement, *, scoped: FieldOwner | None = None
    ) -> MappingIssue | None:
        field, owner = scoped if scoped is not None else self.fields[field_id]
        target, removal = placement.target, placement.removable_block
        try:
            if field.required_target is not None and target != field.required_target:
                raise LocatorError(
                    "target_not_found",
                    "This field requires its original Word location.",
                )
            paragraph = (
                self.package.insertion_target(target)
                if isinstance(target, InsertionTarget)
                else self.package.text_target(target)
            )
            if removal is not None:
                contents = self.package.block(removal)
                if removal.end != removal.start + 1 or not _contains(removal, target):
                    raise LocatorError(
                        "unsupported_structure",
                        "Use one complete labeled paragraph or row for removal.",
                    )
                label = (
                    paragraph.text
                    if isinstance(target, InsertionTarget)
                    else paragraph.text[: target.start] + paragraph.text[target.end :]
                )
                if not (
                    label.strip()
                    or (
                        isinstance(field.source, CVSource)
                        and isinstance(target, TextTarget)
                        and removal == paragraph.block
                        and plain_text_line(paragraph.element)
                    )
                    or any(
                        entry.element is not paragraph.element
                        and entry.text.strip()
                        and any(
                            entry.element is element
                            or element in entry.element.iterancestors()
                            for element in contents
                        )
                        for entry in self.package.paragraphs.values()
                    )
                ):
                    raise LocatorError(
                        "unsupported_structure", "The line cannot safely be omitted."
                    )
            footprint = placement.footprint
            if owner is not None and not _contains(owner.block, footprint):
                raise LocatorError(
                    "overlapping_targets", "The field is outside its repeat block."
                )
            child_groups = owner.groups if owner is not None else self.mapping.groups
            if any(_intersects(group.block, footprint) for group in child_groups):
                raise LocatorError(
                    "overlapping_targets", "The field overlaps another repeat scope."
                )
            if any(
                _intersects(protected.region, footprint)
                for protected in self.protected_regions
            ):
                raise LocatorError(
                    "overlapping_targets", "The field overlaps protected Word content."
                )
            if any(
                _intersects(guidance, target)
                for guidance in self.mapping.report_guidance
            ):
                raise LocatorError(
                    "overlapping_targets", "The field overlaps report guidance."
                )
            if any(
                _intersects(example, footprint)
                for example in self.mapping.omitted_examples
            ):
                raise LocatorError(
                    "overlapping_targets", "The field overlaps an omitted example."
                )
            if any(
                other_id != field_id and _intersects(required, footprint)
                for other_id, required in self.required_targets.items()
            ):
                raise LocatorError(
                    "overlapping_targets",
                    "The target overlaps a required Word location.",
                )
        except LocatorError as error:
            return _issue(
                error.code,
                str(error),
                field=field,
                group=owner,
                location=self.context(target),
            )
        return None

    def overlap_issue(self, field_id: str, placement: Placement) -> MappingIssue:
        field, group = self.fields[field_id]
        return _issue(
            "overlapping_targets",
            "The target or removable line overlaps another field.",
            field=field,
            group=group,
            location=self.context(placement.target),
        )

    def context(self, region: PlacementRegion) -> str | None:
        if not isinstance(region, BlockTarget):
            path = region.paragraph
            paragraph = self.package.paragraphs.get((path.part, path.children))
            return paragraph.context if paragraph else None
        paragraphs = [
            paragraph
            for paragraph in self.package.paragraphs.values()
            if _contains(
                region,
                TextTarget(kind="text", paragraph=paragraph.path, start=0, end=1),
            )
        ]
        if not paragraphs:
            return None
        return (
            " / ".join(
                dict.fromkeys(
                    part
                    for part in (
                        paragraphs[0].section,
                        *(para.visible.strip() for para in paragraphs),
                    )
                    if part
                )
            )
            or "Blank paragraph"
        )


def _open_for_mapping(docx_bytes: bytes) -> Package:
    try:
        return Package(docx_bytes)
    except UploadFormatError:
        raise MappingValidationError(
            "The Word package could not be opened.",
            code=TemplateFailure.WORD_UNREADABLE,
        ) from None


def check_approved(package: Package, mapping: TemplateMapping) -> MappingCheck:
    check = MappingCheck(package, mapping)
    if issues := check.structure_issues():
        raise MappingValidationError(issues[0].message)
    placements: list[Placement] = []
    for field, _ in check.fields.values():
        if field.target is None:
            raise MappingValidationError("The mapping has an unresolved target.")
        placement = Placement(field.target, field.removable_block)
        if issue := check.placement_issue(field.id, placement):
            raise MappingValidationError(issue.message)
        if any(
            _intersects(placement.footprint, prior.footprint) for prior in placements
        ):
            raise MappingValidationError(
                check.overlap_issue(field.id, placement).message
            )
        placements.append(placement)
    return check


def validate_approved_mapping(docx_bytes: bytes, mapping: TemplateMapping) -> None:
    check_approved(_open_for_mapping(docx_bytes), mapping)


def make_review(
    package: Package,
    mapping: TemplateMapping,
    proposals: dict[str, tuple[Placement, ...]],
    prior_issues: dict[str, MappingIssue] | None = None,
) -> MappingReview:
    check = MappingCheck(package, mapping)
    issues = check.structure_issues()
    failures = dict(prior_issues or {})
    remaining: dict[str, list[Placement]] = {}
    for id_, (field, group) in check.fields.items():
        candidates = []
        seen: set[tuple[str, tuple[int, ...], int, int]] = set()
        for placement in proposals.get(id_, ()):
            target = placement.target
            key = (
                target.paragraph.part,
                target.paragraph.children,
                target.start if isinstance(target, TextTarget) else -1,
                target.end if isinstance(target, TextTarget) else -1,
            )
            if key in seen:
                continue
            if issue := check.placement_issue(id_, placement):
                failures[id_] = issue
            else:
                seen.add(key)
                candidates.append(placement)
        if candidates:
            remaining[id_] = candidates
        else:
            failures.setdefault(
                id_,
                _issue(
                    "target_not_found",
                    "No editable target was found for the field.",
                    field=field,
                    group=group,
                ),
            )

    selected: dict[str, Placement] = {}
    while singles := {
        id_: candidates[0]
        for id_, candidates in remaining.items()
        if len(candidates) == 1
    }:
        for id_, placement in singles.items():
            del remaining[id_]
            if any(
                other_id != id_ and _intersects(other.footprint, placement.footprint)
                for other_id, other in singles.items()
            ):
                failures[id_] = check.overlap_issue(id_, placement)
            else:
                selected[id_] = placement
        for id_, candidates in tuple(remaining.items()):
            viable = [
                choice
                for choice in candidates
                if not any(
                    _intersects(choice.footprint, placement.footprint)
                    for placement in selected.values()
                )
            ]
            if viable:
                remaining[id_] = viable
            else:
                failures[id_] = check.overlap_issue(id_, candidates[0])
                del remaining[id_]

    choice_number = 0
    for id_, (field, group) in check.fields.items():
        if id_ in remaining:
            choices = []
            for placement in sorted(
                remaining[id_],
                key=lambda item: (
                    package.order[item.target.paragraph.part],
                    item.target.paragraph.children,
                    item.target.start if isinstance(item.target, TextTarget) else -1,
                    item.target.end if isinstance(item.target, TextTarget) else -1,
                ),
            ):
                choice_number += 1
                choices.append(
                    TargetChoice(
                        id=f"choice-{choice_number}",
                        context=check.context(placement.target) or field.label,
                        target=placement.target,
                        removable_block=placement.removable_block,
                    )
                )
            issues.append(
                _issue(
                    "ambiguous_target",
                    "Multiple editable targets match this field.",
                    field=field,
                    group=group,
                    choices=tuple(choices),
                )
            )
        elif id_ not in selected:
            issues.append(failures[id_])

    def fill(field: Field) -> Field:
        placement = selected.get(field.id)
        return field.model_copy(
            update={
                "target": placement.target if placement else None,
                "removable_block": placement.removable_block if placement else None,
            }
        )

    def fill_group(group: RepeatGroup) -> RepeatGroup:
        return group.model_copy(
            update={
                "fields": tuple(fill(field) for field in group.fields),
                "groups": tuple(fill_group(child) for child in group.groups),
            }
        )

    return MappingReview(
        mapping=mapping.model_copy(
            update={
                "fields": tuple(fill(field) for field in mapping.fields),
                "groups": tuple(fill_group(group) for group in mapping.groups),
            }
        ),
        issues=tuple(issues),
    )


def _saved_choices(review: MappingReview) -> dict[str, tuple[TargetChoice, ...]]:
    return {
        issue.field_id: issue.choices
        for issue in review.issues
        if issue.field_id is not None and issue.severity == "blocking" and issue.choices
    }


def _accepted(mapping: TemplateMapping) -> dict[str, Placement]:
    return {
        field.id: Placement(field.target, field.removable_block)
        for field, _ in _fields(mapping)
        if field.target is not None
    }


def _overlaps_accepted(
    field_id: str, placement: Placement, accepted: dict[str, Placement]
) -> bool:
    return any(
        other_id != field_id and _intersects(placement.footprint, other.footprint)
        for other_id, other in accepted.items()
    )


def _editable_targets(
    check: MappingCheck,
    review: MappingReview,
    *,
    scopes_requested: tuple[FieldOwner, ...] | None = None,
    draft_key: str = "",
) -> tuple[EditableFieldTargets, ...]:
    # Slot analysis also uses the mapping validator.
    from .slots import (
        _DISPUTED_SAMPLE_MESSAGE,
        _known_editable_sample,
        _removable,
        _scan,
    )

    if check.structure_issues():
        return tuple(
            EditableFieldTargets(field_id=field.id, choices=())
            for field, _ in scopes_requested or ()
        )
    field_editor = scopes_requested is not None
    package = check.package
    slots = _scan(
        package, list(check.protected_regions), include_standalone_samples=True
    )
    marker_counts = Counter(
        (slot.target.paragraph.part, slot.target.paragraph.children)
        for slot in slots
        if slot.valid and not slot.sample
    )
    saved = _saved_choices(review)
    reported_locations = {
        issue.field_id: issue.location
        for issue in review.issues
        if issue.severity == "blocking" and issue.location
    }
    disputed = {
        issue.field_id
        for issue in review.issues
        if issue.code == "fixed_or_editable"
        or issue.message == _DISPUTED_SAMPLE_MESSAGE
    }
    accepted = _accepted(review.mapping)
    # Keep IDs from cached location-only reviews readable after the schema grows.
    legacy = {
        "mapping": {
            key
            for key, spans in (
                ("cleared_markers", review.mapping.cleared_markers),
                ("report_guidance", review.mapping.report_guidance),
                ("omitted_examples", review.mapping.omitted_examples),
            )
            if not spans
        }
    }
    draft = sha256(review.model_dump_json(exclude=legacy).encode()).digest()
    scopes: dict[str, str] = {}

    def index_scopes(groups: tuple[RepeatGroup, ...], parent: tuple[str, ...]) -> None:
        for group in groups:
            path = (*parent, group.id.replace("_", " ").capitalize())
            scopes[group.id] = " / ".join(path)
            index_scopes(group.groups, path)

    index_scopes(review.mapping.groups, ())

    def choices_for(
        field: Field, group: RepeatGroup | None
    ) -> tuple[TargetChoice, ...]:
        field_id = field.id
        stored = saved.get(field_id, ())
        candidates: list[TargetChoice] = []
        seen: set[str] = set()
        scope = (group.id if group else "").encode()
        namespace = (
            b"\0editor\0" + draft_key.encode() + b"\0" + scope if field_editor else b""
        )
        prefer_removal = field.removable_block is not None or any(
            choice.removable_block is not None for choice in stored
        )

        def offer(placement: Placement, context: str) -> None:
            if not field_editor and placement.target == field.target:
                return
            key = placement.target.model_dump_json()
            if (
                key in seen
                or check.placement_issue(field_id, placement, scoped=(field, group))
                or _overlaps_accepted(field_id, placement, accepted)
                or any(
                    marker != placement.target and _intersects(marker, placement.target)
                    for marker in review.mapping.cleared_markers
                )
            ):
                return
            seen.add(key)
            digest = sha256(
                draft + field_id.encode() + namespace + b"\0" + key.encode()
            )
            if group:
                name = scopes[group.id]
                if not field_editor or not context.casefold().startswith(
                    f"{name.casefold()} / "
                ):
                    context = f"{name} / {context}"
            candidates.append(
                TargetChoice(
                    id=f"target-{digest.hexdigest()[:32]}",
                    context=context,
                    target=placement.target,
                    removable_block=placement.removable_block,
                )
            )

        if field_editor and field.target is not None:
            offer(
                Placement(field.target, field.removable_block),
                check.context(field.target) or field.label,
            )
        for choice in stored:
            offer(Placement(choice.target, choice.removable_block), choice.context)
        if field.required_target is not None:
            offer(
                Placement(field.required_target, None),
                check.context(field.required_target) or field.label,
            )
        for slot in slots:
            if (
                not slot.valid
                or (
                    field_editor
                    and slot.sample
                    and reported_locations.get(field_id) != slot.paragraph.context
                )
                or (
                    slot.candidate_label
                    and field_id != review.mapping.candidate_name_field_id
                    and slot.target != field.required_target
                )
            ):
                continue
            context = slot.context
            path = slot.target.paragraph
            if not slot.sample and marker_counts[path.part, path.children] > 1:
                context = f"{context} / {slot.marker}"
            if prefer_removal:
                removal = _removable(package, slot, slots)
                offer(Placement(slot.target, removal), context)
            offer(Placement(slot.target, None), context)

        candidates.sort(
            key=lambda choice: (
                package.order[choice.target.paragraph.part],
                choice.target.paragraph.children,
                choice.target.start if isinstance(choice.target, TextTarget) else -1,
            )
        )
        counts = Counter(choice.context for choice in candidates)
        occurrences: Counter[str] = Counter()
        for index, choice in enumerate(candidates):
            if counts[choice.context] > 1:
                occurrences[choice.context] += 1
                candidates[index] = choice.model_copy(
                    update={
                        "context": f"{choice.context} ({occurrences[choice.context]})"
                    }
                )
        if (
            not field_editor
            and field_id in disputed
            and field_id != review.mapping.candidate_name_field_id
            and isinstance(target := field.required_target, TextTarget)
            and any(choice.target == target for choice in candidates)
            and (
                any(
                    choice.id == KEEP_FIXED_CHOICE and choice.target == target
                    for choice in stored
                )
                or any(
                    slot.target == target
                    and slot.valid
                    and slot.sample
                    and not _known_editable_sample(slot)
                    for slot in slots
                )
            )
        ):
            candidates.append(
                TargetChoice(
                    id=KEEP_FIXED_CHOICE,
                    context="Keep the original Word text",
                    target=target,
                    removable_block=None,
                )
            )
        return tuple(candidates)

    return tuple(
        EditableFieldTargets(field_id=field.id, choices=choices)
        for field, group in (
            scopes_requested if scopes_requested is not None else check.fields.values()
        )
        if (choices := choices_for(field, group)) or field_editor
    )


def editable_targets(
    docx_bytes: bytes, review: MappingReview
) -> tuple[EditableFieldTargets, ...]:
    """Offer locally validated choices for the current draft's fields."""
    check = MappingCheck(_open_for_mapping(docx_bytes), review.mapping)
    return _editable_targets(check, review)


def select_mapping_target(
    docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
) -> MappingReview:
    package = _open_for_mapping(docx_bytes)
    check = MappingCheck(package, review.mapping)
    accepted = _accepted(review.mapping)
    saved = _saved_choices(review)
    selected = next(
        (
            choice
            for entry in _editable_targets(check, review)
            if entry.field_id == field_id
            for choice in entry.choices
            if choice.id == choice_id
        ),
        None,
    )
    if selected is None and field_id in check.fields and not check.structure_issues():
        # Accept IDs from saved reviews created before editable targets were exposed.
        selected = next(
            (choice for choice in saved.get(field_id, ()) if choice.id == choice_id),
            None,
        )
    if selected is None or selected.target == check.fields[field_id][0].target:
        raise InvalidMappingChoice("The choice was not offered for this field.")
    if choice_id == KEEP_FIXED_CHOICE:
        if not isinstance(selected.target, TextTarget):
            raise InvalidMappingChoice("Choose authored Word text to keep fixed.")
        mapping = review.mapping

        def remove_field(group: RepeatGroup) -> RepeatGroup:
            return group.model_copy(
                update={
                    "fields": tuple(
                        field for field in group.fields if field.id != field_id
                    ),
                    "groups": tuple(remove_field(child) for child in group.groups),
                }
            )

        mapping = mapping.model_copy(
            update={
                "fields": tuple(
                    field for field in mapping.fields if field.id != field_id
                ),
                "groups": tuple(remove_field(group) for group in mapping.groups),
                "protected_regions": (
                    *mapping.protected_regions,
                    ProtectedRegion(kind="fixed_text", region=selected.target),
                ),
            }
        )
        return refresh_review(
            package, review, mapping, accepted, changed_field=field_id
        )
    placement = Placement(selected.target, selected.removable_block)
    if check.placement_issue(field_id, placement) or _overlaps_accepted(
        field_id, placement, accepted
    ):
        raise InvalidMappingChoice("The choice conflicts with the saved Word mapping.")
    accepted[field_id] = placement
    mapping = review.mapping.model_copy(
        update={
            "cleared_markers": tuple(
                marker
                for marker in review.mapping.cleared_markers
                if marker != placement.target
            )
        }
    )
    return refresh_review(package, review, mapping, accepted, changed_field=field_id)


def refresh_review(
    package: Package,
    review: MappingReview,
    mapping: TemplateMapping,
    accepted: dict[str, Placement],
    *,
    changed_field: str,
) -> MappingReview:
    check = MappingCheck(package, mapping)
    proposals = {id_: (placement,) for id_, placement in accepted.items()}
    failures: dict[str, MappingIssue] = {}
    preserved: list[MappingIssue] = []
    for issue in review.issues:
        id_ = issue.field_id
        if issue.severity != "blocking" or id_ == changed_field:
            continue
        if id_ is None or id_ in accepted or id_ not in check.fields:
            preserved.append(issue)
            continue
        if issue.code == "ambiguous_target":
            for choice in issue.choices:
                prior = Placement(choice.target, choice.removable_block)
                if failure := check.placement_issue(id_, prior):
                    failures[id_] = failure
                elif any(
                    _intersects(marker, prior.target)
                    for marker in mapping.cleared_markers
                ):
                    continue
                elif _overlaps_accepted(id_, prior, accepted):
                    failures[id_] = check.overlap_issue(id_, prior)
                else:
                    proposals[id_] = (*proposals.get(id_, ()), prior)
        failures.setdefault(id_, issue)

    updated = make_review(package, mapping, proposals, failures)
    resulting = _accepted(updated.mapping)
    if any(resulting.get(id_) != prior for id_, prior in accepted.items()):
        raise InvalidMappingChoice("The choice conflicts with the saved Word mapping.")
    issues = (
        *updated.issues,
        *(issue for issue in preserved if issue not in updated.issues),
    )
    return updated.model_copy(update={"issues": issues})


def describe_mapping(docx_bytes: bytes, review: MappingReview) -> MappingSummary:
    mapping = review.mapping
    package = _open_for_mapping(docx_bytes)
    check = MappingCheck(package, mapping)

    def describe_field(field: Field) -> ReviewField:
        return ReviewField(
            field_id=field.id,
            label=field.label,
            description=field.description,
            source=field.source,
            target_context=check.context(field.target) if field.target else None,
            can_remove_line=field.removable_block is not None,
        )

    def describe_group(group: RepeatGroup) -> ReviewGroup:
        return ReviewGroup(
            group_id=group.id,
            context=check.context(group.block) or "Repeat block",
            fields=tuple(describe_field(field) for field in group.fields),
            groups=tuple(describe_group(child) for child in group.groups),
        )

    def describe_region(region: WordRegion) -> str:
        if isinstance(region, TextTarget):
            path = region.paragraph
            paragraph = package.paragraphs.get((path.part, path.children))
            if paragraph is not None and 0 <= region.start < region.end <= len(
                paragraph.text
            ):
                return paragraph.text[region.start : region.end]
        return check.context(region) or "Protected content"

    return MappingSummary(
        fields=tuple(describe_field(field) for field in mapping.fields),
        groups=tuple(describe_group(group) for group in mapping.groups),
        protected_regions=tuple(
            ReviewRegion(kind=region.kind, context=describe_region(region.region))
            for region in check.protected_regions
        ),
        candidate_name_field_id=mapping.candidate_name_field_id,
        document_outline=WordOutline(package).describe(mapping),
    )
