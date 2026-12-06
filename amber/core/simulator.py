"""Multi-Day Discrete Event Simulator and Virtual Clock for Amber Computer.

Enables asynchronous time-stepping (advance_time(days=N)), event priority queues,
delayed vendor reply delivery, and disruption injection per docs/DATABASE.md Section 4.3
and docs/API_CONTRACT.md Section 3.4.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from pydantic import BaseModel, Field

from amber.core.db import get_db_connection, transaction_context
from amber.core.models import (
    ActionAuditLog,
    VirtualClockEvent,
    current_iso_time,
)

logger = logging.getLogger("amber.core.simulator")

DEFAULT_SIM_START = "2027-02-01T08:00:00Z"


class SimulatedClockEvent(BaseModel):
    """Event queued in discrete simulator timeline."""

    event_id: str
    job_id: str
    scheduled_virtual_time: str
    event_type: str
    payload: Dict[str, Any]
    status: str = "PENDING"
    processed_at: Optional[str] = None


class SimulationAdvanceResult(BaseModel):
    """Result returned when virtual simulation time is stepped forward."""

    previous_virtual_time: str
    current_virtual_time: str
    advanced_days: int
    dequeued_events: List[SimulatedClockEvent] = Field(default_factory=list)
    re_evaluations_triggered: List[str] = Field(default_factory=list)
    handled_events: List[Dict[str, Any]] = Field(default_factory=list, description="What each registered handler answered for each event (4.1).")


class DiscreteEventSimulator:
    """Controls the virtual simulation clock and event priority queue."""

    def __init__(
        self,
        db_conn: Optional[sqlite3.Connection] = None,
        db_path: Optional[str] = None,
        initial_virtual_time: str = DEFAULT_SIM_START,
    ):
        self._db_path = db_path
        self._external_conn = db_conn
        self.current_virtual_time = initial_virtual_time
        self.initial_virtual_time = initial_virtual_time
        self._event_handlers: Dict[str, List[Callable[[SimulatedClockEvent], Any]]] = {}

    def _get_conn(self) -> sqlite3.Connection:
        if self._external_conn:
            return self._external_conn
        return get_db_connection(self._db_path)

    def register_handler(
        self,
        event_type: str,
        handler: Callable[[SimulatedClockEvent], Any],
    ) -> None:
        """Register a callback handler for a specific clock event type."""
        if event_type not in self._event_handlers:
            self._event_handlers[event_type] = []
        self._event_handlers[event_type].append(handler)

    def schedule_event(
        self,
        event_id: str,
        scheduled_virtual_time: str,
        event_type: str,
        payload: Dict[str, Any],
        job_id: str = "job-alpha-001",
    ) -> None:
        """Persist a discrete event to the virtual_clock_events table."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            with transaction_context(conn) as cursor:
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO virtual_clock_events (
                        event_id, job_id, scheduled_virtual_time, event_type, payload_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
                    """,
                    (
                        event_id,
                        job_id,
                        scheduled_virtual_time,
                        event_type,
                        json.dumps(payload),
                        current_iso_time(),
                    ),
                )
            logger.info(f"Scheduled virtual event {event_id} ({event_type}) for {scheduled_virtual_time}")
        finally:
            if close_after:
                conn.close()

    def load_seed_mailbox_events(
        self,
        mailbox_json_path: Union[str, Path],
        job_id: str = "job-alpha-001",
    ) -> int:
        """Load simulated future events from project_mailbox.json into the queue."""
        p = Path(mailbox_json_path)
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)

        scheduled_count = 0
        for evt in data.get("simulated_future_events", []):
            self.schedule_event(
                event_id=evt["event_id"],
                scheduled_virtual_time=evt["scheduled_virtual_time"],
                event_type=evt["event_type"],
                payload=evt.get("payload", {}),
                job_id=job_id,
            )
            scheduled_count += 1

        logger.info(f"Loaded {scheduled_count} future simulation events from {p.name}")
        return scheduled_count

    def get_simulation_state(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        """Return current virtual time, elapsed days, and pending event count."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            cursor = conn.cursor()
            # If job_id specified, read virtual_clock_date from jobs table
            if job_id:
                cursor.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,))
                row = cursor.fetchone()
                if row:
                    self.current_virtual_time = row["virtual_clock_date"]

            # Count pending events
            if job_id:
                cursor.execute(
                    "SELECT COUNT(*) as cnt, MIN(scheduled_virtual_time) as next_event FROM virtual_clock_events WHERE job_id = ? AND status = 'PENDING'",
                    (job_id,),
                )
            else:
                cursor.execute(
                    "SELECT COUNT(*) as cnt, MIN(scheduled_virtual_time) as next_event FROM virtual_clock_events WHERE status = 'PENDING'"
                )
            stat = cursor.fetchone()
            pending_count = stat["cnt"] if stat else 0
            next_time = stat["next_event"] if stat else None

            # Calculate elapsed days
            t_start = datetime.fromisoformat(self.initial_virtual_time.replace("Z", "+00:00"))
            t_curr = datetime.fromisoformat(self.current_virtual_time.replace("Z", "+00:00"))
            elapsed_days = (t_curr - t_start).days

            cursor.close()
            return {
                "current_virtual_time": self.current_virtual_time,
                "elapsed_simulated_days": max(0, elapsed_days),
                "pending_events_count": pending_count,
                "next_event_scheduled_at": next_time,
            }
        finally:
            if close_after:
                conn.close()

    def advance_time(
        self,
        days: int = 1,
        job_id: str = "job-alpha-001",
    ) -> SimulationAdvanceResult:
        """Step the virtual simulation clock forward by N calendar days.

        Dequeues all pending events scheduled at or before the new virtual date,
        updates job clock, records audit logs, and invokes registered callbacks.
        """
        if days < 1:
            raise ValueError("days_to_advance must be at least 1")

        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            # Read the job's own virtual clock so projects with different baseline dates never jump to a stale global clock.
            if job_id:
                row = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if row and row["virtual_clock_date"]:
                    self.current_virtual_time = row["virtual_clock_date"]
            # Parse current time
            curr_dt = datetime.fromisoformat(self.current_virtual_time.replace("Z", "+00:00"))
            new_dt = curr_dt + timedelta(days=days)
            new_time_str = new_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            previous_time_str = self.current_virtual_time

            dequeued_events: List[SimulatedClockEvent] = []
            re_evaluations: List[str] = []

            with transaction_context(conn) as cursor:
                # 1. Advance virtual clock date on the job
                cursor.execute(
                    """
                    UPDATE jobs 
                    SET virtual_clock_date = ?, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (new_time_str, current_iso_time(), job_id),
                )

                # 2. Select pending events up to new_time_str
                cursor.execute(
                    """
                    SELECT event_id, job_id, scheduled_virtual_time, event_type, payload_json
                    FROM virtual_clock_events
                    WHERE job_id = ?
                      AND status = 'PENDING'
                      AND scheduled_virtual_time <= ?
                    ORDER BY scheduled_virtual_time ASC
                    """,
                    (job_id, new_time_str),
                )
                rows = cursor.fetchall()

                # 3. Mark selected events as PROCESSED
                proc_time = current_iso_time()
                for r in rows:
                    p_data = json.loads(r["payload_json"])
                    sim_evt = SimulatedClockEvent(
                        event_id=r["event_id"],
                        job_id=r["job_id"],
                        scheduled_virtual_time=r["scheduled_virtual_time"],
                        event_type=r["event_type"],
                        payload=p_data,
                        status="PROCESSED",
                        processed_at=proc_time,
                    )
                    dequeued_events.append(sim_evt)

                    cursor.execute(
                        """
                        UPDATE virtual_clock_events
                        SET status = 'PROCESSED', processed_at = ?
                        WHERE event_id = ?
                        """,
                        (proc_time, r["event_id"]),
                    )
                    # the event is logged in the same transaction that marks it processed
                    cursor.execute(
                        "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                        "VALUES (?, 'EVENT_RECEIVED', 1, 'SYSTEM', 'EVENT_SIMULATOR', ?, ?, ?)",
                        (job_id, json.dumps({"event_id": r["event_id"], "event_type": r["event_type"], "scheduled_virtual_time": r["scheduled_virtual_time"],
                                             "payload": p_data}, default=str), new_time_str, proc_time),
                    )

                    # Trigger re-evaluation topics based on event types
                    if r["event_type"] == "VENDOR_EMAIL_RECEIVED":
                        re_evaluations.append(f"VENDOR_EMAIL_PROCESSED:{r['event_id']}")
                    elif r["event_type"] == "SUPPLY_CHAIN_LEAD_TIME_SLIP":
                        re_evaluations.append("CRITICAL_PATH_FLOAT_RECALCULATION")
                    elif r["event_type"] == "MISSING_DOCUMENT_NOTICE":
                        re_evaluations.append("MILESTONE_ACTION_REQUIRED")

                # Always trigger overdue audit when clock advances
                re_evaluations.append("SUBMITTAL_TRACKER_OVERDUE_AUDIT")

                # 4. Record simulation advance in action_audit_log
                audit_meta = json.dumps({
                    "previous_time": previous_time_str,
                    "new_time": new_time_str,
                    "days_advanced": days,
                    "dequeued_count": len(dequeued_events),
                })
                cursor.execute(
                    """
                    INSERT INTO action_audit_log (
                        job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at
                    ) VALUES (?, 'SIMULATION_ADVANCED', 2, 'SYSTEM', 'EVENT_SIMULATOR', ?, ?, ?)
                    """,
                    (job_id, audit_meta, new_time_str, current_iso_time()),
                )

            # Update in-memory state
            self.current_virtual_time = new_time_str

            # Dispatch registered handlers; what they answer is returned to the caller (not a constant list)
            handled: List[Dict[str, Any]] = []
            for evt in dequeued_events:
                handlers = self._event_handlers.get(evt.event_type, [])
                for h in handlers:
                    try:
                        answer = h(evt)
                        if isinstance(answer, dict):
                            handled.append(answer)
                    except Exception as err:
                        logger.error(f"Error executing handler for {evt.event_id}: {err}")
                        handled.append({"event_id": evt.event_id, "event_type": evt.event_type, "handled": False, "outcome": "ERROR", "summary": str(err)})
                if not handlers:
                    handled.append({"event_id": evt.event_id, "event_type": evt.event_type, "handled": False, "outcome": "NO_HANDLER",
                                    "summary": "no handler is registered for this event type"})

            return SimulationAdvanceResult(
                previous_virtual_time=previous_time_str,
                current_virtual_time=new_time_str,
                advanced_days=days,
                dequeued_events=dequeued_events,
                re_evaluations_triggered=list(set(re_evaluations)),
                handled_events=handled,
            )
        finally:
            if close_after:
                conn.close()

    def inject_disruption(
        self,
        event_type: str,
        payload: Dict[str, Any],
        job_id: str = "job-alpha-001",
        delay_days: int = 0,
    ) -> str:
        """Inject an external disruption (e.g. factory delay or notice) into the event queue."""
        curr_dt = datetime.fromisoformat(self.current_virtual_time.replace("Z", "+00:00"))
        sched_dt = curr_dt + timedelta(days=delay_days)
        sched_str = sched_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        event_id = f"EVT-DISRUPT-{datetime.now(timezone.utc).strftime('%H%M%S%f')[:8]}"
        self.schedule_event(
            event_id=event_id,
            scheduled_virtual_time=sched_str,
            event_type=event_type,
            payload=payload,
            job_id=job_id,
        )
        return event_id
