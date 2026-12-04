"""Helpers for tests that drive a whole job through the Conductor on a temporary SQLite database."""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor
from amber.core.db import init_db
from amber.core.state_machine import JobStateMachine
from amber.data.project_store import ProjectContext
from llm_fakes import NoLLM

NO_SLEEP = lambda s: None  # noqa: E731


def make_job(db: str, prompt: str, job_id: str = "JOB-1", llm: Any = None, conductor: Optional[Conductor] = None,
             project_id: str = "project-alpha") -> Conductor:
    """Create the job row, plan it deterministically (no LLM), start it, and return the conductor."""
    init_db(db)
    project = ProjectContext.load(project_id)
    JobStateMachine(db_path=db).create_job(job_id, prompt, f"{project.baseline_date}T08:00:00Z", project_id)
    outcome = Planner.plan(prompt, project=project, llm=NoLLM(), job_id=job_id, db_path=db)
    assert outcome.status == "PLANNED", outcome.reason
    cond = conductor or Conductor(db_path=db, llm=llm if llm is not None else NoLLM(), sleep=NO_SLEEP)
    cond.start(job_id, outcome.plan)
    return cond


def q(db: str, sql: str, *params):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def statuses(cond: Conductor, job_id: str = "JOB-1") -> Dict[str, str]:
    return {s.step_id: s.status for s in cond.steps(job_id)}


def tool_output(cond: Conductor, tool: str, job_id: str = "JOB-1") -> Dict[str, Any]:
    """Stored output of the first completed step that ran `tool`."""
    for s in cond.steps(job_id):
        if s.tool == tool and s.status in ("COMPLETED", "WAITING_HUMAN") and s.output is not None:
            return s.output
    raise AssertionError(f"no stored output for tool {tool}")


def approval_card(db: str, job_id: str = "JOB-1") -> Dict[str, Any]:
    import json

    rows = q(db, "SELECT proposed_payload_json FROM human_approvals WHERE job_id = ? AND status = 'PENDING'", job_id)
    assert rows, "no pending approval"
    return json.loads(rows[0][0])
