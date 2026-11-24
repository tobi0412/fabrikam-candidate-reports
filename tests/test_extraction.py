import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Literal

import pymupdf
import pytest
from fabrikam.contracts.extraction import (
    ExtractionError,
    ExtractionRequest,
    ExtractionResult,
    ImageEvidence,
    RequestedField,
    RequestedGroup,
    TextEvidence,
)
from fabrikam.contracts.model import (
    ModelProvider,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
)
from fabrikam.contracts.uploads import UploadFormatError
from fabrikam.extraction import _response_schema, extract_cv, validate_pdf_upload
from jsonschema import Draft202012Validator

from tests.fixtures.documents import CvVariant, pdf_bytes
from tests.fixtures.model_responses import ScriptedModelProvider, cv_response


@dataclass
class _Executor:
    provider: ModelProvider

    async def execute(self, request: ModelRequest) -> ModelResponse:
        return await self.provider.send(request)


def _request(version: Literal["v1", "v2"] = "v2") -> ExtractionRequest:
    fields = (
        RequestedField(
            id="candidate_name", description="Full name shown on the document"
        ),
    )
    if version == "v2":
        fields += (
            RequestedField(
                id="professional_membership",
                description="Name of the professional organization",
            ),
            RequestedField(id="location", description="Candidate's stated location"),
        )
    return ExtractionRequest(
        template_version_id=version,
        fields=fields,
        groups=(
            RequestedGroup(
                id="employment",
                fields=(RequestedField(id="employer", description="Employer name"),),
                groups=(
                    RequestedGroup(
                        id="roles",
                        fields=(
                            RequestedField(
                                id="title", description="Title at the employer"
                            ),
                            RequestedField(
                                id="dates", description="Date range as written"
                            ),
                        ),
                        groups=(),
                    ),
                ),
            ),
        ),
    )


def _expected_result(response: ModelResponse) -> ExtractionResult:
    raw = json.loads(response.output_json)
    del raw["cv_regions"]
    return ExtractionResult.model_validate_json(json.dumps(raw))


async def test_non_cv_response_discards_extracted_facts() -> None:
    response = ModelResponse(
        output_json=json.dumps(
            {
                "is_cv": False,
                "cv_regions": [],
                "root": {
                    "fields": {
                        "candidate_name": {
                            "value": "Alex Example",
                            "evidence": [
                                {"kind": "text", "page": 1, "quote": "Alex Example"}
                            ],
                        }
                    },
                    "groups": {},
                },
            }
        )
    )
    provider = ScriptedModelProvider(response)
    result = await extract_cv(
        pdf_bytes("letter"), _request(), executor=_Executor(provider)
    )

    assert result.model_dump(mode="json") == {
        "is_cv": False,
        "root": {"fields": {}, "groups": {}},
    }


@pytest.mark.parametrize(
    "variant",
    [
        "cv",
        "revised",
        "columns",
        "missing",
        "sparse",
        "combined",
        "letter",
        "invoice",
        "unverified",
    ],
)
async def test_text_extraction(variant: CvVariant) -> None:
    provider = ScriptedModelProvider(cv_response(variant))
    result = await extract_cv(
        pdf_bytes(variant), _request(), executor=_Executor(provider)
    )
    assert result == _expected_result(cv_response(variant))
    assert len(provider.requests) == 1
    call = provider.requests[0]
    assert call.purpose == "cv_extraction"
    assert not call.images
    schema = json.dumps(call.response_schema)
    assert "Name of the professional organization" in schema
    assert '"assignment_title"' not in schema
    assert '"is_cv"' in schema
    assert '"document_kind"' not in schema
    if variant == "columns":
        assert call.input_text.splitlines()[1:] == [
            "1 | Alex Example",
            "2 | Example Systems",
            "3 | Engineer, 2021–Present",
            "4 | Member of the Synthetic Engineering Guild",
        ]
    if variant == "cv":
        expected = Path("tests/fixtures/v2-result.json").read_bytes()
        assert result == ExtractionResult.model_validate_json(expected)


async def test_v1_has_its_own_schema_and_mapped_fields() -> None:
    provider = ScriptedModelProvider(cv_response(version="v1"))
    result = await extract_cv(pdf_bytes(), _request("v1"), executor=_Executor(provider))
    assert set(result.root.fields) == {"candidate_name"}
    assert "professional_membership" not in json.dumps(
        provider.requests[0].response_schema
    )


async def test_mapping_keys_are_listed_by_scope_on_both_mixed_document_calls() -> None:
    request = ExtractionRequest(
        template_version_id="custom",
        fields=(RequestedField(id="person", description="The candidate's name"),),
        groups=(
            RequestedGroup(
                id="engagements",
                fields=(RequestedField(id="organization", description="Company"),),
                groups=(
                    RequestedGroup(
                        id="assignments",
                        fields=(RequestedField(id="summary", description="Work done"),),
                        groups=(),
                    ),
                ),
            ),
        ),
    )
    raw = json.loads(cv_response("combined-scan", phase="image").output_json)
    fields = raw["root"]["fields"]
    raw["root"] = {"fields": {"person": fields["candidate_name"]}, "groups": {}}
    provider = ScriptedModelProvider(
        cv_response("combined-scan"),
        ModelResponse(output_json=json.dumps(raw)),
    )
    result = await extract_cv(
        pdf_bytes("combined-scan"), request, executor=_Executor(provider)
    )
    assert result.is_cv is True
    assert result.root.fields["person"] is not None
    text_call, image_call = provider.requests
    text_prompt, text_pages = text_call.system_prompt.rsplit("\n", 1)
    image_prompt, image_pages = image_call.system_prompt.rsplit("\n", 1)
    assert text_prompt == image_prompt
    assert text_pages == "Available original PDF page IDs by kind: text=[1] image=[]"
    assert image_pages == "Available original PDF page IDs by kind: text=[1] image=[2]"
    assert "Treat an application letter as a letter" in image_prompt
    assert "Copy the organization name alone" in image_prompt
    assert "For each employment entry" in image_prompt
    assert "A responsibility describes the candidate's work" in image_prompt
    assert "transcribe the whole line exactly" in image_prompt
    assert (
        '$.root {"fields":{"person":null},"groups":{"engagements":[]}}'
        in image_call.system_prompt
    )
    assert (
        '$.root.groups["engagements"][*] {"fields":{"organization":null},'
        '"groups":{"assignments":[]}}' in image_call.system_prompt
    )
    assert (
        '$.root.groups["engagements"][*].groups["assignments"][*] '
        '{"fields":{"summary":null},"groups":{}}' in image_call.system_prompt
    )
    assert "candidate_name" not in image_call.system_prompt


async def test_scan_fallback_keeps_text_and_same_employer_tree() -> None:
    provider = ScriptedModelProvider(
        cv_response("scan"), cv_response("scan", phase="image")
    )
    result = await extract_cv(
        pdf_bytes("scan"), _request(), executor=_Executor(provider)
    )
    text_call, image_call = provider.requests
    assert not text_call.images
    (image,) = image_call.images
    assert image.page == 2
    with pymupdf.open(stream=image.png_bytes) as png:
        assert png[0].rect.height > 800
    assert image_call.input_text.startswith(text_call.input_text)
    validated_text = _expected_result(cv_response("scan"))
    assert validated_text.model_dump_json() in image_call.input_text
    (employer,) = result.root.groups["employment"]
    assert len(employer.groups["roles"]) == 2
    title = employer.groups["roles"][1].fields["title"]
    assert title is not None
    (entry,) = title.evidence
    assert isinstance(entry, ImageEvidence)
    assert entry.page == 2
    assert entry.bbox == (0.05, 0.05, 0.45, 0.20)
    assert title.value == "Lead Engineer"
    assert result.root.fields == validated_text.root.fields


async def test_combined_document_rejects_text_cited_from_introductory_letter() -> None:
    raw = json.loads(cv_response("combined").output_json)
    fields = raw["root"]["fields"]
    fields["candidate_name"]["evidence"].insert(
        0, {"kind": "text", "page": 1, "quote": "Alex Example"}
    )
    fields["location"] = {
        "value": "London",
        "evidence": [
            {"kind": "text", "page": 1, "quote": "I am applying from London."}
        ],
    }
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(
        pdf_bytes("combined"), _request(), executor=_Executor(provider)
    )
    assert result.is_cv is True
    assert result.root.fields["location"] is None
    name = result.root.fields["candidate_name"]
    assert name is not None
    assert [entry.page for entry in name.evidence] == [2]


@pytest.mark.parametrize("request_fields", [False, True])
async def test_fallback_classifies_a_scanned_cv_after_a_text_letter(
    request_fields: bool,
) -> None:
    request = (
        _request()
        if request_fields
        else ExtractionRequest(template_version_id="empty", fields=(), groups=())
    )
    responses: list[ModelResponse] = []
    for phase in ("text", "image"):
        raw = json.loads(cv_response("combined-scan", phase=phase).output_json)
        if not request_fields:
            raw["root"] = {"fields": {}, "groups": {}}
        responses.append(ModelResponse(output_json=json.dumps(raw)))
    provider = ScriptedModelProvider(*responses)
    result = await extract_cv(
        pdf_bytes("combined-scan"), request, executor=_Executor(provider)
    )
    text_call, image_call = provider.requests
    assert not text_call.images
    assert [image.page for image in image_call.images] == [2]
    assert result.is_cv is True
    if request_fields:
        name = result.root.fields["candidate_name"]
        assert name is not None
        (entry,) = name.evidence
        assert isinstance(entry, ImageEvidence)
        assert entry.page == 2
    else:
        assert result.root.fields == {}
        assert result.root.groups == {}


def _simple_pdf(*page_lines: str) -> bytes:
    with pymupdf.open() as pdf:
        for lines in page_lines:
            page = pdf.new_page()
            page.insert_font(
                fontname="Synthetic", fontbuffer=pymupdf.Font("helv").buffer
            )
            page.insert_text((40, 70), lines, fontname="Synthetic")
        return pdf.tobytes()


def _empty_result() -> ModelResponse:
    return ModelResponse(
        output_json='{"is_cv":false,"cv_regions":[],"root":{"fields":{},"groups":{}}}'
    )


async def test_same_page_cv_region_excludes_letter_lines_and_crossing_quotes() -> None:
    raw = json.loads(cv_response("sparse").output_json)
    raw["cv_regions"][0].update(first_line=3, last_line=5)
    raw["root"]["fields"]["candidate_name"]["evidence"] = [
        {"kind": "text", "page": 1, "quote": "Alex Example Curriculum Vitae"},
        {"kind": "text", "page": 1, "quote": "Curriculum Vitae Alex Example"},
    ]
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(
        _simple_pdf(
            "Application letter\nAlex Example\nCurriculum Vitae\nAlex Example\nEducation"
        ),
        _request(),
        executor=_Executor(provider),
    )
    name = result.root.fields["candidate_name"]
    assert name is not None
    (entry,) = name.evidence
    assert isinstance(entry, TextEvidence)
    assert entry.quote == "Curriculum Vitae Alex Example"


async def test_text_line_reference_grounds_only_the_selected_cv_lines() -> None:
    raw = json.loads(cv_response("sparse").output_json)
    raw["cv_regions"][0].update(first_line=3, last_line=5)
    fields = raw["root"]["fields"]
    fields["candidate_name"]["evidence"] = [
        {"kind": "text_lines", "page": 1, "first_line": 1, "last_line": 2},
        {"kind": "text_lines", "page": 1, "first_line": 2, "last_line": 4},
        {"kind": "text_lines", "page": 1, "first_line": 4, "last_line": 4},
        {"kind": "text_lines", "page": 1, "first_line": 4, "last_line": 6},
    ]
    fields["location"] = {
        "value": "Berlin",
        "evidence": [
            {"kind": "text_lines", "page": 1, "first_line": 4, "last_line": 4}
        ],
    }
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(
        _simple_pdf("Berlin\nAlex Example\nCurriculum Vitae\nAlex Example\nEducation"),
        _request(),
        executor=_Executor(provider),
    )
    name = result.root.fields["candidate_name"]
    assert name is not None
    assert name.evidence == (TextEvidence(kind="text", page=1, quote="Alex Example"),)
    assert result.root.fields["location"] is None


async def test_scanned_line_reference_keeps_the_entire_role_in_original_coordinates() -> (
    None
):
    raw = json.loads(cv_response("scan", phase="image").output_json)
    role = raw["root"]["groups"]["employment"][0]["groups"]["roles"][1]
    line = {
        "kind": "image_line",
        "page": 2,
        "line": 1,
        "transcription": "Lead Engineer, Mar 2023–Present",
    }
    for field in role["fields"].values():
        field["evidence"] = [line, {**line, "line": 2}]
    provider = ScriptedModelProvider(
        cv_response("scan"), ModelResponse(output_json=json.dumps(raw))
    )
    result = await extract_cv(
        pdf_bytes("scan"), _request(), executor=_Executor(provider)
    )
    _, image_call = provider.requests
    assert re.search(r"PDF page 2.*image line 1", image_call.input_text, re.DOTALL)
    role_result = result.root.groups["employment"][0].groups["roles"][1]
    for key, value in (("title", "Lead Engineer"), ("dates", "Mar 2023–Present")):
        supported = role_result.fields[key]
        assert supported is not None
        assert supported.value == value
        (entry,) = supported.evidence
        assert isinstance(entry, ImageEvidence)
        assert entry.page == 2
        assert entry.bbox == pytest.approx((0.06, 0.08, 0.34, 0.092), abs=0.01)


async def test_scan_line_reference_requires_a_sent_page_cv_region_and_matching_text() -> (
    None
):
    raw = json.loads(cv_response("combined-scan", phase="image").output_json)
    raw["cv_regions"][0]["bbox"] = [0, 0.093, 1, 1]
    line = {
        "kind": "image_line",
        "page": 2,
        "line": 2,
        "transcription": "Alex Example",
    }
    raw["root"]["fields"]["candidate_name"]["evidence"] = [
        {**line, "page": 1},
        {**line, "line": 1},
        {**line, "transcription": "Curriculum Vitae"},
        line,
    ]
    provider = ScriptedModelProvider(
        cv_response("combined-scan"),
        ModelResponse(output_json=json.dumps(raw)),
    )
    result = await extract_cv(
        pdf_bytes("combined-scan"), _request(), executor=_Executor(provider)
    )
    name = result.root.fields["candidate_name"]
    assert name is not None
    (entry,) = name.evidence
    assert isinstance(entry, ImageEvidence)
    assert entry.page == 2
    assert entry.bbox == pytest.approx((0.06, 0.098, 0.17, 0.11), abs=0.006)
    assert entry.transcription == name.value


async def test_image_evidence_box_must_fit_inside_the_cv_region() -> None:
    raw = json.loads(cv_response("combined-scan", phase="image").output_json)
    raw["cv_regions"][0]["bbox"] = [0, 0.09, 1, 1]
    evidence = raw["root"]["fields"]["candidate_name"]["evidence"]
    evidence.insert(0, {**evidence[0], "bbox": [0.06, 0.08, 0.20, 0.12]})
    provider = ScriptedModelProvider(
        cv_response("combined-scan"),
        ModelResponse(output_json=json.dumps(raw)),
    )
    result = await extract_cv(
        pdf_bytes("combined-scan"), _request(), executor=_Executor(provider)
    )
    name = result.root.fields["candidate_name"]
    assert name is not None
    (entry,) = name.evidence
    assert isinstance(entry, ImageEvidence)
    assert entry.bbox == (0.06, 0.09, 0.20, 0.12)


@pytest.mark.parametrize("unusable", ["", "––", "(cid:85)"])
async def test_no_usable_text_uses_images_only(unusable: str) -> None:
    provider = ScriptedModelProvider(_empty_result())
    result = await extract_cv(
        _simple_pdf(unusable), _request(), executor=_Executor(provider)
    )
    (call,) = provider.requests
    assert [image.page for image in call.images] == [1]
    assert result.is_cv is False
    assert not result.root.groups


async def test_text_overlaid_in_distinct_blocks_falls_back() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 70), "Example Systems", fontsize=20)
        page.insert_text((60, 63), "Another company", fontsize=8)
        source = pdf.tobytes()
    provider = ScriptedModelProvider(_empty_result())
    await extract_cv(source, _request(), executor=_Executor(provider))
    assert [image.page for image in provider.requests[0].images] == [1]


async def test_page_wide_heading_does_not_split_column_reading_order() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for position, line in [
            ((40, 70), "Synthetic work history and professional memberships"),
            ((320, 90), "Right column entry"),
            ((40, 200), "Second left entry"),
            ((40, 90), "First left entry"),
        ]:
            page.insert_text(position, line, fontsize=12)
        source = pdf.tobytes()
    provider = ScriptedModelProvider(_empty_result())
    await extract_cv(source, _request(), executor=_Executor(provider))
    assert provider.requests[0].input_text.splitlines()[1:] == [
        "1 | Synthetic work history and professional memberships",
        "2 | First left entry",
        "3 | Second left entry",
        "4 | Right column entry",
    ]


async def test_cv_keeps_nfc_matched_value() -> None:
    raw = {
        "is_cv": True,
        "cv_regions": [{"kind": "text", "page": 1, "first_line": 1, "last_line": 2}],
        "root": {
            "fields": {
                "candidate_name": {
                    "value": "Jose\u0301 Example",
                    "evidence": [
                        {"kind": "text", "page": 1, "quote": "Jose\u0301   Example"}
                    ],
                },
                "location": {
                    "value": "London",
                    "evidence": [{"kind": "text", "page": 1, "quote": "London"}],
                },
            },
            "groups": {},
        },
    }
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(
        _simple_pdf("José Example\nLondonderry"),
        _request(),
        executor=_Executor(provider),
    )
    assert result.is_cv is True
    assert result.root.fields["candidate_name"] is not None
    assert result.root.fields["location"] is None


@pytest.mark.parametrize("variant", [b"", b"not a PDF", b"\x89PNG\r\n\x1a\n"])
async def test_invalid_pdf_never_reaches_model(
    variant: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = ScriptedModelProvider()
    with pytest.raises(UploadFormatError, match="^invalid_pdf$"):
        validate_pdf_upload(variant)
    with pytest.raises(UploadFormatError, match="^invalid_pdf$"):
        await extract_cv(variant, _request(), executor=_Executor(provider))
    assert not provider.requests
    assert capsys.readouterr() == ("", "")


async def test_pdf_page_limit_applies_before_model_work() -> None:
    page = "Curriculum Vitae\nSynthetic Candidate"
    validate_pdf_upload(_simple_pdf(*([page] * 10)))

    oversized = _simple_pdf(*([page] * 11))
    with pytest.raises(UploadFormatError, match="^pdf_page_limit_exceeded$"):
        validate_pdf_upload(oversized)
    provider = ScriptedModelProvider()
    with pytest.raises(UploadFormatError, match="^pdf_page_limit_exceeded$"):
        await extract_cv(oversized, _request(), executor=_Executor(provider))
    assert not provider.requests


def test_pdf_upload_accepts_images_but_rejects_password_lock() -> None:
    validate_pdf_upload(pdf_bytes("scan"))
    validate_pdf_upload(_simple_pdf(""))
    with pymupdf.open(stream=pdf_bytes()) as document:
        destination = BytesIO()
        document.save(
            destination,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="synthetic-owner",
            user_pw="synthetic-user",
        )
    with pytest.raises(UploadFormatError, match="^pdf_password_required$"):
        validate_pdf_upload(destination.getvalue())


@pytest.mark.parametrize(
    "evidence",
    [
        [],
        [
            {
                "kind": "text",
                "page": 1,
                "quote": "Member of the Synthetic Engineering Guild",
            }
        ],
        [{"kind": "text", "page": "1", "quote": "Alex Example"}],
        [{"kind": "unsupported", "page": 1}, None, 7],
    ],
)
async def test_unsupported_value_is_null(evidence: list[object]) -> None:
    raw = json.loads(cv_response().output_json)
    raw["root"]["fields"]["location"] = {"value": "London", "evidence": evidence}
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(pdf_bytes(), _request(), executor=_Executor(provider))
    assert result.root.fields["location"] is None
    assert result.root.fields["candidate_name"] is not None


async def test_invalid_page_keeps_valid_dates_and_drops_only_invalid_entries() -> None:
    raw = json.loads(cv_response().output_json)
    roles = raw["root"]["groups"]["employment"][0]["groups"]["roles"]
    last = roles[1]["fields"]
    last["title"]["evidence"][0]["page"] = 1
    last["dates"]["evidence"].append(
        {"kind": "text", "page": 0, "quote": "Mar 2023–Present"}
    )
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(pdf_bytes(), _request(), executor=_Executor(provider))
    role = result.root.groups["employment"][0].groups["roles"][1]
    assert role.fields["title"] is None
    dates = role.fields["dates"]
    assert dates is not None
    assert dates.value == "Mar 2023–Present"
    assert [entry.page for entry in dates.evidence] == [2]


@pytest.mark.parametrize(
    "patch",
    [
        {"page": 1},
        {"page": 3},
        {"bbox": [0.05, 0.05, 1.2, 0.20]},
        {"bbox": [0.05, 0.30, 0.45, 0.20]},
        {"bbox": [0.05, 0.05, float("inf"), 0.20]},
        {"transcription": " "},
        {"transcription": "Mar 2023–Present"},
    ],
)
async def test_invalid_image_reference_leaves_only_supported_role_facts(
    patch: dict[str, object],
) -> None:
    raw = json.loads(cv_response("scan", phase="image").output_json)
    fields = raw["root"]["groups"]["employment"][0]["groups"]["roles"][1]["fields"]
    fields["title"]["evidence"][0].update(patch)
    provider = ScriptedModelProvider(
        cv_response("scan"), ModelResponse(output_json=json.dumps(raw))
    )
    result = await extract_cv(
        pdf_bytes("scan"), _request(), executor=_Executor(provider)
    )
    role = result.root.groups["employment"][0].groups["roles"][1]
    assert role.fields["title"] is None
    assert role.fields["dates"] is not None
    assert result.root.fields["candidate_name"] is not None


async def test_missing_keys_are_filled_and_empty_repeated_items_are_omitted() -> None:
    raw = json.loads(cv_response().output_json)
    del raw["root"]["fields"]["location"]
    employment = raw["root"]["groups"]["employment"]
    del employment[0]["groups"]["roles"]
    employment.append(
        {"fields": {"employer": {"value": " ", "evidence": []}}, "groups": {}}
    )
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(pdf_bytes(), _request(), executor=_Executor(provider))
    assert result.root.fields["location"] is None
    (employer,) = result.root.groups["employment"]
    assert employer.groups["roles"] == ()


@pytest.mark.parametrize(
    "failure",
    [
        "unknown_field",
        "unknown_group",
        "wrong_field_scope",
        "wrong_nesting",
        "malformed",
        "bad_value",
        "bad_json",
        "bad_region",
        "missing_is_cv",
        "non_boolean_is_cv",
        "cv_without_region",
        "non_cv_with_region",
    ],
)
async def test_invalid_result_structure_is_rejected(failure: str) -> None:
    raw = json.loads(cv_response(version="v1").output_json)
    if failure == "unknown_field":
        raw["root"]["fields"]["location"] = None
    elif failure == "unknown_group":
        raw["root"]["groups"]["credentials"] = []
    elif failure == "wrong_field_scope":
        raw["root"]["groups"]["employment"][0]["fields"]["candidate_name"] = None
    elif failure == "wrong_nesting":
        raw["root"]["groups"]["roles"] = []
    elif failure == "malformed":
        raw["root"]["groups"]["employment"] = {}
    elif failure == "bad_value":
        raw["root"]["fields"]["candidate_name"]["value"] = 9
    elif failure == "bad_region":
        raw["cv_regions"][0]["last_line"] = 99
    elif failure == "missing_is_cv":
        del raw["is_cv"]
    elif failure == "non_boolean_is_cv":
        raw["is_cv"] = "true"
    elif failure == "cv_without_region":
        raw["cv_regions"] = []
    elif failure == "non_cv_with_region":
        raw["is_cv"] = False
    output = "private unfinished output" if failure == "bad_json" else json.dumps(raw)
    provider = ScriptedModelProvider(ModelResponse(output_json=output))
    with pytest.raises(ExtractionError, match="^invalid_extraction_result$") as error:
        await extract_cv(pdf_bytes(), _request("v1"), executor=_Executor(provider))
    if failure in {
        "unknown_field",
        "unknown_group",
        "wrong_field_scope",
        "wrong_nesting",
    }:
        assert error.value.code == "cv_unknown_field"
    elif failure in {"cv_without_region", "non_cv_with_region"}:
        assert error.value.code == "cv_selection_inconsistent"
    elif failure == "bad_region":
        assert error.value.code == "cv_region_invalid"
    else:
        assert error.value.code == "cv_result_schema"


async def test_context_rejects_other_employers_role_and_restores_source_order() -> None:
    def fact(value: str, quote: str) -> dict[str, object]:
        return {
            "value": value,
            "evidence": [{"kind": "text", "page": 1, "quote": quote}],
        }

    def role(title: str, dates: str, line: str) -> dict[str, object]:
        return {
            "fields": {"title": fact(title, line), "dates": fact(dates, line)},
            "groups": {},
        }

    first = "2021–Present, Engineer"
    second = "2020–Present, Architect"
    # Candidate membership and semantic group ownership are separate checks.
    wrong = role("Architect", "2020–Present", second)
    raw = {
        "is_cv": True,
        "cv_regions": [{"kind": "text", "page": 1, "first_line": 1, "last_line": 4}],
        "root": {
            "fields": {},
            "groups": {
                "employment": [
                    {
                        "fields": {
                            "employer": fact("Second Company", "Second Company")
                        },
                        "groups": {"roles": [wrong]},
                    },
                    {
                        "fields": {"employer": fact("First Company", "First Company")},
                        "groups": {
                            "roles": [role("Engineer", "2021–Present", first), wrong]
                        },
                    },
                ]
            },
        },
    }
    source = _simple_pdf("First Company\n" + first + "\nSecond Company\n" + second)
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(source, _request(), executor=_Executor(provider))
    first_employer, second_employer = result.root.groups["employment"]
    assert first_employer.fields["employer"].value == "First Company"
    assert second_employer.fields["employer"].value == "Second Company"
    (first_role,) = first_employer.groups["roles"]
    assert first_role.fields["title"].value == "Engineer"
    assert first_role.fields["dates"].value == "2021–Present"


@pytest.mark.parametrize(
    "field_order",
    [
        ("dates", "employer", "role", "details"),
        ("role", "details", "employer", "dates"),
    ],
)
async def test_job_record_keeps_titles_above_dates_regardless_of_word_order(
    field_order: tuple[str, ...],
) -> None:
    records = (
        {
            "role": "Engineer",
            "dates": "2022–Present",
            "employer": "First Company",
            "details": "Built a reporting pipeline.",
        },
        {
            "role": "Analyst",
            "dates": "2018–2022",
            "employer": "Second Company",
            "details": "Audited monthly reports.",
        },
    )
    lines = [value for record in records for value in record.values()]
    request = ExtractionRequest(
        template_version_id="template",
        fields=(),
        groups=(
            RequestedGroup(
                id="experience",
                fields=tuple(
                    RequestedField(id=field, description=field) for field in field_order
                ),
                groups=(),
            ),
        ),
    )
    raw = {
        "is_cv": True,
        "cv_regions": [
            {"kind": "text", "page": 1, "first_line": 1, "last_line": len(lines)}
        ],
        "root": {
            "fields": {},
            "groups": {
                "experience": [
                    {
                        "fields": {
                            key: {
                                "value": value,
                                "evidence": [
                                    {"kind": "text", "page": 1, "quote": value}
                                ],
                            }
                            for key, value in record.items()
                        },
                        "groups": {},
                    }
                    for record in reversed(records)
                ]
            },
        },
    }
    provider = ScriptedModelProvider(ModelResponse(output_json=json.dumps(raw)))
    result = await extract_cv(
        _simple_pdf("\n".join(lines)), request, executor=_Executor(provider)
    )
    assert [
        {key: fact.value for key, fact in record.fields.items() if fact is not None}
        for record in result.root.groups["experience"]
    ] == list(records)


async def test_incomplete_image_response_cannot_drop_supported_text() -> None:
    raw = json.loads(cv_response("scan", phase="image").output_json)
    raw["root"] = {"fields": {}, "groups": {}}
    provider = ScriptedModelProvider(
        cv_response("scan"), ModelResponse(output_json=json.dumps(raw))
    )
    with pytest.raises(ExtractionError, match="^invalid_extraction_result$"):
        await extract_cv(pdf_bytes("scan"), _request(), executor=_Executor(provider))


async def test_429_from_image_call_preserves_retry_metadata_for_worker() -> None:
    error = ModelRateLimited(datetime(2026, 11, 20, tzinfo=UTC))
    provider = ScriptedModelProvider(cv_response("scan"), error)
    with pytest.raises(ModelRateLimited) as raised:
        await extract_cv(pdf_bytes("scan"), _request(), executor=_Executor(provider))
    assert raised.value is error
    assert len(provider.requests) == 2


def test_extraction_schema_keeps_evidence_and_scope_constraints() -> None:
    request = ExtractionRequest(
        template_version_id="pilot",
        fields=(RequestedField(id="employer", description="Employer name"),),
        groups=(),
    )
    schema = _response_schema(request, include_selection=False)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid({"root": {"fields": {"employer": None}, "groups": {}}})
    assert validator.is_valid(
        {
            "root": {
                "fields": {
                    "employer": {
                        "value": "Example Ltd",
                        "evidence": [
                            {"kind": "text", "page": 1, "quote": "Example Ltd"}
                        ],
                    }
                },
                "groups": {},
            }
        }
    )
    for root in (
        {"fields": {"employer": "Example Ltd"}, "groups": {}},
        {"fields": {"employer": {"value": "Example Ltd"}}, "groups": {}},
        {"fields": {"other": None}, "groups": {}},
        {"fields": {}, "groups": {"jobs": []}},
    ):
        assert not validator.is_valid({"root": root})
