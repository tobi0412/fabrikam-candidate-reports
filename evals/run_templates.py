"""Generate and score synthetic Word templates with the production Azure pipeline."""

import argparse
import asyncio
import logging
import os
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import httpx
from docx import Document
from fabrikam.contracts.extraction import (
    ExtractionError,
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelExecutionError, ModelRateLimited
from fabrikam.contracts.render import PositionValues, RenderError
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.contracts.word import (
    BlockTarget,
    CVSource,
    ElementPath,
    Field,
    FieldTarget,
    InsertionTarget,
    MappingReview,
    MappingValidationError,
    PositionSource,
    ProtectedRegion,
    RepeatGroup,
    TemplateMapping,
    TextTarget,
)
from fabrikam.docx.package import Package, Paragraph
from fabrikam.engines import default_pdf, default_word
from fabrikam.model.azure import AzureOpenAIProvider
from pydantic import ValidationError

from evals.run_live import LiveExecutor, RateLimitWaitExceeded, _emit
from evals.template_cases import (
    CAREER_VALUES,
    CASES,
    COMMENTS,
    DENSE_VALUES,
    FOOTER,
    HEADER,
    NOTICE,
    ExpectedGroup,
    TemplateCase,
    expected_report_body,
    generate_template,
)
from tests.fixtures.documents import pdf_bytes

FIXTURES = Path(__file__).parent / "fixtures" / "synthetic-templates"
POSITION = PositionValues(job_title="Platform Lead", hiring_company="Example Hiring")
type GroupPath = tuple[BlockTarget, ...]


@dataclass(frozen=True)
class Usage:
    status: int
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None


class MeteredTransport(httpx.AsyncHTTPTransport):
    def __init__(self) -> None:
        super().__init__(trust_env=False)
        self.calls: list[Usage] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        await response.aread()
        try:
            body = response.json() if response.is_success else {}
            first = next(iter(body.get("choices", [])), {})
            usage = body.get("usage") or {}
            finish = first.get("finish_reason")
            self.calls.append(
                Usage(
                    response.status_code,
                    finish
                    if finish in ("stop", "length", "content_filter", "tool_calls")
                    else None,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                )
            )
        except (AttributeError, ValueError, TypeError):
            self.calls.append(Usage(response.status_code, None, None, None))
        return response


def _span(package: Package, marker: str) -> TextTarget:
    (paragraph,) = (p for p in package.paragraphs.values() if marker in p.text)
    start = paragraph.text.index(marker)
    return TextTarget(
        kind="text",
        paragraph=paragraph.path,
        start=start,
        end=start + len(marker),
    )


def _expected_target(package: Package, marker: str, *, blank: bool) -> FieldTarget:
    span = _span(package, marker)
    if blank:
        return InsertionTarget(
            kind="insert", paragraph=span.paragraph, anchor="after_tab"
        )
    return span


def _block(package: Package, group: ExpectedGroup) -> BlockTarget:
    first = _span(package, group.first_marker + "[")
    last = _span(package, group.last_marker + "[")
    assert first.paragraph.children[:-1] == last.paragraph.children[:-1]
    return BlockTarget(
        kind="block",
        container=ElementPath(
            part=first.paragraph.part, children=first.paragraph.children[:-1]
        ),
        start=first.paragraph.children[-1],
        end=last.paragraph.children[-1] + 1,
    )


def _groups(
    groups: tuple[RepeatGroup, ...], parent: GroupPath = ()
) -> Iterator[tuple[GroupPath, RepeatGroup]]:
    for group in groups:
        location = (*parent, group.block)
        yield location, group
        yield from _groups(group.groups, location)


def _covers(paragraph: Paragraph, region: BlockTarget | TextTarget) -> bool:
    if isinstance(region, TextTarget):
        return (
            region.paragraph == paragraph.path
            and region.start == 0
            and region.end == len(paragraph.text)
        )
    parent = region.container
    path = paragraph.path
    depth = len(parent.children)
    return (
        parent.part == path.part
        and len(path.children) > depth
        and parent.children == path.children[:depth]
        and region.start <= path.children[depth] < region.end
    )


def score_review(
    case: TemplateCase, source: bytes, review: MappingReview
) -> dict[str, object]:
    package = Package(source)
    group_blocks = {group.scope: _block(package, group) for group in case.groups}
    expected_paths = {
        scope: tuple(group_blocks[scope[:index]] for index in range(1, len(scope) + 1))
        for scope in group_blocks
    }
    mapping = review.mapping
    groups = list(_groups(mapping.groups))
    fields: list[tuple[GroupPath, Field]] = [((), field) for field in mapping.fields]
    fields.extend((path, field) for path, group in groups for field in group.fields)
    matched_fields = []
    wrong_source = []
    for expected in case.fields:
        target = _expected_target(package, expected.marker, blank=expected.blank)
        scope = expected_paths.get(expected.scope, ())
        candidates = [
            field for path, field in fields if path == scope and field.target == target
        ]
        if any(
            isinstance(field.source, CVSource)
            if expected.position_key is None
            else isinstance(field.source, PositionSource)
            and field.source.key == expected.position_key
            for field in candidates
        ):
            matched_fields.append(expected.marker)
        elif candidates:
            wrong_source.append(expected.marker)

    comments = [
        p for p in package.paragraphs.values() if p.text in ("Comments", COMMENTS)
    ]
    comments_protected = len(comments) == 2 and all(
        any(
            entry.kind == "comments" and _covers(p, entry.region)
            for entry in mapping.protected_regions
        )
        for p in comments
    )
    return {
        "fields_correct": len(matched_fields),
        "fields_expected": len(case.fields),
        "fields_proposed": len(fields),
        "missing_or_wrong_fields": [
            field.marker for field in case.fields if field.marker not in matched_fields
        ],
        "wrong_source": wrong_source,
        "groups_correct": sum(
            any(path == actual for actual, _ in groups)
            for path in expected_paths.values()
        ),
        "groups_expected": len(case.groups),
        "groups_proposed": len(groups),
        "comments_protected": comments_protected,
        "candidate_name_correct": any(
            field.id == mapping.candidate_name_field_id
            and field.target
            == _expected_target(
                package, case.fields[0].marker, blank=case.fields[0].blank
            )
            and isinstance(field.source, CVSource)
            for field in mapping.fields
        ),
        "blocking": dict(
            Counter(
                issue.code for issue in review.issues if issue.severity == "blocking"
            )
        ),
    }


def _meter(transport: MeteredTransport, start: int) -> dict[str, object]:
    calls = transport.calls[start:]
    return {
        "http_status": [call.status for call in calls],
        "finish_reasons": [
            call.finish_reason for call in calls if call.finish_reason is not None
        ],
        "input_tokens": sum(
            call.input_tokens for call in calls if call.input_tokens is not None
        )
        if any(call.input_tokens is not None for call in calls)
        else None,
        "output_tokens": sum(
            call.output_tokens for call in calls if call.output_tokens is not None
        )
        if any(call.output_tokens is not None for call in calls)
        else None,
    }


def _mapping_error(error: MappingValidationError) -> dict[str, object]:
    context = error.__context__
    if isinstance(context, ValidationError):
        return {
            "code": "invalid_proposal_schema",
            "schema_error_types": dict(
                Counter(
                    item["type"]
                    for item in context.errors(
                        include_input=False, include_context=False, include_url=False
                    )
                )
            ),
        }
    reason = {
        "The model used an unknown Word location.": "unknown_word_location",
        "The mapping has invalid field or group metadata.": "invalid_mapping_metadata",
        "The Candidate name must refer to a root CV field.": "invalid_candidate_name_field",
    }.get(str(error), "mapping_validation_failed")
    return {"code": reason}


def reference_control_mapping(source: bytes) -> TemplateMapping:
    package = Package(source)
    identities = ("candidate_name", "assignment_title", "hiring_company")
    fields = tuple(
        Field(
            id=field_id,
            label=label,
            description=description,
            source=(
                CVSource(kind="cv")
                if expected.position_key is None
                else PositionSource(kind="position", key=expected.position_key)
            ),
            target=_span(package, expected.marker),
            removable_block=None,
        )
        for field_id, label, description, expected in zip(
            identities,
            ("Candidate", "Assignment", "Hiring company"),
            (
                "Full name of the candidate as written in the CV",
                "Title of this assignment",
                "Company hiring for this assignment",
            ),
            CASES[0].fields,
            strict=True,
        )
    )
    return TemplateMapping(
        docx_sha256=sha256(source).hexdigest(),
        fields=fields,
        groups=(),
        protected_regions=tuple(
            ProtectedRegion(kind="comments", region=_span(package, marker))
            for marker in ("Comments", COMMENTS)
        ),
        candidate_name_field_id=identities[0],
    )


async def _render_control(
    source: bytes, mapping: TemplateMapping, executor: LiveExecutor
) -> dict[str, bool]:
    word = default_word()
    request = word.build_extraction_request("synthetic-basic", mapping)
    extraction = await default_pdf().extract_cv(
        pdf_bytes("cv"), request, executor=executor, position=POSITION
    )
    control = next(
        field for field in mapping.fields if field.id == mapping.candidate_name_field_id
    )
    evidence = extraction.root.fields.get(control.id)
    if not extraction.is_cv:
        return {"classified_cv": False}
    report = word.render_report(source, mapping, POSITION, extraction)
    doc = Document(BytesIO(report.docx_bytes))
    lines = [p.text for p in doc.paragraphs]
    return {
        "classified_cv": True,
        "candidate_has_source_evidence": bool(
            evidence and evidence.value == "Alex Example" and evidence.evidence
        ),
        "candidate_rendered": "Candidate: Alex Example" in lines
        and report.candidate_name == "Alex Example",
        "candidate_format": any(
            run.bold and "Alex Example" in run.text
            for p in doc.paragraphs
            for run in p.runs
        ),
        "position_values_rendered": "Assignment: Platform Lead" in lines
        and "Hiring company: Example Hiring" in lines,
        "fixed_wording_preserved": NOTICE in lines
        and doc.sections[0].header.paragraphs[0].text == HEADER
        and doc.sections[0].footer.paragraphs[0].text == FOOTER,
        "comments_preserved": any(
            p.text == COMMENTS and p.runs[0].italic for p in doc.paragraphs
        ),
        "no_placeholders": all(
            field.marker not in "\n".join(lines) for field in CASES[0].fields
        ),
    }


def _fixture_extraction(
    case: TemplateCase, source: bytes, mapping: TemplateMapping
) -> ExtractionResult:
    package = Package(source)
    targets = [
        (_expected_target(package, field.marker, blank=field.blank), field.marker)
        for field in case.fields
        if field.position_key is None
    ]

    def item(
        fields: tuple[Field, ...],
        values: dict[str, str],
        groups: dict[str, tuple[ResultItem, ...]],
    ) -> ResultItem:
        supported = {}
        for field in fields:
            if isinstance(field.source, CVSource):
                marker = next(
                    marker for target, marker in targets if target == field.target
                )
                value = values[marker]
                supported[field.id] = SupportedValue(
                    value=value,
                    evidence=(TextEvidence(kind="text", page=1, quote=value),),
                )
        return ResultItem(fields=supported, groups=groups)

    groups = {}
    if mapping.groups:
        (employers,) = mapping.groups
        (roles,) = employers.groups
        groups[employers.id] = tuple(
            item(
                employers.fields,
                {"[EMPLOYER NAME]": employer},
                {
                    roles.id: tuple(
                        item(
                            roles.fields,
                            {"[ROLE TITLE]": title, "[ROLE DATES]": dates},
                            {},
                        )
                        for title, dates in entries
                    )
                },
            )
            for employer, entries in CAREER_VALUES
        )
    return ExtractionResult(
        is_cv=True,
        root=item(
            mapping.fields,
            {
                **DENSE_VALUES,
                "[FULL NAME]": "Alex Example",
                "Candidate:": "Alex Example",
            },
            groups,
        ),
    )


def _render_layout(
    case: TemplateCase, source: bytes, mapping: TemplateMapping
) -> dict[str, bool]:
    word = default_word()
    report = word.render_report(
        source, mapping, POSITION, _fixture_extraction(case, source, mapping)
    )
    word.validate_docx_upload(report.docx_bytes)
    doc = Document(BytesIO(report.docx_bytes))
    checks = {
        "body": [p.text for p in doc.paragraphs] == expected_report_body(case),
        "candidate_name": report.candidate_name == "Alex Example",
        "footer": [p.text for p in doc.sections[0].footer.paragraphs] == [FOOTER],
        "comments_format": any(
            p.text == COMMENTS
            and len(p.runs) == 1
            and p.runs[0].italic
            and str(p.runs[0].font.color.rgb) == "646464"
            for p in doc.paragraphs
        ),
    }
    header = [p.text for p in doc.sections[0].header.paragraphs]
    if case.case_id == "table-header":
        checks["header"] = header == [HEADER, "Assignment: Platform Lead"]
        checks["table"] = (
            len(doc.tables) == 1
            and doc.tables[0].style.name == "Light Shading Accent 1"
            and [[cell.text for cell in row.cells] for row in doc.tables[0].rows]
            == [
                ["Candidate", "Alex Example"],
                ["Location", "Bristol"],
                ["Languages", "English and Spanish"],
            ]
        )
    else:
        checks["header"] = header == [HEADER]
        checks["no_unexpected_tables"] = not doc.tables
    if case.case_id == "blank-tab":
        checks["candidate_tab_stop"] = any(
            p.text == "Candidate:\tAlex Example"
            and [stop.position.twips for stop in p.paragraph_format.tab_stops] == [1800]
            for p in doc.paragraphs
        )
    elif case.case_id != "table-header":
        checks["candidate_format"] = any(
            run.bold and run.text == "Alex Example"
            for p in doc.paragraphs
            for run in p.runs
        )
    return checks


async def run(cases: Sequence[TemplateCase], *, reference_report: bool = False) -> int:
    transport = MeteredTransport()
    try:
        provider = AzureOpenAIProvider(
            endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            deployment=os.environ["AZURE_OPENAI_DEPLOYMENT"],
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            transport=transport,
        )
    except (KeyError, ValueError):
        _emit(event="error", code="azure_configuration_error")
        return 2
    word = default_word()
    executor = LiveExecutor(provider)
    control = None
    passed_cases = 0
    for case in cases:
        source = (FIXTURES / f"{case.case_id}.docx").read_bytes()
        word.validate_docx_upload(source)
        before = len(transport.calls)
        previous_attempts = executor.counts.attempted_calls
        _emit(event="started", case_id=case.case_id)
        outcome: dict[str, object] = {
            "review": False,
            "approval": False,
            "passed": False,
        }
        try:
            review = await word.analyze_template(source, executor=executor)
            word.describe_mapping(source, review)
            outcome["review"] = True
            outcome.update(score_review(case, source, review))
            try:
                word.validate_approved_mapping(source, review.mapping)
            except MappingValidationError:
                pass
            else:
                outcome["approval"] = True
            passed = (
                outcome["approval"] is True
                and outcome["fields_correct"]
                == outcome["fields_expected"]
                == outcome["fields_proposed"]
                and outcome["groups_correct"]
                == outcome["groups_expected"]
                == outcome["groups_proposed"]
                and outcome["comments_protected"] is True
                and outcome["candidate_name_correct"] is True
            )
            if passed and case.case_id != "basic":
                outcome["render_input"] = "fixture"
                try:
                    checks = _render_layout(case, source, review.mapping)
                except (RenderError, UploadFormatError) as error:
                    outcome["render_code"] = type(error).__name__
                    passed = False
                else:
                    outcome["render_checks"] = checks
                    passed = all(checks.values())
                outcome["render_passed"] = passed
            outcome["passed"] = passed
            passed_cases += passed
            if case.case_id == "basic" and passed:
                control = source, review.mapping
        except ModelExecutionError as error:
            outcome["code"] = error.code
        except MappingValidationError as error:
            outcome.update(_mapping_error(error))
        except (
            ModelRateLimited,
            RateLimitWaitExceeded,
            TimeoutError,
        ) as error:
            outcome["code"] = type(error).__name__
        _emit(
            event="template",
            case_id=case.case_id,
            **outcome,
            **_meter(transport, before),
            attempted_calls=executor.counts.attempted_calls - previous_attempts,
        )
    mapping_source = "model"
    if control is None and reference_report:
        source = (FIXTURES / "basic.docx").read_bytes()
        control = source, reference_control_mapping(source)
        mapping_source = "reference"
    report_passed = None
    if control is not None:
        _emit(event="started", case_id="basic-report")
        before = len(transport.calls)
        try:
            checks = await _render_control(*control, executor)
            report_passed = all(checks.values())
            _emit(
                event="report",
                checks=checks,
                passed=report_passed,
                mapping_source=mapping_source,
                **_meter(transport, before),
            )
        except (
            ModelExecutionError,
            ModelRateLimited,
            RateLimitWaitExceeded,
            TimeoutError,
            RenderError,
            ExtractionError,
        ) as error:
            _emit(
                event="report",
                code=type(error).__name__,
                passed=False,
                mapping_source=mapping_source,
                **_meter(transport, before),
            )
            report_passed = False
    elif any(case.case_id == "basic" for case in cases):
        _emit(event="report", skipped="basic_mapping_did_not_pass")
    _emit(
        event="summary",
        cases=len(cases),
        passed=passed_cases,
        report_passed=report_passed,
    )
    return int(passed_cases != len(cases) or report_passed is False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", action="store_true")
    mode.add_argument("--live", action="store_true")
    mode.add_argument(
        "--reference-report",
        action="store_true",
        help="test the downstream control with a known mapping",
    )
    by_id = {case.case_id: case for case in CASES}
    parser.add_argument("--case", action="append", choices=by_id)
    args = parser.parse_args()
    cases = [by_id[case_id] for case_id in args.case or by_id]
    if args.generate:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        word = default_word()
        for case in cases:
            source = generate_template(case)
            word.validate_docx_upload(source)
            (FIXTURES / f"{case.case_id}.docx").write_bytes(source)
        return 0
    logging.disable(logging.CRITICAL)
    return asyncio.run(
        run((), reference_report=True)
        if args.reference_report
        else run(cases, reference_report=any(case.case_id == "basic" for case in cases))
    )


if __name__ == "__main__":
    raise SystemExit(main())
