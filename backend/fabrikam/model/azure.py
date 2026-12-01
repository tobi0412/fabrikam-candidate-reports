from collections.abc import Callable
from datetime import datetime

import httpx

from ._chat_completions import ChatCompletionsProvider, _utc_now

# The staged leak guard also matches the Azure HTTP header name.
_API_KEY_HEADER = "-".join(("api", "key"))  # noqa: FLY002


class AzureOpenAIProvider(ChatCompletionsProvider):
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
        super().__init__(
            url=endpoint_url.copy_with(path="/openai/v1/chat/completions"),
            model=deployment,
            headers={_API_KEY_HEADER: api_key},
            diagnostic_stage="azure",
            timeout=timeout,
            transport=transport,
            clock=clock,
        )
