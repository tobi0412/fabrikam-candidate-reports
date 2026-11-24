import json
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from docx import Document
from fabrikam.contracts.extraction import ExtractionResult
from fabrikam.contracts.render import PositionValues
from openapi_spec_validator import validate
from pydantic import ValidationError

from tests.fixtures.documents import (
    pdf_at_size,
    pdf_bytes,
    template_at_size,
    template_bytes,
)


def test_contracts() -> None:
    validate(json.loads(Path("docs/openapi.json").read_bytes()))
    result = ExtractionResult.model_validate_json(
        Path("tests/fixtures/v2-result.json").read_bytes()
    )
    assert (
        result.root.groups["employment"][0]
        .groups["roles"][1]
        .fields["title"]
        .evidence[0]
        .page
        == 2
    )
    with pytest.raises(ValidationError):
        PositionValues.model_validate({"job_title": "Lead", "hiring_company": 123})


def test_documents() -> None:
    for version in ("v1", "v2", "v1-table", "v2-ambiguous", "v2-unsupported"):
        doc = Document(BytesIO(template_bytes(version)))
        assert doc.sections[0].header.paragraphs[0].text == "Fabrikam Search"
    for variant in ("cv", "revised", "letter", "columns", "scan"):
        with pymupdf.open(stream=pdf_bytes(variant)) as pdf:
            if variant == "scan":
                assert pdf[1].get_images() and not pdf[1].get_text()
            if variant == "cv":
                assert "Mar 2023–Present" in pdf[1].get_text()


@pytest.mark.parametrize("size", [15 * 1024**2, 15 * 1024**2 + 1])
def test_exact_upload_boundaries(size: int) -> None:
    pdf, word = pdf_at_size(size), template_at_size(size)
    assert len(pdf) == len(word) == size
    assert Document(BytesIO(word)).paragraphs
    with pymupdf.open(stream=pdf) as source:
        assert source.page_count == 2


def test_portal_explains_every_public_job_error() -> None:
    from fabrikam.api.views import AnalysisError, ReportError
    from pydantic import TypeAdapter
    from pydantic.json_schema import JsonSchemaValue

    catalog = json.loads(Path("web/lib/job-errors.json").read_text())
    schema = TypeAdapter(AnalysisError | ReportError).json_schema()

    def codes(node: JsonSchemaValue) -> set[str]:
        if "$ref" in node:
            return codes(schema["$defs"][node["$ref"].rsplit("/", 1)[1]])
        if "enum" in node:
            return set(node["enum"])
        if "const" in node:
            return {node["const"]}
        return set().union(*(codes(item) for item in node["anyOf"]))

    assert set(catalog) == codes(schema)
    assert all(
        isinstance(message, str) and message.strip() for message in catalog.values()
    )
