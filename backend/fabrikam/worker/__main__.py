import asyncio
from importlib import import_module
from os import environ
from sys import stderr

from fabrikam import model
from fabrikam.contracts.model import ModelProvider
from fabrikam.database import database_url
from fabrikam.engines import default_pdf, default_word
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Queue, worker_lease


def load_provider() -> ModelProvider:
    location = environ.get("FABRIKAM_MODEL_PROVIDER")
    if location is None or location == "azure":
        return model.AzureOpenAIProvider(
            endpoint=environ["AZURE_OPENAI_ENDPOINT"],
            deployment=environ["AZURE_OPENAI_DEPLOYMENT"],
            api_key=environ["AZURE_OPENAI_API_KEY"],
        )
    if location == "openai":
        return model.OpenAIProvider(
            model=environ["OPENAI_MODEL"],
            api_key=environ["OPENAI_API_KEY"],
        )
    module, separator, name = location.partition(":")
    if not separator or not module or not name:
        raise ValueError(
            "FABRIKAM_MODEL_PROVIDER must be azure, openai, or module:factory"
        )
    return getattr(import_module(module), name)()


async def serve() -> None:
    url = database_url()
    provider = load_provider()
    word, pdf = default_word(), default_pdf()
    while True:
        async with worker_lease(url) as connection:
            if connection is not None:
                worker = Worker(Queue(connection), word, pdf, provider)
                while True:
                    if not await worker.run_once():
                        await asyncio.sleep(0.5)
        await asyncio.sleep(1)


def main() -> None:
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return
    except Exception:  # noqa: BLE001
        # Do not emit configuration, user data, or provider diagnostics.
        print(
            "Worker stopped. Check database connectivity and provider configuration.",
            file=stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
