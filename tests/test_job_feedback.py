import pytest
from fabrikam.api.views import analysis_milestone
from psycopg.types.json import Jsonb

from tests.fixtures.documents import template_bytes
from tests.test_portal import PortalTest, app, database, sign_in, upload_template

__all__ = ["app", "database"]


@pytest.mark.parametrize(
    ("job_state", "checkpoint", "expected"),
    [
        ("queued", "reflection_ready", None),
        ("running", None, None),
        ("running", "unknown", None),
        ("running", "repair_ready", "checking_fields"),
        ("running", "repair_started", "checking_fields"),
        ("running", "review_ready", "checking_fields"),
        ("running", "reflection_ready", "checking_fields"),
        ("running", "reflected", "preparing_review"),
        ("retry_wait", "reflection_ready", None),
        ("succeeded", "reflected", None),
        ("failed", "reflected", None),
        ("canceled", "reflected", None),
    ],
)
def test_public_milestone_follows_saved_job_state(
    job_state: str, checkpoint: str | None, expected: str | None
) -> None:
    assert (
        analysis_milestone(
            {
                "state": "pending",
                "job_state": job_state,
                "analysis_checkpoint": checkpoint,
            }
        )
        == expected
    )


async def test_running_template_exposes_only_milestone_and_field_count(
    app: PortalTest,
) -> None:
    client = app.client
    await sign_in(client, "manager")
    proposal_id = await upload_template(client, "feedback", template_bytes())
    path = f"/templates/{proposal_id}"
    async with app.worker() as worker:
        claim = await worker.queue.claim_next()
        assert claim is not None
        legacy = (await client.get(path)).json()
        assert legacy["analysis_state"] == "running"
        assert legacy["analysis_milestone"] is None
        assert legacy["analysis_field_count"] is None

        marker = "private checkpoint content"
        field = {"label": marker}
        await worker.queue.connection.execute(
            "UPDATE jobs SET template_analysis_progress = %s WHERE id = %s",
            (
                Jsonb(
                    {
                        "status": "reflection_ready",
                        "draft": {
                            "review": {
                                "mapping": {
                                    "fields": [field],
                                    "groups": [
                                        {
                                            "fields": [field],
                                            "groups": [{"fields": [field]}],
                                        }
                                    ],
                                }
                            }
                        },
                        "tool_progress": {"content": marker, "fields": [field]},
                    }
                ),
                claim.job_id,
            ),
        )
        listing = await client.get("/templates")
        detail = await client.get(path)
        public = detail.json()
        assert public == listing.json()["proposals"][0]
        assert public["analysis_milestone"] == "checking_fields"
        assert public["analysis_field_count"] == 3
        assert public["mapping"] is None
        assert "template_analysis_progress" not in public
        assert marker not in listing.text

        await worker.queue.fail(claim, "template_analysis_failed")
        failed = (await client.get(path)).json()
        assert failed["analysis_state"] == "failed"
        assert failed["analysis_milestone"] is None
        assert failed["analysis_field_count"] is None
