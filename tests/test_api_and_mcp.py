"""Integration tests for Amber Computer FastAPI Application and FastMCP Server.

Verifies:
- OpenAPI / REST endpoints (Jobs, Steps, Simulation, Approval Gate, WAL Recovery, Artifacts, Benchmarks, Context, Health)
- WebSocket connection and real-time broadcasting manager (Thoughts, Step Updates, Approvals)
- FastMCP 9 domain tools execution and MCP resource endpoints
"""

import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

# Patch Windows Proactor self-pipe socket for sandboxed execution
if sys.platform == "win32":
    try:
        from asyncio.proactor_events import BaseProactorEventLoop

        def _make_self_pipe_sandboxed(self):
            m = MagicMock()
            m.fileno.return_value = -1
            self._ssock = m
            self._csock = m
            self._internal_fds = 0

        BaseProactorEventLoop._make_self_pipe = _make_self_pipe_sandboxed
        BaseProactorEventLoop._close_self_pipe = lambda self: None
        BaseProactorEventLoop._loop_self_reading = lambda self, f=None: None
        BaseProactorEventLoop._write_to_self = lambda self: None
    except Exception:
        pass

from amber.api.server import app, service, ws_manager
from amber.specialists.requirements import evaluate_requirement
from tests.alpha_data import ALPHA, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, BIDS, PKG, leveled_total
from amber.core.db import get_db_connection
from amber.mcp.server import (
    amber_advance_simulation,
    amber_approve_action,
    amber_audit_spec,
    amber_execute_step,
    amber_forecast_schedule,
    amber_get_job_status,
    amber_level_bids,
    amber_plan_job,
    amber_track_submittals,
    get_audit_log_resource,
    get_bids_resource,
    get_job_resource,
    get_spec_resource,
    get_submittals_resource,
    mcp_server,
)


async def decide(client, job_id, approval_id, decision="APPROVE", notes="", by="Priya Raman"):
    """The human's click: exactly this approval of exactly this job."""
    return await client.post(f"/api/v1/jobs/{job_id}/approvals/{approval_id}/decision", json={"decision": decision, "notes": notes, "decided_by": by})


@pytest.fixture
async def client():
    """Async test client with ASGITransport for fast, socket-free testing."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
        yield ac


@pytest.mark.asyncio
async def test_01_health_check(client):
    """Verify GET /health diagnostics."""
    res = await client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"
    assert data["service"] == "amber-computer"
    assert data["database"]["healthy"] is True
    assert data["database"]["journal_mode"] == "WAL"
    assert "websocket" in data
    assert data["websocket"]["supported"] is True
    assert data["websocket"]["library"] in ("websockets", "wsproto")


@pytest.mark.asyncio
async def test_01c_websocket_http_fallback(client):
    """Verify GET /api/v1/ws/{job_id} returns RFC 7231 / RFC 6455 426 Upgrade Required fallback."""
    res = await client.get("/api/v1/ws/test-job-fallback-001")
    assert res.status_code == 426
    payload = res.json()
    assert payload["success"] is False
    assert payload["error"]["code"] == "UPGRADE_REQUIRED"
    assert res.headers.get("upgrade") == "websocket"


@pytest.mark.asyncio
async def test_01b_system_config(client):
    """Verify GET /api/v1/config returns production baseline and developer tools flags."""
    res = await client.get("/api/v1/config")
    assert res.status_code == 200
    payload = res.json()
    assert payload["success"] is True
    data = payload["data"]
    assert data["env"] == os.getenv("AMBER_ENV", "production")
    assert data["version"] == "1.0.0"
    assert "enable_dev_tools" in data
    assert data["project_id"] == "proj-alpha-hyperscale"
    assert data["project_name"] == "Project Alpha (Hyperscale Facility)"
    assert data["active_phase"] == "Construction Phase 2A - Electrical & Mechanical"


@pytest.mark.asyncio
async def test_02_job_lifecycle_rest_endpoints(client):
    """Verify job creation, listing, execution, approval, and completion."""
    # 1. Create job
    prompt = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000."
    res = await client.post("/api/v1/jobs", json={
        "prompt": prompt,
        "project_id": "project-alpha",
        "autonomous_mode": False,
    })
    assert res.status_code == 202
    envelope = res.json()
    assert envelope["success"] is True
    job_data = envelope["data"]
    job_id = job_data["job_id"]
    assert "job-project-alpha" in job_id
    assert job_data["status"] == "EXECUTING"            # planned, steps registered, nothing run yet
    assert job_data["planning"]["status"] == "PLANNED"

    # 2. Get Job Detail
    res = await client.get(f"/api/v1/jobs/{job_id}")
    assert res.status_code == 200
    job_detail = res.json()["data"]
    assert job_detail["job_id"] == job_id
    assert len(job_detail["steps"]) == 9        # 7 plan steps + the approval gate + the final report

    # 3. List Jobs
    res = await client.get("/api/v1/jobs?limit=10")
    assert res.status_code == 200
    items = res.json()["data"]["items"]
    assert len(items) > 0

    # 4. Advance execution to Tier 3 Approval Gate
    res = await client.post(f"/api/v1/jobs/{job_id}/execute", json={"auto_approve_tier3": False})
    assert res.status_code == 200
    exec_res = res.json()["data"]
    assert exec_res["status"] == "WAITING_FOR_APPROVAL"

    # 5. Retrieve Pending Approval Packet
    res = await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")
    assert res.status_code == 200
    appr_packet = res.json()["data"]
    assert "approval_token" not in appr_packet, "the signing token stays on the server"
    assert len(appr_packet["human_code"]) == 6 and appr_packet["expires_at"] and appr_packet["payload_hash"]
    assert appr_packet["action_tier"] == 3
    assert BIDS[BID_FULLY_COMPLIANT]["vendor_name"] in appr_packet["summary"]
    assert appr_packet["cost_impact_usd"] == leveled_total(BID_FULLY_COMPLIANT)
    assert appr_packet["budget_allocated_usd"] == 600000.0   # the budget stated in this job's prompt wins over the project default
    assert appr_packet["verifiable_citations"], "approval card must carry citations from the audit"

    # 6. Get Step Detail with Citations
    res = await client.get(f"/api/v1/jobs/{job_id}/steps/S1")
    assert res.status_code == 200
    step_1 = res.json()["data"]
    assert step_1["step_id"] == "S1"
    assert step_1["status"] == "COMPLETED"

    # 7. An approval id that does not exist for this job is a 404, not a guess
    res = await decide(client, job_id, "APPR-DOES-NOT-EXIST", notes="Testing an unknown approval")
    assert res.status_code == 404

    # 8. Approve exactly this approval
    res = await decide(client, job_id, appr_packet["approval_id"], notes="Approved. Meets all CSI 26 24 19 requirements.")
    assert res.status_code == 200
    appr_res = res.json()["data"]
    assert appr_res["status"] == "APPROVED"
    assert appr_res["idempotency_key"] is not None

    # 9. Complete Remaining Execution Step
    res = await client.post(f"/api/v1/jobs/{job_id}/execute", json={"auto_approve_tier3": True})
    assert res.status_code == 200
    final_exec = res.json()["data"]
    assert final_exec["status"] == "COMPLETED"

    # 10. Retrieve Artifacts
    res = await client.get(f"/api/v1/artifacts/{job_id}")
    assert res.status_code == 200
    artifacts = res.json()["data"]
    assert len(artifacts) > 0
    artifact_types = [a["artifact_type"] for a in artifacts]
    assert "BID_LEVELING_MATRIX" in artifact_types


@pytest.mark.asyncio
async def test_03_time_stepping_and_simulation(client):
    """Verify POST /api/v1/jobs/{job_id}/advance-time and /api/v1/simulation/advance."""
    # Check initial state
    res = await client.get("/api/v1/simulation/state")
    assert res.status_code == 200
    state_initial = res.json()["data"]
    assert "current_virtual_time" in state_initial

    # Step forward 3 days
    res = await client.post("/api/v1/simulation/advance", json={"days_to_advance": 3})
    assert res.status_code == 200
    adv_res = res.json()["data"]
    assert adv_res["advanced_days"] == 3
    assert adv_res["previous_virtual_time"] != adv_res["current_virtual_time"]


@pytest.fixture
def crash_switch(monkeypatch):
    """Switch crash injection on and replace only the last instruction (os._exit) by a flag, so the test process survives."""
    import threading

    from amber.core import faults

    died = threading.Event()

    def pretend_to_die():
        died.set()
        raise SystemExit(faults.EXIT_CODE)       # ends the background thread that was running the step, like the exit would end the process

    monkeypatch.setenv("AMBER_ENABLE_CRASH_ENDPOINT", "1")
    monkeypatch.setattr(faults, "die", pretend_to_die)
    return died


@pytest.mark.asyncio
async def test_04_crash_simulation_and_recovery(client, crash_switch):
    """POST /simulate-crash arms a real crash during the next step; POST /recover (what a restarted server does at start) picks the job up from SQLite."""
    res = await client.post("/api/v1/jobs", json={"prompt": "Get 480V switchgear ordered for crash recovery test", "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]

    res = await client.post(f"/api/v1/jobs/{job_id}/simulate-crash")
    assert res.status_code == 200
    crash_data = res.json()["data"]
    assert crash_data["armed"] is True and crash_data["will_die_during_step"] == "S1"
    assert crash_switch.wait(timeout=30), "the step ran and the process would have exited"
    row = get_db_connection(service.db_path)
    try:
        assert row.execute("SELECT status FROM plan_steps WHERE job_id = ? AND step_id = 'S1'", (job_id,)).fetchone()[0] == "RUNNING"
        assert row.execute("SELECT COUNT(*) FROM action_audit_log WHERE job_id = ? AND event_type = 'CRASH_INJECTED'", (job_id,)).fetchone()[0] == 1
    finally:
        row.close()

    res = await client.post(f"/api/v1/jobs/{job_id}/recover")
    assert res.status_code == 200
    rec_data = res.json()["data"]
    assert rec_data["recovered"] is True and rec_data["restored_step_count"] > 0 and rec_data["next_step_id"] == "S1"


@pytest.mark.asyncio
async def test_04b_crash_endpoint_is_a_development_switch(client, monkeypatch, crash_switch):
    """Without AMBER_ENABLE_CRASH_ENDPOINT=1 the endpoint is closed (no fake crash is offered); with it, bad requests are refused cleanly."""
    res = await client.post("/api/v1/jobs", json={"prompt": "Get 480V switchgear ordered for the crash switch test", "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]

    monkeypatch.delenv("AMBER_ENABLE_CRASH_ENDPOINT")
    for headers, query in (({}, ""), ({"X-Amber-Test": "true"}, ""), ({}, "?allow_sandbox=true")):     # the old sandbox overrides no longer open it
        res = await client.post(f"/api/v1/jobs/{job_id}/simulate-crash{query}", headers=headers)
        assert res.status_code == 403 and "switched off" in res.json()["error"]["detail"].lower()

    monkeypatch.setenv("AMBER_ENABLE_CRASH_ENDPOINT", "1")
    assert (await client.post("/api/v1/jobs/job-does-not-exist/simulate-crash")).status_code == 404

    await client.post(f"/api/v1/jobs/{job_id}/execute")                         # runs to the approval gate: nothing is ready to run
    res = await client.post(f"/api/v1/jobs/{job_id}/simulate-crash")
    assert res.status_code == 409 and "nothing to interrupt" in res.json()["error"]["detail"]
    assert not crash_switch.is_set()


@pytest.mark.asyncio
async def test_04c_journal_endpoint_returns_the_whole_record(client):
    """GET /jobs/{id}/journal: ordered audit rows, every specialist call and every model call, read back from SQLite."""
    res = await client.post("/api/v1/jobs", json={"prompt": "Get 480V switchgear ordered for the journal test", "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]
    await client.post(f"/api/v1/jobs/{job_id}/execute")

    res = await client.get(f"/api/v1/jobs/{job_id}/journal")
    assert res.status_code == 200
    journal = res.json()["data"]
    assert journal["job_id"] == job_id and journal["totals"]["specialist_calls"] == len(journal["specialist_calls"]) > 0
    assert journal["event_counts"]["PLAN_CREATED"] == 1 and journal["event_counts"]["STEP_STARTED"] >= journal["totals"]["specialist_calls"] - 1
    assert "THOUGHT" not in journal["event_counts"]
    with_thoughts = (await client.get(f"/api/v1/jobs/{job_id}/journal?include_thoughts=true")).json()["data"]
    assert with_thoughts["event_counts"].get("THOUGHT", 0) > 0

    assert (await client.get("/api/v1/jobs/job-does-not-exist-xyz/journal")).status_code == 404


@pytest.mark.asyncio
async def test_05_benchmark_and_context_endpoints(client):
    """Verify GET /api/v1/benchmark/{dataset} and /api/v1/context/*."""
    # Benchmark spec
    res = await client.get("/api/v1/benchmark/spec_26_24_19_switchgear")
    assert res.status_code == 200
    assert "sections" in res.json()["data"]

    # Benchmark submittals
    res = await client.get("/api/v1/benchmark/submittal_log_project_alpha")
    assert res.status_code == 200
    assert "submittals" in res.json()["data"]

    # Context spec
    res = await client.get("/api/v1/context/specs/26-24-19")
    assert res.status_code == 200

    # Context submittals
    res = await client.get("/api/v1/context/submittals")
    assert res.status_code == 200

    # Context schedule
    res = await client.get("/api/v1/context/schedule")
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_06_websocket_telemetry_stream():
    """Verify WebSocket manager connection, broadcast, and message dispatch."""
    mock_ws = AsyncMock()
    job_id = "test-ws-job-999"

    # Connect
    await ws_manager.connect(mock_ws, job_id)
    assert job_id in ws_manager.active_connections
    assert mock_ws in ws_manager.active_connections[job_id]

    # Broadcast event
    test_event = {
        "type": "AGENT_THOUGHT_STREAM",
        "job_id": job_id,
        "chunk": "Reasoning about electrical specification...",
    }
    await ws_manager.broadcast_to_job(job_id, test_event)
    mock_ws.send_text.assert_called_once()
    sent_text = mock_ws.send_text.call_args[0][0]
    assert "AGENT_THOUGHT_STREAM" in sent_text

    # Disconnect
    ws_manager.disconnect(mock_ws, job_id)
    assert job_id not in ws_manager.active_connections


def test_07_mcp_domain_tools_execution():
    """Verify all 9 required FastMCP tools execute correctly."""
    # 1. amber_plan_job
    plan_out = amber_plan_job("Get the 480 V switchgear package ordered", project_id="project-alpha")
    assert plan_out["success"] is True
    job_id = plan_out["job"]["job_id"]

    # 2. amber_execute_step
    step_out = amber_execute_step(job_id=job_id)
    assert step_out["success"] is True

    # 3. amber_track_submittals
    sub_out = amber_track_submittals(current_date="2027-02-08", threshold_days=7)
    assert sub_out["success"] is True
    assert sub_out["data"]["overdue_count"] > 0

    # 4. amber_audit_spec
    spec_out = amber_audit_spec(bid_id=BID_LOW_PRICE_UNSAFE)
    assert spec_out["success"] is True
    assert spec_out["data"]["overall_compliant"] is False
    expected_critical = sum(
        1 for r in ALPHA.requirements(PKG)
        if r["severity_if_failed"] in ("LIFE_SAFETY_CRITICAL", "CODE_VIOLATION")
        and not evaluate_requirement(r, BIDS[BID_LOW_PRICE_UNSAFE]).is_compliant
    )
    assert spec_out["data"]["critical_failure_count"] == expected_critical >= 2

    # 5. amber_level_bids
    bid_out = amber_level_bids()
    assert bid_out["success"] is True
    assert bid_out["data"]["best_value_vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]

    # 6. amber_forecast_schedule
    cpm_out = amber_forecast_schedule(
        planned_order_date=PKG["target_order_date"],
        required_on_site_date=PKG["required_on_site_date"],
    )
    assert cpm_out["success"] is True
    assert len(cpm_out["data"]["vendor_evaluations"]) > 0

    # 7. amber_advance_simulation
    sim_out = amber_advance_simulation(days=2)
    assert sim_out["success"] is True
    assert sim_out["data"]["advanced_days"] == 2

    # 8. amber_approve_action: without the human code from the approval card an agent cannot decide
    refused = amber_approve_action(job_id=job_id, approval_id="APPR-X", decision="APPROVE", decided_by="agent")
    assert refused["success"] is False

    # 9. amber_get_job_status
    status_out = amber_get_job_status(job_id=job_id)
    assert status_out["success"] is True
    assert status_out["job"]["job_id"] == job_id


def test_08_mcp_resources():
    """Verify MCP resource endpoints return grounded data."""
    # 1. amber://submittals
    sub_json = get_submittals_resource()
    assert "submittals" in json.loads(sub_json)

    # 2. amber://spec/262419
    spec_json = get_spec_resource()
    assert "sections" in json.loads(spec_json)

    # 3. amber://bids
    bids_json = get_bids_resource()
    assert "bids" in json.loads(bids_json)

    # 4. amber://jobs/{job_id}
    job_json = get_job_resource("test-non-existent")
    assert "error" in json.loads(job_json)


@pytest.mark.asyncio
async def test_09_static_ui_serving(client):
    """Verify Mission Control UI static entrypoint and asset delivery."""
    res = await client.get("/")
    assert res.status_code == 200
    assert "AMBER" in res.text

    # Test CSS and JS assets
    css_res = await client.get("/style.css")
    assert css_res.status_code == 200
    assert len(css_res.text) > 0

    js_res = await client.get("/app.js")
    assert js_res.status_code == 200
    assert len(js_res.text) > 0

    # Test favicon 204 response to prevent browser 404 console errors
    fav_res = await client.get("/favicon.ico")
    assert fav_res.status_code == 204


def test_10_the_mcp_server_has_no_tool_that_approves_its_own_drafts():
    """The old draft/execute tools staged an approval and accepted the token they had just returned: an agent could buy on its own."""
    import amber.mcp.server as mcp_module

    for gone in ("draft_purchase_order", "execute_purchase_order", "draft_vendor_transmittal", "send_vendor_transmittal"):
        assert not hasattr(mcp_module, gone), gone


@pytest.mark.asyncio
async def test_11_approval_workflow_resumes_and_updates_db(client):
    """Verify approval workflow updates SQLite jobs and plan_steps tables and resumes plan execution."""
    # 1. Create a job
    create_res = await client.post("/api/v1/jobs", json={
        "prompt": "Evaluate switchgear vendor proposals, check CSI 26 24 19 spec compliance, level bids, and stage purchase order package.",
        "project_id": "project-alpha",
    })
    assert create_res.status_code == 202
    job_id = create_res.json()["data"]["job_id"]

    # 2. Execute until Tier 3 gate is hit
    exec_res = await client.post(f"/api/v1/jobs/{job_id}/execute", json={"auto_approve_tier3": False})
    assert exec_res.status_code == 200
    assert exec_res.json()["data"]["status"] == "WAITING_FOR_APPROVAL"

    # Verify initial pending state in get_job
    job_detail = await client.get(f"/api/v1/jobs/{job_id}")
    assert job_detail.status_code == 200
    job_data = job_detail.json()["data"]
    assert job_data["status"] == "WAITING_FOR_APPROVAL"
    assert job_data["active_approval_id"] is not None

    # Get pending approval packet
    appr_res = await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")
    assert appr_res.status_code == 200
    appr_data = appr_res.json()["data"]

    # 3. Submit Approval
    approve_res = await decide(client, job_id, appr_data["approval_id"], notes="Approved: Full technical and commercial compliance verified.")
    assert approve_res.status_code == 200
    assert approve_res.json()["data"]["status"] == "APPROVED"

    # 4. Verify get_job returns COMPLETED immediately without needing another execute call
    job_after = await client.get(f"/api/v1/jobs/{job_id}")
    assert job_after.status_code == 200
    job_after_data = job_after.json()["data"]
    assert job_after_data["status"] == "COMPLETED"
    assert job_after_data["active_approval_id"] is None
    assert job_after_data["completed_step_count"] == job_after_data["step_count"]
    for s in job_after_data["steps"]:
        assert s["status"] == "COMPLETED"

    # 5. Direct inspection of SQLite WAL database to guarantee persistence
    conn = get_db_connection(service.db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,))
        job_row = cur.fetchone()
        assert job_row is not None
        assert job_row["status"] == "COMPLETED"

        cur.execute("SELECT step_id, status, completed_at FROM plan_steps WHERE job_id = ?", (job_id,))
        steps = cur.fetchall()
        assert len(steps) > 0
        for st in steps:
            assert st["status"] == "COMPLETED"
            assert st["completed_at"] is not None

        cur.execute("SELECT status FROM human_approvals WHERE job_id = ?", (job_id,))
        appr_db = cur.fetchone()
        assert appr_db is not None
        assert appr_db["status"] == "APPROVED"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_12_approval_rejection_updates_db(client):
    """Rejecting the gate skips the Tier 3 step (nothing is issued); the job still finishes with its report. The approval row is REJECTED."""
    # 1. Create a job
    create_res = await client.post("/api/v1/jobs", json={
        "prompt": "Evaluate switchgear vendor proposals, check CSI 26 24 19 spec compliance, level bids, and stage purchase order package.",
        "project_id": "project-alpha",
    })
    assert create_res.status_code == 202
    job_id = create_res.json()["data"]["job_id"]

    # 2. Execute until Tier 3 gate
    await client.post(f"/api/v1/jobs/{job_id}/execute", json={"auto_approve_tier3": False})

    # Get pending approval token
    appr_res = await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")
    approval_id = appr_res.json()["data"]["approval_id"]

    # 3. Reject action (a rejection needs a note)
    assert (await decide(client, job_id, approval_id, "REJECT", notes="")).status_code == 422
    reject_res = await decide(client, job_id, approval_id, "REJECT", notes="Rejected: Budget variance exceeds owner tolerance.")
    assert reject_res.status_code == 200
    assert reject_res.json()["data"]["status"] == "REJECTED"

    # 4. Verify get_job status
    job_after = await client.get(f"/api/v1/jobs/{job_id}")
    assert job_after.status_code == 200
    job_data = job_after.json()["data"]
    assert job_data["status"] == "COMPLETED"
    assert job_data["active_approval_id"] is None
    by_id = {s["step_id"]: s["status"] for s in job_data["steps"]}
    assert by_id["GATE-S7"] == "SKIPPED" and by_id["S7"] == "SKIPPED" and by_id["REPORT"] == "COMPLETED"

    # 5. Direct inspection of SQLite database
    conn = get_db_connection(service.db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,))
        job_row = cur.fetchone()
        assert job_row is not None
        assert job_row["status"] == "COMPLETED"
        assert conn.execute("SELECT COUNT(*) FROM purchase_orders WHERE job_id = ?", (job_id,)).fetchone()[0] == 0

        cur.execute("SELECT status FROM human_approvals WHERE job_id = ?", (job_id,))
        appr_db = cur.fetchone()
        assert appr_db is not None
        assert appr_db["status"] == "REJECTED"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_api_v1_config_endpoint(client: AsyncClient):
    """Verify /api/v1/config returns runtime environment and dev tools feature flag."""
    res = await client.get("/api/v1/config")
    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    data = body["data"]
    assert "environment" in data
    assert "enable_dev_tools" in data
    assert "project_id" in data
    assert "alpha" in data["project_id"]
    assert "features" in data
    assert data["features"]["wal_persistence"] is True


@pytest.mark.asyncio
async def test_13_approval_through_another_jobs_url_is_refused(client: AsyncClient):
    """An approval belongs to one job. Using it through another job's URL, or a made-up job id, changes nothing."""
    ids = []
    for _ in range(2):
        create_res = await client.post("/api/v1/jobs", json={
            "prompt": "Evaluate switchgear vendor proposals, check CSI 26 24 19 spec compliance, level bids, and stage purchase order package.",
            "project_id": "project-alpha",
        })
        assert create_res.status_code == 202
        ids.append(create_res.json()["data"]["job_id"])
        await client.post(f"/api/v1/jobs/{ids[-1]}/execute", json={"auto_approve_tier3": False})
    job_a, job_b = ids
    approval_a = (await client.get(f"/api/v1/jobs/{job_a}/approvals/pending")).json()["data"]["approval_id"]

    assert (await decide(client, job_b, approval_a)).status_code == 404, "job A's approval through job B's URL"
    assert (await decide(client, "completely-wrong-job-id-999", approval_a)).status_code == 404
    assert (await client.get(f"/api/v1/jobs/{job_b}/approvals/{approval_a}")).status_code == 404

    conn = get_db_connection(service.db_path)
    try:
        assert conn.execute("SELECT status FROM human_approvals WHERE approval_id = ?", (approval_a,)).fetchone()["status"] == "PENDING"
        assert conn.execute("SELECT COUNT(*) FROM purchase_orders WHERE job_id IN (?, ?)", (job_a, job_b)).fetchone()[0] == 0
    finally:
        conn.close()
    assert (await decide(client, job_a, approval_a, notes="ok")).status_code == 200      # the right job works


@pytest.mark.asyncio
async def test_14_pending_approvals_endpoint_returns_null_when_resolved(client: AsyncClient):
    """Verify GET /api/v1/jobs/{job_id}/approvals/pending returns data: null when resolved/completed."""
    # 1. Create and advance a job
    create_res = await client.post("/api/v1/jobs", json={
        "prompt": "Evaluate switchgear vendor proposals, check CSI 26 24 19 spec compliance, level bids, and stage purchase order package.",
        "project_id": "project-alpha",
    })
    job_id = create_res.json()["data"]["job_id"]
    await client.post(f"/api/v1/jobs/{job_id}/execute", json={"auto_approve_tier3": False})

    # 2. Verify pending packet is initially returned
    appr_res = await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")
    assert appr_res.status_code == 200
    assert appr_res.json()["data"] is not None
    approval_id = appr_res.json()["data"]["approval_id"]

    # 3. Approve action
    await decide(client, job_id, approval_id, notes="Approved and committed.")

    # 4. Now GET /pending must return 200 with data: null
    pending_res = await client.get(f"/api/v1/jobs/{job_id}/approvals/pending")
    assert pending_res.status_code == 200
    body = pending_res.json()
    assert body["success"] is True
    assert body["data"] is None





@pytest.mark.asyncio
async def test_04d_inject_failure_endpoint_arms_failures_the_job_then_retries(client, monkeypatch):
    """POST /jobs/{id}/inject-failure is a development switch like the crash endpoint; armed failures are retried, then a human is asked."""
    res = await client.post("/api/v1/jobs", json={"prompt": "Get 480V switchgear ordered for the failure injection test", "project_id": "project-alpha"})
    job_id = res.json()["data"]["job_id"]
    monkeypatch.delenv("AMBER_ENABLE_CRASH_ENDPOINT", raising=False)
    res = await client.post(f"/api/v1/jobs/{job_id}/inject-failure", json={"tool": "level_bids", "times": 2})
    assert res.status_code == 403 and "switched off" in res.json()["error"]["detail"].lower()

    monkeypatch.setenv("AMBER_ENABLE_CRASH_ENDPOINT", "1")
    assert (await client.post("/api/v1/jobs/job-does-not-exist/inject-failure", json={"tool": "level_bids"})).status_code == 404
    assert (await client.post(f"/api/v1/jobs/{job_id}/inject-failure", json={"tool": "no_such_tool"})).status_code == 422
    res = await client.post(f"/api/v1/jobs/{job_id}/inject-failure", json={"tool": "level_bids", "times": 2})
    assert res.status_code == 200 and res.json()["data"]["armed"] == {"tool": "level_bids", "times": 2}

    await client.post(f"/api/v1/jobs/{job_id}/execute")
    journal = (await client.get(f"/api/v1/jobs/{job_id}/journal")).json()["data"]
    assert journal["event_counts"]["FAULT_ARMED"] == 1 and journal["event_counts"]["STEP_RETRY"] == 2 and journal["event_counts"]["FAULT_INJECTED"] == 2


def test_15_cli_port_resolution_prefers_cloud_port_env(monkeypatch):
    """Cloud hosts (e.g. Railway) inject PORT; cli resolves PORT -> AMBER_PORT -> 8000."""
    from amber.cli import _default_port

    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("AMBER_PORT", raising=False)
    assert _default_port() == 8000

    monkeypatch.setenv("AMBER_PORT", "8080")
    assert _default_port() == 8080

    monkeypatch.setenv("PORT", "9123")
    assert _default_port() == 9123


@pytest.mark.asyncio
async def test_16_mcp_sse_and_streamable_http_accept_public_hosts(monkeypatch):
    """Verify both /mcp/sse and /mcp/http work behind a non-localhost Host header (no 421 or 307)."""
    monkeypatch.setenv("AMBER_TEST_MODE", "1")
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://amber-demo.up.railway.app",
        ) as remote_client:
            # SSE message endpoint should not be blocked by localhost DNS-rebinding middleware (returns 400 missing session_id, not 421)
            sse_msg = await remote_client.post("/mcp/messages/", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert sse_msg.status_code != 421

            # Streamable HTTP MCP initialization + tools/list works cleanly at /mcp/http without redirect
            init_res = await remote_client.post(
                "/mcp/http",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "remote-mcp-test", "version": "1.0.0"},
                    },
                },
                headers={"Accept": "application/json, text/event-stream"},
            )
            assert init_res.status_code == 200
            session_id = init_res.headers.get("mcp-session-id")
            assert session_id

            notif_res = await remote_client.post(
                "/mcp/http",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "mcp-session-id": session_id,
                    "mcp-protocol-version": "2025-03-26",
                },
            )
            assert notif_res.status_code in (200, 202)

            tools_res = await remote_client.post(
                "/mcp/http",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "mcp-session-id": session_id,
                    "mcp-protocol-version": "2025-03-26",
                },
            )
            assert tools_res.status_code == 200
            assert "amber_plan_job" in tools_res.text
