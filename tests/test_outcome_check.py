"""A job must not say COMPLETED when it did not do what was asked.

Three layers are tested: the request is read correctly (which outside-world actions it asks for), a plan that leaves the action out is
turned away before anything runs, and a job that still ends without the action is reported as not done, not as completed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from pathlib import Path

import pytest
import yaml

from flow_helpers import make_job, q
from llm_fakes import FakeLLM, NoLLM, fixture

from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor
from amber.conductor.outcome_check import missing_from_plan, requested_actions, unmet_outcomes
from amber.conductor.plan_models import PlannerResponse
from amber.conductor.plan_validation import check_request_values, validate_plan
from amber.core.db import init_db
from amber.core.state_machine import JobStateMachine
from amber.data.project_store import ProjectContext
from amber.tools.registry import get_registry
from tests.alpha_data import ALPHA, PROMPT_PROCUREMENT

ROOT = Path(__file__).resolve().parents[1]


def keys(prompt: str):
    return [a.key for a in requested_actions(prompt)]


# ---- 1. reading the request ---------------------------------------------------------------------------------------------

def _scenarios():
    data = yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8"))
    return data.get("scenarios", data) if isinstance(data, dict) else data


@pytest.mark.parametrize("scenario", _scenarios(), ids=lambda s: s["id"])
def test_every_evaluation_prompt_is_read_as_the_action_it_asks_for(scenario):
    sid = scenario["id"]
    expected = ["rfi"] if "rfi" in sid else ["chase"] if ("chase" in sid or "plus_3d" in sid) else ["order"]
    assert keys(scenario["prompt"]) == expected, scenario["prompt"]


@pytest.mark.parametrize("prompt", [
    "Which submittals are late?",
    "When should we order the switchgear?",
    "What is the order-by date for the chiller package?",
    "Compare the switchgear bids and recommend one, but do not order it",
    "Only draft the chase e-mails, do not send them",
    "Draft an RFI to the Engineer of Record about the seismic gap",
    "Remind me which submittals are late",
    "Review the three bids before we order anything",
    "Summarise the specification for the switchgear",
    "Who should we chase first?",
    "",
])
def test_requests_that_do_not_ask_for_an_outside_action_are_left_alone(prompt):
    assert keys(prompt) == [], prompt


@pytest.mark.parametrize("prompt, expected", [
    ("Can you order the switchgear by March?", ["order"]),
    ("Please buy the chillers within $1.2m", ["order"]),
    ("Issue a purchase order to the winning bidder", ["order"]),
    ("Get the generator package purchased by 2027-04-01", ["order"]),
    ("Send an e-mail to every late vendor", ["chase"]),
    ("Nudge the vendors that have not replied", ["chase"]),
    ("Send the RFI to the engineer", ["rfi"]),
])
def test_requests_that_do_ask_for_one(prompt, expected):
    assert keys(prompt) == expected, prompt


# ---- 2. a plan that leaves the action out is turned away ------------------------------------------------------------------

def _resp(*tools):
    steps = [{"step_id": f"S{i + 1}", "title": t, "tool": t, "inputs": {}, "depends_on": [], "why": "w"} for i, t in enumerate(tools)]
    return PlannerResponse.model_validate({"goal_summary": "g", "steps": steps})


def test_a_buyout_plan_without_create_po_is_reported():
    errs = missing_from_plan("Order the switchgear package", ["find_package", "level_bids", "report"])
    assert len(errs) == 1 and "create_po" in errs[0] and "cannot_plan" in errs[0]
    assert missing_from_plan("Order the switchgear package", ["find_package", "create_po", "report"]) == []


def test_the_validator_feeds_the_message_back_to_the_model():
    errs = check_request_values("Order the switchgear package", _resp("find_package", "level_bids", "report"))
    assert any("create_po" in e for e in errs)


def test_a_plan_that_stops_to_ask_the_person_may_leave_the_action_out():
    resp = PlannerResponse.model_validate({"goal_summary": "g", "steps": [
        {"step_id": "S1", "title": "t", "tool": "find_package", "inputs": {}, "depends_on": [], "why": "w"}],
        "missing_context": [{"what": "order-by date", "why": "w", "question": "q", "suggested_actions": []}]})
    assert check_request_values("Order the switchgear package", resp) == []


def test_the_chase_rule_is_not_reported_twice():
    errs = check_request_values("Chase every late submittal", _resp("track_submittals", "draft_chase_emails", "report"))
    assert len([e for e in errs if "send_email" in e]) == 1


def _analysis_only_plan():
    data = fixture("plan_switchgear_ok")
    data["steps"] = [s for s in data["steps"] if s["tool"] not in ("create_po", "draft_po")]
    return data


def test_a_weak_model_that_leaves_out_the_order_twice_falls_back_to_the_template_that_orders():
    llm = FakeLLM(_analysis_only_plan(), _analysis_only_plan())
    out = Planner.plan(PROMPT_PROCUREMENT, project=ALPHA, llm=llm, virtual_date="2027-02-01T09:00:00Z")
    assert out.status == "PLANNED" and out.source == "template"
    assert "create_po" in {s.tool for s in out.plan.steps}
    assert any("create_po" in n for n in out.notes), "the rejection reason is kept in the notes"
    assert "create_po" in llm.calls[1]["user"], "the second prompt told the model what it left out"


def test_a_model_that_corrects_itself_on_the_second_try_is_used():
    llm = FakeLLM(_analysis_only_plan(), "plan_switchgear_ok")
    out = Planner.plan(PROMPT_PROCUREMENT, project=ALPHA, llm=llm, virtual_date="2027-02-01T09:00:00Z")
    assert out.status == "PLANNED" and out.source == "llm" and len(llm.calls) == 2


# ---- 3. a job that still ends without the action is not "completed" -----------------------------------------------------------

@pytest.fixture
def db():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        yield os.path.join(tmp, "oc.db")


def _job_without_the_order(db: str) -> Conductor:
    """Plans a buyout the way a weak model might: every analysis step, no purchase step (bypassing the plan check on purpose)."""
    init_db(db)
    resp = PlannerResponse.model_validate(_analysis_only_plan())
    plan, errors = validate_plan(resp, get_registry(), source="llm")
    assert plan is not None, errors
    JobStateMachine(db_path=db).create_job("JOB-1", PROMPT_PROCUREMENT, f"{ALPHA.baseline_date}T08:00:00Z", "project-alpha")
    cond = Conductor(db_path=db, llm=NoLLM(), sleep=lambda s: None)
    cond.start("JOB-1", plan)
    return cond


def test_a_job_that_never_ordered_does_not_report_completed(db):
    cond = _job_without_the_order(db)
    run = cond.run_until_blocked("JOB-1")
    assert run.job_status == "FAILED", "every step ran, but the order the person asked for was never placed"
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
    audit = q(db, "SELECT event_data FROM action_audit_log WHERE event_type = 'JOB_FAILED'")
    assert audit and "purchase order" in json.loads(audit[0][0])["unmet_outcomes"][0]
    report = next(s for s in cond.steps("JOB-1") if s.tool == "report")
    assert report.output["not_done"] and "purchase order" in report.output["not_done"][0]
    assert report.output["headline"].startswith("NOT DONE:")
    assert report.output["overall_confidence"] == 0.0


def test_a_job_that_did_everything_completes_with_no_gap(db):
    cond = make_job(db, PROMPT_PROCUREMENT)
    run = cond.run_until_blocked("JOB-1")
    cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
    done = cond.run_until_blocked("JOB-1")
    assert done.job_status == "COMPLETED"
    report = next(s for s in cond.steps("JOB-1") if s.tool == "report")
    assert report.output["not_done"] == [] and not report.output["headline"].startswith("NOT DONE")
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1


def test_a_person_saying_no_is_a_decision_not_a_gap(db):
    cond = make_job(db, PROMPT_PROCUREMENT)
    run = cond.run_until_blocked("JOB-1")
    cond.approve("JOB-1", run.pending_approval_id, "REJECT", "Priya Raman", "too expensive")
    done = cond.run_until_blocked("JOB-1")
    assert done.job_status == "COMPLETED"
    report = next(s for s in cond.steps("JOB-1") if s.tool == "report")
    assert report.output["not_done"] == []
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
    # the report says out loud that a person said no and that nothing was ordered: "Done" alone would read as if it had been
    assert len(report.output["declined"]) == 1
    assert report.output["declined"][0].startswith("The purchase order was declined by Priya Raman")
    assert "declined by Priya Raman" in report.output["declined"][0] and "too expensive" in report.output["declined"][0]
    assert "Nothing was done" in report.output["declined"][0]
    assert report.output["headline"].startswith("DECLINED BY A PERSON:")


def test_an_approved_job_has_nothing_declined(db):
    cond = make_job(db, PROMPT_PROCUREMENT)
    run = cond.run_until_blocked("JOB-1")
    cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
    cond.run_until_blocked("JOB-1")
    report = next(s for s in cond.steps("JOB-1") if s.tool == "report")
    assert report.output["declined"] == [] and not report.output["headline"].startswith("DECLINED")


def test_nothing_to_send_because_nothing_is_late_is_a_result_not_a_gap(db):
    cond = make_job(db, "Chase every submittal more than 90 days late")
    assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
    assert unmet_outcomes("Chase every submittal more than 90 days late", [("send_email", "SKIPPED", "nothing to do: there is nothing to feed 'message_ids'")]) == []


def test_a_job_re_planned_on_purpose_may_end_without_the_original_action_and_says_so(db):
    cond = _job_without_the_order(db)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE jobs SET replan_count = 1")
    conn.commit()
    conn.close()
    assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
    report = next(s for s in cond.steps("JOB-1") if s.tool == "report")
    assert report.output["headline"].startswith("RE-PLANNED, NOT DONE:") and report.output["not_done"]
    audit = q(db, "SELECT event_data FROM action_audit_log WHERE event_type = 'JOB_COMPLETED'")
    assert json.loads(audit[0][0])["unmet_after_replan"], "the gap is still recorded in the log"


def test_unmet_outcomes_in_isolation():
    steps = [("find_package", "COMPLETED", None), ("create_po", "SKIPPED", "skipped because S5 did not complete"), ("report", "COMPLETED", None)]
    assert "did not complete" in unmet_outcomes("Order the switchgear", steps)[0]
    assert unmet_outcomes("Order the switchgear", steps[:1] + steps[2:])[0].startswith("The plan never included")
    assert unmet_outcomes("Order the switchgear", [("create_po", "COMPLETED", None)]) == []
    assert unmet_outcomes("Order the switchgear", [("create_po", "SKIPPED", "approval rejected by Priya Raman: no")]) == []
    assert unmet_outcomes("Order the switchgear", [("create_po", "PENDING", None)], final=False) == []
    assert unmet_outcomes("Which bids are compliant?", steps[:1]) == []
