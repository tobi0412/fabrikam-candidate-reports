from collections.abc import Callable
from datetime import datetime

import httpx

from ._chat_completions import ChatCompletionsProvider, _utc_now


class OpenAIProvider(ChatCompletionsProvider):
    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        timeout: float = 90.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not model.strip() or not api_key.strip():
            raise ValueError("invalid_openai_configuration")
        super().__init__(
            url=httpx.URL("https://api.openai.com/v1/chat/completions"),
            model=model,
            headers={"Authorization": f"Bearer {api_key}"},
            diagnostic_stage="openai",
            timeout=timeout,
            transport=transport,
            clock=clock,
        )
