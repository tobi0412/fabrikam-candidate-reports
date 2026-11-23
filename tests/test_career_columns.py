import json
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.extraction import (
    ExtractionResult,
    ResultItem,
    SupportedValue,
    TextEvidence,
)
from fabrikam.contracts.model import ModelRequest, ModelResponse, ModelToolCall
from fabrikam.contracts.render import PositionValues
from fabrikam.docx import (
    analyze_template,
    build_extraction_request,
    render_report,
    validate_approved_mapping,
)
from fabrikam.docx.package import Package
from fabrikam.docx.slots import _paired_rows, _scan

from evals.check_career_preview import JOBS, matches_two_jobs


def template(
    row: str, heading: str = "Professional Career", columns: str = ""
) -> bytes:
    doc = Document()
    doc.add_heading(heading, level=1)
    if columns:
        doc.add_paragraph(columns)
    p = doc.add_paragraph()
    left, right = row.split("\t")
    p.add_run(left[:2]).bold = True
    p.add_run(left[2:] + "\t")
    p.add_run(right).italic = True
    doc.add_heading("Comments", level=1)
    doc.add_paragraph("XXXX-XX\tName of company")
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


class SwappedColumns:
    supports_tool_calls = True

    async def execute(self, request: ModelRequest) -> ModelResponse:
        if request.tools:
            return ModelResponse(
                tool_calls=(ModelToolCall(name="finish_review", arguments="{}"),)
            )
        (row,) = json.loads(request.input_text)["paired_rows"]
        left = row["left_slot"]
        (right,) = row["right_slots"]
        # Reproduce swapped meanings, an incorrectly fixed value and no repeat.
        return ModelResponse(
            output_json=json.dumps(
                {
                    "fields": {
                        left: {"label": "Employer", "description": "Company name"},
                        right: {"label": "Period", "description": "Years"},
                    },
                    "fixed_samples": [right],
                }
            )
        )


@pytest.mark.parametrize("marker", ["XXXX-XX", "XXXX"])
async def test_render_two_jobs_from_their_extraction_facts(marker: str) -> None:
    docx = template(marker + "\tName of company")
    review = await analyze_template(docx, executor=SwappedColumns())
    validate_approved_mapping(docx, review.mapping)
    request = build_extraction_request("pilot", review.mapping)
    (employment,) = request.groups
    by_description = {f.description: f.id for f in employment.fields}
    period = by_description["Start and end dates or years of this employment record."]
    employer = by_description["Name of the employer for this employment record."]
    items = tuple(
        ResultItem(
            fields={
                key: SupportedValue(
                    value=value,
                    evidence=(TextEvidence(kind="text", page=1, quote=value),),
                )
                for key, value in ((period, dates), (employer, name))
            },
            groups={},
        )
        for dates, name in JOBS
    )
    result = ExtractionResult(
        is_cv=True, root=ResultItem(fields={}, groups={employment.id: items})
    )
    report = render_report(
        docx,
        review.mapping,
        PositionValues(job_title="Director", hiring_company="Hiring client"),
        result,
    )
    paragraphs = Document(BytesIO(report.docx_bytes)).paragraphs
    assert [p.text for p in paragraphs] == [
        "Professional Career",
        "2019–2022\tExample Ltd",
        "2023–2025\tPilot Research",
        "Comments",
        "XXXX-XX\tName of company",
    ]
    assert all(p.runs[-1].italic for p in paragraphs[1:3])


@pytest.mark.parametrize(
    ("row", "heading", "columns", "expected"),
    [
        ("XXXX\tProcess engineer", "Professional Career", "", False),
        ("XXXX\tName of company", "Professional Career", "Department\tEmployer", False),
        ("XXXX\tSample Co", "Employment", "Period\tEmployer", True),
        ("XXXX\tCollege", "Education", "", False),
        ("XXXX-XX\tInstructions", "Notes", "", False),
    ],
)
def test_only_evidenced_period_employer_rows_get_fixed_meanings(
    row: str, heading: str, columns: str, expected: bool
) -> None:
    package = Package(template(row, heading, columns))
    slots = _scan(package, list(package.comments_regions()))
    assert any("column_facts" in r for r in _paired_rows(package, slots)) is expected


def test_preview_checks_employer_rows_in_their_job_context() -> None:
    report = [
        "Company:\tPilot Research",
        "2023–2025\tPilot\u00a0Research",
        "2023–2025\tLead Analyst",
        "2019 - 2022\tExample Ltd",
    ]
    assert matches_two_jobs(report)
    assert not matches_two_jobs(report + [report[-1]])
    assert not matches_two_jobs([*report[:-1], "2023–2025\tExample Ltd"])
