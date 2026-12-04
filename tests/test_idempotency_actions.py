"""No double actions (Execution_Plan 4.6): every Tier 3 action goes through one executor that checks a ledger key before it acts, does the
side effect and the ledger update in ONE transaction, and reconciles what a crash left behind. No network."""

from __future__ import annotations

import json
import sqlite3
import uuid

import pytest

from amber.conductor.loop import Conductor
from amber.core.db import init_db
from amber.core.state_machine import JobStateMachine
from amber.data.project_store import ProjectContext
from amber.tools import get_registry
from amber.tools.executor import action_key
from amber.tools.registry import ApprovalGrant, ApprovalRequired, ToolContext, load_record_updates
from llm_fakes import NoLLM
from flow_helpers import NO_SLEEP, make_job, q

REGISTRY = get_registry()
BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
CHASE = "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"
DANA = "dana.whitfield@northgate-power.example.com"


class ProcessDied(BaseException):
    """The process is killed at this exact point (BaseException: nothing in the code can swallow it)."""


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "idem.db")
    init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO jobs (job_id, job_prompt, status) VALUES ('JOB-T', 'test prompt', 'EXECUTING')")
    conn.commit()
    conn.close()
    return path


def ctx(db: str, step_id: str = "S1", tool: str = "send_email", approval_step: str = None, job_id: str = "JOB-T") -> ToolContext:
    project = ProjectContext.load("project-alpha").with_updates(load_record_updates(db, "project-alpha"))
    grant = ApprovalGrant("A-" + (approval_step or step_id), job_id, approval_step or step_id, tool, "tester")
    return ToolContext(job_id=job_id, step_id=step_id, project=project, virtual_date="2027-02-01T08:00:00Z", db_path=db, approval=grant)


def draft(db: str, to: str = DANA, purpose: str = "p1") -> str:
    res = REGISTRY.invoke("draft_email", ctx(db, tool="draft_email"), {"messages": [{"to": to, "subject": f"S {purpose}", "body": "B", "purpose": purpose}]})
    return res.output["drafts"][0]["message_id"]


def send(db: str, ids, step_id: str = "S1", tool: str = "send_email"):
    return REGISTRY.invoke(tool, ctx(db, step_id=step_id, tool=tool), {"message_ids": list(ids)})


def po_inputs(db: str) -> dict:
    c = ctx(db, tool="draft_po")
    audits = REGISTRY.invoke("spec_audit", c, {"package_id": "PKG-26-24-19"})
    leveling = REGISTRY.invoke("level_bids", c, {"package_id": "PKG-26-24-19"})
    forecast = REGISTRY.invoke("forecast_schedule", c, {"package_id": "PKG-26-24-19"})
    arb = REGISTRY.invoke("select_vendor", c, {"spec_audits": audits.output["audits"], "bid_leveling": leveling.output, "schedule_forecast": forecast.output})
    return {"po": REGISTRY.invoke("draft_po", c, {"package_id": "PKG-26-24-19", "award": arb.output, "bid_leveling": leveling.output}).output}


def n(db: str, sql: str, *p) -> int:
    return q(db, sql, *p)[0][0]


def audit_count(db: str, event: str) -> int:
    return n(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = ?", event)


# ------------------------------------------------------------------------------------------------ the key
class TestKey:
    def spec(self):
        return REGISTRY.get("send_email")

    def test_the_key_does_not_contain_the_step_id(self, db):
        a = action_key(self.spec(), ctx(db, step_id="S5"), {"message_ids": ["M1", "M2"]})
        b = action_key(self.spec(), ctx(db, step_id="S99"), {"message_ids": ["M2", "M1"]})
        assert a == b, "a re-plan that renames the step, and a different order of the same messages, is the same action"

    def test_a_different_message_or_job_is_a_different_action(self, db):
        base = action_key(self.spec(), ctx(db), {"message_ids": ["M1"]})
        assert base != action_key(self.spec(), ctx(db), {"message_ids": ["M2"]})
        assert base != action_key(self.spec(), ctx(db, job_id="JOB-OTHER"), {"message_ids": ["M1"]})

    def test_the_tool_name_is_part_of_the_key(self, db):
        assert action_key(REGISTRY.get("send_email"), ctx(db), {"message_ids": ["M1"]}) != action_key(REGISTRY.get("send_rfi"), ctx(db), {"message_ids": ["M1"]})


# ------------------------------------------------------------------------------------------------ doing it twice
class TestDoubleExecute:
    def test_the_second_send_does_nothing_and_says_so_in_the_audit_log(self, db):
        mid = draft(db)
        first = send(db, [mid])
        sent_at = q(db, "SELECT sent_at FROM outbox_messages")[0][0]
        second = send(db, [mid])
        assert first.output["sent"] == [mid] and second.already_done and second.output["sent"] == [mid]
        assert n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 1 and q(db, "SELECT sent_at FROM outbox_messages")[0][0] == sent_at
        assert audit_count(db, "ACTION_COMMITTED") == 1 and audit_count(db, "DUPLICATE_SUPPRESSED") == 1
        assert n(db, "SELECT COUNT(*) FROM idempotency_ledger WHERE status = 'COMMITTED'") == 1

    def test_the_audit_rows_name_the_tool_the_key_and_the_step(self, db):
        mid = draft(db)
        send(db, [mid], step_id="S7")
        row = q(db, "SELECT action_tier, actor_type, actor_id, event_data FROM action_audit_log WHERE event_type = 'ACTION_COMMITTED'")[0]
        data = json.loads(row[3])
        assert row[0] == 3 and row[2] == "send_email" and data["step_id"] == "S7" and data["idempotency_key"] == q(db, "SELECT idempotency_key FROM idempotency_ledger")[0][0]

    def test_the_po_is_issued_once(self, db):
        inputs = po_inputs(db)
        a = REGISTRY.invoke("create_po", ctx(db, tool="create_po"), inputs)
        b = REGISTRY.invoke("create_po", ctx(db, tool="create_po"), inputs)
        assert a.output["status"] == "ISSUED" and b.already_done
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 1

    def test_a_re_plan_with_new_step_ids_does_not_send_the_same_email_again(self, db):
        mid = draft(db)
        send(db, [mid], step_id="S5")
        again = send(db, [mid], step_id="S11")          # the new plan has new ids and, necessarily, a new human approval
        assert again.already_done and n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 1

    def test_the_same_vendor_and_purpose_maps_to_the_same_draft_so_it_is_one_email(self, db):
        first, second = draft(db), draft(db)            # drafted again by a re-planned step
        assert first == second
        send(db, [first], step_id="S5")
        assert send(db, [second], step_id="S12").already_done

    def test_a_tier3_tool_without_a_matching_approval_never_reaches_the_ledger(self, db):
        mid = draft(db)
        c = ctx(db, step_id="S1", approval_step="S2")
        with pytest.raises(ApprovalRequired):
            REGISTRY.invoke("send_email", c, {"message_ids": [mid]})
        assert n(db, "SELECT COUNT(*) FROM idempotency_ledger") == 0 and n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 0

    def test_the_database_itself_refuses_a_second_row_with_the_same_key(self, db):
        po = po_inputs(db)["po"]
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO purchase_orders (po_id, job_id, vendor_name, total_amount_usd, payload_json, status, idempotency_key) VALUES ('P1','JOB-T','V',1,'{}','ISSUED','k1')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO purchase_orders (po_id, job_id, vendor_name, total_amount_usd, payload_json, status, idempotency_key) VALUES ('P2','JOB-T','V',1,'{}','ISSUED','k1')")
        conn.execute("INSERT INTO outbox_messages (message_id, job_id, to_address, subject, body, idempotency_key) VALUES ('M1','JOB-T','a','s','b','k2')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO outbox_messages (message_id, job_id, to_address, subject, body, idempotency_key) VALUES ('M2','JOB-T','a','s','b','k2')")
        conn.close()
        assert po["po_number"]


# ------------------------------------------------------------------------------------------------ a crash between claim and commit
class TestCrash:
    def dying_handler(self, monkeypatch, tool: str):
        """The real handler runs (writes its rows) and then the process dies before the commit."""
        spec = REGISTRY.get(tool)
        real = spec.handler

        def handler(c, inp):
            real(c, inp)
            raise ProcessDied()

        monkeypatch.setattr(spec, "handler", handler)

    def test_a_crash_after_the_side_effect_but_before_the_commit_leaves_no_side_effect(self, db, monkeypatch):
        mid = draft(db)
        self.dying_handler(monkeypatch, "send_email")
        with pytest.raises(ProcessDied):
            send(db, [mid])
        assert q(db, "SELECT status FROM outbox_messages")[0][0] == "DRAFT", "the send was rolled back with everything else"
        assert q(db, "SELECT status FROM idempotency_ledger")[0][0] == "IN_PROGRESS"
        monkeypatch.undo()
        done = send(db, [mid])
        assert done.output["sent"] == [mid] and not done.already_done
        assert n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 1 and q(db, "SELECT status FROM idempotency_ledger")[0][0] == "COMMITTED"
        assert audit_count(db, "ACTION_RECLAIMED") == 1 and audit_count(db, "ACTION_COMMITTED") == 1

    def test_a_crash_while_issuing_a_po_leaves_no_po_and_the_retry_issues_exactly_one(self, db, monkeypatch):
        inputs = po_inputs(db)
        self.dying_handler(monkeypatch, "create_po")
        with pytest.raises(ProcessDied):
            REGISTRY.invoke("create_po", ctx(db, tool="create_po"), inputs)
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 0
        monkeypatch.undo()
        REGISTRY.invoke("create_po", ctx(db, tool="create_po"), inputs)
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 1

    def test_an_ordinary_error_rolls_back_marks_the_key_failed_and_can_be_retried(self, db, monkeypatch):
        mid = draft(db)
        spec = REGISTRY.get("send_email")
        real = spec.handler

        def broken(c, inp):
            real(c, inp)
            raise RuntimeError("mail server down")

        monkeypatch.setattr(spec, "handler", broken)
        with pytest.raises(RuntimeError):
            send(db, [mid])
        assert q(db, "SELECT status FROM outbox_messages")[0][0] == "DRAFT" and q(db, "SELECT status FROM idempotency_ledger")[0][0] == "FAILED"
        monkeypatch.undo()
        assert send(db, [mid]).output["sent"] == [mid]

    def test_an_in_progress_key_whose_po_already_exists_is_reconciled_not_repeated(self, db):
        inputs = po_inputs(db)
        c = ctx(db, tool="create_po")
        spec = REGISTRY.get("create_po")
        key = action_key(spec, c, json.loads(spec.input_model.model_validate(inputs).model_dump_json()))
        po = inputs["po"]
        conn = sqlite3.connect(db)      # what an older, non-atomic crash would have left: the PO is stored, the ledger still says IN_PROGRESS
        conn.execute("INSERT INTO idempotency_ledger (idempotency_key, job_id, action_type, target_entity_id, payload_hash, status) VALUES (?,?,?,?,?,'IN_PROGRESS')",
                     (key, "JOB-T", "create_po", "JOB-T", "h"))
        conn.execute("INSERT INTO purchase_orders (po_id, job_id, vendor_name, total_amount_usd, payload_json, status, idempotency_key) VALUES (?,?,?,?,?,'ISSUED',?)",
                     (po["po_number"], "JOB-T", po["vendor"], po["total_amount_usd"], "{}", key))
        conn.commit()
        conn.close()
        res = REGISTRY.invoke("create_po", c, inputs)
        assert res.already_done and res.output["po_id"] == po["po_number"]
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 1 and q(db, "SELECT status FROM idempotency_ledger")[0][0] == "COMMITTED"
        assert audit_count(db, "ACTION_RECONCILED") == 1 and audit_count(db, "ACTION_COMMITTED") == 0

    def test_an_interrupted_send_with_everything_already_sent_is_reconciled(self, db):
        a, b = draft(db, purpose="p1"), draft(db, purpose="p2")
        c = ctx(db)
        spec = REGISTRY.get("send_email")
        key = action_key(spec, c, {"message_ids": [a, b]})
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO idempotency_ledger (idempotency_key, job_id, action_type, target_entity_id, payload_hash, status) VALUES (?,?,?,?,?,'IN_PROGRESS')",
                     (key, "JOB-T", "send_email", "JOB-T", "h"))
        conn.execute("UPDATE outbox_messages SET status = 'SENT', sent_at = '2027-02-01T08:00:00Z'")
        conn.commit()
        conn.close()
        res = send(db, [a, b])
        assert res.already_done and sorted(res.output["sent"]) == sorted([a, b]) and audit_count(db, "ACTION_RECONCILED") == 1
        assert q(db, "SELECT sent_at FROM outbox_messages")[0][0] == "2027-02-01T08:00:00Z", "nothing was sent again"

    def test_an_interrupted_send_that_got_half_way_sends_only_the_rest(self, db):
        a, b = draft(db, purpose="p1"), draft(db, purpose="p2")
        c = ctx(db)
        key = action_key(REGISTRY.get("send_email"), c, {"message_ids": [a, b]})
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO idempotency_ledger (idempotency_key, job_id, action_type, target_entity_id, payload_hash, status) VALUES (?,?,?,?,?,'IN_PROGRESS')",
                     (key, "JOB-T", "send_email", "JOB-T", "h"))
        conn.execute("UPDATE outbox_messages SET status = 'SENT', sent_at = '2027-02-01T08:00:00Z' WHERE message_id = ?", (a,))
        conn.commit()
        conn.close()
        res = send(db, [a, b])
        assert res.output["sent"] == [b] and res.output["skipped_already_sent"] == [a] and not res.already_done
        assert n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 2
        assert q(db, "SELECT sent_at FROM outbox_messages WHERE message_id = ?", a)[0][0] == "2027-02-01T08:00:00Z"
        assert audit_count(db, "ACTION_RECLAIMED") == 1


# ------------------------------------------------------------------------------------------------ whole jobs, killed and restarted
def fresh(db: str) -> Conductor:
    return Conductor(db_path=db, llm=NoLLM(), sleep=NO_SLEEP)


def restart(db: str) -> None:
    JobStateMachine(db_path=db).rehydrate_active_jobs()


class TestWholeJobs:
    def die_in_handler(self, monkeypatch, tool: str):
        spec = REGISTRY.get(tool)
        real = spec.handler

        def handler(c, inp):
            real(c, inp)
            raise ProcessDied()

        monkeypatch.setattr(spec, "handler", handler)

    def test_a_crash_while_issuing_the_po_then_a_restart_gives_exactly_one_po(self, tmp_path, monkeypatch):
        db = str(tmp_path / "po.db")
        init_db(db)
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
        self.die_in_handler(monkeypatch, "create_po")
        with pytest.raises(ProcessDied):
            cond.run_until_blocked("JOB-1")
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 0
        monkeypatch.undo()
        restart(db)
        done = fresh(db).run_until_blocked("JOB-1")
        assert done.job_status == "COMPLETED" and n(db, "SELECT COUNT(*) FROM purchase_orders WHERE status = 'ISSUED'") == 1
        assert fresh(db).run_until_blocked("JOB-1").job_status == "COMPLETED"
        assert n(db, "SELECT COUNT(*) FROM purchase_orders") == 1 and n(db, "SELECT COUNT(*) FROM idempotency_ledger WHERE status = 'COMMITTED'") == 1

    def test_a_crash_while_sending_then_a_restart_gives_exactly_one_email_per_vendor(self, tmp_path, monkeypatch):
        db = str(tmp_path / "chase.db")
        init_db(db)
        cond = make_job(db, CHASE)
        run = cond.run_until_blocked("JOB-1")
        drafts = n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'DRAFT'")
        vendors = n(db, "SELECT COUNT(DISTINCT to_address) FROM outbox_messages")
        assert drafts == vendors >= 2
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Marcus Vance")
        self.die_in_handler(monkeypatch, "send_email")
        with pytest.raises(ProcessDied):
            cond.run_until_blocked("JOB-1")
        assert n(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'") == 0
        monkeypatch.undo()
        restart(db)
        assert fresh(db).run_until_blocked("JOB-1").job_status == "COMPLETED"
        fresh(db).run_until_blocked("JOB-1")                         # replaying the job changes nothing
        sent = q(db, "SELECT to_address FROM outbox_messages WHERE status = 'SENT'")
        assert len(sent) == vendors and len({s[0] for s in sent}) == vendors, "one email per vendor"
        assert n(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'ACTION_COMMITTED'") == 1

    def test_replaying_the_approved_step_again_after_completion_sends_nothing_more(self, tmp_path):
        db = str(tmp_path / "replay.db")
        init_db(db)
        cond = make_job(db, CHASE)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Marcus Vance")
        cond.run_until_blocked("JOB-1")
        before = q(db, "SELECT message_id, sent_at FROM outbox_messages ORDER BY message_id")
        conn = sqlite3.connect(db)                                    # force the send step to run again, as a replayed event would
        conn.execute("UPDATE plan_steps SET status = 'PENDING' WHERE step_id = 'S5'")
        conn.execute("UPDATE jobs SET status = 'EXECUTING'")
        conn.commit()
        conn.close()
        again = fresh(db).run_until_blocked("JOB-1")
        assert q(db, "SELECT message_id, sent_at FROM outbox_messages ORDER BY message_id") == before
        assert audit_count(db, "DUPLICATE_SUPPRESSED") == 1 and again.job_status == "COMPLETED"
