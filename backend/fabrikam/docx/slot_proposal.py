"""Model proposals and checkpoint data for slot-based Word analysis."""

from fabrikam.contracts.base import ContractModel
from fabrikam.contracts.report_dates import ReportDateStyle
from fabrikam.contracts.word import PositionKey

from .identity import FieldSubject


class SlotField(ContractModel):
    label: str
    description: str
    alternatives: tuple[int, ...] = ()
    position: PositionKey | None = None
    date_style: ReportDateStyle | None = None
    remove_if_missing: bool = False
    key: str | None = None
    subject: FieldSubject | None = None


class SlotGroup(ContractModel):
    label: str
    first_slot: int
    last_slot: int
    groups: tuple["SlotGroup", ...] = ()
    repeats: bool = True
    alternate_examples: tuple[tuple[int, int], ...] = ()


class SlotProposal(ContractModel):
    fields: dict[int, SlotField]
    groups: tuple[SlotGroup, ...] = ()
    candidate_name_slot: int | None = None
    fixed_samples: tuple[int, ...] = ()
    unused_slots: tuple[int, ...] = ()


class RepeatChoice(ContractModel):
    id: str
    first_slot: int
    last_slot: int
    first_context: str
    last_context: str


class RepeatProblem(ContractModel):
    group_id: str
    path: tuple[int, ...]
    choices: tuple[RepeatChoice, ...]


class RepeatRepair(ContractModel):
    proposal: SlotProposal
    problems: tuple[RepeatProblem, ...]
