"""Validate mappings and project review choices against source coordinates."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256

from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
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
    RepeatGroup,
    ReviewField,
    ReviewGroup,
    ReviewRegion,
    TargetChoice,
    TemplateMapping,
    TextTarget,
    WordRegion,
)

from .package import LocatorError, Package

_ID = re.compile(r"[a-z][a-z0-9_]*")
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
        severity="warning" if code == "no_removable_block" else "blocking",
        field_id=field.id if field else None,
        group_id=group.id if group else None,
        location=location,
        choices=choices,
    )


class MappingCheck:
    def __init__(self, package: Package, mapping: TemplateMapping) -> None:
        if mapping.docx_sha256 != sha256(package.original).hexdigest():
            raise MappingValidationError(
                "The mapping belongs to a different Word package."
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
                "The mapping has invalid field or group metadata."
            )
        self.fields = {field.id: (field, group) for field, group in owners}
        if mapping.candidate_name_field_id is not None and not any(
            field.id == mapping.candidate_name_field_id
            and isinstance(field.source, CVSource)
            for field in mapping.fields
        ):
            raise MappingValidationError(
                "The Candidate name must refer to a root CV field."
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
        for protected in self.mapping.protected_regions:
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
        return issues

    def placement_issue(
        self, field_id: str, placement: Placement
    ) -> MappingIssue | None:
        field, owner = self.fields[field_id]
        target, removal = placement.target, placement.removable_block
        try:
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
                        "unsupported_structure", "The removable line has no label."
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
                for protected in self.mapping.protected_regions
            ):
                raise LocatorError(
                    "overlapping_targets", "The field overlaps protected Word content."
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
        raise MappingValidationError("The Word package could not be opened.") from None


def check_approved(package: Package, mapping: TemplateMapping) -> None:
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
        elif (
            isinstance(field.source, CVSource) and selected[id_].removable_block is None
        ):
            issues.append(
                _issue(
                    "no_removable_block",
                    "A missing value will leave the surrounding line in place.",
                    field=field,
                    group=group,
                    location=check.context(selected[id_].target),
                )
            )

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


def select_mapping_target(
    docx_bytes: bytes, review: MappingReview, *, field_id: str, choice_id: str
) -> MappingReview:
    package = _open_for_mapping(docx_bytes)
    check = MappingCheck(package, review.mapping)
    proposals = {
        field.id: (Placement(field.target, field.removable_block),)
        for field, _ in check.fields.values()
        if field.target is not None
    }
    failures: dict[str, MappingIssue] = {}
    selected: TargetChoice | None = None
    for issue in review.issues:
        if issue.field_id is None or issue.severity != "blocking":
            continue
        if issue.code != "ambiguous_target":
            failures[issue.field_id] = issue
            continue
        if issue.field_id == field_id:
            selected = next(
                (choice for choice in issue.choices if choice.id == choice_id), None
            )
            if selected is not None:
                proposals[field_id] = (
                    Placement(selected.target, selected.removable_block),
                )
        else:
            proposals[issue.field_id] = tuple(
                Placement(choice.target, choice.removable_block)
                for choice in issue.choices
            )
    if (
        selected is None
        or field_id not in check.fields
        or check.fields[field_id][0].target is not None
    ):
        raise InvalidMappingChoice("The choice was not offered for this field.")
    updated = make_review(package, review.mapping, proposals, failures)
    if any(
        issue.severity == "blocking"
        and issue.field_id in proposals
        and (
            issue.field_id == field_id
            or check.fields[issue.field_id][0].target is not None
        )
        for issue in updated.issues
    ):
        raise InvalidMappingChoice("The choice conflicts with the saved Word mapping.")
    return updated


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
            for region in mapping.protected_regions
        ),
        candidate_name_field_id=mapping.candidate_name_field_id,
    )
