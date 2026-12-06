"""Escalations reach a person, who answers, and the job continues. REST and MCP, offline."""

from __future__ import annotations

import json
import sys

import pytest
from httpx import ASGITransport, AsyncClient

if sys.platform == "win32":      # the same sandbox patch as the other API tests
    try:
        import socket
        from asyncio.proactor_events import BaseProactorEventLoop

        def _make_self_pipe_sandboxed(self):
            self._ssock, self._csock = socket.socketpair()
            self._ssock.setblocking(False)
            self._csock.setblocking(False)
            self._internal_fds += 1

        BaseProactorEventLoop._make_self_pipe = _make_self_pipe_sandboxed
        BaseProactorEventLoop._close_self_pipe = lambda self: None
        BaseProactorEventLoop._loop_self_reading = lambda self, f=None: None
        BaseProactorEventLoop._write_to_self = lambda self: None
    except Exception:
        pass

from amber.api.server import app, service
from amber.conductor.escalation_view import structured_options
from amber.mcp.server import amber_answer_escalation, amber_list_escalations

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def strict_threshold():
    """Force a low-confidence stop: level_bids finishes at 0.80, below this threshold (the default is 0.75)."""
    old = service.conductor.threshold
    service.conductor.threshold = 0.85
    yield
    service.conductor.threshold = old


async def stopped_job(client, prompt=BUYOUT):
    res = await client.post("/api/v1/jobs", json={"prompt": prompt, "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]
    run = await client.post(f"/api/v1/jobs/{job_id}/execute")
    return job_id, run.json()["data"]


@pytest.mark.asyncio
async def test_a_forced_low_confidence_step_creates_an_escalation_the_api_shows(client, strict_threshold):
    job_id, run = await stopped_job(client)
    assert run["status"] == "WAITING_HUMAN"
    res = await client.get(f"/api/v1/jobs/{job_id}/escalations?status=OPEN")
    assert res.status_code == 200
    (esc,) = res.json()["data"]
    assert esc["type"] == "LOW_CONFIDENCE" and esc["step_id"] == "S3" and "level_bids" in esc["blocker"] and "0.80" in esc["blocker"]
    assert esc["confidence_breakdown"] and esc["evidence"][0]["summary"], "the evidence and the confidence breakdown travel with the question"
    by_decision = {o["decision"]: o for o in esc["options"]}
    assert {"accept", "retry", "skip", "abort"} <= set(by_decision)
    assert all(o["effect"] and o["option_id"] for o in esc["options"]), "every option says what will happen"
    rec = [o for o in esc["options"] if o["recommended"]]
    assert len(rec) == 1 and rec[0]["decision"] == "retry" and rec[0]["reason"] and esc["recommended_option_id"] == rec[0]["option_id"]
    assert "weakest part" in rec[0]["reason"]


@pytest.mark.asyncio
async def test_answering_accept_resumes_the_job_and_it_is_logged(client, strict_threshold):
    job_id, _ = await stopped_job(client)
    (esc,) = (await client.get(f"/api/v1/jobs/{job_id}/escalations?status=OPEN")).json()["data"]
    accept = next(o for o in esc["options"] if o["decision"] == "accept")
    res = await client.post(f"/api/v1/jobs/{job_id}/escalations/{esc['escalation_id']}/answer", json={"answered_by": "Priya Raman", "option_id": accept["option_id"]})
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["decision"] == "accept" and data["escalation"]["status"] == "ANSWERED" and data["escalation"]["answered_by"] == "Priya Raman"
    still_open = (await client.get(f"/api/v1/jobs/{job_id}/escalations?status=OPEN")).json()["data"]
    assert all(e["step_id"] != "S3" for e in still_open), "the job went past the step that asked (with this strict threshold a later step may ask next)"
    steps = {s["step_id"]: s["status"] for s in (await client.get(f"/api/v1/jobs/{job_id}")).json()["data"]["steps"]}
    assert steps["S3"] == "COMPLETED"
    journal = (await client.get(f"/api/v1/jobs/{job_id}/journal")).json()["data"]
    assert journal["event_counts"]["ESCALATION_RAISED"] >= 1 and journal["event_counts"]["ESCALATION_ANSWERED"] == 1


@pytest.mark.asyncio
async def test_bad_answers_are_refused(client, strict_threshold):
    job_id, _ = await stopped_job(client)
    (esc,) = (await client.get(f"/api/v1/jobs/{job_id}/escalations?status=OPEN")).json()["data"]
    url = f"/api/v1/jobs/{job_id}/escalations/{esc['escalation_id']}/answer"
    assert (await client.post(url, json={"answered_by": "x", "decision": "use_a"})).status_code == 422, "not offered for this question"
    assert (await client.post(url, json={"answered_by": "x", "option_id": "opt-99"})).status_code == 422
    assert (await client.post(url, json={"option_id": "opt-1"})).status_code == 422, "an answer needs a name"
    other, _ = await stopped_job(client)
    wrong = await client.post(f"/api/v1/jobs/{other}/escalations/{esc['escalation_id']}/answer", json={"answered_by": "x", "decision": "accept"})
    assert wrong.status_code == 404, "another job's escalation"
    assert (await client.get(f"/api/v1/jobs/{other}/escalations/not-a-route")).status_code in (404, 405)
    assert (await client.get("/api/v1/jobs/no-such-job/escalations")).status_code == 404
    assert (await client.post(url, json={"answered_by": "x", "decision": "skip"})).status_code == 200
    again = await client.post(url, json={"answered_by": "x", "decision": "skip"})
    assert again.status_code == 409 and "already ANSWERED" in again.json()["error"]["detail"]


@pytest.mark.asyncio
async def test_mcp_lists_and_answers_escalations_and_the_actor_is_logged(client, strict_threshold):
    job_id, _ = await stopped_job(client)
    listed = amber_list_escalations(job_id=job_id)
    assert listed["success"] is True and len(listed["data"]) == 1
    esc = listed["data"][0]
    refused = amber_answer_escalation(job_id=job_id, escalation_id=esc["escalation_id"], answered_by="", decision="accept")
    assert refused["success"] is False
    ok = amber_answer_escalation(job_id=job_id, escalation_id=esc["escalation_id"], answered_by="Priya Raman", option_id=esc["recommended_option_id"])
    assert ok["success"] is True and ok["data"]["decision"] == "retry"
    journal = (await client.get(f"/api/v1/jobs/{job_id}/journal")).json()["data"]
    answered = [r for r in journal["audit"] if r["event_type"] == "ESCALATION_ANSWERED"] if "audit" in journal else []
    assert amber_list_escalations(job_id=job_id, status="ANSWERED")["data"][0]["answered_by"] == "Priya Raman (via MCP)"
    assert journal["event_counts"]["ESCALATION_ANSWERED"] == 1 and (not answered or answered[0]["actor_id"] == "Priya Raman (via MCP)")


@pytest.mark.asyncio
async def test_a_request_that_could_not_be_planned_is_answered_with_the_missing_text(client):
    """Job-level question: the answer's text is added to the request and the job is planned and runs."""
    job_id, run = await stopped_job(client, "Order the thing")
    (esc,) = (await client.get(f"/api/v1/jobs/{job_id}/escalations?status=OPEN")).json()["data"]
    assert esc["step_id"] is None and esc["type"] in ("MISSING_CONTEXT", "CANNOT_PLAN")
    retry = next(o for o in esc["options"] if o["decision"] == "retry")
    assert "planned again" in retry["effect"]
    res = await client.post(f"/api/v1/jobs/{job_id}/escalations/{esc['escalation_id']}/answer",
                            json={"answered_by": "Priya Raman", "option_id": retry["option_id"], "value": "the 480 V switchgear package ordered by 2027-03-15 within budget $425k"})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["planned"] is True and data["job_status"] == "WAITING_FOR_APPROVAL"
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()["data"]
    assert detail["step_count"] > 0 and "switchgear" in detail["prompt"].lower()


def test_options_are_mapped_to_conductor_actions_with_one_recommended():
    disagreement = structured_options("DISAGREEMENT", ["Use the data files (A)", "Use the model's reading (B)", "Investigate"], step_id="S2")
    assert [o["decision"] for o in disagreement] == ["use_a", "use_b", "investigate", "abort"]
    assert [o["option_id"] for o in disagreement if o["recommended"]] == ["opt-1"] and "record of the job" in disagreement[0]["reason"]
    citation = structured_options("CITATION", ["Retry the step", "Accept as unverified", "Skip this step", "Provide more information"], step_id="S2")
    assert [o["decision"] for o in citation] == ["retry", "accept", "skip", "retry", "abort"]
    assert citation[3]["needs_input"] is True and citation[0]["recommended"] and "quote" in citation[0]["reason"]
    tool = structured_options("TOOL_FAILURE", ["retry: run the step again", "skip: continue without it", "abort: stop the job"], step_id="S3")
    assert [o["decision"] for o in tool] == ["retry", "skip", "abort"] and tool[0]["label"] == "run the step again" and len(tool) == 3
    missing = structured_options("MISSING_CONTEXT", ["Upload the vendor bids", "Draft an RFQ asking vendors to quote"], step_id=None)
    assert [o["decision"] for o in missing] == ["retry", "retry", "abort"] and "planned again" in missing[0]["effect"]
    assert json.dumps(missing)
