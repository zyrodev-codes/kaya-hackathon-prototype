"""The agent notices what is missing and asks, instead of inventing it.

Every case runs on a COPY of Project Alpha with one fact removed, so the tests prove behaviour on data, not on a script.
"""

import json
import shutil
import sqlite3

import pytest

from amber.core.service import AmberService
from amber.data.project_store import ProjectContext

PROMPT_OK = "Get the 480 V switchgear package ordered by 2027-03-15 within budget $425,000."


def _db(path, sql):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@pytest.fixture
def make_service(tmp_path, monkeypatch):
    """-> function(mutate_project_json=None) giving an offline AmberService on a private copy of Project Alpha."""
    alpha = ProjectContext.load("project-alpha").root

    def build(mutate=None):
        root = tmp_path / "projects"
        if not root.exists():
            shutil.copytree(alpha, root / "project-alpha")
        if mutate:
            pj = root / "project-alpha" / "project.json"
            data = json.loads(pj.read_text(encoding="utf-8"))
            mutate(data)
            pj.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setenv("AMBER_PROJECTS_DIR", str(root))
        return AmberService(db_path=str(tmp_path / "amber.db"), force_offline=True)

    return build


def _nothing_was_produced(db, *, analysis_ran=False):
    """No message drafted, no PO, no approval card; and, unless earlier read-only steps legitimately ran, no deliverable either."""
    tables = ("outbox_messages", "purchase_orders", "human_approvals") + (() if analysis_ran else ("project_artifacts",))
    for table in tables:
        assert _db(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 0, table


def test_chiller_request_waits_for_a_human_and_names_what_is_missing(make_service):
    svc = make_service()
    job = svc.create_job("Order the chiller package for Building B by 2027-06-01 within $1.2m")

    assert job["status"] == "WAITING_HUMAN"
    assert job["planning"]["status"] == "CANNOT_PLAN" and job["step_count"] == 0
    assert {n["key"] for n in job["planning"]["needed"]} == {"package", "bids", "spec"}
    # it says which package and which project, not a generic error
    text = json.dumps(job["planning"]["needed"])
    assert "chiller" in text and "project-alpha" in text

    detail = svc.get_job(job["job_id"])
    esc = detail["open_escalations"]
    assert len(esc) == 1 and esc[0]["type"] == "MISSING_CONTEXT"
    assert "chiller" in esc[0]["blocker"]
    assert detail["steps"] == []
    _nothing_was_produced(svc.db_path)


def test_the_escalation_carries_a_question_and_next_actions(make_service):
    svc = make_service()
    job = svc.create_job("Order the chiller package for Building B by 2027-06-01 within $1.2m")
    row = _db(svc.db_path, "SELECT question, options_json FROM escalations")[0]
    assert "chiller" in row[0] and row[0].endswith("?")
    options = json.loads(row[1])
    assert any("RFQ" in o for o in options) and any("Upload" in o or "Add the package" in o for o in options)
    assert job["job_id"]


def test_generator_request_also_stops_without_inventing_anything(make_service):
    svc = make_service()
    job = svc.create_job("Order the generator package by next Friday")
    assert job["status"] == "WAITING_HUMAN"
    _nothing_was_produced(svc.db_path)


def test_a_package_without_bids_blocks_before_any_step_runs(make_service):
    svc = make_service(lambda d: d["packages"][0].pop("bid_doc_id"))
    job = svc.create_job(PROMPT_OK)
    assert job["status"] == "WAITING_HUMAN" and job["step_count"] == 0
    assert [n["key"] for n in job["planning"]["needed"]] == ["bids:PKG-26-24-19"]
    assert "bids are missing" in job["planning"]["reason"]
    _nothing_was_produced(svc.db_path)


def test_a_package_without_a_specification_blocks_before_any_step_runs(make_service):
    svc = make_service(lambda d: d["packages"][0].pop("spec_doc_id"))
    job = svc.create_job(PROMPT_OK)
    assert job["status"] == "WAITING_HUMAN"
    assert [n["key"] for n in job["planning"]["needed"]] == ["spec:PKG-26-24-19"]
    _nothing_was_produced(svc.db_path)


def test_unknown_budget_stops_at_the_step_that_needs_it(make_service):
    """No budget in the prompt and none in the project record: the earlier steps may run, the budget is never invented."""
    svc = make_service(lambda d: d["packages"][0].pop("budget_usd"))
    job = svc.create_job("Get the 480 V switchgear package ordered by 2027-03-15.")
    assert job["status"] == "EXECUTING"
    run = svc.execute_job(job["job_id"])
    assert run["status"] == "WAITING_HUMAN"

    steps = {s["step_id"]: s["status"] for s in svc.get_job(job["job_id"])["steps"]}
    assert steps["S3"] == "WAITING_HUMAN"                                   # level_bids needs the budget
    assert all(steps[s] == "PENDING" for s in ("S4", "S5", "S6", "S7"))     # nothing downstream ran
    esc = svc.get_job(job["job_id"])["open_escalations"][0]
    assert esc["type"] == "MISSING_CONTEXT" and "No budget" in esc["blocker"]
    _nothing_was_produced(svc.db_path, analysis_ran=True)


def test_unknown_deadline_stops_at_the_forecast_step(make_service):
    svc = make_service(lambda d: d["packages"][0].pop("required_on_site_date"))
    job = svc.create_job(PROMPT_OK)
    svc.execute_job(job["job_id"])
    steps = {s["step_id"]: s["status"] for s in svc.get_job(job["job_id"])["steps"]}
    assert steps["S4"] == "WAITING_HUMAN" and steps["S5"] == "PENDING"
    assert "required on-site date" in svc.get_job(job["job_id"])["open_escalations"][0]["blocker"]
    _nothing_was_produced(svc.db_path, analysis_ran=True)


def test_a_complete_project_does_not_ask_anything(make_service):
    svc = make_service()
    job = svc.create_job(PROMPT_OK)
    run = svc.execute_job(job["job_id"])
    assert run["status"] == "WAITING_FOR_APPROVAL"          # stops only at the human approval gate
    assert svc.get_job(job["job_id"])["open_escalations"] == []


def test_the_question_offers_each_choice_once():
    """A person is shown the options of every missing item together: the same choice (such as drafting an RFQ) must not appear twice."""
    from amber.conductor.templates import missing_package_items

    items = missing_package_items(ProjectContext.load("project-alpha"), "turbine")
    offered = [a.strip().lower() for item in items for a in item.suggested_actions]
    rfq = [a for a in offered if "rfq" in a]
    assert len(rfq) == 1, rfq
    assert len(offered) == len(set(offered))

