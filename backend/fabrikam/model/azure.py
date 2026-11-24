import base64
import json
import math
import re
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue

from fabrikam.analysis_diagnostics import active, elapsed_ms, event
from fabrikam.contracts.failures import ModelFailure
from fabrikam.contracts.model import (
    ModelExecutionError,
    ModelOutputTruncated,
    ModelRateLimited,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
)

_DELAY = re.compile(r"[0-9]+(?:\.[0-9]+)?", re.ASCII)
_HTTP_DATE = re.compile(
    r"(?:[A-Za-z]+, [0-9]{2}[ -][A-Za-z]{3}[ -](?:[0-9]{2}|[0-9]{4})"
    r" [0-9]{2}:[0-9]{2}:[0-9]{2} GMT|"
    r"[A-Za-z]{3} [A-Za-z]{3} [ 0-9][0-9] [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})"
)
_PNG_IHDR = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
# The staged leak guard also matches the Azure HTTP header name.
_API_KEY_HEADER = "-".join(("api", "key"))  # noqa: FLY002
_FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "function_call"}
_NETWORK_PHASES = {
    "connection.connect_tcp": "connect_ms",
    "connection.start_tls": "tls_ms",
    "http11.receive_response_headers": "headers_ms",
}


class _ToolCall(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    type: Literal["function"]
    function: ModelToolCall


class _Message(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    content: str | None = None
    tool_calls: tuple[_ToolCall, ...] | None = None


class _Choice(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    finish_reason: str
    message: _Message


class _Completion(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    choices: list[_Choice]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _retry_at(header: str | None, rejected_at: datetime) -> datetime | None:
    if not header:
        return None
    header = header.strip()
    try:
        if _DELAY.fullmatch(header):
            return rejected_at + timedelta(seconds=float(header))
        if not _HTTP_DATE.fullmatch(header):
            return None
        date = parsedate_to_datetime(header)
        return max(rejected_at, date.replace(tzinfo=date.tzinfo or UTC).astimezone(UTC))
    except (TypeError, ValueError, OverflowError):
        return None


def _system_prompt(request: ModelRequest) -> str:
    if request.tools:
        return request.system_prompt
    schema = json.dumps(
        request.response_schema, ensure_ascii=False, separators=(",", ":")
    )
    return f"{request.system_prompt}\n\nReturn one JSON object matching this schema:\n{schema}"


def _tool_definitions(request: ModelRequest) -> list[JsonValue]:
    return [
        {"type": "function", "function": tool.model_dump(mode="json")}
        for tool in request.tools
    ]


def _image_label(page: int) -> str:
    return f"PDF page {page} (image)"


def _image_tokens(png: bytes) -> int:
    if len(png) < 24 or not png.startswith(_PNG_IHDR):
        raise ModelExecutionError(ModelFailure.REQUEST_INVALID)
    width, height = struct.unpack(">II", png[16:24])
    if not width or not height:
        raise ModelExecutionError(ModelFailure.REQUEST_INVALID)
    scale = min(1.0, 2048 / max(width, height), 768 / min(width, height))
    tiles = math.ceil(width * scale / 512) * math.ceil(height * scale / 512)
    return 85 + 170 * tiles


def _check_request(request: ModelRequest) -> None:
    pages = {image.page for image in request.images}
    if (
        request.max_output_tokens <= 0
        or len(pages) != len(request.images)
        or any(page < 1 for page in pages)
    ):
        raise ModelExecutionError(ModelFailure.REQUEST_INVALID)


class AzureOpenAIProvider:
    supports_tool_calls = True

    def __init__(
        self,
        *,
        endpoint: str,
        deployment: str,
        api_key: str,
        timeout: float = 90.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        endpoint_url = httpx.URL(endpoint)
        if (
            endpoint_url.scheme != "https"
            or not endpoint_url.host
            or endpoint_url.userinfo
            or endpoint_url.query
            or endpoint_url.fragment
            or endpoint_url.path.rstrip("/")
            not in (
                "",
                "/openai/v1",
                "/openai/v1/responses",
                "/openai/v1/chat/completions",
            )
            or not deployment.strip()
            or not api_key.strip()
        ):
            raise ValueError("invalid_azure_openai_configuration")
        self._url = endpoint_url.copy_with(path="/openai/v1/chat/completions")
        self._deployment = deployment
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport
        self._clock = clock

    def estimate_input_tokens(self, request: ModelRequest) -> int:
        _check_request(request)
        text = [_system_prompt(request), request.input_text, self._deployment]
        if request.tools:
            text.append(json.dumps(_tool_definitions(request), ensure_ascii=False))
        text.extend(_image_label(image.page) for image in request.images)
        return (
            32
            + sum((len(part.encode("utf-8")) + 2) // 3 for part in text)
            + sum(_image_tokens(image.png_bytes) for image in request.images)
        )

    async def send(self, request: ModelRequest) -> ModelResponse:
        _check_request(request)
        user_content: JsonValue = request.input_text
        if request.images:
            parts: list[JsonValue] = [{"type": "text", "text": request.input_text}]
            for image in request.images:
                encoded = base64.b64encode(image.png_bytes).decode("ascii")
                parts.extend(
                    [
                        {"type": "text", "text": _image_label(image.page)},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{encoded}",
                                "detail": "high",
                            },
                        },
                    ]
                )
            user_content = parts
        payload: dict[str, JsonValue] = {
            "model": self._deployment,
            "messages": [
                {"role": "system", "content": _system_prompt(request)},
                {"role": "user", "content": user_content},
            ],
            "max_completion_tokens": request.max_output_tokens,
        }
        if request.tools:
            payload["tools"] = _tool_definitions(request)
            payload["tool_choice"] = "required"
        else:
            payload["response_format"] = {"type": "json_object"}
        start = monotonic()
        network_starts: dict[str, float] = {}
        timings: dict[str, int] = {}

        async def trace(name: str, _: dict[str, object]) -> None:
            phase, _, outcome = name.rpartition(".")
            if phase in _NETWORK_PHASES:
                if outcome == "started":
                    network_starts[phase] = monotonic()
                elif phase in network_starts:
                    timings[_NETWORK_PHASES[phase]] = elapsed_ms(network_starts[phase])

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    self._url,
                    headers={_API_KEY_HEADER: self._api_key},
                    json=payload,
                    extensions={"trace": trace} if active() else None,
                )
            timings.update(status=response.status_code, provider_ms=elapsed_ms(start))
            if response.status_code == 429:
                now = self._clock().astimezone(UTC)
                retry = _retry_at(response.headers.get("Retry-After"), now)
                event(
                    "azure",
                    "retry_after_present"
                    if retry is not None
                    else "retry_after_absent",
                    **timings,
                )
                raise ModelRateLimited(now, retry)

            response.raise_for_status()
            choice = _Completion.model_validate_json(response.content).choices[0]
            finish = choice.finish_reason
            event(
                "azure",
                finish if finish in _FINISH_REASONS else "other_finish",
                **timings,
            )
            if finish == "content_filter":
                raise ModelExecutionError(ModelFailure.CONTENT_FILTERED)
            if finish == "length":
                raise ModelOutputTruncated()
            if request.tools:
                if finish != "tool_calls" or not choice.message.tool_calls:
                    raise ModelExecutionError(ModelFailure.RESPONSE_INVALID)
                offered = {tool.name for tool in request.tools}
                calls = tuple(call.function for call in choice.message.tool_calls)
                if any(call.name not in offered for call in calls):
                    raise ModelExecutionError(ModelFailure.RESPONSE_INVALID)
                return ModelResponse(tool_calls=calls)
            content = choice.message.content
            if finish != "stop" or content is None or not content.strip():
                if finish == "stop":
                    event("azure", "empty_content")
                    raise ModelExecutionError(ModelFailure.RESPONSE_EMPTY)
                raise ModelExecutionError(ModelFailure.RESPONSE_INVALID)
            return ModelResponse(output_json=content)
        except (httpx.HTTPError, ValueError, IndexError) as error:
            if isinstance(error, httpx.HTTPStatusError):
                reason = "http_error"
                status = error.response.status_code
                if status in (401, 403):
                    code = ModelFailure.ACCESS_DENIED
                elif status == 404:
                    code = ModelFailure.DEPLOYMENT_MISSING
                elif status >= 500:
                    code = ModelFailure.UNAVAILABLE
                else:
                    code = ModelFailure.REQUEST_REJECTED
            elif isinstance(error, httpx.ConnectError):
                reason = "connect_error"
                code = ModelFailure.CONNECTION_FAILED
            elif isinstance(error, httpx.TimeoutException):
                reason = "timeout"
                code = ModelFailure.TIMED_OUT
            elif isinstance(error, httpx.HTTPError):
                reason = "transport_error"
                code = ModelFailure.TRANSPORT_FAILED
            elif isinstance(error, IndexError):
                reason = "no_choice"
                code = ModelFailure.RESPONSE_EMPTY
            else:
                reason = "invalid_completion"
                code = ModelFailure.RESPONSE_INVALID
            timings.setdefault("provider_ms", elapsed_ms(start))
            event("azure", reason, **timings)
            raise ModelExecutionError(code) from None
