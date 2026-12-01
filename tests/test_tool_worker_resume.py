import json

import httpx
import pytest
from fabrikam.contracts.model import ModelProvider
from fabrikam.contracts.word import MappingReview, TextTarget
from fabrikam.database import fetch
from fabrikam.docx import validate_approved_mapping
from fabrikam.engines import default_pdf, default_word
from fabrikam.model import AzureOpenAIProvider, OpenAIProvider
from fabrikam.worker.pipeline import Worker
from fabrikam.worker.queue import Queue, worker_lease

from tests import test_template_analysis_workflow as workflow
from tests.fixtures.portal import Clock
from tests.test_template_reflection import _source

analysis_database = workflow.analysis_db


@pytest.mark.parametrize("provider_name", ["azure", "openai"])
async def test_tool_edit_survives_rate_limit_and_worker_restart(
    analysis_database: tuple[str, Clock, bytes],
    provider_name: str,
) -> None:
    url, clock, _ = analysis_database
    missed = "Commissioning Organization"
    source = _source(missed)
    requests: list[bytes] = []

    def completion(request: httpx.Request) -> httpx.Response:
        requests.append(request.content)
        body = json.loads(request.content)
        assert body["tool_choice"] == "required"
        state = json.loads(body["messages"][1]["content"])
        if len(requests) == 1:
            excerpt = next(item for item in state["excerpts"] if item["text"] == missed)
            name = "add_fields"
            arguments = {
                "fields": [
                    {
                        "excerpt": excerpt["id"],
                        "quote": missed,
                        "label": "Hiring company",
                        "description": "Organization commissioning this assignment",
                        "source": "hiring_company",
                    }
                ]
            }
        elif len(requests) == 2:
            return httpx.Response(429, headers={"Retry-After": "30"})
        else:
            assert len(requests) == 3
            (last,) = state["last_results"]
            assert last["tool"] == "add_fields"
            assert last["result"]["fields"][0]["ok"] is True
            name = "finish_review"
            arguments = {}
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
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(arguments),
                                    },
                                }
                            ],
                        },
                    }
                ]
            },
        )

    transport = httpx.MockTransport(completion)
    provider: ModelProvider
    if provider_name == "openai":
        provider = OpenAIProvider(
            model="synthetic",
            api_key="example-test-key",
            clock=clock,
            transport=transport,
        )
    else:
        provider = AzureOpenAIProvider(
            endpoint="https://azure-model.example.test",
            deployment="synthetic",
            api_key="example-test-key",
            clock=clock,
            transport=transport,
        )
    async with worker_lease(url) as connection:
        assert connection is not None
        await connection.execute("UPDATE template_proposals SET docx = %s", (source,))
        worker = Worker(
            Queue(connection, clock, clock.sleep),
            default_word(),
            default_pdf(),
            provider,
        )
        assert await worker.run_once()
        job = await fetch(connection, "SELECT * FROM jobs")
        assert job is not None and job["state"] == "retry_wait"
        assert len(requests) == 2
        pending = await fetch(connection, "SELECT state FROM template_proposals")
        assert pending is not None and pending["state"] == "pending"
        progress = job["template_analysis_progress"]
        assert progress["tool_progress"]["turns"] == 1
        assert not await worker.run_once()
    clock.advance(40)
    async with worker_lease(url) as connection:
        assert connection is not None
        worker = Worker(
            Queue(connection, clock, clock.sleep),
            default_word(),
            default_pdf(),
            provider,
        )
        assert await worker.run_once()
        job = await fetch(connection, "SELECT * FROM jobs")
        assert job is not None and job["state"] == "succeeded"
        assert job["template_analysis_progress"] is None
        proposal = await fetch(
            connection, "SELECT state, review, docx FROM template_proposals"
        )
        assert proposal is not None and proposal["state"] == "reviewable"
        assert proposal["docx"] == source
        review = MappingReview.model_validate_json(json.dumps(proposal["review"]))
        (field,) = (
            field for field in review.mapping.fields if field.label == "Hiring company"
        )
        assert isinstance(field.target, TextTarget)
        assert (field.target.start, field.target.end) == (0, len(missed))
        validate_approved_mapping(source, review.mapping)
    assert requests[1] == requests[2]
