"""Tool failure handling (Execution_Plan 4.3): transient failures are retried with backoff, then a person is asked with the error trail.

Failures are injected three ways: `AMBER_FAULTS="tool:n"`, the `TOOL_FAILURE` event, and `POST /api/v1/jobs/{id}/inject-failure`. No network.
The tool used in the examples is `level_bids` (it is part of the switchgear buy-out plan; `read_bids` is not).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from amber.core import faults
from amber.core.db import init_db
from amber.core.service import AmberService
from amber.tools.registry import PermanentToolError, TransientToolError
from flow_helpers import q

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"


@pytest.fixture()
def svc(tmp_path, monkeypatch) -> AmberService:
    monkeypatch.delenv("AMBER_FAULTS", raising=False)
    db = str(tmp_path / "failures.db")
    init_db(db)
    return AmberService(db_path=db, force_offline=True)


def new_job(svc: AmberService) -> str:
    return svc.create_job(prompt=BUYOUT, project_id="project-alpha")["job_id"]


def audit(svc: AmberService, job_id: str, event_type: str) -> List[Dict[str, Any]]:
    return [json.loads(r[0]) for r in q(svc.db_path, "SELECT event_data FROM action_audit_log WHERE job_id = ? AND event_type = ? ORDER BY log_id", job_id, event_type)]


def step_row(svc: AmberService, job_id: str, step_id: str):
    return q(svc.db_path, "SELECT status, retry_count, error_message FROM plan_steps WHERE job_id = ? AND step_id = ?", job_id, step_id)[0]


class TestEnvFaults:
    def test_two_failures_then_success_on_the_third_attempt(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:2")
        job_id = new_job(svc)
        res = svc.execute_job(job_id)
        assert res["status"] == "WAITING_FOR_APPROVAL", "the job went on to the approval after the retries"
        assert step_row(svc, job_id, "S3") == ("COMPLETED", 2, None)
        retries = audit(svc, job_id, "STEP_RETRY")
        assert [r["attempt"] for r in retries] == [1, 2] and all(r["step_id"] == "S3" for r in retries)
        assert [r["backoff_seconds"] for r in retries] == [0.5, 1.0] and {r["backoff_clock"] for r in retries} == {"virtual"}
        assert [d["attempt"] for d in audit(svc, job_id, "STEP_STARTED") if d["step_id"] == "S3"] == [1, 2, 3]
        assert len(audit(svc, job_id, "FAULT_INJECTED")) == 2
        # the failed attempts are calls too: each has a specialist_executions row with the error
        errors = q(svc.db_path, "SELECT output_payload FROM specialist_executions WHERE job_id = ? AND step_id = 'S3' AND output_payload LIKE '%injected failure%'", job_id)
        assert len(errors) == 2

    def test_the_backoff_is_virtual_no_real_sleep(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:2")
        slept: List[float] = []
        svc.conductor._sleep = slept.append
        svc.execute_job(new_job(svc))
        assert slept == []

    def test_five_failures_end_waiting_for_a_human_with_a_clear_message(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:5")
        job_id = new_job(svc)
        res = svc.execute_job(job_id)
        assert res["status"] == "WAITING_HUMAN"
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "WAITING_HUMAN"
        assert step_row(svc, job_id, "S3")[:2] == ("WAITING_HUMAN", 4), "tried 4 times: the first call and 3 retries"
        assert len(audit(svc, job_id, "STEP_RETRY")) == 3
        (esc,) = q(svc.db_path, "SELECT escalation_type, blocker, question, evidence_json, options_json FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)
        assert esc[0] == "TOOL_FAILURE" and "level_bids failed 4 times in a row" in esc[1] and "injected failure #4" in esc[1]
        assert "S3" in esc[2] and "What should I do?" in esc[2]
        trail = json.loads(esc[3])
        assert [t["attempt"] for t in trail] == [1, 2, 3, 4] and all("injected failure" in t["error"] for t in trail)
        assert [o.split(":")[0] for o in json.loads(esc[4])] == ["retry", "skip", "abort"]
        failed = audit(svc, job_id, "STEP_FAILED")
        assert failed[-1]["retries_exhausted"] is True and failed[-1]["attempts"] == 4 and failed[-1]["escalation_id"]
        assert len(audit(svc, job_id, "ESCALATION_RAISED")) == 1
        assert q(svc.db_path, "SELECT status FROM plan_steps WHERE job_id = ? AND step_id IN ('S4','S5')", job_id) == [("PENDING",), ("PENDING",)], "nothing after it ran"

    def test_answering_retry_runs_the_step_again_and_the_job_goes_on(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:5")
        job_id = new_job(svc)
        svc.execute_job(job_id)
        esc_id = q(svc.db_path, "SELECT escalation_id FROM escalations WHERE job_id = ?", job_id)[0][0]
        svc.conductor.answer_escalation(job_id, esc_id, {"decision": "retry"}, "Priya Raman")
        assert step_row(svc, job_id, "S3")[:2] == ("PENDING", 0)
        res = svc.execute_job(job_id)          # the 5th injected failure is used up by the first attempt, the second attempt works
        assert res["status"] == "WAITING_FOR_APPROVAL" and step_row(svc, job_id, "S3")[0] == "COMPLETED"
        assert len(audit(svc, job_id, "FAULT_INJECTED")) == 5, "no failure is injected twice, also not after the answer"

    def test_a_tool_failure_cannot_be_accepted_there_is_no_result(self, svc, monkeypatch):
        from amber.core.state_machine import StateMachineError

        monkeypatch.setenv("AMBER_FAULTS", "level_bids:5")
        job_id = new_job(svc)
        svc.execute_job(job_id)
        esc_id = q(svc.db_path, "SELECT escalation_id FROM escalations WHERE job_id = ?", job_id)[0][0]
        with pytest.raises(StateMachineError, match="no result to accept"):
            svc.conductor.answer_escalation(job_id, esc_id, {"decision": "accept"}, "Priya Raman")
        assert q(svc.db_path, "SELECT status FROM escalations WHERE escalation_id = ?", esc_id)[0][0] == "OPEN"

    def test_answering_abort_cancels_the_job(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:5")
        job_id = new_job(svc)
        svc.execute_job(job_id)
        esc_id = q(svc.db_path, "SELECT escalation_id FROM escalations WHERE job_id = ?", job_id)[0][0]
        svc.conductor.answer_escalation(job_id, esc_id, {"decision": "abort"}, "Priya Raman")
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "CANCELLED"
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0

    def test_a_wrong_setting_is_refused_loudly(self, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "level_bids:two")
        with pytest.raises(ValueError, match="tool:count"):
            faults.env_faults()

    def test_the_setting_applies_to_the_named_tool_only(self, svc, monkeypatch):
        monkeypatch.setenv("AMBER_FAULTS", "draft_po:1")
        job_id = new_job(svc)
        svc.execute_job(job_id)
        assert step_row(svc, job_id, "S3")[1] == 0 and step_row(svc, job_id, "S6")[:2] == ("COMPLETED", 1)


class TestToolFailureEvent:
    def test_the_event_arms_failures_that_the_next_calls_consume(self, svc, tmp_path, monkeypatch):
        import shutil

        from amber.data.project_store import projects_root

        root = tmp_path / "projects"
        shutil.copytree(projects_root() / "project-alpha", root / "project-alpha")
        path = root / "project-alpha" / "mailbox" / "mailbox.json"
        box = json.loads(path.read_text(encoding="utf-8"))
        box["simulated_future_events"].append(
            {"event_id": "EVT-TEST-FAULT", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "TOOL_FAILURE", "sender": "system@projectalpha.example.com",
             "subject": "Simulated tool failure", "payload": {"tool": "level_bids", "times": 2, "message_body": "level_bids is unavailable."}})
        path.write_text(json.dumps(box, indent=1), encoding="utf-8")
        monkeypatch.setenv("AMBER_PROJECTS_DIR", str(root))
        job_id = new_job(svc)
        svc.execute_job(job_id)
        svc.advance_time(days=2, job_id=job_id)             # the event arms 2 failures; the follow-up of EVT-MAIL-002 (day 4) is not yet due
        svc.advance_time(days=3, job_id=job_id)             # EVT-MAIL-002 adds steps, but level_bids is not one of them: the faults stay owed
        assert len(audit(svc, job_id, "FAULT_ARMED")) == 1 and len(audit(svc, job_id, "FAULT_INJECTED")) == 0
        # a bid change re-runs level_bids: with the price change of EVT-MAIL-005 the fault is hit on the new leveling step
        svc.advance_time(days=6, job_id=job_id)
        assert len(audit(svc, job_id, "FAULT_INJECTED")) == 2 and len(audit(svc, job_id, "STEP_RETRY")) == 2
        assert q(svc.db_path, "SELECT status FROM plan_steps WHERE job_id = ? AND step_id = 'E2-S2'", job_id)[0][0] == "COMPLETED"


class TestClassification:
    def test_transient_and_permanent_errors(self):
        from amber.conductor.loop import _is_transient

        assert _is_transient(TransientToolError("503")) and _is_transient(TimeoutError()) and _is_transient(ConnectionError())
        assert not _is_transient(PermanentToolError("missing data")) and not _is_transient(ValueError("bad input"))
