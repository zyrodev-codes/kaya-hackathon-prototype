"""Project Beta (HVAC rotary-screw water chillers, CSI 23 64 26) + generic comparator/clock tests."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

if sys.platform == "win32":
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

from amber.api import server as api_server
from amber.api.server import app
from amber.core.parsing import parse_quantity
from amber.core.service import AmberService
from amber.data.lint import all_project_ids, lint_by_id
from amber.data.project_store import ProjectContext
from amber.specialists.bid_reader import interpret
from amber.specialists.disagreement import compare_bid
from amber.specialists.requirements import evaluate_requirement
from amber.tools.registry import ToolContext, get_registry

ROOT = Path(__file__).resolve().parents[1]
BETA_PROMPTS = {
    p["id"]: p
    for p in json.loads((ROOT / "scripts" / "demo_prompts_beta.json").read_text(encoding="utf-8"))["prompts"]
}


def _rows(db_path: str, sql: str, *params):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _svc(tmp_path) -> AmberService:
    return AmberService(db_path=str(tmp_path / "beta.db"), force_offline=True)


def _approve(svc: AmberService, job_id: str, who: str = "Tariq Al-Mansoor"):
    card = svc.get_pending_approval(job_id)
    assert card is not None
    return card, svc.approve_action(
        job_id=job_id,
        approval_id=card["approval_id"],
        user_id=who,
        decision_reason="Approved for Project Beta verification",
    )


# --------------------------------------------------------------------------- generic fixes verified on Beta
def test_hvac_quantity_units_and_max_number_comparator():
    assert parse_quantity("500 tons at AHRI", "tons") == 500.0
    assert parse_quantity("520 RT nominal", "tons") == 520.0
    assert parse_quantity("0.55 kW/ton full load", "kW/ton") == 0.55
    assert parse_quantity("81 dBA at 1 meter", "dBA") == 81.0
    assert parse_quantity("79 dB(A) free field", "dBA") == 79.0
    assert parse_quantity("60 Hz", "Hz") == 60.0

    req = {"requirement_id": "REQ-EFF", "parameter_key": "eff", "label": "Efficiency", "comparator": "max_number", "required_value": 0.58, "unit": "kW/ton"}
    ok = evaluate_requirement(req, {"parameters": {"eff": {"value": 0.55, "unit": "kW/ton"}}})
    bad = evaluate_requirement(req, {"parameters": {"eff": {"value": 0.64, "unit": "kW/ton"}}})
    assert ok.is_compliant is True
    assert bad.is_compliant is False and "exceeds the maximum allowed 0.58 kW/ton" in (bad.reason or "")

    # Unknown unit in _numeric falls back instead of crashing
    custom_req = {"requirement_id": "REQ-C", "parameter_key": "x", "label": "X", "comparator": "max_number", "required_value": 10, "unit": "gpm"}
    assert evaluate_requirement(custom_req, {"parameters": {"x": {"value": "8.5", "unit": "gpm"}}}).is_compliant is True

    # bid_reader.interpret and disagreement.compare_bid treat max_number numerically
    assert interpret("0.55 kW/ton", "max_number", "kW/ton") == 0.55
    beta = ProjectContext.load("project-beta")
    pkg = beta.get_package("PKG-23-64-26")
    bid = beta.bids(pkg)[0]
    reqs = beta.requirements(pkg)
    assert compare_bid(beta, bid, bid, reqs) == []


# --------------------------------------------------------------------------- data & lint
def test_project_beta_is_discovered_and_lints_with_zero_issues():
    assert "project-beta" in all_project_ids(ROOT / "data" / "projects")
    issues = lint_by_id("project-beta")
    assert issues == [], "\n".join(str(i) for i in issues)


# --------------------------------------------------------------------------- 4 prompts adapted to Beta (deterministic)
def test_beta_chiller_buyout_awards_boreal_and_issues_one_po(tmp_path):
    svc = _svc(tmp_path)
    job = svc.create_job(BETA_PROMPTS["a"]["prompt"], project_id="project-beta")
    assert job["project_id"] == "project-beta"
    assert job["virtual_clock_date"] == "2027-04-01T08:00:00Z"
    assert job["planning"]["status"] == "PLANNED"

    run = svc.execute_job(job["job_id"])
    assert run["status"] == "WAITING_FOR_APPROVAL"

    detail = svc.get_job(job["job_id"])
    audits = next(s for s in detail["steps"] if s["tool_name"] == "spec_audit")["output"]["audits"]
    assert audits["BID-CTE-2027-01"]["overall_compliant"] is False   # Cascade fails 0.58 kW/ton limit
    assert audits["BID-BCW-2027-02"]["overall_compliant"] is True    # Boreal commercial gap priced
    assert audits["BID-KCC-2027-03"]["overall_compliant"] is True    # Kestrel fully compliant

    leveling = next(s for s in detail["steps"] if s["tool_name"] == "level_bids")["output"]
    by_vendor = {b["vendor_name"]: b for b in leveling["normalized_bids"]}
    assert by_vendor["Boreal Chiller Works"]["adjusted_total_usd"] == 1062000.0
    assert by_vendor["Boreal Chiller Works"]["variance_vs_budget_usd"] == -138000.0
    assert len(by_vendor["Boreal Chiller Works"]["scope_adjustments"]) == 2

    forecast = next(s for s in detail["steps"] if s["tool_name"] == "forecast_schedule")["output"]
    f_by_vendor = {e["vendor_name"]: e for e in forecast["vendor_evaluations"]}
    assert f_by_vendor["Boreal Chiller Works"]["total_float_remaining_days"] == 49
    assert f_by_vendor["Boreal Chiller Works"]["pessimistic_float_remaining_days"] == 28
    assert f_by_vendor["Kestrel Cooling Corp."]["total_float_remaining_days"] == 14
    assert f_by_vendor["Kestrel Cooling Corp."]["pessimistic_float_remaining_days"] < 0
    assert f_by_vendor["Kestrel Cooling Corp."]["breaches_must_finish_by_date"] is True

    card = svc.get_pending_approval(job["job_id"])
    assert card["action_type"] == "create_po"
    assert card["to_whom"]["name"] == "Boreal Chiller Works"
    assert card["cost_impact_usd"] == 1062000.0
    assert card["verifiable_citations"]

    _, res = _approve(svc, job["job_id"])
    assert res["job_status"] == "COMPLETED"
    pos = _rows(svc.db_path, "SELECT vendor_name, total_amount_usd FROM purchase_orders")
    assert pos == [("Boreal Chiller Works", 1062000.0)]


def test_beta_submittal_chase_enforces_strict_7_day_cutoff(tmp_path):
    svc = _svc(tmp_path)
    job = svc.create_job(BETA_PROMPTS["b"]["prompt"], project_id="project-beta")
    assert svc.execute_job(job["job_id"])["status"] == "WAITING_FOR_APPROVAL"

    detail = svc.get_job(job["job_id"])
    overdue = next(s for s in detail["steps"] if s["tool_name"] == "track_submittals")["output"]["overdue_items"]
    overdue_ids = {i["submittal_id"] for i in overdue}
    # SUB-23-004 is scheduled 2027-03-25 -> exactly 7 days at 2027-04-01 -> excluded
    assert overdue_ids == {"SUB-23-001", "SUB-23-003", "SUB-23-006", "SUB-23-008"}

    _, res = _approve(svc, job["job_id"])
    assert res["job_status"] == "COMPLETED"
    sent = _rows(svc.db_path, "SELECT to_address FROM outbox_messages WHERE status = 'SENT'")
    assert len(sent) == 4


def test_beta_rfi_tool_and_impossible_package(tmp_path):
    svc = _svc(tmp_path)
    # (c) deterministic planner honestly refuses RFI (needs LLM)
    rfi_job = svc.create_job(BETA_PROMPTS["c"]["prompt"], project_id="project-beta")
    assert rfi_job["status"] == "WAITING_HUMAN" and rfi_job["planning"]["status"] == "CANNOT_PLAN"

    # (d) unknown package escalates with nothing made up
    unk_job = svc.create_job(BETA_PROMPTS["d"]["prompt"], project_id="project-beta")
    assert unk_job["status"] == "WAITING_HUMAN" and unk_job["planning"]["status"] == "CANNOT_PLAN"
    assert "cooling tower" in svc.get_job(unk_job["job_id"])["open_escalations"][0]["blocker"].lower()
    assert _rows(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0

    # draft_rfi tool directly on Beta works and cites Boreal witness testing + spec 2.4
    beta = ProjectContext.load("project-beta")
    reg = get_registry()
    ctx = ToolContext(job_id="job-rfi-test", step_id="S1", project=beta, virtual_date="2027-04-01T08:00:00Z", db_path=svc.db_path)
    # Ensure job row exists for outbox FK
    svc.state_machine.create_job("job-rfi-test", "Draft RFI", "2027-04-01T08:00:00Z", project_id="project-beta")
    res = reg.invoke("draft_rfi", ctx, {"package_id": "PKG-23-64-26", "topic": "witness", "vendor": "Boreal Chiller Works"})
    sources = " | ".join(e["source"] for e in res.output["evidence"])
    assert "Boreal Chiller Works" in sources and "23 64 26" in sources


# --------------------------------------------------------------------------- Beta multi-day events
def test_beta_events_advance_from_beta_clock_and_switch_award_on_slip(tmp_path):
    svc = _svc(tmp_path)
    job = svc.create_job(BETA_PROMPTS["a"]["prompt"], project_id="project-beta")
    jid = job["job_id"]
    assert svc.execute_job(jid)["status"] == "WAITING_FOR_APPROVAL"
    first_card = svc.get_pending_approval(jid)
    assert first_card["to_whom"]["name"] == "Boreal Chiller Works"

    # Advance +4 days -> 2027-04-05 (must NOT jump back to 2027-02-xx!)
    adv1 = svc.advance_time(days=4, job_id=jid)
    assert adv1["previous_virtual_time"] == "2027-04-01T08:00:00Z"
    assert adv1["current_virtual_time"] == "2027-04-05T08:00:00Z"
    assert [e["event_id"] for e in adv1["dequeued_events"]] == ["EVT-BETA-001"]

    # Advance +2 days -> 2027-04-07: EVT-BETA-002 (Boreal slips 32->40w -> -7d float) switches award to Kestrel!
    adv2 = svc.advance_time(days=2, job_id=jid)
    assert adv2["current_virtual_time"] == "2027-04-07T08:00:00Z"
    assert [e["event_id"] for e in adv2["dequeued_events"]] == ["EVT-BETA-002"]
    second_card = svc.get_pending_approval(jid)
    assert second_card is not None and second_card["approval_id"] != first_card["approval_id"]
    assert second_card["to_whom"]["name"] == "Kestrel Cooling Corp."
    assert second_card["cost_impact_usd"] == 1095000.0

    # Advance +5 days -> 2027-04-12: price change (003), PM OOO reroute to Hannah Lindholm (004), prompt injection quarantined (005)
    adv3 = svc.advance_time(days=5, job_id=jid)
    ids = [e["event_id"] for e in adv3["dequeued_events"]]
    assert ids == ["EVT-BETA-003", "EVT-BETA-004", "EVT-BETA-005"]
    audit_types = {r[0] for r in _rows(svc.db_path, "SELECT event_type FROM action_audit_log WHERE job_id = ?", jid)}
    assert "SUSPECTED_PROMPT_INJECTION" in audit_types
    assert "APPROVAL_REROUTED" in audit_types


# --------------------------------------------------------------------------- API + UI project-beta endpoints
@pytest.mark.asyncio
async def test_api_exposes_project_beta_documents_prompts_and_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(api_server, "service", AmberService(db_path=str(tmp_path / "api_beta.db"), force_offline=True))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        projects = (await client.get("/api/v1/projects")).json()["data"]
        assert any(p["project_id"] == "project-beta" for p in projects)

        prompts = (await client.get("/api/v1/projects/project-beta/prompts")).json()["data"]
        assert len(prompts) == 4 and "chiller" in prompts[0]["prompt"].lower()

        docs = (await client.get("/api/v1/projects/project-beta/documents")).json()["data"]
        assert len(docs) == 5

        src = await client.get(
            "/api/v1/projects/project-beta/documents/DOC-CSI-236426-REV1",
            params={"locator": "2.2/p2", "quote": "Full-load power input shall not exceed 0.58 kW/ton"},
        )
        assert src.status_code == 200
        assert src.json()["data"]["quote_found"] is True

        created = await client.post("/api/v1/jobs", json={"prompt": prompts[0]["prompt"], "project_id": "project-beta"})
        assert created.status_code in (200, 201, 202)
        jid = created.json()["data"]["job_id"]
        executed = await client.post(f"/api/v1/jobs/{jid}/execute")
        assert executed.status_code == 200 and executed.json()["data"]["status"] == "WAITING_FOR_APPROVAL"
        card = (await client.get(f"/api/v1/jobs/{jid}/approvals/pending")).json()["data"]
        assert card["to_whom"]["name"] == "Boreal Chiller Works" and card["cost_impact_usd"] == 1062000.0
