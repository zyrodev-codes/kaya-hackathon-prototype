"""Plan versions in the `job_plans` table (Execution_Plan 2.3 step 5, section 5.7)."""

from __future__ import annotations

import sqlite3
from typing import Optional

from amber.conductor.plan_models import PlanSpec
from amber.core.db import get_db_connection


def latest_version(job_id: str, db_path: Optional[str] = None) -> int:
    conn = get_db_connection(db_path)
    try:
        row = conn.execute("SELECT MAX(version) AS v FROM job_plans WHERE job_id = ?", (job_id,)).fetchone()
        return int(row["v"]) if row and row["v"] is not None else 0
    finally:
        conn.close()


def save_plan(job_id: str, plan: PlanSpec, reason: str = "INITIAL_PLAN", db_path: Optional[str] = None, conn: Optional[sqlite3.Connection] = None) -> int:
    """Store `plan` as the next version of the job's plan; returns the version number.

    With `conn` the row is written inside the caller's transaction (the caller commits), so a plan version and the steps that go with it
    are stored together or not at all.
    """
    own = conn is None
    c = get_db_connection(db_path) if own else conn
    try:
        row = c.execute("SELECT MAX(version) AS v FROM job_plans WHERE job_id = ?", (job_id,)).fetchone()
        version = (int(row["v"]) if row and row["v"] is not None else 0) + 1
        plan.version = version
        c.execute(
            "INSERT INTO job_plans (job_id, version, plan_json, reason) VALUES (?,?,?,?)",
            (job_id, version, plan.model_dump_json(), reason),
        )
        if own:
            c.commit()
        return version
    finally:
        if own:
            c.close()


def load_plan(job_id: str, version: Optional[int] = None, db_path: Optional[str] = None) -> Optional[PlanSpec]:
    conn = get_db_connection(db_path)
    try:
        if version is None:
            row = conn.execute("SELECT plan_json FROM job_plans WHERE job_id = ? ORDER BY version DESC LIMIT 1", (job_id,)).fetchone()
        else:
            row = conn.execute("SELECT plan_json FROM job_plans WHERE job_id = ? AND version = ?", (job_id, version)).fetchone()
        return PlanSpec.model_validate_json(row["plan_json"]) if row else None
    finally:
        conn.close()
