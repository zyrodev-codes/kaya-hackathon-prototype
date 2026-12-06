"""Crash injection for the restart test. Development only.

A real crash is the process dying with no chance to clean up: `os._exit`. Two ways to ask for one, both refused unless
`AMBER_ENABLE_CRASH_ENDPOINT=1` is set in the environment of the process:

* `AMBER_CRASH_AT_STEP=S4` makes the process die right AFTER the tool of step S4 ran and BEFORE its result is committed (the dangerous moment:
  a Tier 3 action may already be done while the step still says RUNNING). `AMBER_CRASH_AT_STEP=S4:before` dies after the step was marked
  RUNNING and before the tool runs.
* `POST /api/v1/jobs/{id}/simulate-crash` arms the crash for the next step of that job (see `arm`).

A crash happens once per (job, step): the injection is written to the audit log (`CRASH_INJECTED`) just before the process dies, and a
restarted process that still has the variable set does not die again.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from typing import Dict, Optional, Tuple

from amber.core.db import get_db_connection

logger = logging.getLogger("amber.faults")

EXIT_CODE = 86
_armed: Dict[str, str] = {}      # job id -> "before" | "after": armed through the endpoint (in memory: the process is about to die anyway)


def enabled() -> bool:
    return os.getenv("AMBER_ENABLE_CRASH_ENDPOINT", "").strip().lower() in ("1", "true", "yes")


def configured() -> Optional[Tuple[str, str]]:
    """(step id, phase) from AMBER_CRASH_AT_STEP, or None."""
    raw = os.getenv("AMBER_CRASH_AT_STEP", "").strip()
    if not raw:
        return None
    step, _, phase = raw.partition(":")
    phase = (phase or "after").lower()
    if phase not in ("before", "after"):
        raise ValueError(f"AMBER_CRASH_AT_STEP phase must be 'before' or 'after', got '{phase}'")
    return step, phase


def arm(job_id: str, phase: str = "after") -> None:
    """Make the process die during the next step of this job."""
    if not enabled():
        raise PermissionError("crash injection is switched off (set AMBER_ENABLE_CRASH_ENDPOINT=1 in the server's environment)")
    _armed[job_id] = phase


# ------------------------------------------------------------------------------------------------ tool failures (4.3)
def _audit_data(conn: sqlite3.Connection, job_id: str, event_type: str) -> list:
    """The `event_data` of every audit row of this type for this job, as dicts (matched in Python, never with text search)."""
    out = []
    for r in conn.execute("SELECT event_data FROM action_audit_log WHERE job_id = ? AND event_type = ?", (job_id, event_type)):
        try:
            out.append(json.loads(r[0]))
        except (TypeError, ValueError):
            continue
    return out


def env_faults() -> Dict[str, int]:
    """`AMBER_FAULTS="read_bids:2,level_bids:1"`: every job's first N calls of that tool fail (transient). Bad entries raise ValueError."""
    out: Dict[str, int] = {}
    for part in os.getenv("AMBER_FAULTS", "").split(","):
        part = part.strip()
        if not part:
            continue
        tool, sep, n = part.partition(":")
        if not tool.strip() or (sep and not n.strip().isdigit()):
            raise ValueError(f"AMBER_FAULTS entry '{part}' must look like tool:count")
        out[tool.strip()] = int(n) if sep else 1
    return out


def arm_tool_failure(db_path: Optional[str], job_id: str, tool: str, times: int, source: str) -> None:
    """Make the next `times` calls of `tool` in this job fail. Recorded in the audit log, so it survives a restart."""
    conn = get_db_connection(db_path)
    try:
        vd = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        with conn:
            conn.execute(
                "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                "VALUES (?,?,1,'SYSTEM','FAULT_INJECTION',?,?,STRFTIME('%Y-%m-%dT%H:%M:%fZ','NOW'))",
                (job_id, "FAULT_ARMED", json.dumps({"tool": tool, "times": times, "source": source}), vd["virtual_clock_date"] if vd else ""),
            )
    finally:
        conn.close()


def take_tool_failure(db_path: Optional[str], job_id: str, tool: str, step_id: str) -> Optional[str]:
    """If a failure is still owed for this tool in this job, record that it was injected and return its message; else None.

    Owed = what AMBER_FAULTS gives every job + what FAULT_ARMED rows armed (the TOOL_FAILURE event, the endpoint) - what FAULT_INJECTED rows used."""
    env_n = env_faults().get(tool, 0)
    conn = get_db_connection(db_path)
    try:
        armed = sum(int(d.get("times", 0)) for d in _audit_data(conn, job_id, "FAULT_ARMED") if d.get("tool") == tool)
        used = sum(1 for d in _audit_data(conn, job_id, "FAULT_INJECTED") if d.get("tool") == tool)
        owed = env_n + armed - used
        if owed <= 0:
            return None
        vd = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        n = used + 1
        with conn:
            conn.execute(
                "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                "VALUES (?,?,1,'SYSTEM','FAULT_INJECTION',?,?,STRFTIME('%Y-%m-%dT%H:%M:%fZ','NOW'))",
                (job_id, "FAULT_INJECTED", json.dumps({"tool": tool, "step_id": step_id, "n": n}), vd["virtual_clock_date"] if vd else ""),
            )
        return f"injected failure #{n} of {tool} (503 service unavailable)"
    finally:
        conn.close()


def die() -> None:  # pragma: no cover - the process ends here; tests replace this function
    os._exit(EXIT_CODE)


def maybe_crash(db_path: Optional[str], job_id: str, step_id: str, phase: str) -> None:
    """Called by the conductor at the two crash points of a step. Does nothing unless crash injection was asked for and enabled."""
    if not enabled():
        return
    want = configured()
    hit = (want is not None and want == (step_id, phase)) or _armed.get(job_id) == phase
    if not hit:
        return
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = get_db_connection(db_path)
        done = any(d.get("step_id") == step_id for d in _audit_data(conn, job_id, "CRASH_INJECTED"))
        if done:
            return                       # this step was already crashed once; the restarted process carries on
        _armed.pop(job_id, None)
        vd = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        with conn:
            conn.execute(
                "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                "VALUES (?,?,1,'SYSTEM','FAULT_INJECTION',?,?,STRFTIME('%Y-%m-%dT%H:%M:%fZ','NOW'))",
                (job_id, "CRASH_INJECTED", json.dumps({"step_id": step_id, "phase": phase, "pid": os.getpid()}), vd["virtual_clock_date"] if vd else ""),
            )
    finally:
        if conn is not None:
            conn.close()
    logger.error("CRASH INJECTED at step %s (%s): the process dies now", step_id, phase)
    die()
