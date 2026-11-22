"""Score synthetic Word layout families with scripted proposals or opt-in Azure."""

import argparse
import asyncio
import json
import logging
import os
from collections.abc import Sequence
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.table import Table as WordTable
from docx.text.paragraph import Paragraph
from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelExecutor,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.contracts.render import RenderError
from fabrikam.contracts.word import (
    Field,
    MappingValidationError,
    RepeatGroup,
    TemplateMapping,
    TextTarget,
)
from fabrikam.engines import default_word
from fabrikam.model.azure import AzureOpenAIProvider

from evals.generalization_cases import (
    CANDIDATE,
    COMMENTS,
    COUNTS,
    DEVELOPMENT,
    FOOTER,
    Case,
    Line,
    Node,
    Repeat,
    Table,
    generate,
    groups,
    lines,
    record_range,
)
from evals.run_live import LiveExecutor, RateLimitWaitExceeded, _emit
from evals.run_templates import POSITION, MeteredTransport, _meter, _span


class ScriptedExecutor:
    """Describe known facts while reproducing the old singleton-group proposal."""

    def __init__(self, case: Case):
        self.case = case
        self.calls = 0

    async def execute(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if request.purpose != "template_analysis":
            raise AssertionError("Unexpected model request")
        if "omissions" in request.response_schema["properties"]:
            return ModelResponse(output_json='{"omissions":[]}')
        slots = {
            slot["marker"]: slot["id"]
            for slot in json.loads(request.input_text)["slots"]
        }
        semantic = (
            "subject" in request.response_schema["$defs"]["SlotField"]["properties"]
        )
        fields = {}
        primary = None
        for line in (*lines(self.case.body), *self.case.header):
            if line.fact is None:
                continue
            index = slots[line.marker]
            if line.fact == "candidate" and primary is None:
                primary = index
            fields[index] = {
                "key": f"field_{index}",
                "label": "Name"
                if line.fact in ("candidate", "referee", "unknown")
                else line.fact,
                "description": f"{line.fact} name"
                if line.fact in ("candidate", "referee", "unknown")
                else line.fact,
            }
            if semantic:
                fields[index]["subject"] = {
                    "candidate": "candidate_name",
                    "unknown": "ambiguous",
                }.get(line.fact, "other")
            elif line.fact == "candidate":
                fields[index]["label"] = "Candidate name"

        def group(repeat: Repeat) -> dict:
            boundaries = [
                slots[line.marker] for line in lines(repeat.body) if line.marker
            ]
            return {
                "label": repeat.label,
                "first_slot": boundaries[0],
                "last_slot": boundaries[-1],
                "groups": [group(child) for child in groups(repeat.body)],
            }

        repeats = [group(repeat) for repeat in groups(self.case.body)]
        if self.case.singleton:
            name, first, last = self.case.singleton
            repeats.append(
                {"label": name, "first_slot": slots[first], "last_slot": slots[last]}
            )
            if semantic:
                repeats[-1]["repeats"] = False

        return ModelResponse(
            output_json=json.dumps(
                {"fields": fields, "candidate_name_slot": primary, "groups": repeats}
            )
        )


def _rendered_line(paragraph: Paragraph) -> tuple:
    return (
        paragraph.style.name,
        paragraph.text,
        tuple(stop.position.twips for stop in paragraph.paragraph_format.tab_stops),
        tuple(
            (run.text, bool(run.bold), bool(run.italic), str(run.font.color.rgb))
            for run in paragraph.runs
            if run.text
        ),
    )


def _expected_line(line: Line, record: tuple[int, ...] = ()) -> tuple:
    value = line.value(record) if line.marker else ""
    runs = []
    if line.text:
        runs.append((line.text, False, False, "None"))
    if value:
        runs.append((value, True, False, "305080"))
    return (
        line.style,
        line.text + value,
        (1800,) if "\t" in line.text else (),
        tuple(runs),
    )


def _expected_blocks(
    nodes: tuple[Node, ...], count: int, parent: tuple[int, ...] = ()
) -> list[tuple]:
    blocks = []
    for node in nodes:
        if isinstance(node, Repeat):
            for index in record_range(count, node, parent):
                blocks.extend(_expected_blocks(node.body, count, (*parent, index)))
        elif isinstance(node, Line):
            blocks.append(_expected_line(node, parent))
        elif isinstance(node, Table):
            rows = _expected_blocks(node.rows, count, parent)
            blocks.append(("Light Shading Accent 1", tuple(rows)))
        else:
            blocks.append(tuple((_expected_line(line, parent),) for line in node))
    return blocks


def score_report(case: Case, count: int, rendered: bytes) -> dict[str, bool]:
    """Reopen the actual output without using production targets or rendering code."""
    doc = Document(BytesIO(rendered))
    section = doc.sections[0]
    body = []
    for element in doc.iter_inner_content():
        if isinstance(element, WordTable):
            body.append(
                (
                    element.style.name,
                    tuple(
                        tuple(
                            tuple(_rendered_line(p) for p in cell.paragraphs)
                            for cell in row.cells
                        )
                        for row in element.rows
                    ),
                )
            )
        else:
            body.append(_rendered_line(element))
    expected = _expected_blocks(case.body, count)
    return {
        "body_positions_values_counts_format": body[:-2] == expected,
        "protected_comments": body[-2:]
        == [
            _expected_line(Line("Comments", style="Heading 1")),
            ("Normal", COMMENTS, (), ((COMMENTS, False, True, "None"),)),
        ],
        "header_positions_values_format": [
            _rendered_line(p) for p in section.header.paragraphs
        ]
        == [
            _expected_line(Line("Example Search", style="Header")),
            *map(_expected_line, case.header),
        ],
        "footer_preserved": [_rendered_line(p) for p in section.footer.paragraphs]
        == [_expected_line(Line(FOOTER, style="Footer"))],
        "page_size_preserved": (section.page_width, section.page_height)
        == (7772400, 10058400),
    }


def fixtures(case: Case, source: bytes) -> tuple[tuple[TextTarget, Line], ...]:
    # Only the input side uses the production locator. The output scorer follows
    # the authored story/table structure and compares each exact position.
    from fabrikam.docx.package import Package

    package = Package(source)
    return tuple(
        (_span(package, line.marker), line)
        for line in (*lines(case.body), *case.header)
        if line.marker
    )


def extraction(
    case: Case, source: bytes, mapping: TemplateMapping, count: int
) -> ExtractionResult:
    slots = fixtures(case, source)
    request = default_word().build_extraction_request(
        "synthetic-generalization", mapping
    )
    requested = {field.id for field in request.fields}

    def item(
        fields: tuple[Field, ...],
        repeat_groups: tuple[RepeatGroup, ...],
        path: tuple[int, ...] = (),
    ) -> ResultItem:
        supported = {}
        for field in fields:
            if not path and field.id not in requested:
                continue
            line = next(
                (line for target, line in slots if target == field.target), None
            )
            if line is None:
                continue
            # Attribute canonical identity to the requested semantic fact, even
            # when testing a map that points it at the wrong person.
            if field.id == mapping.candidate_name_field_id:
                value = CANDIDATE
            elif line.fact == "unknown":
                value = "Unassigned Example"
            elif line.fact == "role":
                values = (*path, 0, 0)
                value = line.value(values[:2])
            elif line.fact in ("school", "employer"):
                value = line.value((*path, 0))
            else:
                value = line.value(path)
            supported[field.id] = SupportedValue(
                value=value, evidence=(TextEvidence(kind="text", page=1, quote=value),)
            )
        entries = {
            group.id: tuple(
                item(group.fields, group.groups, (*path, index))
                for index in (range((0, 2, 3)[path[0]]) if path else range(count))
            )
            for group in repeat_groups
        }
        return ResultItem(fields=supported, groups=entries)

    return ExtractionResult(is_cv=True, root=item(mapping.fields, mapping.groups))


async def evaluate(case: Case, executor: ModelExecutor) -> dict:
    word = default_word()
    source = generate(case)
    word.validate_docx_upload(source)
    result: dict = {"passed": False, "approved": False, "reports_scored": 0}
    try:
        review = await word.analyze_template(source, executor=executor)
    except (
        MappingValidationError,
        ModelExecutionError,
        ModelRateLimited,
        RateLimitWaitExceeded,
        TimeoutError,
    ) as error:
        return {**result, "code": type(error).__name__}
    word.describe_mapping(source, review)
    mapping = review.mapping
    result["blockers"] = sorted(
        {issue.code for issue in review.issues if issue.severity == "blocking"}
    )
    try:
        word.validate_approved_mapping(source, mapping)
    except MappingValidationError:
        pass
    else:
        result["approved"] = True

    slots = fixtures(case, source)
    all_fields = [(field, ()) for field in mapping.fields]

    def walk(repeat_groups: tuple[RepeatGroup, ...], path: tuple[int, ...]) -> None:
        for index, group in enumerate(repeat_groups):
            scope = (*path, index)
            all_fields.extend((field, scope) for field in group.fields)
            walk(group.groups, scope)

    walk(mapping.groups, ())
    identity_slots = [
        f.target
        for f, scope in all_fields
        if not scope
        and (f.id == mapping.candidate_name_field_id or f.candidate_name_copy)
    ]
    expected_identity = [target for target, line in slots if line.fact == "candidate"]
    result["identity_targets"] = len(expected_identity) == len(identity_slots) and all(
        target in identity_slots for target in expected_identity
    )
    result["exact_field_count"] = len(all_fields) == len(slots)
    if case.ambiguous:
        (target,) = (target for target, line in slots if line.fact == "unknown")
        unresolved = {
            f.id
            for f, _ in all_fields
            if f.required_target == target and f.target is None
        }
        result["reviewable"] = any(
            issue.field_id in unresolved and issue.severity == "blocking"
            for issue in review.issues
        )
        result["passed"] = (
            result["identity_targets"]
            and result["reviewable"]
            and not result["approved"]
        )
        return result
    if not result["approved"]:
        return result

    scores = {}
    for count in COUNTS:
        try:
            report = word.render_report(
                source, mapping, POSITION, extraction(case, source, mapping, count)
            )
        except (RenderError, MappingValidationError) as error:
            scores[count] = {type(error).__name__: False}
        else:
            scores[count] = score_report(case, count, report.docx_bytes)
            scores[count]["primary_identity"] = report.candidate_name == CANDIDATE
            result["reports_scored"] += 1
    result["checks"] = scores
    result["passed"] = (
        result["identity_targets"]
        and result["exact_field_count"]
        and all(all(row.values()) for row in scores.values())
    )
    return result


async def run(cases: Sequence[Case], *, live: bool) -> int:
    transport = MeteredTransport()
    azure = None
    if live:
        try:
            azure = LiveExecutor(
                AzureOpenAIProvider(
                    endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
                    deployment=os.environ["AZURE_OPENAI_DEPLOYMENT"],
                    api_key=os.environ["AZURE_OPENAI_API_KEY"],
                    transport=transport,
                )
            )
        except (KeyError, ValueError):
            _emit(event="error", code="azure_configuration_error")
            return 2

    passed = 0
    reports = 0
    calls = 0
    async with transport:
        for case in cases:
            before = len(transport.calls)
            attempted = azure.counts.attempted_calls if azure else 0
            script = ScriptedExecutor(case)
            _emit(event="started", case_id=case.case_id)
            outcome = await evaluate(case, azure or script)
            attempts = (
                azure.counts.attempted_calls - attempted if azure else script.calls
            )
            calls += attempts
            passed += outcome["passed"]
            reports += outcome["reports_scored"]
            _emit(
                event="template",
                case_id=case.case_id,
                model="azure" if live else "scripted",
                attempted_calls=attempts,
                **outcome,
                **_meter(transport, before),
            )
    _emit(
        event="summary",
        cases=len(cases),
        passed=passed,
        reports_scored=reports,
        reports_expected=sum(len(COUNTS) for case in cases if not case.ambiguous),
        attempted_calls=calls,
    )
    return int(passed != len(cases))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scripted", action="store_true")
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--manifest", action="store_true")
    parser.add_argument(
        "--split", choices=("development", "holdout", "all"), default="development"
    )
    args = parser.parse_args()
    cases = DEVELOPMENT if args.split != "holdout" else ()
    if args.split != "development":
        from evals.generalization_cases import HOLDOUT

        cases = (*cases, *HOLDOUT)
    if args.manifest:
        for case in cases:
            _emit(
                case_id=case.case_id,
                split=case.split,
                sha256=sha256(generate(case)).hexdigest(),
                expected="blocked" if case.ambiguous else list(COUNTS),
                live=case.live,
            )
        return 0
    if args.live:
        cases = tuple(case for case in cases if case.live)
    logging.disable(logging.CRITICAL)
    return asyncio.run(run(cases, live=args.live))


if __name__ == "__main__":
    raise SystemExit(main())
