"""Questions about the project's documents, and jobs that must stop short of an order or an e-mail when none was asked for.

`search_documents` is how the agent takes a job it has no specialised tool for: it looks in every document type and quotes what it
finds, and it says so when the documents do not mention something. These tests run on both sample projects with no model.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from flow_helpers import make_job, q, statuses, tool_output

from amber.conductor.llm_planner import Planner
from amber.data.project_store import ProjectContext
from amber.data.search import query_terms, search, tokens
from llm_fakes import NoLLM

ALPHA = ProjectContext.load("project-alpha")
BETA = ProjectContext.load("project-beta")


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        yield os.path.join(tmp, "ds.db")


# ---- the search itself --------------------------------------------------------------------------------------------------

def test_numbers_and_units_meet_however_they_are_written():
    assert tokens("480V") == tokens("480 V") == ["480", "v"]
    assert query_terms("What is the float on the switchgear delivery?") == ["float", "switchgear", "delivery"]


@pytest.mark.parametrize("project", [ALPHA, BETA], ids=["alpha", "beta"])
@pytest.mark.parametrize("question", [
    "seismic anchorage", "which bids exclude prepaid freight", "warranty months", "interrupting capacity of the breakers",
    "float on the delivery", "e-mail about a price change", "submittal status", "payment terms"])
def test_every_passage_returned_is_a_verified_quote_of_the_document(project, question):
    res = search(project, question, "2030-01-01T00:00:00Z", limit=15)      # a date by which every e-mail has arrived
    assert res.hits, question
    for h in res.hits:
        span = project.cite(h["document_id"], h["snippet"], locator=h["locator"], page=h["page"], section_code=h["section"], title=h["document_title"])
        assert span.verified, (question, h)


def test_the_best_passage_is_the_one_that_answers():
    top = search(ALPHA, "short circuit interrupting capacity", ALPHA.baseline_date + "T23:00:00Z", limit=1).hits[0]
    assert top["document_type"] == "spec" and "interrupting capacity" in top["snippet"].lower()
    freight = search(ALPHA, "which bids exclude prepaid freight", ALPHA.baseline_date + "T23:00:00Z", limit=3).hits[0]
    assert "prepaid freight" in freight["snippet"].lower() and "Brightline" in freight["context"]


def test_a_topic_the_project_does_not_have_is_not_made_up():
    res = search(BETA, "generator package", BETA.baseline_date + "T23:00:00Z")
    assert res.hits == [] and res.unmatched == ["generator"]


def test_a_word_that_exists_nowhere_is_reported_next_to_the_passages_that_do_exist():
    res = search(ALPHA, "seismic outriggers", ALPHA.baseline_date + "T23:00:00Z")
    assert res.unmatched == ["outriggers"] and res.hits and all("seismic" in h["matched_terms"] for h in res.hits)


def test_words_that_mean_the_same_find_each_other():
    res = search(ALPHA, "seismic bracing", ALPHA.baseline_date + "T23:00:00Z")
    assert res.unmatched == [] and any("anchorage" in h["snippet"].lower() for h in res.hits)


def test_mail_that_has_not_arrived_yet_is_not_searched():
    early = search(ALPHA, "price", ALPHA.baseline_date + "T00:00:00Z", limit=15)
    late = search(ALPHA, "price", "2030-01-01T00:00:00Z", limit=15)
    assert {h["locator"] for h in early.hits if h["document_type"] == "mailbox"} <= {h["locator"] for h in late.hits if h["document_type"] == "mailbox"}


# ---- jobs without a template ----------------------------------------------------------------------------------------------

def test_a_question_about_the_documents_is_planned_and_answered_with_quotes(db):
    cond = make_job(db, "Which bids mention prepaid freight?")
    run = cond.run_until_blocked("JOB-1")
    assert run.job_status == "COMPLETED"
    out = tool_output(cond, "search_documents")
    assert out["hit_count"] >= 1 and any("prepaid freight" in h["snippet"].lower() for h in out["hits"])
    step = next(s for s in cond.steps("JOB-1") if s.tool == "search_documents")
    assert step.confidence is not None and step.confidence >= 0.75
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0 and q(db, "SELECT COUNT(*) FROM outbox_messages")[0][0] == 0


def test_a_question_the_documents_cannot_answer_is_stopped_at_planning_with_the_reason():
    out = Planner.plan("Which bids mention the generator?", project=BETA, llm=NoLLM())
    assert out.status == "CANNOT_PLAN" and out.plan is None
    assert "generator" in out.reason.lower() and out.needed[0].question and out.needed[0].suggested_actions


def test_the_tool_itself_asks_when_a_model_planned_a_search_that_finds_nothing(db):
    """A model can plan a search the template would have refused; the step then ends with a question, not an invented answer."""
    from amber.conductor.loop import Conductor
    from amber.conductor.plan_models import PlannerResponse
    from amber.conductor.plan_validation import validate_plan
    from amber.core.db import init_db
    from amber.core.state_machine import JobStateMachine
    from amber.tools.registry import get_registry

    init_db(db)
    resp = PlannerResponse.model_validate({"goal_summary": "g", "steps": [
        {"step_id": "S1", "title": "search", "tool": "search_documents", "inputs": {"query": "generator"}, "depends_on": [], "why": "w"}]})
    plan, errors = validate_plan(resp, get_registry(), source="llm")
    assert plan is not None, errors
    JobStateMachine(db_path=db).create_job("JOB-1", "Which bids mention the generator?", f"{BETA.baseline_date}T08:00:00Z", "project-beta")
    cond = Conductor(db_path=db, llm=NoLLM(), sleep=lambda s: None)
    cond.start("JOB-1", plan)
    assert cond.run_until_blocked("JOB-1").job_status == "WAITING_HUMAN"
    row = q(db, "SELECT escalation_type, blocker FROM escalations WHERE job_id = 'JOB-1'")[0]
    assert row[0] == "MISSING_CONTEXT" and "generator" in row[1]


@pytest.mark.parametrize("prompt", [
    "When should we order the switchgear?",
    "Level the bids for the switchgear package",
    "Compare the switchgear bids, but do not order anything",
])
def test_a_request_that_does_not_ask_for_an_order_never_reaches_a_purchase_order(db, prompt):
    cond = make_job(db, prompt)
    tools = [s.tool for s in cond.steps("JOB-1")]
    assert "create_po" not in tools and "draft_po" not in tools and "approval_gate" not in tools
    run = cond.run_until_blocked("JOB-1")
    assert run.job_status == "COMPLETED" and run.pending_approval_id is None
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0 and q(db, "SELECT COUNT(*) FROM human_approvals")[0][0] == 0


def test_a_question_about_late_submittals_does_not_draft_or_send_e_mail(db):
    cond = make_job(db, "Which submittals are late?")
    tools = [s.tool for s in cond.steps("JOB-1")]
    assert "send_email" not in tools and "draft_chase_emails" not in tools and "track_submittals" in tools
    assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
    assert q(db, "SELECT COUNT(*) FROM outbox_messages")[0][0] == 0


def test_asking_for_the_order_still_plans_the_order():
    out = Planner.plan("Get the 480 V switchgear package ordered by 2027-03-15 within budget $425k", project=ALPHA, llm=NoLLM())
    assert {s.tool for s in out.plan.steps} >= {"draft_po", "approval_gate", "create_po"} and out.plan.template == "buyout"
    out = Planner.plan("Chase every submittal more than a week late", project=ALPHA, llm=NoLLM())
    assert "send_email" in {s.tool for s in out.plan.steps} and out.plan.template == "submittal_chase"


def test_a_job_nothing_can_do_still_says_so():
    out = Planner.plan("Update the 3-week lookahead schedule and send it to the crew", project=ALPHA, llm=NoLLM())
    assert out.status == "CANNOT_PLAN" and out.needed
