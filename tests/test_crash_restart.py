"""A real crash test (Execution_Plan 4.5): a separate process is killed in the middle of a job (os._exit, no cleanup), another process is started on
the same SQLite file, and the job resumes at the same step with no repeated action. No network: the child processes run offline."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from amber.core import faults
from amber.core.db import init_db
from amber.core.service import AmberService
from amber.core.state_machine import JobStateMachine

ROOT = Path(__file__).resolve().parent.parent
pytestmark = [pytest.mark.slow, pytest.mark.timeout(240)]      # real processes are started and killed; `pytest -m "not slow"` skips this file
BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
CHASE = "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "crash.db")
    init_db(path)
    return path


def child_env(db: str, **extra: str) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("AMBER_TEST_MODE", "AMBER_CRASH_AT_STEP", "AMBER_ENABLE_CRASH_ENDPOINT")}
    env.update({"AMBER_DB_PATH": db, "AMBER_OFFLINE_MODE": "1", "AMBER_LLM_CACHE": "off", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    env.update(extra)
    return env


def worker(db: str, job_id: str, crash_at: Optional[str] = None, timeout: int = 120) -> subprocess.CompletedProcess:
    """One worker process: recover, run the job until blocked or done, exit. `crash_at` ('S4' or 'S4:before') makes it die there."""
    extra = {"AMBER_ENABLE_CRASH_ENDPOINT": "1", "AMBER_CRASH_AT_STEP": crash_at} if crash_at else {}
    return subprocess.run([sys.executable, str(ROOT / "main.py"), "--run-job", job_id], cwd=str(ROOT), env=child_env(db, **extra),
                          capture_output=True, text=True, timeout=timeout)


def new_job(db: str, prompt: str) -> str:
    return AmberService(db_path=db, force_offline=True).create_job(prompt)["job_id"]


def q(db: str, sql: str, *params):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def step(db: str, step_id: str) -> Dict[str, object]:
    row = q(db, "SELECT status, retry_count, meta_json, output_json FROM plan_steps WHERE step_id = ?", step_id)[0]
    return {"status": row[0], "retry": row[1], "meta": json.loads(row[2] or "{}"), "output": row[3]}


def audit(db: str, event: str, job_id: Optional[str] = None) -> List[Dict[str, object]]:
    rows = q(db, "SELECT event_data FROM action_audit_log WHERE event_type = ?" + (" AND job_id = ?" if job_id else ""), *([event] + ([job_id] if job_id else [])))
    return [json.loads(r[0]) for r in rows]


def approve(db: str, job_id: str) -> None:
    """Record the human's decision only (the service's approve_action also runs the step; here the worker must be the one that does it)."""
    conductor = AmberService(db_path=db, force_offline=True).conductor
    approval_id = q(db, "SELECT approval_id FROM human_approvals WHERE job_id = ? AND status = 'PENDING'", job_id)[0][0]
    conductor.approve(job_id, approval_id, "APPROVE", "Priya Raman", "approved for the test")


# ------------------------------------------------------------------------------------------------ a worker killed in the middle of a job
class TestKilledWorker:
    def test_killed_after_the_tool_ran_and_before_the_commit_resumes_at_the_same_step(self, db):
        job = new_job(db, BUYOUT)
        crashed = worker(db, job, crash_at="S4")
        assert crashed.returncode == faults.EXIT_CODE, crashed.stderr[-600:]
        assert [step(db, s)["status"] for s in ("S1", "S2", "S3")] == ["COMPLETED"] * 3
        s4 = step(db, "S4")
        assert s4["status"] == "RUNNING" and s4["output"] is None, "the result of the step was never committed"
        assert q(db, "SELECT COUNT(*) FROM specialist_executions WHERE step_id = 'S4'")[0][0] == 0
        attempted = s4["meta"]["resolved_inputs"]
        assert audit(db, "CRASH_INJECTED", job)[0]["step_id"] == "S4"

        again = worker(db, job, crash_at="S4")             # the variable is still set: a restarted process must NOT die a second time
        assert again.returncode == 0, again.stderr[-600:]
        assert json.loads(again.stdout.strip().splitlines()[-1])["status"] == "WAITING_FOR_APPROVAL"
        s4 = step(db, "S4")
        assert s4["status"] == "COMPLETED" and s4["retry"] == 1 and s4["meta"]["resolved_inputs"] == attempted, "same step, same inputs"
        assert [step(db, s)["status"] for s in ("S5", "S6")] == ["COMPLETED"] * 2
        rec = audit(db, "RECOVERED_AFTER_CRASH", job)
        assert len(rec) == 1 and rec[0]["step_id"] == "S4" and rec[0]["attempt"] == 1
        assert q(db, "SELECT COUNT(*) FROM specialist_executions WHERE step_id = 'S4'")[0][0] == 1, "the step ran to completion once"

    def test_killed_before_the_tool_runs_resumes_the_same_way(self, db):
        job = new_job(db, BUYOUT)
        assert worker(db, job, crash_at="S2:before").returncode == faults.EXIT_CODE
        assert step(db, "S2")["status"] == "RUNNING" and step(db, "S1")["status"] == "COMPLETED" and step(db, "S3")["status"] == "PENDING"
        done = worker(db, job)
        assert done.returncode == 0 and json.loads(done.stdout.strip().splitlines()[-1])["status"] == "WAITING_FOR_APPROVAL"
        assert step(db, "S2")["status"] == "COMPLETED" and step(db, "S2")["retry"] == 1

    def test_two_crashes_at_different_steps_then_a_clean_finish(self, db):
        job = new_job(db, BUYOUT)
        assert worker(db, job, crash_at="S2").returncode == faults.EXIT_CODE
        assert worker(db, job, crash_at="S5").returncode == faults.EXIT_CODE      # the recovery of S2 happened inside this process before it died at S5
        assert step(db, "S2")["status"] == "COMPLETED" and step(db, "S5")["status"] == "RUNNING"
        done = worker(db, job)
        assert done.returncode == 0 and step(db, "S5")["status"] == "COMPLETED"
        assert sorted(r["step_id"] for r in audit(db, "RECOVERED_AFTER_CRASH", job)) == ["S2", "S5"]

    def test_a_job_with_no_crash_has_no_recovery_rows(self, db):
        job = new_job(db, BUYOUT)
        assert worker(db, job).returncode == 0
        assert audit(db, "RECOVERED_AFTER_CRASH", job) == [] and audit(db, "CRASH_INJECTED", job) == []

    def test_crash_injection_is_refused_without_the_dev_switch(self, db):
        job = new_job(db, BUYOUT)
        env = child_env(db, AMBER_CRASH_AT_STEP="S2")          # no AMBER_ENABLE_CRASH_ENDPOINT
        done = subprocess.run([sys.executable, str(ROOT / "main.py"), "--run-job", job], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0 and audit(db, "CRASH_INJECTED", job) == [], "a production process ignores the crash variable"


# ------------------------------------------------------------------------------------------------ killed around a Tier 3 action
class TestKilledAroundIrreversibleActions:
    def test_killed_after_the_po_was_issued_and_before_the_step_was_committed_gives_exactly_one_po(self, db):
        job = new_job(db, BUYOUT)
        assert worker(db, job).returncode == 0
        approve(db, job)
        assert worker(db, job, crash_at="S7").returncode == faults.EXIT_CODE
        assert q(db, "SELECT COUNT(*) FROM purchase_orders WHERE status = 'ISSUED'")[0][0] == 1, "the dangerous moment: the PO exists, the step still says RUNNING"
        assert step(db, "S7")["status"] == "RUNNING"
        done = worker(db, job)
        assert done.returncode == 0 and json.loads(done.stdout.strip().splitlines()[-1])["status"] == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1
        assert q(db, "SELECT COUNT(*) FROM idempotency_ledger WHERE status = 'COMMITTED'")[0][0] == 1
        assert len(audit(db, "DUPLICATE_SUPPRESSED", job)) == 1, "the second attempt found the first and did nothing"
        assert step(db, "S7")["status"] == "COMPLETED" and step(db, "REPORT")["status"] == "COMPLETED"

    def test_killed_after_the_emails_went_out_gives_exactly_one_email_per_vendor(self, db):
        job = new_job(db, CHASE)
        assert worker(db, job).returncode == 0
        vendors = q(db, "SELECT COUNT(DISTINCT to_address) FROM outbox_messages")[0][0]
        assert vendors >= 2
        approve(db, job)
        assert worker(db, job, crash_at="S5").returncode == faults.EXIT_CODE
        assert q(db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'")[0][0] == vendors
        assert worker(db, job).returncode == 0
        sent = q(db, "SELECT to_address FROM outbox_messages WHERE status = 'SENT'")
        assert len(sent) == vendors and len({s[0] for s in sent}) == vendors
        assert len(audit(db, "DUPLICATE_SUPPRESSED", job)) == 1 and q(db, "SELECT COUNT(*) FROM idempotency_ledger WHERE status = 'COMMITTED'")[0][0] == 1

    def test_a_pending_approval_survives_a_kill_and_is_not_staged_again(self, db):
        job = new_job(db, BUYOUT)
        assert worker(db, job).returncode == 0
        pending = q(db, "SELECT approval_id FROM human_approvals WHERE status = 'PENDING'")
        assert len(pending) == 1
        assert worker(db, job).returncode == 0                  # another worker starts later: the job just waits for the human
        assert q(db, "SELECT approval_id FROM human_approvals WHERE status = 'PENDING'") == pending


# ------------------------------------------------------------------------------------------------ recovery itself
class TestRecovery:
    def test_an_interrupted_step_is_counted_logged_and_put_back_to_pending(self, db):
        job = new_job(db, BUYOUT)
        service = AmberService(db_path=db, force_offline=True)
        service.conductor.tick(job)
        conn = sqlite3.connect(db)
        conn.execute("UPDATE plan_steps SET status = 'RUNNING' WHERE step_id = 'S2'")
        conn.commit()
        conn.close()
        report = AmberService(db_path=db, force_offline=True).startup_recovery(resume=False)
        assert report["resumed"] == [] and report["jobs"][0]["interrupted_steps"][0]["step_id"] == "S2"
        assert step(db, "S2")["status"] == "PENDING" and step(db, "S2")["retry"] == 1
        assert audit(db, "RECOVERED_AFTER_CRASH", job)[0]["outcome"] == "set back to PENDING"

    def test_a_step_that_keeps_killing_the_process_is_not_started_again(self, db):
        job = new_job(db, BUYOUT)
        conn = sqlite3.connect(db)
        conn.execute("UPDATE plan_steps SET status = 'RUNNING', retry_count = 3 WHERE step_id = 'S1'")
        conn.commit()
        conn.close()
        JobStateMachine(db_path=db).rehydrate_active_jobs()
        failed = step(db, "S1")
        assert failed["status"] == "FAILED" and q(db, "SELECT error_message FROM plan_steps WHERE step_id = 'S1'")[0][0].startswith("interrupted by a crash 4 times")

    def test_an_action_left_in_progress_is_not_thrown_away_by_the_recovery(self, db):
        job = new_job(db, BUYOUT)
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO idempotency_ledger (idempotency_key, job_id, action_type, target_entity_id, payload_hash, status) VALUES ('k', ?, 'create_po', ?, 'h', 'IN_PROGRESS')", (job, job))
        conn.commit()
        conn.close()
        JobStateMachine(db_path=db).rehydrate_active_jobs()
        assert q(db, "SELECT status FROM idempotency_ledger")[0][0] == "IN_PROGRESS", "the executor decides, from the side-effect table, when the step runs again"

    def test_jobs_that_were_executing_are_resumed_automatically_and_waiting_ones_are_left_alone(self, db):
        executing = new_job(db, BUYOUT)
        waiting = new_job(db, BUYOUT)
        service = AmberService(db_path=db, force_offline=True)
        service.execute_job(waiting)                                  # now waiting for approval
        service.conductor.tick(executing)
        report = AmberService(db_path=db, force_offline=True).startup_recovery(resume=True)
        assert report["resumed"] == [executing] and report["waiting_for_human"] == [waiting]
        deadline = time.time() + 60
        while time.time() < deadline and q(db, "SELECT status FROM jobs WHERE job_id = ?", executing)[0][0] != "WAITING_FOR_APPROVAL":
            time.sleep(0.2)
        assert q(db, "SELECT status FROM jobs WHERE job_id = ?", executing)[0][0] == "WAITING_FOR_APPROVAL"

    def test_manual_mode_leaves_the_job_for_a_person_to_resume(self, db, monkeypatch):
        job = new_job(db, BUYOUT)
        AmberService(db_path=db, force_offline=True).conductor.tick(job)
        monkeypatch.setenv("AMBER_RESUME_ON_START", "manual")
        report = AmberService(db_path=db, force_offline=True).startup_recovery()
        assert report["resume_mode"] == "manual" and report["resumed"] == [] and q(db, "SELECT status FROM jobs")[0][0] == "EXECUTING"


class TestInjectionSwitches:
    def test_arming_needs_the_dev_switch(self, monkeypatch):
        monkeypatch.delenv("AMBER_ENABLE_CRASH_ENDPOINT", raising=False)
        with pytest.raises(PermissionError):
            faults.arm("JOB-1")

    def test_a_bad_phase_is_refused(self, monkeypatch):
        monkeypatch.setenv("AMBER_CRASH_AT_STEP", "S4:sometime")
        with pytest.raises(ValueError):
            faults.configured()

    def test_nothing_happens_when_the_step_does_not_match(self, db, monkeypatch):
        monkeypatch.setenv("AMBER_ENABLE_CRASH_ENDPOINT", "1")
        monkeypatch.setenv("AMBER_CRASH_AT_STEP", "S4")
        monkeypatch.setattr(faults, "die", lambda: (_ for _ in ()).throw(AssertionError("must not die")))
        faults.maybe_crash(db, "JOB-1", "S3", "after")
        faults.maybe_crash(db, "JOB-1", "S4", "before")


# ------------------------------------------------------------------------------------------------ the real server, killed and started again
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(method: str, url: str, body: Optional[dict] = None, timeout: int = 30):
    data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def start_server(db: str, port: int, **extra: str) -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, str(ROOT / "main.py"), "--host", "127.0.0.1", "--port", str(port)], cwd=str(ROOT),
                            env=child_env(db, **extra), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"the server exited early with code {proc.returncode}")
        try:
            http("GET", f"http://127.0.0.1:{port}/health", timeout=2)
            return proc
        except (urllib.error.URLError, ConnectionError, OSError):
            time.sleep(0.3)
    proc.kill()
    raise AssertionError("the server did not start in 60 s")


def test_the_real_server_is_killed_by_the_crash_endpoint_and_the_next_server_resumes_the_job(db):
    port = free_port()
    server = start_server(db, port, AMBER_ENABLE_CRASH_ENDPOINT="1")
    try:
        job = http("POST", f"http://127.0.0.1:{port}/api/v1/jobs", {"prompt": BUYOUT, "project_id": "project-alpha"})["data"]["job_id"]
        try:
            http("POST", f"http://127.0.0.1:{port}/api/v1/jobs/{job}/simulate-crash", timeout=30)   # the process dies in the middle of the next step
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        assert server.wait(timeout=60) == faults.EXIT_CODE
    finally:
        if server.poll() is None:
            server.kill()
    assert step(db, "S1")["status"] == "RUNNING", "the first step was interrupted, nothing of it was committed"
    assert audit(db, "CRASH_INJECTED", job)

    second = start_server(db, port)             # a new process on the same file: it finds the job by itself
    try:
        deadline = time.time() + 90
        status = ""
        while time.time() < deadline:
            status = http("GET", f"http://127.0.0.1:{port}/api/v1/jobs/{job}")["data"]["status"]
            if status == "WAITING_FOR_APPROVAL":
                break
            time.sleep(0.5)
        assert status == "WAITING_FOR_APPROVAL", status
    finally:
        second.terminate()
        try:
            second.wait(timeout=20)
        except subprocess.TimeoutExpired:
            second.kill()
    assert step(db, "S1")["status"] == "COMPLETED" and step(db, "S1")["retry"] == 1
    assert len(audit(db, "RECOVERED_AFTER_CRASH", job)) == 1
    assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
