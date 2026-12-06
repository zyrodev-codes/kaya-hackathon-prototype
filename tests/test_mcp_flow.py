"""The MCP route end to end, in process: plan, run to the gate, read the card, refusal without the code, approval with it."""

from __future__ import annotations

import json
import sqlite3

import pytest

from amber.core.service import get_amber_service
from amber.mcp.server import (
    amber_approve_action,
    amber_execute_step,
    amber_get_approval_card,
    amber_get_job_status,
    amber_list_escalations,
    amber_list_tools,
    amber_plan_job,
)
from tests.project_oracle import load_oracle


def run_to_the_gate(prompt: str, project_id: str) -> str:
    job_id = amber_plan_job(prompt=prompt, project_id=project_id)["job"]["job_id"]
    for _ in range(20):
        amber_execute_step(job_id=job_id)
        if amber_get_job_status(job_id=job_id)["job"]["status"] in ("WAITING_FOR_APPROVAL", "WAITING_HUMAN", "COMPLETED", "FAILED"):
            break
    return job_id


def purchase_orders(job_id: str) -> int:
    conn = sqlite3.connect(get_amber_service().db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM purchase_orders WHERE job_id = ?", (job_id,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("project_id", ["project-alpha", "project-beta"])
def test_plan_run_to_the_gate_read_card_refuse_without_code_then_approve(project_id):
    oracle = load_oracle(project_id)
    job_id = run_to_the_gate(oracle.buyout_prompt, project_id)
    job = amber_get_job_status(job_id=job_id)["job"]
    assert job["status"] == "WAITING_FOR_APPROVAL" and job["active_approval_id"]

    card = amber_get_approval_card(job_id=job_id)
    assert card["success"] is True and card["data"]["approval_id"] == job["active_approval_id"]
    assert card["data"]["action_type"] == "create_po"
    assert card["data"]["cost_impact_usd"] == pytest.approx(oracle.leveled_total(oracle.expected_winner_bid_id()))
    assert card["data"]["sources"], "the card carries its sources"

    person_code = get_amber_service().get_pending_approval(job_id, include_code=True)["human_code"]   # what the person reads in the workstation
    assert person_code not in json.dumps(card), "the code is never part of what an AI client can read"
    assert "human_code" not in card["data"]

    refused = amber_approve_action(job_id=job_id, approval_id=card["data"]["approval_id"], decision="APPROVE", decided_by="assistant")
    assert refused["success"] is False and purchase_orders(job_id) == 0

    done = amber_approve_action(job_id=job_id, approval_id=card["data"]["approval_id"], decision="APPROVE", human_code=person_code, decided_by="Test Person via assistant")
    assert done["success"] is True
    assert amber_get_job_status(job_id=job_id)["job"]["status"] == "COMPLETED"
    assert purchase_orders(job_id) == 1
    assert amber_get_approval_card(job_id=job_id)["data"] is None, "nothing is waiting any more"


def test_card_is_empty_when_no_approval_is_waiting():
    job_id = amber_plan_job(prompt=load_oracle("project-alpha").buyout_prompt, project_id="project-alpha")["job"]["job_id"]
    card = amber_get_approval_card(job_id=job_id)
    assert card["success"] is True and card["data"] is None


def test_card_for_an_unknown_job_is_a_clean_error_not_a_crash():
    card = amber_get_approval_card(job_id="no-such-job")
    assert card["success"] is False or card["data"] is None


def test_an_impossible_request_ends_with_a_question_a_client_can_read():
    job_id = run_to_the_gate("Order the generator package by next Friday", "project-alpha")
    assert amber_get_job_status(job_id=job_id)["job"]["status"] == "WAITING_HUMAN"
    out = amber_list_escalations(job_id=job_id)
    assert out["success"] is True and out["data"], "an open question is listed"
    assert out["data"][0]["options"], "with options the person or client can pick"
    assert purchase_orders(job_id) == 0


def test_tool_list_names_the_safety_tier_of_every_tool():
    out = amber_list_tools()
    listed = (out.get("data") or out)["tools"]
    assert len(listed) >= 20 and all(t["tier"] in (1, 2, 3) for t in listed)
    assert any(t["tier"] == 3 for t in listed), "the actions that need a person are marked"
