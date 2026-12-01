import base64
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Literal

import httpx
import pymupdf
import pytest
from fabrikam.analysis_diagnostics import template_trace
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelImage,
    ModelOutputTruncated,
    ModelRateLimited,
    ModelRequest,
    ModelTool,
    ModelToolCall,
)
from fabrikam.model import AzureOpenAIProvider, OpenAIProvider

_NOW = datetime(2026, 11, 20, 19, 30, tzinfo=UTC)


def _request(
    purpose: Literal["template_analysis", "cv_extraction"] = "cv_extraction",
    images: tuple[ModelImage, ...] = (),
) -> ModelRequest:
    return ModelRequest(
        purpose=purpose,
        system_prompt="Respond with the requested data.",
        input_text="Synthetic data",
        images=images,
        response_schema={
            "type": "object",
            "properties": {"synthetic_field": {"type": "string"}},
        },
        max_output_tokens=250,
    )


def _image(width: int = 850, height: int = 1120, page: int = 2) -> ModelImage:
    with pymupdf.open() as pdf:
        png = pdf.new_page(width=width, height=height).get_pixmap().tobytes("png")
    return ModelImage(page=page, png_bytes=png)


def _provider(transport: httpx.MockTransport, path: str = "") -> AzureOpenAIProvider:
    return AzureOpenAIProvider(
        endpoint="https://azure-model.example.test" + path,
        deployment="example-deployment",
        api_key="example-test-key",
        transport=transport,
        clock=lambda: _NOW,
    )


async def test_template_trace_allowlists_provider_finish_reason(
    capfd: pytest.CaptureFixture[str],
) -> None:
    provider = _provider(
        httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "private-provider-detail",
                            "message": {"content": "private-model-response"},
                        }
                    ]
                },
            )
        )
    )
    with template_trace("private-raw-job-id"), pytest.raises(ModelExecutionError):
        await provider.send(_request("template_analysis"))
    logs = capfd.readouterr().err
    assert logs.startswith("template_diagnostic ")
    record = json.loads(logs.removeprefix("template_diagnostic "))
    assert record["stage"] == "azure"
    assert record["code"] == "other_finish"
    assert record["status"] == 200
    assert len(record["job"]) == 16
    assert "private" not in logs
    assert "Synthetic data" not in logs


@pytest.mark.parametrize(
    "path", ["", "/openai/v1/responses", "/openai/v1/chat/completions/"]
)
@pytest.mark.parametrize("purpose", ["template_analysis", "cv_extraction"])
async def test_sends_schema_and_multimodal_payload_once(
    purpose: Literal["template_analysis", "cv_extraction"],
    path: str,
) -> None:
    image = _image()
    model_request = _request(purpose, (image,) if purpose == "cv_extraction" else ())
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"synthetic_field":"value"}'},
                    }
                ]
            },
        )

    provider = _provider(httpx.MockTransport(handle), path)
    result = await provider.send(model_request)
    assert json.loads(result.output_json) == {"synthetic_field": "value"}
    (request,) = requests
    assert request.method == "POST"
    assert request.url == "https://azure-model.example.test/openai/v1/chat/completions"
    header = "-".join(("api", "key"))  # noqa: FLY002
    assert request.headers[header] == "example-test-key"
    payload = json.loads(request.content)
    assert payload["model"] == "example-deployment"
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["max_completion_tokens"] == 250
    system, user = payload["messages"]
    assert "synthetic_field" in system["content"]
    if purpose == "cv_extraction":
        text, heading, attachment = user["content"]
        assert text == {"type": "text", "text": "Synthetic data"}
        assert heading == {"type": "text", "text": "PDF page 2 (image)"}
        assert attachment["type"] == "image_url"
        assert attachment["image_url"]["detail"] == "high"
        uri = attachment["image_url"]["url"]
        assert uri.startswith("data:image/png;base64,")
        assert base64.b64decode(uri.split(",", 1)[1]) == image.png_bytes
    else:
        assert user["content"] == "Synthetic data"


def test_estimate_counts_schema_prompt_and_all_images() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("Estimating tokens must not contact the provider")

    provider = _provider(httpx.MockTransport(unexpected))
    plain = _request()
    text_tokens = provider.estimate_input_tokens(plain)
    assert (
        provider.estimate_input_tokens(
            plain.model_copy(update={"max_output_tokens": 500})
        )
        == text_tokens
    )
    assert (
        provider.estimate_input_tokens(
            plain.model_copy(update={"system_prompt": "large prompt " * 100})
        )
        > text_tokens
    )
    assert (
        provider.estimate_input_tokens(
            plain.model_copy(update={"input_text": "large input " * 100})
        )
        > text_tokens
    )
    schema_tokens = provider.estimate_input_tokens(
        plain.model_copy(
            update={"response_schema": {"description": "large description " * 100}}
        )
    )
    assert schema_tokens > text_tokens
    image = _image()
    with_image = provider.estimate_input_tokens(_request(images=(image,)))
    multi_image = provider.estimate_input_tokens(
        _request(images=(image, image.model_copy(update={"page": 4})))
    )
    assert with_image - text_tokens >= 85 + 170 * 4
    assert multi_image - with_image == with_image - text_tokens


async def test_openai_sends_bearer_credentials_to_official_endpoint() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.openai.com/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-openai-credential"
        azure_header = "-".join(("api", "key"))  # noqa: FLY002
        assert azure_header not in request.headers
        payload = json.loads(request.content)
        assert payload["model"] == "synthetic-model"
        assert payload["response_format"] == {"type": "json_object"}
        content = payload["messages"][1]["content"]
        assert content[2]["type"] == "image_url"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"synthetic_field":"value"}'},
                    }
                ]
            },
        )

    provider = OpenAIProvider(
        model="synthetic-model",
        api_key="synthetic-openai-credential",
        transport=httpx.MockTransport(handle),
    )
    result = await provider.send(_request(images=(_image(),)))
    assert json.loads(result.output_json) == {"synthetic_field": "value"}


@pytest.mark.parametrize(
    ("header", "delay"),
    [
        ("0", 0),
        (" 35 ", 35),
        ("1.5", 1.5),
        (format_datetime(_NOW + timedelta(seconds=90), usegmt=True), 90),
        (format_datetime(_NOW - timedelta(seconds=90), usegmt=True), 0),
        (None, None),
        ("-1", None),
        ("NaN", None),
        ("1e2", None),
        ("20 Nov 2026 19:31:00 +0000", None),
        ("9999999999999999999999999999999", None),
        ("invalid", None),
    ],
)
async def test_429_uses_provider_retry_after_without_retrying(
    header: str | None, delay: float | None
) -> None:
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": header} if header is not None else None,
            content=b"synthetic raw provider body",
        )

    provider = _provider(httpx.MockTransport(handle))
    with pytest.raises(ModelRateLimited, match="^model_rate_limited$") as error:
        await provider.send(_request())
    assert calls == 1
    assert error.value.rejected_at == _NOW
    assert error.value.retry_not_before == (
        _NOW + timedelta(seconds=delay) if delay is not None else None
    )


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (403, {"error": "synthetic raw provider body"}, "model_access_denied"),
        (500, {"error": "synthetic raw provider body"}, "model_unavailable"),
        (307, {}, "model_request_rejected"),
        (404, {}, "model_deployment_missing"),
        (200, {"choices": []}, "model_response_empty"),
        (200, {}, "model_response_invalid"),
        (
            200,
            {
                "choices": [
                    {"finish_reason": "length", "message": {"content": "{partial"}}
                ]
            },
            "model_output_truncated",
        ),
        (
            200,
            {
                "choices": [
                    {"finish_reason": "content_filter", "message": {"content": None}}
                ]
            },
            "model_content_filtered",
        ),
    ],
)
async def test_provider_failures_are_typed_and_sanitized(
    status: int,
    payload: dict[str, object],
    expected: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    history: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        history.append(request)
        return httpx.Response(
            status, headers={"location": "https://redirect.example.test"}, json=payload
        )

    provider = _provider(httpx.MockTransport(handle))
    with pytest.raises(ModelExecutionError, match=f"^{expected}$") as error:
        await provider.send(_request())
    assert error.value.code == expected
    if expected == "model_output_truncated":
        assert isinstance(error.value, ModelOutputTruncated)
    assert len(history) == 1
    assert "synthetic raw provider body" not in caplog.text


async def test_transport_error_is_typed() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("synthetic raw transport error", request=request)

    provider = _provider(httpx.MockTransport(handle))
    with pytest.raises(ModelExecutionError, match="^model_timed_out$"):
        await provider.send(_request())


@pytest.mark.parametrize("invalid", ["output", "page", "duplicate"])
async def test_invalid_request_fails_before_send(invalid: str) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("An invalid request must not contact the provider")

    image = _image(page=0 if invalid == "page" else 2)
    request = _request(images=(image, image) if invalid == "duplicate" else (image,))
    if invalid == "output":
        request = request.model_copy(update={"max_output_tokens": 0})
    provider = _provider(httpx.MockTransport(unexpected))
    with pytest.raises(ModelExecutionError, match="^model_request_invalid$"):
        provider.estimate_input_tokens(request)
    with pytest.raises(ModelExecutionError, match="^model_request_invalid$"):
        await provider.send(request)


def _reflection_tool(name: str) -> ModelTool:
    return ModelTool(
        name=name,
        description="Inspect one part of the draft",
        parameters={
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    )


async def test_round_trip_native_tool_calls_and_reserve_schema_tokens() -> None:
    tools = (_reflection_tool("inspect"), _reflection_tool("get_status"))
    reflection = _request("template_analysis").model_copy(update={"tools": tools})

    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["tools"] == [
            {"type": "function", "function": tool.model_dump()} for tool in tools
        ]
        assert payload["tool_choice"] == "required"
        assert "response_format" not in payload
        assert payload["messages"][0]["content"] == reflection.system_prompt
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call_{i}",
                                    "type": "function",
                                    "function": {
                                        "name": tool.name,
                                        "arguments": json.dumps({"id": i}),
                                    },
                                }
                                for i, tool in enumerate(tools)
                            ],
                        },
                    }
                ]
            },
        )

    provider = _provider(httpx.MockTransport(handle))
    bigger = tools[0].model_copy(update={"description": "long schema " * 100})
    assert provider.estimate_input_tokens(
        reflection.model_copy(update={"tools": (bigger, tools[1])})
    ) > provider.estimate_input_tokens(reflection)
    result = await provider.send(reflection)
    assert result.output_json == ""
    assert result.tool_calls == (
        ModelToolCall(name="inspect", arguments='{"id": 0}'),
        ModelToolCall(name="get_status", arguments='{"id": 1}'),
    )


@pytest.mark.parametrize(
    ("finish", "calls"),
    [
        ("stop", []),
        (
            "length",
            [{"type": "function", "function": {"name": "inspect", "arguments": "{}"}}],
        ),
        ("tool_calls", []),
        (
            "tool_calls",
            [{"type": "function", "function": {"name": "other", "arguments": "{}"}}],
        ),
        (
            "tool_calls",
            [{"type": "function", "function": {"name": "inspect", "arguments": {}}}],
        ),
    ],
)
async def test_rejects_incomplete_and_unoffered_calls(
    finish: str, calls: list[dict[str, object]]
) -> None:
    reflection = _request("template_analysis").model_copy(
        update={"tools": (_reflection_tool("inspect"),)}
    )
    message = {"content": "private", "tool_calls": calls}
    provider = _provider(
        httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"choices": [{"finish_reason": finish, "message": message}]}
            )
        )
    )
    expected = (
        "model_output_truncated" if finish == "length" else "model_response_invalid"
    )
    with pytest.raises(ModelExecutionError, match=f"^{expected}$"):
        await provider.send(reflection)
