import json
from datetime import date
from io import BytesIO

import pytest
from docx import Document
from fabrikam.contracts.extraction import ExtractionError
from fabrikam.contracts.model import ModelRequest, ModelResponse, ModelToolCall
from fabrikam.contracts.render import PositionValues
from fabrikam.contracts.word import PositionSource
from fabrikam.docx import (
    analyze_template,
    build_extraction_request,
    render_mapping_preview,
    render_report,
)
from fabrikam.extraction.two_stage import extract_cv

from tests.fixtures.documents import pdf_bytes
from tests.fixtures.field_editor import field_editor_source
from tests.fixtures.model_responses import cv_response, selection_response


class TemplateModel:
    supports_tool_calls = True

    def __init__(self, sample: str, pattern: str, locale: str) -> None:
        self.sample = sample
        self.style = {"pattern": pattern, "locale": locale}

    async def execute(self, request: ModelRequest) -> ModelResponse:
        payload = json.loads(request.input_text)
        if request.tools:
            return ModelResponse(
                tool_calls=(ModelToolCall(name="finish_review", arguments="{}"),)
            )
        slots = payload["slots"]
        assert any(slot["marker"] == self.sample for slot in slots)
        fields = {
            slot["id"]: {
                "label": "Issue date",
                "description": "Issue date of this report",
                "position": "report_date",
                "date_style": self.style,
            }
            for slot in slots
            if slot["marker"] == self.sample
        }
        fixed = [
            s["id"] for s in slots if s["marker"] == "Date" and s["id"] not in fields
        ]
        for slot in slots:
            if slot["marker"] == "[Birth date]":
                fields[slot["id"]] = {
                    "label": "Birth date",
                    "description": "The candidate's date of birth",
                }
        return ModelResponse(
            output_json=json.dumps({"fields": fields, "fixed_samples": fixed})
        )


class GenerationModel:
    def __init__(self, field_id: str, value: str | None, pattern: str) -> None:
        self.field_id = field_id
        self.value = value
        self.pattern = pattern

    async def execute(self, request: ModelRequest) -> ModelResponse:
        if request.response_schema.get("title") == "CvSelection":
            return selection_response(cv_response())
        schema = request.response_schema["properties"]["report_dates"]
        assert schema["required"] == [self.field_id]
        assert self.pattern in schema["properties"][self.field_id]["description"]
        assert "report_date: 2027-02-03" in request.input_text
        body = {"root": {"fields": {}, "groups": {}}}
        if self.value is not None:
            body["report_dates"] = {self.field_id: self.value}
        return ModelResponse(output_json=json.dumps(body))


@pytest.mark.parametrize(
    ("location", "sample", "pattern", "locale", "value", "preview"),
    [
        ("cover", "Date", "yyyy-MM-dd", "en", "2027-02-03", "2030-01-15"),
        ("header", "March 2025", "MMMM yyyy", "en", "February 2027", "January 2030"),
        ("header", "mars 2025", "MMMM yyyy", "fr", "février 2027", "janvier 2030"),
        ("header", "DD/MM/YYYY", "dd/MM/yyyy", "en_GB", "03/02/2027", "15/01/2030"),
    ],
)
async def test_model_discovers_date_and_generation_fills_it(
    location: str, sample: str, pattern: str, locale: str, value: str, preview: str
) -> None:
    doc = Document()
    doc.add_heading("Report for the board", level=1)
    p = (
        doc.add_paragraph()
        if location == "cover"
        else doc.sections[0].header.paragraphs[0]
    )
    prefix = "" if location == "cover" else "Issued: "
    p.add_run(prefix)
    p.add_run(sample[:2]).bold = True
    p.add_run(sample[2:])
    doc.add_paragraph("Born: [Birth date]")
    doc.sections[0].footer.paragraphs[0].text = "Copyright 2020"
    buffer = BytesIO()
    doc.save(buffer)
    raw = buffer.getvalue()
    review = await analyze_template(
        raw, executor=TemplateModel(sample, pattern, locale)
    )
    req = build_extraction_request("template", review.mapping)
    (issued,) = req.report_dates
    assert [field.description for field in req.fields] == [
        "The candidate's date of birth"
    ]
    pos = PositionValues(
        job_title="Director", hiring_company="Client", report_date=date(2027, 2, 3)
    )
    result = await extract_cv(
        pdf_bytes(),
        req,
        executor=GenerationModel(issued.id, value, pattern),
        position=pos,
    )
    assert result.report_dates == {issued.id: value}

    for output, expected in (
        (render_report(raw, review.mapping, pos, result).docx_bytes, value),
        (render_mapping_preview(raw, review), preview),
    ):
        opened = Document(BytesIO(output))
        target = (
            opened.paragraphs[1]
            if location == "cover"
            else opened.sections[0].header.paragraphs[0]
        )
        assert target.text == prefix + expected
        assert opened.sections[0].footer.paragraphs[0].text == "Copyright 2020"
    for wrong in (None, "1990-01-01"):
        with pytest.raises(ExtractionError, match="invalid_report_date"):
            await extract_cv(
                pdf_bytes(),
                req,
                executor=GenerationModel(issued.id, wrong, pattern),
                position=pos,
            )


def test_older_approved_report_dates_use_the_existing_iso_default() -> None:
    source = PositionSource.model_validate_json(
        '{"kind":"position","key":"report_date"}'
    )
    assert source.report_date_style().display(date(2027, 2, 3)) == "2027-02-03"


def test_date_in_an_approved_repeat_is_requested_once_for_the_report() -> None:
    _, review = field_editor_source(role_in_career=True)
    (group,) = review.mapping.groups
    (field,) = group.fields
    issued = field.model_copy(
        update={
            "id": "issued",
            "description": "Report issue date",
            "source": PositionSource(kind="position", key="report_date"),
        }
    )
    mapping = review.mapping.model_copy(
        update={"groups": (group.model_copy(update={"fields": (field, issued)}),)}
    )

    request = build_extraction_request("version", mapping)
    assert [entry.id for entry in request.report_dates] == ["issued"]
    assert [entry.id for entry in request.groups[0].fields] == [field.id]
