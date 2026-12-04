"""Execution_Plan 2.6: the four demo prompts behave as written in scripts/demo_prompts.json, in both modes.

Deterministic mode = no LLM configured (templates, honest CANNOT_PLAN). LLM mode = planner replies replayed from
tests/fixtures/llm (hand-written until the first live Gemini run caches real ones; see that folder's README).
"""

import json
import sqlite3
from pathlib import Path

import pytest

from amber.core.service import AmberService
from llm_fakes import FakeLLM

DEMO = json.loads((Path(__file__).resolve().parents[1] / "scripts" / "demo_prompts.json").read_text(encoding="utf-8"))
PROMPTS = {p["id"]: p for p in DEMO["prompts"]}


def rows(db, sql, *params):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def service(tmp_path, *fixtures):
    svc = AmberService(db_path=str(tmp_path / "demo.db"), force_offline=not fixtures)
    if fixtures:
        svc.llm = FakeLLM(*fixtures)
        svc.conductor._llm = svc.llm
    return svc


def approve(svc, job_id, who="Priya Raman"):
    card = svc.get_pending_approval(job_id)
    assert card is not None, "expected a pending approval"
    return card, svc.approve_action(job_id=job_id, approval_token=card["approval_token"], user_id=who, decision_reason="Demo approval")


def test_the_demo_file_has_the_four_prompts():
    assert set(PROMPTS) == {"a", "b", "c", "d"} and all(p["prompt"] for p in PROMPTS.values())


# ----------------------------------------------------------------------------------------------- (a) switchgear buyout
@pytest.mark.parametrize("llm_fixture", [None, "plan_switchgear_ok"])
def test_a_switchgear_buyout_runs_to_the_gate_then_issues_exactly_one_po(tmp_path, llm_fixture):
    svc = service(tmp_path, *([llm_fixture] if llm_fixture else []))
    job = svc.create_job(PROMPTS["a"]["prompt"])
    expect = PROMPTS["a"]["expect"]["llm" if llm_fixture else "deterministic"]
    assert job["planning"]["status"] == expect["planning"] and job["planning"]["source"] == expect["source"]

    run = svc.execute_job(job["job_id"])
    assert run["status"] == expect["stops_at"]
    assert rows(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0           # nothing issued before approval
    card = svc.get_pending_approval(job["job_id"])
    assert card["action_type"] == expect["pending_action"]
    assert card["verifiable_citations"], "the approval card must show its sources"

    audits = next(s for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] == "spec_audit")["output"]["audits"]
    flagged = [a["vendor_name"] for a in audits.values() if not a["overall_compliant"]]
    assert PROMPTS["a"]["expect"]["deterministic"]["flags_non_compliant_bid"] in flagged

    _, result = approve(svc, job["job_id"])
    assert result["job_status"] == "COMPLETED"
    assert rows(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1
    assert rows(svc.db_path, "SELECT vendor_name FROM purchase_orders")[0][0] == PROMPTS["a"]["expect"]["deterministic"]["awarded_vendor"]
    report = next(s for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] == "report")
    assert report["status"] == "COMPLETED" and report["output"]


# ----------------------------------------------------------------------------------------------- (b) submittal chase
@pytest.mark.parametrize("llm_fixture", [None, "plan_submittal_chase_ok"])
def test_b_submittal_chase_sends_each_chase_email_exactly_once_and_only_after_approval(tmp_path, llm_fixture):
    svc = service(tmp_path, *([llm_fixture] if llm_fixture else []))
    job = svc.create_job(PROMPTS["b"]["prompt"])
    expect = PROMPTS["b"]["expect"]["llm" if llm_fixture else "deterministic"]
    assert job["planning"]["status"] == expect["planning"] and job["planning"]["source"] == expect["source"]

    assert svc.execute_job(job["job_id"])["status"] == expect["stops_at"]
    assert svc.get_pending_approval(job["job_id"])["action_type"] == expect["pending_action"]
    drafts = rows(svc.db_path, "SELECT message_id, to_address FROM outbox_messages WHERE status = 'DRAFT'")
    overdue = next(s for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] == "track_submittals")["output"]["overdue_items"]
    assert len(drafts) == len({i["vendor_contact_email"] for i in overdue}) < len(overdue)   # one email per vendor, not per submittal
    assert rows(svc.db_path, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'")[0][0] == 0

    risk = next(s for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] == "assess_submittal_risk")["output"]
    assert risk, "schedule risk must be reported"

    _, result = approve(svc, job["job_id"])
    assert result["job_status"] == "COMPLETED"
    sent = [r[0] for r in rows(svc.db_path, "SELECT message_id FROM outbox_messages WHERE status = 'SENT'")]
    assert sorted(sent) == sorted(r[0] for r in drafts) and len(set(sent)) == len(sent)     # every draft sent, none twice
    assert rows(svc.db_path, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'DRAFT'")[0][0] == 0


# ----------------------------------------------------------------------------------------------- (c) RFI
def test_c_rfi_without_an_llm_is_explained_not_failed(tmp_path):
    svc = service(tmp_path)
    job = svc.create_job(PROMPTS["c"]["prompt"])
    assert job["status"] == "WAITING_HUMAN" and job["planning"]["status"] == "CANNOT_PLAN"
    assert "RFI" in job["planning"]["reason"] and "llm" in json.dumps(job["planning"]["needed"]).lower()
    assert svc.get_job(job["job_id"])["steps"] == []


def test_c_rfi_with_an_llm_cites_the_exclusion_and_the_clause_and_waits_to_send(tmp_path):
    svc = service(tmp_path, "plan_rfi_ok")
    job = svc.create_job(PROMPTS["c"]["prompt"])
    expect = PROMPTS["c"]["expect"]["llm"]
    assert job["planning"]["status"] == "PLANNED" and job["planning"]["source"] == "llm"
    assert [s["tool_name"] for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] in expect["tools"]] == expect["tools"]

    assert svc.execute_job(job["job_id"])["status"] == "WAITING_FOR_APPROVAL"
    assert svc.get_pending_approval(job["job_id"])["action_type"] == "send_rfi"
    draft = next(s for s in svc.get_job(job["job_id"])["steps"] if s["tool_name"] == "draft_rfi")["output"]
    sources = " | ".join(e["source"] for e in draft["evidence"])
    assert "Brightline Energy proposal" in sources and "Low-Voltage Switchgear" in sources       # bid exclusion + spec clause
    assert all(e["quote"] for e in draft["evidence"])
    assert rows(svc.db_path, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'")[0][0] == 0

    _, result = approve(svc, job["job_id"])
    assert result["job_status"] == "COMPLETED"
    assert rows(svc.db_path, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'")[0][0] == 1


# ----------------------------------------------------------------------------------------------- (d) no such package
@pytest.mark.parametrize("llm_fixture", [None, "plan_generator_cannot_plan"])
def test_d_unknown_package_waits_for_a_human_and_makes_nothing_up(tmp_path, llm_fixture):
    svc = service(tmp_path, *([llm_fixture] if llm_fixture else []))
    job = svc.create_job(PROMPTS["d"]["prompt"])
    assert job["status"] == "WAITING_HUMAN" and job["planning"]["status"] == "CANNOT_PLAN"
    detail = svc.get_job(job["job_id"])
    assert detail["steps"] == [] and detail["open_escalations"][0]["type"] in ("MISSING_CONTEXT", "CANNOT_PLAN")
    assert "generator" in detail["open_escalations"][0]["blocker"].lower()
    for table in ("outbox_messages", "purchase_orders", "project_artifacts", "human_approvals"):
        assert rows(svc.db_path, f"SELECT COUNT(*) FROM {table}")[0][0] == 0, table


# ----------------------------------------------------------------------------------------------- real model responses
@pytest.mark.parametrize("pid", ["a", "b", "c", "d"])
def test_real_gemini_plans_recorded_on_2026_12_03_still_validate_and_behave(tmp_path, pid):
    """tests/fixtures/llm/live_plan_<id>.json are the planner replies recorded from a live Gemini run (not hand-written)."""
    svc = service(tmp_path, f"live_plan_{pid}")
    job = svc.create_job(PROMPTS[pid]["prompt"])
    if pid == "d":
        assert job["status"] == "WAITING_HUMAN" and job["planning"]["status"] == "CANNOT_PLAN"
        assert svc.get_job(job["job_id"])["steps"] == []
        return
    assert job["planning"]["status"] == "PLANNED" and job["planning"]["source"] == "llm"
    run = svc.execute_job(job["job_id"])
    assert run["status"] == "WAITING_FOR_APPROVAL"
    expected = {"a": "create_po", "b": "send_email", "c": "send_rfi"}[pid]
    assert svc.get_pending_approval(job["job_id"])["action_type"] == expected
