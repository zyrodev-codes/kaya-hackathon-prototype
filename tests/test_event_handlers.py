"""Event handlers: events from the simulated clock change the work. One test group per event type. No network.

The alpha project's own events are used where they exist (the vendor's advance draft, the Halcyon warning, the milestone notice). The
firm lead-time slip and the variance have no event in the alpha data, so those tests run on a temporary copy of the project whose mailbox has one.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from amber.core.db import get_db_connection, init_db
from amber.core.service import AmberService
from amber.data.project_store import ProjectContext, projects_root
from flow_helpers import q

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
CHASE = "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"

NORTHGATE_SLIP = {
    "event_id": "EVT-TEST-SLIP", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "SUPPLY_CHAIN_LEAD_TIME_SLIP",
    "sender": "dana.whitfield@northgate-power.example.com", "subject": "Production re-sequenced: new lead time",
    "payload": {"vendor": "Northgate Power Systems", "new_lead_time_weeks": 30,
                "message_body": "Marcus, our factory has re-sequenced production. The lead time for your switchgear lineup is now 30 weeks from approved submittal drawings."},
}
VARIANCE = {
    "event_id": "EVT-TEST-VAR", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "SUBMITTAL_VARIANCE_DISCOVERED",
    "sender": "system@projectalpha.example.com", "subject": "Variance found in SUB-26-001 shop drawings",
    "payload": {"submittal_id": "SUB-26-001", "vendor": "Northgate Power Systems",
                "variance": "The shop drawings show 65 kAIC breakers where the specification requires 100 kAIC.",
                "message_body": "Shop drawing review found 65 kAIC breakers where the specification requires 100 kAIC."},
}


@pytest.fixture()
def project_with(tmp_path, monkeypatch):
    """Factory: a copy of project-alpha whose mailbox also holds the given events, in effect for this test."""

    def make(*events: Dict[str, Any], edit_manifest: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        root = tmp_path / "projects"
        shutil.copytree(projects_root() / "project-alpha", root / "project-alpha")
        path = root / "project-alpha" / "mailbox" / "mailbox.json"
        box = json.loads(path.read_text(encoding="utf-8"))
        box["simulated_future_events"].extend(events)
        path.write_text(json.dumps(box, indent=1), encoding="utf-8")
        if edit_manifest is not None:
            manifest_path = root / "project-alpha" / "project.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            edit_manifest(manifest)
            manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        monkeypatch.setenv("AMBER_PROJECTS_DIR", str(root))

    return make


@pytest.fixture()
def svc(tmp_path) -> AmberService:
    db = str(tmp_path / "events.db")
    init_db(db)
    return AmberService(db_path=db, force_offline=True)


def start(svc: AmberService, prompt: str = BUYOUT, run: bool = True) -> str:
    job_id = svc.create_job(prompt=prompt, project_id="project-alpha")["job_id"]
    if run:
        svc.execute_job(job_id)
    return job_id


def steps(svc: AmberService, job_id: str) -> Dict[str, str]:
    return {r[0]: r[1] for r in q(svc.db_path, "SELECT step_id, status FROM plan_steps WHERE job_id = ? ORDER BY step_index", job_id)}


def audit(svc: AmberService, job_id: str, event_type: str) -> List[Dict[str, Any]]:
    return [json.loads(r[0]) for r in q(svc.db_path, "SELECT event_data FROM action_audit_log WHERE job_id = ? AND event_type = ? ORDER BY log_id", job_id, event_type)]


def approve_pending(svc: AmberService, job_id: str) -> None:
    approval_id, token = q(svc.db_path, "SELECT approval_id, approval_token FROM human_approvals WHERE job_id = ? AND status = 'PENDING'", job_id)[0]
    svc.conductor.approve(job_id, approval_id, "APPROVE", "Priya Raman", "ok", token)


def handled(result: Dict[str, Any], event_id: str) -> Dict[str, Any]:
    return next(h for h in result["handled_events"] if h["event_id"] == event_id)


# ------------------------------------------------------------------------------------------------ the general contract
class TestAdvanceTimeReportsWhatWasDone:
    def test_nothing_due_means_nothing_handled(self, svc):
        job_id = start(svc)
        res = svc.advance_time(days=1, job_id=job_id)
        assert res["handled_events"] == [] and res["re_evaluations_triggered"] == [] and res["follow_ups"] == {}

    def test_every_delivered_event_is_handled_and_logged_once(self, svc):
        job_id = start(svc)
        res = svc.advance_time(days=12, job_id=job_id)          # EVT-MAIL-001..007 are all due
        ids = ["EVT-MAIL-001", "EVT-MAIL-002", "EVT-MAIL-003", "EVT-MAIL-007", "EVT-MAIL-005", "EVT-MAIL-006", "EVT-MAIL-004"]    # in order of their virtual time
        assert [h["event_id"] for h in res["handled_events"]] == ids
        assert len(audit(svc, job_id, "EVENT_RECEIVED")) == 7 and len(audit(svc, job_id, "EVENT_HANDLED")) == 7
        assert {h["outcome"] for h in res["handled_events"]} <= {"STEPS_ADDED", "ASKED_HUMAN", "NO_ACTION", "STATE_CHANGED"}
        assert "SUBMITTAL_LOG_UPDATED" in res["re_evaluations_triggered"], "the list comes from what the handlers did, not a constant"

    def test_an_event_without_a_handler_says_so(self, svc):
        job_id = start(svc)
        svc.simulator.schedule_event("EVT-X", "2027-02-02T09:00:00Z", "SOMETHING_ELSE", {}, job_id=job_id)
        res = svc.advance_time(days=2, job_id=job_id)
        assert handled(res, "EVT-X")["outcome"] == "NO_HANDLER"


# ------------------------------------------------------------------------------------------------ VENDOR_EMAIL_RECEIVED
class TestVendorEmail:
    def test_advance_draft_updates_the_log_row_and_cites_the_email(self, svc):
        job_id = start(svc)
        version_before = q(svc.db_path, "SELECT plan_version FROM jobs WHERE job_id = ?", job_id)[0][0]
        res = svc.advance_time(days=5, job_id=job_id)           # EVT-MAIL-002 (SUB-26-001) arrives on day 4
        h = handled(res, "EVT-MAIL-002")
        assert h["outcome"] == "STEPS_ADDED" and h["steps_added"] == ["E1-S1", "E1-S2", "E1-S3", "E1-REPORT"]
        st = steps(svc, job_id)
        assert all(st[s] == "COMPLETED" for s in h["steps_added"]), "the follow-up steps ran"
        # the row was changed through the audited path, with the e-mail as its source
        upd = q(svc.db_path, "SELECT record_id, field_name, new_value, source_ref_json FROM project_record_updates WHERE record_type = 'submittal'")
        assert len(upd) == 1 and upd[0][0] == "SUB-26-001" and upd[0][1] == "notes" and "EVT-MAIL-002" in upd[0][2]
        assert json.loads(upd[0][3])["source_message_id"] == "EVT-MAIL-002"
        row = next(r for r in ProjectContext.load("project-alpha").with_updates(
            [{"record_type": "submittal", "record_id": upd[0][0], "field_name": upd[0][1], "new_value": upd[0][2]}]).submittal_rows() if r["submittal_id"] == "SUB-26-001")
        assert "EVT-MAIL-002" in row["notes"] and row["review_status"] == "Late", "a note, not a made-up status"
        assert q(svc.db_path, "SELECT plan_version FROM jobs WHERE job_id = ?", job_id)[0][0] == version_before + 1
        assert audit(svc, job_id, "PLAN_REVISED")[-1]["trigger"].startswith("EVENT: EVT-MAIL-002")

    def test_follow_ups_run_while_the_po_approval_waits_and_leave_it_alone(self, svc):
        job_id = start(svc)
        svc.advance_time(days=5, job_id=job_id)
        approvals = q(svc.db_path, "SELECT step_id, status FROM human_approvals WHERE job_id = ?", job_id)
        assert approvals == [("GATE-S7", "PENDING")]
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "WAITING_FOR_APPROVAL"
        approve_pending(svc, job_id)
        assert svc.execute_job(job_id)["status"] == "COMPLETED"
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders WHERE status = 'ISSUED'")[0][0] == 1

    def test_the_risk_step_after_the_event_reads_the_updated_log(self, svc):
        job_id = start(svc)
        svc.advance_time(days=5, job_id=job_id)
        out = json.loads(q(svc.db_path, "SELECT output_json FROM plan_steps WHERE job_id = ? AND step_id = 'E1-S2'", job_id)[0][0])
        assert any(i["submittal_id"] == "SUB-26-001" for i in out["overdue_items"]), "the overdue list was measured again after the update"

    def test_a_warning_inside_the_existing_range_changes_nothing(self, svc):
        job_id = start(svc)
        version = q(svc.db_path, "SELECT plan_version FROM jobs WHERE job_id = ?", job_id)[0][0]
        res = svc.advance_time(days=3, job_id=job_id)           # EVT-MAIL-001: Halcyon says 30 weeks; its pessimistic case is already 32
        h = handled(res, "EVT-MAIL-001")
        assert h["outcome"] == "NO_ACTION" and h["steps_added"] == [] and "nothing changes" in h["summary"]
        assert q(svc.db_path, "SELECT plan_version FROM jobs WHERE job_id = ?", job_id)[0][0] == version
        assert q(svc.db_path, "SELECT COUNT(*) FROM human_approvals WHERE status = 'INVALIDATED'")[0][0] == 0
        assert len(audit(svc, job_id, "EVENT_HANDLED")) == 1, "a deliberate no-action is still logged"

    def test_other_kinds_of_email_are_kept_without_action(self, svc):
        job_id = start(svc)
        res = svc.advance_time(days=8, job_id=job_id)
        assert handled(res, "EVT-MAIL-003")["outcome"] == "NO_ACTION"    # Brightline addendum: price changes are 4.2

    def test_an_email_for_an_unknown_submittal_is_not_applied(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-BAD", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "VENDOR_EMAIL_RECEIVED",
                      "sender": "x@y.example.com", "subject": "Draft", "payload": {"vendor": "Northgate Power Systems", "update_type": "ADVANCE_SUBMITTAL_DRAFT",
                                                                                    "submittal_id": "SUB-99-999", "message_body": "Draft ready."}})
        job_id = start(svc)
        res = svc.advance_time(days=2, job_id=job_id)
        h = handled(res, "EVT-TEST-BAD")
        assert h["outcome"] == "NO_ACTION" and "not in the log" in h["summary"]


# ------------------------------------------------------------------------------------------------ SUPPLY_CHAIN_LEAD_TIME_SLIP
class TestLeadTimeSlip:
    def test_a_slip_before_the_po_changes_the_forecast_and_restages_the_approval(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc)
        old_forecast = json.loads(q(svc.db_path, "SELECT output_json FROM plan_steps WHERE job_id = ? AND step_id = 'S4'", job_id)[0][0])
        res = svc.advance_time(days=2, job_id=job_id)
        h = handled(res, "EVT-TEST-SLIP")
        assert h["outcome"] == "STEPS_ADDED"
        assert h["steps_added"] == ["E1-S1", "E1-S2", "E1-S3", "E1-S4", "GATE-E1-S5", "E1-S5", "E1-REPORT"]
        assert {"CRITICAL_PATH_FLOAT_RECALCULATION", "VENDOR_SELECTION_RERUN", "APPROVAL_INVALIDATED_AND_RESTAGED"} <= set(res["re_evaluations_triggered"])

        # the lead time was recorded with the e-mail as source and the forecast changed because of it
        upd = q(svc.db_path, "SELECT record_id, field_name, new_value FROM project_record_updates WHERE record_type = 'bid'")
        assert upd[0][0] == "BID-NPS-2027-01" and json.loads(upd[0][2])["most_likely"] == 30
        assert json.loads(upd[0][2])["source"]["locator"] == "EVT-TEST-SLIP"
        new_forecast = json.loads(q(svc.db_path, "SELECT output_json FROM plan_steps WHERE job_id = ? AND step_id = 'E1-S2'", job_id)[0][0])

        def north(f):
            return next(e for e in f["vendor_evaluations"] if e["vendor_name"] == "Northgate Power Systems")

        assert north(old_forecast)["lead_time_distribution"]["most_likely_mode_weeks"] == 20
        assert north(new_forecast)["lead_time_distribution"]["most_likely_mode_weeks"] == 30
        assert north(new_forecast)["total_float_remaining_days"] < north(old_forecast)["total_float_remaining_days"]
        assert north(new_forecast)["lead_time_citation"]["locator"] == "EVT-TEST-SLIP" and north(new_forecast)["lead_time_citation"]["verified"]

        # the old approval is withdrawn (not left open), a new one is staged for the new card
        st = q(svc.db_path, "SELECT step_id, status, decision_reason FROM human_approvals WHERE job_id = ? ORDER BY created_at, rowid", job_id)
        assert [(s[0], s[1]) for s in st] == [("GATE-S7", "INVALIDATED"), ("GATE-E1-S5", "PENDING")]
        assert "EVT-TEST-SLIP" in st[0][2]
        assert steps(svc, job_id)["S7"] == "SKIPPED" and steps(svc, job_id)["REPORT"] == "SKIPPED"
        assert len(audit(svc, job_id, "APPROVAL_INVALIDATED")) == 1

    def test_the_old_approval_can_no_longer_be_used(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc)
        old_id, old_token = q(svc.db_path, "SELECT approval_id, approval_token FROM human_approvals WHERE job_id = ?", job_id)[0]
        svc.advance_time(days=2, job_id=job_id)
        with pytest.raises(Exception, match="already resolved|INVALIDATED"):
            svc.conductor.approve(job_id, old_id, "APPROVE", "Priya Raman", "ok", old_token)
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0

    def test_approving_the_new_card_issues_exactly_one_po(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc)
        svc.advance_time(days=2, job_id=job_id)
        approve_pending(svc, job_id)
        assert svc.execute_job(job_id)["status"] == "COMPLETED"
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders WHERE status = 'ISSUED'")[0][0] == 1
        assert steps(svc, job_id)["E1-REPORT"] == "COMPLETED"

    def test_a_slip_after_the_po_is_issued_asks_a_human(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc)
        approve_pending(svc, job_id)
        assert svc.execute_job(job_id)["status"] == "COMPLETED"
        res = svc.advance_time(days=2, job_id=job_id)
        h = handled(res, "EVT-TEST-SLIP")
        assert h["outcome"] == "ASKED_HUMAN" and "ESCALATION_PO_ALREADY_ISSUED" in h["re_evaluations"]
        assert h["steps_added"] == ["E1-S1", "E1-S2", "E1-S3", "E1-REPORT"]
        st = steps(svc, job_id)
        assert st["E1-S1"] == "COMPLETED" and st["E1-S2"] == "COMPLETED", "the lead time is recorded and the forecast shows the effect"
        assert st["E1-S3"] == "WAITING_HUMAN" and q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "WAITING_HUMAN"
        (esc,) = q(svc.db_path, "SELECT escalation_type, question, options_json FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)
        assert "already issued" in esc[1] and "expedite" in esc[2].lower()
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1, "no second PO"

    def test_a_slip_before_the_forecast_ran_is_simply_taken_into_it(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc, run=False)                           # planned, nothing run yet
        res = svc.advance_time(days=2, job_id=job_id, run_follow_ups=False)
        h = handled(res, "EVT-TEST-SLIP")
        assert h["steps_added"] == ["E1-S1"] and "ANALYSIS_WILL_USE_NEW_FIGURE" in h["re_evaluations"]
        deps = json.loads(q(svc.db_path, "SELECT dependencies_json FROM plan_steps WHERE job_id = ? AND step_id = 'S4'", job_id)[0][0])
        assert "E1-S1" in deps
        svc.execute_job(job_id)
        forecast = json.loads(q(svc.db_path, "SELECT output_json FROM plan_steps WHERE job_id = ? AND step_id = 'S4'", job_id)[0][0])
        north = next(e for e in forecast["vendor_evaluations"] if e["vendor_name"] == "Northgate Power Systems")
        assert north["lead_time_distribution"]["most_likely_mode_weeks"] == 30, "the forecast that ran after the event used the new lead time"

    def test_a_figure_that_is_not_in_the_mailbox_is_not_recorded(self, svc):
        job_id = start(svc)
        svc.simulator.schedule_event("EVT-NOT-IN-MAILBOX", "2027-02-02T09:00:00Z", "SUPPLY_CHAIN_LEAD_TIME_SLIP",
                                     {"vendor": "Northgate Power Systems", "new_lead_time_weeks": 40, "message_body": "now 40 weeks"}, job_id=job_id)
        res = svc.advance_time(days=2, job_id=job_id)
        h = handled(res, "EVT-NOT-IN-MAILBOX")
        assert h["outcome"] == "ASKED_HUMAN" and "cannot be cited" in json.dumps(q(svc.db_path, "SELECT question FROM escalations WHERE job_id = ?", job_id))
        assert q(svc.db_path, "SELECT COUNT(*) FROM project_record_updates WHERE record_type = 'bid'")[0][0] == 0

    def test_a_vendor_that_is_not_a_bidder_is_ignored(self, svc, project_with):
        ev = json.loads(json.dumps(NORTHGATE_SLIP))
        ev["payload"]["vendor"] = "Nobody Electric"
        project_with(ev)
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-SLIP")
        assert h["outcome"] == "NO_ACTION" and "not a bidder" in h["summary"]

    def test_a_job_that_does_not_use_lead_times_does_nothing(self, svc, project_with):
        project_with(NORTHGATE_SLIP)
        job_id = start(svc, CHASE)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-SLIP")
        assert h["outcome"] == "NO_ACTION" and "does not use the lead time" in h["summary"]


# ------------------------------------------------------------------------------------------------ MISSING_DOCUMENT_NOTICE
class TestMissingDocument:
    def test_a_near_deadline_creates_a_task_and_asks_a_human(self, svc):
        job_id = start(svc)
        res = svc.advance_time(days=12, job_id=job_id)           # EVT-MAIL-004: ACT-120 due in 3 days (the advance draft EVT-MAIL-002 was event 1, the price change EVT-MAIL-005 event 2)
        h = handled(res, "EVT-MAIL-004")
        assert h["outcome"] == "ASKED_HUMAN" and h["steps_added"] == ["E3-S1", "E3-S2", "E3-REPORT"] and "MILESTONE_ACTION_REQUIRED" in h["re_evaluations"]
        tasks = q(svc.db_path, "SELECT new_value FROM project_record_updates WHERE record_type = 'followup_task'")
        assert len(tasks) == 1 and "ACT-120" in tasks[0][0] and "2027-02-15" in tasks[0][0]
        (esc,) = q(svc.db_path, "SELECT escalation_type, question FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)
        assert esc[0] == "QUESTION" and "ACT-120" in esc[1] and "3 days" in esc[1]

    def test_a_far_deadline_only_creates_the_task(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-DOC", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "MISSING_DOCUMENT_NOTICE",
                      "sender": "system@projectalpha.example.com", "subject": "Document needed",
                      "payload": {"activity_id": "ACT-110", "target_date": "2027-03-20", "days_remaining": 30, "message_body": "The seismic certificate is still missing."}})
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-DOC")
        assert h["outcome"] == "STEPS_ADDED" and h["steps_added"] == ["E1-S1", "E1-REPORT"]
        assert q(svc.db_path, "SELECT COUNT(*) FROM escalations WHERE job_id = ?", job_id)[0][0] == 0


# ------------------------------------------------------------------------------------------------ SUBMITTAL_VARIANCE_DISCOVERED
class TestVariance:
    def test_a_variance_re_runs_the_spec_audit_for_that_vendor_and_asks_a_human(self, svc, project_with):
        project_with(VARIANCE)
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-VAR")
        assert h["outcome"] == "ASKED_HUMAN" and h["steps_added"] == ["E1-S1", "E1-S2", "E1-S3", "E1-REPORT"]
        audit_step = json.loads(q(svc.db_path, "SELECT inputs_json FROM plan_steps WHERE job_id = ? AND step_id = 'E1-S2'", job_id)[0][0])
        assert audit_step["bid_ids"] == ["BID-NPS-2027-01"]
        out = json.loads(q(svc.db_path, "SELECT output_json FROM plan_steps WHERE job_id = ? AND step_id = 'E1-S2'", job_id)[0][0])
        assert list(out["audits"]) == ["BID-NPS-2027-01"], "only that vendor was audited again"
        note = q(svc.db_path, "SELECT new_value FROM project_record_updates WHERE record_type = 'submittal'")[0][0]
        assert "100 kAIC" in note and "EVT-TEST-VAR" in note
        (esc,) = q(svc.db_path, "SELECT question FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)
        assert "Northgate" in esc[0] and "variance" in esc[0].lower()

    def test_a_variance_for_a_vendor_outside_the_job_is_not_acted_on(self, svc, project_with):
        ev = json.loads(json.dumps(VARIANCE))
        ev["payload"]["vendor"] = "Nobody Electric"
        project_with(ev)
        job_id = start(svc)
        assert handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-VAR")["outcome"] == "NO_ACTION"


# ------------------------------------------------------------------------------------------------ robustness
class TestRobustness:
    def test_a_handler_that_fails_is_logged_and_does_not_stop_the_clock(self, svc, monkeypatch):
        from amber.conductor import events

        job_id = start(svc)
        monkeypatch.setitem(events.HANDLERS, "VENDOR_EMAIL_RECEIVED", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        res = svc.advance_time(days=5, job_id=job_id)
        assert handled(res, "EVT-MAIL-002")["outcome"] == "ERROR"
        assert any(a.get("outcome") == "ERROR" and "boom" in a["error"] for a in audit(svc, job_id, "EVENT_HANDLED"))
        assert res["current_virtual_time"].startswith("2027-02-06")

    def test_an_event_for_a_failed_job_is_only_logged(self, svc):
        job_id = start(svc)
        conn = get_db_connection(svc.db_path)
        conn.execute("UPDATE jobs SET status = 'FAILED' WHERE job_id = ?", (job_id,))
        conn.commit()
        conn.close()
        res = svc.advance_time(days=5, job_id=job_id)
        assert all(h["outcome"] == "NO_ACTION" for h in res["handled_events"]) and res["follow_ups"] == {}
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "FAILED"

    def test_handled_events_survive_a_restart(self, svc, tmp_path):
        job_id = start(svc)
        svc.advance_time(days=5, job_id=job_id)
        other = AmberService(db_path=svc.db_path, force_offline=True)
        journal = other.get_journal(job_id)
        assert journal["event_counts"]["EVENT_HANDLED"] == 2 and journal["event_counts"]["PLAN_REVISED"] == 1
        assert other.get_job(job_id)["steps"], "the job record is rebuilt from SQLite"


# ================================================================================================ 4.2: more event types
def approvals_of(svc: AmberService, job_id: str) -> List[Dict[str, Any]]:
    return svc.conductor.load(job_id)["approvals"]


def pending_card(svc: AmberService, job_id: str) -> Dict[str, Any]:
    return next(a for a in approvals_of(svc, job_id) if a["status"] == "PENDING")


class TestPriceChange:
    @staticmethod
    def _alpha_price_change_figures() -> tuple[str, float, float]:
        ctx = ProjectContext.load("project-alpha")
        events = json.loads((ctx.root / "mailbox" / "mailbox.json").read_text(encoding="utf-8"))["simulated_future_events"]
        ev = next(m for m in events if m["event_id"] == "EVT-MAIL-005")
        vendor = ev["payload"]["vendor"]
        bid = next(b for b in ctx.bids(ctx.packages()[0]) if b["vendor_name"] == vendor)
        old_usd = float(bid["base_equipment_price_usd"]["value"])
        new_usd = float(ev["payload"]["new_price_usd"])
        return vendor, old_usd, new_usd

    def test_a_price_change_before_approval_restages_the_card_with_a_diff(self, svc):
        vendor, old_usd, new_usd = self._alpha_price_change_figures()
        job_id = start(svc)
        old_card = pending_card(svc, job_id)["proposed_payload"]
        res = svc.advance_time(days=10, job_id=job_id)             # EVT-MAIL-005 (vendor +4%) arrives on day 9
        h = handled(res, "EVT-MAIL-005")
        assert h["outcome"] == "STEPS_ADDED" and "APPROVAL_INVALIDATED_AND_RESTAGED" in h["re_evaluations"] and "BID_LEVELING_RERUN" in h["re_evaluations"]
        upd = q(svc.db_path, "SELECT record_id, new_value FROM project_record_updates WHERE record_type = 'bid' AND field_name = 'base_equipment_price_usd'")
        assert upd[0][0] == "BID-NPS-2027-01" and json.loads(upd[0][1])["value"] == new_usd and json.loads(upd[0][1])["source"]["locator"] == "EVT-MAIL-005"

        approvals = approvals_of(svc, job_id)
        old, new = approvals[0], approvals[-1]
        assert old["status"] == "INVALIDATED" and new["status"] == "PENDING"
        diff = f"{vendor} price changed from ${old_usd:,.2f} to ${new_usd:,.2f}"
        assert diff in old["decision_reason"], "the withdrawn approval says why"
        sup = new["proposed_payload"]["supersedes"]
        assert diff in sup["what_changed"] and "EVT-MAIL-005" in sup["what_changed"] and sup["approval_ids"] == [old["approval_id"]]
        assert new["proposed_payload"]["total_amount_usd"] != old_card["total_amount_usd"], "the card shows the new data"

    def test_approving_the_restaged_card_issues_one_po_at_the_new_figures(self, svc):
        job_id = start(svc)
        svc.advance_time(days=10, job_id=job_id)
        card = pending_card(svc, job_id)["proposed_payload"]
        approve_pending(svc, job_id)
        assert svc.execute_job(job_id)["status"] == "COMPLETED"
        rows = q(svc.db_path, "SELECT vendor_name, total_amount_usd FROM purchase_orders WHERE status = 'ISSUED'")
        assert len(rows) == 1 and rows[0][1] == pytest.approx(card["total_amount_usd"])

    def test_a_price_change_after_the_po_asks_a_human_and_issues_nothing_more(self, svc):
        _, old_usd, new_usd = self._alpha_price_change_figures()
        job_id = start(svc)
        approve_pending(svc, job_id)
        assert svc.execute_job(job_id)["status"] == "COMPLETED"
        h = handled(svc.advance_time(days=10, job_id=job_id), "EVT-MAIL-005")
        assert h["outcome"] == "ASKED_HUMAN"
        (esc,) = q(svc.db_path, "SELECT question FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)
        assert f"${old_usd:,.2f}" in esc[0] and f"${new_usd:,.2f}" in esc[0]
        assert q(svc.db_path, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1

    def test_the_same_price_changes_nothing(self, svc, project_with):
        vendor, old_usd, _ = self._alpha_price_change_figures()
        project_with({"event_id": "EVT-TEST-SAME", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "PRICE_CHANGE_AFTER_QUOTE",
                      "sender": "x@y.example.com", "subject": "Price confirmation",
                      "payload": {"vendor": vendor, "new_price_usd": old_usd, "message_body": f"We confirm the total firm base price of ${old_usd:,.2f}."}})
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-SAME")
        assert h["outcome"] == "NO_ACTION"


class TestApproverOutOfOffice:
    def test_the_approval_is_assigned_to_the_lowest_limit_that_covers_it(self, svc):
        job_id = start(svc)
        routing = pending_card(svc, job_id)["routing"]
        assert routing["status"] == "ASSIGNED" and routing["name"] == "Priya Raman" and routing["approval_limit_usd"] == 2000000

    AWAY = {"event_id": "EVT-TEST-AWAY", "scheduled_virtual_time": "2027-02-03T09:00:00Z", "event_type": "APPROVER_OUT_OF_OFFICE", "sender": "priya.raman@projectalpha.example.com",
            "subject": "Out of office", "payload": {"person_id": "pm-01", "from": "2027-02-03", "to": "2027-02-26", "message_body": "I am out of office until the 26th."}}

    def test_absence_of_the_approver_reroutes_to_the_next_person_with_enough_authority(self, svc, project_with):
        project_with(self.AWAY)       # the alpha event EVT-MAIL-006 comes after the price change, which already withdraws this approval
        job_id = start(svc)
        approval = pending_card(svc, job_id)
        h = handled(svc.advance_time(days=3, job_id=job_id), "EVT-TEST-AWAY")
        assert h["outcome"] == "STATE_CHANGED" and h["rerouted"] == [{"approval_id": approval["approval_id"], "from": "Priya Raman", "to": "Daniel Okoro"}]
        assert "APPROVER_AVAILABILITY_UPDATED" in h["re_evaluations"]
        after = pending_card(svc, job_id)
        assert after["approval_id"] == approval["approval_id"], "the same approval: the card did not change, only who is asked"
        assert after["routing"]["name"] == "Daniel Okoro" and after["routing"]["status"] == "ASSIGNED"
        row = audit(svc, job_id, "APPROVAL_REROUTED")[0]
        assert row["from"] == "Priya Raman" and row["to"] == "Daniel Okoro" and row["event_id"] == "EVT-TEST-AWAY"

    def test_when_nobody_else_can_approve_the_approval_waits_and_says_who_for(self, svc, project_with):
        project_with(self.AWAY, edit_manifest=lambda m: m.update(people=[p for p in m["people"] if p["person_id"] != "dir-01"]))
        job_id = start(svc)
        h = handled(svc.advance_time(days=3, job_id=job_id), "EVT-TEST-AWAY")
        assert h["rerouted"] == [] and h["waiting"][0]["waiting_for"] == "Priya Raman" and h["waiting"][0]["until"] == "2027-02-26"
        routing = pending_card(svc, job_id)["routing"]
        assert routing["status"] == "WAITING_FOR_APPROVER" and routing["out_of_office_until"] == "2027-02-26" and "waits for them" in routing["reason"]
        assert len(audit(svc, job_id, "APPROVAL_WAITING")) == 1 and not audit(svc, job_id, "APPROVAL_REROUTED")

    def test_the_approval_staged_after_the_alpha_absence_goes_to_the_backup(self, svc):
        job_id = start(svc)
        svc.advance_time(days=12, job_id=job_id)         # EVT-MAIL-005 withdraws the approval, EVT-MAIL-006 makes Priya Raman unavailable, a new card is staged
        card = pending_card(svc, job_id)
        assert card["routing"]["name"] == "Daniel Okoro" and card["routing"]["approval_limit_usd"] == 5000000

    def test_an_absence_that_has_not_started_leaves_the_approval_where_it_is(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-LATER", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "APPROVER_OUT_OF_OFFICE",
                      "sender": "x@y.example.com", "subject": "Away from the 20th",
                      "payload": {"person_id": "pm-01", "from": "2027-02-20", "to": "2027-02-27", "message_body": "Away from the 20th."}})
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-LATER")
        assert h["rerouted"] == [] and h["waiting"] == []
        assert pending_card(svc, job_id)["routing"]["name"] == "Priya Raman"

    def test_an_unknown_person_is_not_recorded(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-WHO", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "APPROVER_OUT_OF_OFFICE",
                      "sender": "x@y.example.com", "subject": "Away", "payload": {"person_id": "nobody-99", "from": "2027-02-02", "to": "2027-02-09", "message_body": "Away."}})
        job_id = start(svc)
        assert handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-WHO")["outcome"] == "NO_ACTION"
        assert q(svc.db_path, "SELECT COUNT(*) FROM project_record_updates WHERE record_type = 'person'")[0][0] == 0


class TestToolFailureEvent:
    def test_the_event_arms_a_fault_for_the_named_tool(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-FAULT", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "TOOL_FAILURE", "sender": "system@projectalpha.example.com",
                      "subject": "Simulated tool failure", "payload": {"tool": "read_bids", "times": 2, "message_body": "read_bids is unavailable."}})
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-FAULT")
        assert h["outcome"] == "STATE_CHANGED" and h["armed"] == {"tool": "read_bids", "times": 2}
        assert audit(svc, job_id, "FAULT_ARMED")[0]["tool"] == "read_bids"

    def test_an_unknown_tool_arms_nothing(self, svc, project_with):
        project_with({"event_id": "EVT-TEST-FAULT2", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "TOOL_FAILURE", "sender": "system@projectalpha.example.com",
                      "subject": "Simulated tool failure", "payload": {"tool": "no_such_tool", "times": 2, "message_body": "x"}})
        job_id = start(svc)
        h = handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-FAULT2")
        assert h["outcome"] == "NO_ACTION" and not audit(svc, job_id, "FAULT_ARMED")


class TestDocumentArrived:
    ARRIVAL = {"event_id": "EVT-TEST-DOC-ARR", "scheduled_virtual_time": "2027-02-02T09:00:00Z", "event_type": "DOCUMENT_ARRIVED",
               "sender": "dana.whitfield@northgate-power.example.com", "subject": "Bid documents uploaded",
               "payload": {"package_id": "PKG-26-24-19", "field": "bid_doc_id", "doc_id": "DOC-BIDS-26-24-19", "message_body": "The bid set has been uploaded."}}

    @staticmethod
    def without(*fields):
        def edit(manifest):
            for pkg in manifest["packages"]:
                for f in fields:
                    pkg.pop(f, None)
        return edit

    def test_the_arrival_answers_the_missing_context_question_and_the_job_runs(self, svc, project_with):
        project_with(self.ARRIVAL, edit_manifest=self.without("bid_doc_id"))
        job_id = start(svc, run=False)
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "WAITING_HUMAN"
        res = svc.advance_time(days=2, job_id=job_id)
        h = handled(res, "EVT-TEST-DOC-ARR")
        assert len(h["resolved_escalations"]) == 1 and h["filed"]["doc_id"] == "DOC-BIDS-26-24-19"
        assert q(svc.db_path, "SELECT status, answered_by FROM escalations WHERE escalation_id = ?", h["resolved_escalations"][0])[0] == ("ANSWERED", "system:DOCUMENT_ARRIVED")
        assert res["follow_ups"][job_id]["status"] == "WAITING_FOR_APPROVAL"

    def test_something_else_still_missing_keeps_the_question_open(self, svc, project_with):
        project_with(self.ARRIVAL, edit_manifest=self.without("bid_doc_id", "spec_doc_id"))
        job_id = start(svc, run=False)
        res = svc.advance_time(days=2, job_id=job_id)
        assert handled(res, "EVT-TEST-DOC-ARR")["resolved_escalations"] == []
        assert q(svc.db_path, "SELECT COUNT(*) FROM escalations WHERE job_id = ? AND status = 'OPEN'", job_id)[0][0] == 1
        assert q(svc.db_path, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0] == "WAITING_HUMAN"

    def test_a_document_the_project_does_not_have_is_not_filed(self, svc, project_with):
        ev = json.loads(json.dumps(self.ARRIVAL))
        ev["payload"]["doc_id"] = "DOC-DOES-NOT-EXIST"
        project_with(ev, edit_manifest=self.without("bid_doc_id"))
        job_id = start(svc, run=False)
        assert handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-DOC-ARR")["outcome"] == "NO_ACTION"
        assert q(svc.db_path, "SELECT COUNT(*) FROM project_record_updates WHERE record_type = 'package'")[0][0] == 0

    def test_a_document_that_is_already_filed_is_a_no_action(self, svc, project_with):
        project_with(self.ARRIVAL)
        job_id = start(svc)
        assert handled(svc.advance_time(days=2, job_id=job_id), "EVT-TEST-DOC-ARR")["outcome"] == "NO_ACTION"
