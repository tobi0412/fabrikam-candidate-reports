"""Validated tools for repairing blockers in a Word mapping draft."""

import json
import re
from collections.abc import Iterator
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import Field as Constraint
from pydantic import JsonValue, ValidationError

from fabrikam.contracts.base import ContractModel
from fabrikam.contracts.model import ModelTool
from fabrikam.contracts.word import (
    CVSource,
    EditField,
    Field,
    FieldEditError,
    FieldTarget,
    InvalidMappingChoice,
    MappingIssue,
    MappingReview,
    MappingValidationError,
    PositionSource,
    RepeatGroup,
    TargetChoice,
    TextTarget,
)

from .field_editor import change_mapping_field
from .mapping import (
    KEEP_FIXED_CHOICE,
    MappingCheck,
    Placement,
    _accepted,
    _contains,
    _editable_targets,
    _intersects,
    _open_for_mapping,
    refresh_review,
    select_mapping_target,
    target_owner,
)
from .slots import _scan

type Identifier = Annotated[str, Constraint(min_length=1, max_length=512)]
type Offset = Annotated[int, Constraint(ge=0)]


class Status(ContractModel):
    offset: Offset = 0


class Inspect(ContractModel):
    field_id: Identifier
    offset: Offset = 0


class Choose(ContractModel):
    field_id: Identifier
    choice_id: Identifier


type Disposition = Literal["fill_this_sample", "keep_fixed"]


class SampleSelection(ContractModel):
    field_id: Identifier
    disposition: Disposition


class ResolveSamples(ContractModel):
    selections: Annotated[list[SampleSelection], Constraint(min_length=1, max_length=8)]


class Expand(ContractModel):
    parent_id: Identifier
    child_id: Identifier


class CandidateEmployment(ContractModel):
    field_id: Identifier


class Flatten(ContractModel):
    group_id: Identifier
    blocked_field_id: Identifier


class Retain(ContractModel):
    field_id: Identifier
    blocked_field_id: Identifier


def _tool(name: str, description: str, arguments: type[ContractModel]) -> ModelTool:
    return ModelTool(
        name=name, description=description, parameters=arguments.model_json_schema()
    )


TOOLS = (
    _tool(
        "draft_status",
        "List remaining blockers and their IDs. Page using next_offset.",
        Status,
    ),
    _tool(
        "inspect_blocker",
        "Inspect one unresolved field and its current legal Word choices. Page using next_offset.",
        Inspect,
    ),
    _tool(
        "choose_field",
        "Apply an offered choice for a blocked field. A choice remains valid while its field, scope, action and Word placement are unchanged.",
        Choose,
    ),
    _tool(
        "resolve_samples",
        "Apply up to eight offered field dispositions from draft status together. Each applies only to the exact pinned sample. The batch is atomic.",
        ResolveSamples,
    ),
    _tool(
        "expand_repeat",
        "Extend the identified parent repeat to include its outlying child. CV fields in the newly covered Word region follow their containing repeat.",
        Expand,
    ),
    _tool(
        "use_cv_employment",
        "Use the candidate's CV for an offered current/latest employment role or employer. Preserve its evidenced Word location.",
        CandidateEmployment,
    ),
    _tool(
        "flatten_repeat",
        "Convert a mistakenly repeating section into ordinary fields. Use only when the shown section and its fields occur once per parent. Preserve genuine repeatable records. Accepts only the exact group/field pair offered by status.",
        Flatten,
    ),
    _tool(
        "retain_shared_line",
        "Disable whole-line deletion for field_id so a separate blocked_field_id can share its line. Inspect the blocked field again after this edit.",
        Retain,
    ),
)


def _nested(
    groups: tuple[RepeatGroup, ...],
) -> Iterator[tuple[RepeatGroup, RepeatGroup]]:
    for parent in groups:
        for child in parent.groups:
            yield parent, child
        yield from _nested(parent.groups)


def _choice_handle(
    field_id: str, owner: RepeatGroup | None, choice: TargetChoice
) -> str:
    # Provider-independent handles survive unrelated edits and a checkpoint reload.
    # Recompute them from currently offered choices before every mutation.
    keep = choice.id == KEEP_FIXED_CHOICE
    identity = [
        field_id,
        owner.id if owner else None,
        keep,
        choice.target.model_dump(mode="json"),
        choice.removable_block.model_dump(mode="json")
        if choice.removable_block
        else None,
    ]
    digest = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]
    return ("keep-" if keep else "fill-") + digest


def _pinned_choices(
    field: Field, choices: tuple[TargetChoice, ...]
) -> dict[Disposition, TargetChoice]:
    if field.required_target is None:
        return {}
    result: dict[Disposition, TargetChoice] = {}
    for disposition in ("fill_this_sample", "keep_fixed"):
        matches = [
            choice
            for choice in choices
            if choice.target == field.required_target
            and (choice.id == KEEP_FIXED_CHOICE) == (disposition == "keep_fixed")
        ]
        if len(matches) == 1:
            result[disposition] = matches[0]
    return result


class DraftTools:
    def __init__(self, docx: bytes, review: MappingReview) -> None:
        self.docx = docx
        self.package = _open_for_mapping(docx)
        self.review = review

    def _blocked(self) -> list[MappingIssue]:
        return [issue for issue in self.review.issues if issue.severity == "blocking"]

    def status(self, offset: int = 0) -> dict[str, JsonValue]:
        blockers = self._blocked()
        parents = {
            child.id: parent for parent, child in _nested(self.review.mapping.groups)
        }
        check = MappingCheck(self.package, self.review.mapping)
        for issue in blockers:
            if issue.field_id is not None or issue.group_id not in parents:
                continue
            repair = Expand(
                parent_id=parents[issue.group_id].id, child_id=issue.group_id
            )
            try:
                self._expand(repair, check)
            except (InvalidMappingChoice, MappingValidationError):
                continue
            return {
                "ok": True,
                "blocker_count": len(blockers),
                "next_action": {
                    "name": "expand_repeat",
                    "arguments": repair.model_dump(mode="json"),
                },
                "guidance": "Field choices are unavailable until the repeat structure is repaired. Call this verified next_action first, then review the unlocked fields.",
                "blockers": [
                    {
                        "code": issue.code,
                        "group_id": issue.group_id,
                        "reason": issue.message[:160],
                    }
                ],
                "next_offset": None,
            }
        items: list[JsonValue] = []
        status: dict[str, JsonValue] = {
            "ok": True,
            "blocker_count": len(blockers),
            "blockers": items,
            "next_offset": offset + 8 if offset + 8 < len(blockers) else None,
        }
        page = blockers[offset : offset + 8]
        choices = (
            {e.field_id: e.choices for e in _editable_targets(check, self.review)}
            if page
            else {}
        )
        for issue in page:
            item: dict[str, JsonValue] = {
                "code": issue.code,
                "field_id": issue.field_id,
                "group_id": issue.group_id,
            }
            items.append(item)
            if issue.field_id not in check.fields:
                item["reason"] = issue.message[:160]
                continue
            field, _ = check.fields[issue.field_id]
            offered = choices.get(field.id, ())
            item["choice_count"] = len(offered)
            exact = _pinned_choices(field, offered)
            target = field.required_target
            if exact and self._candidate_employment(check, field):
                item["location"] = (check.context(target) or "")[:140]
                item["source"] = field.source.model_dump(mode="json")
                item["next_action"] = {
                    "name": "use_cv_employment",
                    "arguments": {"field_id": field.id},
                }
                item["reason"] = (
                    "The Word section asks for the candidate’s current employment, but this field takes its value from the assignment."
                )
                continue
            if exact and isinstance(target, TextTarget):
                paragraph = self.package.text_target(target)
                item.update(
                    sample=paragraph.text[target.start : target.end][:100],
                    dispositions=list(exact),
                )
                continue
            if exact:
                item.update(
                    location=(issue.location or "")[:100], dispositions=list(exact)
                )
                continue
            item["reason"] = issue.message[:160]
            evidence = self._scope_evidence(check, issue)
            if evidence is not None:
                item["scope_evidence"] = evidence
            if "next_action" not in status:
                for other in self._removal_conflicts(field.id, check):
                    retain = Retain(field_id=other, blocked_field_id=field.id)
                    try:
                        self._retain(retain, check)
                    except (InvalidMappingChoice, MappingValidationError):
                        continue
                    status["next_action"] = {
                        "name": "retain_shared_line",
                        "arguments": retain.model_dump(mode="json"),
                    }
                    status["guidance"] = (
                        "This verified repair preserves both values on a shared line. Call it to unlock the blocked field."
                    )
                    break
        if "next_action" not in status:
            for field, _ in check.fields.values():
                if field.target is None or not self._candidate_employment(check, field):
                    continue
                args = CandidateEmployment(field_id=field.id)
                try:
                    self._use_cv_employment(args, check)
                except (FieldEditError, InvalidMappingChoice, MappingValidationError):
                    continue
                status["source_finding"] = {
                    "field_id": field.id,
                    "word_location": (check.context(field.target) or "")[:120],
                    "current_source": field.source.model_dump(mode="json"),
                    "expected_source": "candidate CV",
                }
                status["next_action"] = {
                    "name": "use_cv_employment",
                    "arguments": args.model_dump(mode="json"),
                }
                status["guidance"] = (
                    "This bound field has the wrong source for its labeled Word location. Use the verified source correction before finishing."
                )
                break
        return status

    def _resolve_samples(self, args: ResolveSamples) -> MappingReview:
        updated = self.review
        for selection in args.selections:
            fid = selection.field_id
            if not any(
                i.field_id == fid and i.severity == "blocking" for i in updated.issues
            ):
                raise InvalidMappingChoice(
                    f"Field {fid} is not blocked. Get the current draft status."
                )
            check = MappingCheck(self.package, updated.mapping)
            if fid not in check.fields:
                raise InvalidMappingChoice("Field is unavailable.")
            field, _ = check.fields[fid]
            choices = next(
                (
                    e.choices
                    for e in _editable_targets(check, updated)
                    if e.field_id == fid
                ),
                (),
            )
            if self._candidate_employment(check, field):
                raise InvalidMappingChoice(
                    "Use the offered CV employment correction before binding this slot."
                )
            choice = _pinned_choices(field, choices).get(selection.disposition)
            if choice is None:
                raise InvalidMappingChoice(
                    f"Disposition unavailable for {fid}. Inspect this blocker."
                )
            updated = select_mapping_target(
                self.docx, updated, field_id=fid, choice_id=choice.id
            )
        return updated

    def _removal_conflicts(self, field_id: str, check: MappingCheck) -> list[str]:
        field, _ = check.fields[field_id]
        target = field.required_target
        if target is None:
            return []
        return [
            id_
            for id_, placement in _accepted(self.review.mapping).items()
            if id_ != field_id
            and placement.removable_block is not None
            and _contains(placement.removable_block, target)
            and not _intersects(placement.target, target)
        ]

    def _inspect(self, args: Inspect, check: MappingCheck) -> dict[str, JsonValue]:
        field_id = args.field_id
        issue = next((i for i in self._blocked() if i.field_id == field_id), None)
        if issue is None:
            return {"ok": False, "error": "field_not_blocked"}
        if field_id not in check.fields:
            return {"ok": False, "error": "field_unavailable"}
        field, owner = check.fields[field_id]
        target = field.required_target or field.target
        if target is not None and any(
            region.kind == "comments" and _intersects(region.region, target)
            for region in check.protected_regions
        ):
            return {"ok": False, "error": "protected_location"}
        entries = _editable_targets(check, self.review)
        choices = next(
            (entry.choices for entry in entries if entry.field_id == field_id), ()
        )
        result: dict[str, JsonValue] = {
            "ok": True,
            "field_id": field_id,
            "label": field.label[:140],
            "choices": [
                {
                    "choice_id": _choice_handle(field_id, owner, c),
                    "action": "keep_fixed" if c.id == KEEP_FIXED_CHOICE else "fill",
                    "context": c.context[:160],
                }
                for c in choices[args.offset : args.offset + 8]
            ],
            "next_offset": args.offset + 8 if args.offset + 8 < len(choices) else None,
            "conflicting_removal_fields": self._removal_conflicts(field_id, check)[:8],
        }
        evidence = self._scope_evidence(check, issue)
        if evidence is not None:
            result["scope_evidence"] = evidence
        if _pinned_choices(field, choices) and self._candidate_employment(check, field):
            result["choices"] = []
            result["next_action"] = {
                "name": "use_cv_employment",
                "arguments": {"field_id": field_id},
            }
            result["expected_source"] = "candidate CV"
        if isinstance(target, TextTarget):
            paragraph = self.package.paragraphs.get(
                (target.paragraph.part, target.paragraph.children)
            )
            if paragraph is not None:
                result["sample"] = paragraph.text[target.start : target.end][:160]
        return result

    def _expand(self, args: Expand, check: MappingCheck) -> MappingReview:
        pair = next(
            (
                (p, c)
                for p, c in _nested(self.review.mapping.groups)
                if p.id == args.parent_id and c.id == args.child_id
            ),
            None,
        )
        if pair is None:
            raise InvalidMappingChoice("unknown_repeat_pair")
        parent, child = pair
        if parent.block.container != child.block.container or _contains(
            parent.block, child.block
        ):
            raise InvalidMappingChoice("no_outlying_child_in_same_container")
        block = parent.block.model_copy(
            update={
                "start": min(parent.block.start, child.block.start),
                "end": max(parent.block.end, child.block.end),
            }
        )
        if block == child.block:
            raise InvalidMappingChoice("no_distinct_parent_span")

        def expand(group: RepeatGroup) -> RepeatGroup:
            return group.model_copy(
                update={
                    "block": block if group.id == parent.id else group.block,
                    "groups": tuple(expand(g) for g in group.groups),
                }
            )

        groups = tuple(expand(g) for g in self.review.mapping.groups)
        # Growing a repeat can bring root fields into the record. Keep each value
        # attached to its original Word target in the deepest containing scope.
        fields: dict[str | None, list[Field]] = {}
        for f, owner in check.fields.values():
            destination = owner.id if owner else None
            target = f.target or f.required_target
            if target is not None and _contains(block, target):
                new_owner = target_owner(groups, target)
                if new_owner != destination:
                    if (
                        f.candidate_name_copy
                        or f.id == check.mapping.candidate_name_field_id
                        or not isinstance(f.source, CVSource)
                    ):
                        raise InvalidMappingChoice("root_field_would_move")
                    destination = new_owner
            fields.setdefault(destination, []).append(f)

        def attach(group: RepeatGroup) -> RepeatGroup:
            return group.model_copy(
                update={
                    "fields": tuple(fields.get(group.id, [])),
                    "groups": tuple(attach(g) for g in group.groups),
                }
            )

        mapping = self.review.mapping.model_copy(
            update={
                "fields": tuple(fields.get(None, [])),
                "groups": tuple(attach(g) for g in groups),
            }
        )
        before = check.structure_issues()
        updated_check = MappingCheck(self.package, mapping)
        after = updated_check.structure_issues()
        if any(i not in before for i in after) or any(
            i.group_id == child.id for i in after
        ):
            raise InvalidMappingChoice("repeat_expansion_conflicts")
        obsolete = [i for i in before if i not in after]
        if not any(i.group_id == child.id for i in obsolete):
            raise InvalidMappingChoice("no_repeat_issue_resolved")
        # refresh_review preserves non-field blockers by design. Remove exactly
        # the structural findings the updated validator cleared.
        retained: list[MappingIssue] = []
        for issue in self.review.issues:
            if issue in obsolete:
                continue
            if issue.field_id in updated_check.fields:
                _, owner = updated_check.fields[issue.field_id]
                issue = issue.model_copy(
                    update={"group_id": owner.id if owner else None}
                )
            retained.append(issue)
        previous = self.review.model_copy(update={"issues": tuple(retained)})
        return refresh_review(
            self.package, previous, mapping, _accepted(mapping), changed_field=""
        )

    def _candidate_employment(self, check: MappingCheck, field: Field) -> bool:
        # Require source-document evidence. Model-authored labels and descriptions
        # alone cannot override assignment data or candidate identity.
        target = field.target or field.required_target
        if (
            target is None
            or field.candidate_name_copy
            or field.id == check.mapping.candidate_name_field_id
            or not isinstance(field.source, PositionSource)
            or field.source.key == "report_date"
            or any(
                _intersects(region.region, target) for region in check.protected_regions
            )
        ):
            return False
        paragraph = self.package.paragraphs.get(
            (target.paragraph.part, target.paragraph.children)
        )
        if paragraph is None:
            return False
        heading = set(re.findall(r"[a-z]+", paragraph.section.casefold()))
        if not (
            heading & {"current", "latest", "recent", "present"}
            and heading & {"employment", "position", "role", "job"}
            and not heading
            & {
                "target",
                "client",
                "assignment",
                "hiring",
                "desired",
                "sought",
                "vacancy",
            }
        ):
            return False
        caption = paragraph.context.rsplit(" / ", 1)[-1].casefold()
        captions = {
            "job_title": {
                "position",
                "role",
                "title",
                "job title",
                "position title",
                "job role",
            },
            "hiring_company": {"company", "company name", "employer", "employer name"},
        }
        if caption not in captions[field.source.key]:
            return False
        return not any(
            slot.target == target
            and (slot.cover_field is not None or slot.candidate_label)
            for slot in _scan(
                self.package,
                list(check.protected_regions),
                include_standalone_samples=True,
            )
        )

    def _use_cv_employment(
        self, args: CandidateEmployment, check: MappingCheck
    ) -> MappingReview:
        if args.field_id not in check.fields:
            raise InvalidMappingChoice("field_unavailable")
        field, owner = check.fields[args.field_id]
        if field.target is None and not any(
            i.field_id == field.id for i in self._blocked()
        ):
            raise InvalidMappingChoice("field_not_blocked")
        if not self._candidate_employment(check, field):
            raise InvalidMappingChoice(
                "Word source does not identify this slot as the candidate’s current role or employer."
            )
        entries = _editable_targets(
            check, self.review, scopes_requested=((field, owner),)
        )
        # An already-bound field can have other legal targets in the editor.
        # A source correction may use only its original placement/removal policy.
        target = field.target or field.required_target
        eligible = [
            c
            for c in entries[0].choices
            if c.target == target
            and c.id != KEEP_FIXED_CHOICE
            and (field.target is None or c.removable_block == field.removable_block)
        ]
        exact = eligible[0] if len(eligible) == 1 else None
        if exact is None:
            raise InvalidMappingChoice(
                "No exact legal location for this source correction."
            )
        updated = change_mapping_field(
            self.docx,
            self.review,
            EditField(
                kind="edit",
                field_id=field.id,
                label=field.label,
                description=field.description,
                group_id=owner.id if owner else None,
                source=CVSource(kind="cv"),
                choice_id=exact.id,
            ),
        )

        changed, _ = MappingCheck(self.package, updated.mapping).fields[field.id]
        if changed.candidate_name_copy != field.candidate_name_copy:
            raise InvalidMappingChoice(
                "Source correction would change candidate identity."
            )
        return updated

    def _scope_conflict(
        self, check: MappingCheck, issue: MappingIssue
    ) -> tuple[RepeatGroup, FieldTarget] | None:
        if (
            issue.code != "overlapping_targets"
            or issue.field_id not in check.fields
            or not issue.location
        ):
            return None
        field, owner = check.fields[issue.field_id]
        if field.target is not None:
            return None
        target = field.required_target
        if target is None:
            # Failed initial assignments can lose their placement but retain the
            # validator's location. Recover only a unique scanned Word slot.
            matches = [
                s.target
                for s in _scan(
                    self.package,
                    list(check.protected_regions),
                    include_standalone_samples=True,
                )
                if s.valid and s.context == issue.location
            ]
            if len(matches) != 1:
                return None
            target = matches[0]
        problem = check.placement_issue(field.id, Placement(target, None))
        if problem != issue or any(
            _intersects(p.region, target) for p in check.protected_regions
        ):
            return None
        children = owner.groups if owner else check.mapping.groups
        for group in children:
            if (
                _contains(group.block, target)
                and target_owner(group.groups, target) is None
            ):
                return group, target
        return None

    def _scope_evidence(
        self, check: MappingCheck, issue: MappingIssue
    ) -> dict[str, JsonValue] | None:
        conflict = self._scope_conflict(check, issue)
        if conflict is None or issue.field_id is None:
            return None
        group, target = conflict
        field, _ = check.fields[issue.field_id]
        args = Flatten(group_id=group.id, blocked_field_id=field.id)
        try:
            self._flatten(args, check)
        except (InvalidMappingChoice, MappingValidationError):
            return None
        return {
            "field": field.label[:100],
            "field_source": field.source.model_dump(mode="json"),
            "word_location": (check.context(target) or "")[:140],
            "group": group.id,
            "group_fields": [f.label[:48] for f in group.fields[:6]],
            "child_repeat_count": len(group.groups),
            "optional_edit": {
                "name": "flatten_repeat",
                "arguments": args.model_dump(mode="json"),
            },
            "when": "Use only if this is one section per parent, not a list of repeatable records.",
        }

    def _flatten(self, args: Flatten, check: MappingCheck) -> MappingReview:
        issue = next(
            (i for i in self._blocked() if i.field_id == args.blocked_field_id), None
        )
        conflict = self._scope_conflict(check, issue) if issue else None
        if conflict is None or conflict[0].id != args.group_id:
            raise InvalidMappingChoice(
                "There is no verified scope conflict for this group and field."
            )
        group, target = conflict
        field, owner = check.fields[args.blocked_field_id]

        def promote(
            fields: tuple[Field, ...],
            groups: tuple[RepeatGroup, ...],
        ) -> tuple[tuple[Field, ...], tuple[RepeatGroup, ...]]:
            updated_fields = list(fields)
            updated_groups = []
            for other in groups:
                if other.id == group.id:
                    updated_fields.extend(group.fields)
                    updated_groups.extend(group.groups)
                else:
                    fs, children = promote(other.fields, other.groups)
                    updated_groups.append(
                        other.model_copy(update={"fields": fs, "groups": children})
                    )
            return tuple(
                f.model_copy(update={"required_target": target})
                if f.id == field.id
                else f
                for f in updated_fields
            ), tuple(updated_groups)

        fields, groups = promote(self.review.mapping.fields, self.review.mapping.groups)
        mapping = self.review.mapping.model_copy(
            update={"groups": groups, "fields": fields}
        )
        after = MappingCheck(self.package, mapping)
        if after.structure_issues() or after.placement_issue(
            field.id, Placement(target, None)
        ):
            raise InvalidMappingChoice(
                "Flattening would leave an invalid Word location."
            )
        refreshed_issues = []
        promoted = {f.id for f in group.fields}
        for i in self.review.issues:
            if i == issue:
                i = i.model_copy(
                    update={
                        "code": "target_not_found",
                        "message": "Select the verified Word location for this field.",
                        "choices": (),
                    }
                )
            elif i.field_id in promoted:
                i = i.model_copy(update={"group_id": owner.id if owner else None})
            refreshed_issues.append(i)
        previous = self.review.model_copy(update={"issues": tuple(refreshed_issues)})
        updated = refresh_review(
            self.package, previous, mapping, _accepted(mapping), changed_field=""
        )
        offered = next(
            (
                e.choices
                for e in _editable_targets(
                    MappingCheck(self.package, updated.mapping), updated
                )
                if e.field_id == field.id
            ),
            (),
        )
        if not any(c.target == target for c in offered):
            raise InvalidMappingChoice(
                "Flattening would not restore the field's original Word choice."
            )
        return updated

    def _retain(self, args: Retain, check: MappingCheck) -> MappingReview:
        if args.blocked_field_id not in check.fields or not any(
            i.field_id == args.blocked_field_id for i in self._blocked()
        ):
            raise InvalidMappingChoice("field_not_blocked")
        if args.field_id not in self._removal_conflicts(args.blocked_field_id, check):
            raise InvalidMappingChoice("no_shared_line_conflict")
        accepted = _accepted(self.review.mapping)
        accepted[args.field_id] = Placement(accepted[args.field_id].target, None)
        return refresh_review(
            self.package,
            self.review,
            self.review.mapping,
            accepted,
            changed_field=args.field_id,
        )

    def apply(self, name: str, args: dict[str, JsonValue]) -> dict[str, JsonValue]:
        try:
            if name == "draft_status":
                return self.status(Status.model_validate(args).offset)
            check = MappingCheck(self.package, self.review.mapping)
            if name == "inspect_blocker":
                return self._inspect(Inspect.model_validate(args), check)
            if name == "choose_field":
                choice = Choose.model_validate(args)
                if not any(i.field_id == choice.field_id for i in self._blocked()):
                    return {"ok": False, "error": "field_not_blocked"}
                field, owner = check.fields[choice.field_id]
                if self._candidate_employment(check, field):
                    raise InvalidMappingChoice(
                        "Use the offered CV employment correction before binding this slot."
                    )
                selected = next(
                    (
                        x
                        for e in _editable_targets(check, self.review)
                        if e.field_id == choice.field_id
                        for x in e.choices
                        if _choice_handle(choice.field_id, owner, x) == choice.choice_id
                    ),
                    None,
                )
                if selected is None:
                    return {"ok": False, "error": "choice_unavailable_inspect_again"}
                updated = select_mapping_target(
                    self.docx,
                    self.review,
                    field_id=choice.field_id,
                    choice_id=selected.id,
                )
            elif name == "resolve_samples":
                updated = self._resolve_samples(ResolveSamples.model_validate(args))
            elif name == "expand_repeat":
                updated = self._expand(Expand.model_validate(args), check)
            elif name == "use_cv_employment":
                updated = self._use_cv_employment(
                    CandidateEmployment.model_validate(args), check
                )
            elif name == "flatten_repeat":
                updated = self._flatten(Flatten.model_validate(args), check)
            elif name == "retain_shared_line":
                updated = self._retain(Retain.model_validate(args), check)
            else:
                return {"ok": False, "error": "unknown_tool"}
        except ValidationError:
            return {"ok": False, "error": "invalid_tool_arguments"}
        except (FieldEditError, InvalidMappingChoice, MappingValidationError) as error:
            # The Word validator raises authored explanations. Never include
            # input-validation payloads or provider exceptions in a result.
            return {
                "ok": False,
                "error": "edit_rejected_by_validator",
                "reason": str(error)[:180],
            }
        self.review = updated
        return {"ok": True, "blocker_count": len(self._blocked())}
