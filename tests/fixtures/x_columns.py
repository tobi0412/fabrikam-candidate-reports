"""Synthetic tab-column report and model responses for end-to-end verification."""

import json
from io import BytesIO

from docx import Document
from fabrikam.contracts.model import ModelRequest, ModelResponse

from .model_responses import cv_response, selection_response


def x_column_template() -> bytes:
    document = Document()
    document.add_paragraph("Candidate: [NAME]")
    document.add_heading("Career", level=1)
    line = document.add_paragraph()
    line.add_run("XX").bold = True
    line.add_run("XX").bold = True
    line.add_run("\tExample role")
    document.add_heading("Comments", level=1)
    document.add_paragraph("[Retain this prompt]")
    saved = BytesIO()
    document.save(saved)
    return saved.getvalue()


def _fact(value: str, page: int, quote: str) -> dict[str, object]:
    return {
        "value": value,
        "evidence": [{"kind": "text", "page": page, "quote": quote}],
    }


class XColumnProvider:
    def estimate_input_tokens(self, request: ModelRequest) -> int:
        return 600

    async def send(self, request: ModelRequest) -> ModelResponse:
        if request.purpose == "template_analysis":
            if "omissions" in request.response_schema["properties"]:
                return ModelResponse(output_json='{"omissions":[]}')
            slots = {
                slot["marker"]: slot["id"]
                for slot in json.loads(request.input_text)["slots"]
            }
            assert set(slots) in (
                {"[NAME]", "Example role"},
                {"[NAME]", "XXXX", "Example role"},
            )
            fields = {
                slots["[NAME]"]: {"label": "Name", "description": "Candidate name"},
                slots["Example role"]: {
                    "label": "Role",
                    "description": "Latest role title",
                    "remove_if_missing": True,
                },
            }
            if "XXXX" in slots:
                fields[slots["XXXX"]] = {
                    "label": "Role period",
                    "description": "Dates of the latest role as supported by the CV",
                }
            return ModelResponse(
                output_json=json.dumps(
                    {"fields": fields, "candidate_name_slot": slots["[NAME]"]}
                )
            )
        if "root" not in request.response_schema["properties"]:
            return selection_response(cv_response())
        values = {
            "name": _fact("Alex Example", 1, "Alex Example"),
            "role": _fact("Lead Engineer", 2, "Lead Engineer, Mar 2023–Present"),
        }
        if "role_period" in json.dumps(request.response_schema):
            values["role_period"] = _fact(
                "Mar 2023–Present", 2, "Lead Engineer, Mar 2023–Present"
            )
        return ModelResponse(
            output_json=json.dumps({"root": {"fields": values, "groups": {}}})
        )
