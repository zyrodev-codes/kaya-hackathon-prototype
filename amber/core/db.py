"""Database management module for Amber Computer.

Implements SQLite 3 with Write-Ahead Logging (WAL), foreign key enforcement,
safe transaction wrappers, and schema migrations per docs/DATABASE.md.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from pathlib import Path
from typing import Generator, Optional

logger = logging.getLogger("amber.core.db")

DEFAULT_DB_PATH = os.getenv("AMBER_DB_PATH", "data/amber_state.db")

DDL_STATEMENTS = """
-- ============================================================================
-- TABLE 1: jobs
-- Master orchestration entity tracking long-horizon construction jobs
-- ============================================================================
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    job_prompt TEXT NOT NULL,
    current_phase TEXT NOT NULL DEFAULT 'INGESTION',
    status TEXT NOT NULL CHECK(status IN ('PLANNING', 'EXECUTING', 'WAITING_FOR_APPROVAL', 'COMPLETED', 'FAILED', 'CANCELLED')),
    virtual_clock_date TEXT NOT NULL,
    total_tokens_consumed INTEGER NOT NULL DEFAULT 0,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    updated_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_virtual_date ON jobs(virtual_clock_date);

-- ============================================================================
-- TABLE 2: plan_steps
-- Execution Directed Acyclic Graph (DAG) steps decomposed by The Conductor
-- ============================================================================
CREATE TABLE IF NOT EXISTS plan_steps (
    step_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    assigned_specialist TEXT NOT NULL CHECK(assigned_specialist IN ('CONDUCTOR', 'SUBMITTAL_TRACKER', 'SPEC_INSPECTOR', 'BID_ANALYST', 'SCHEDULE_CPM')),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'RUNNING', 'COMPLETED', 'BLOCKED', 'FAILED', 'SKIPPED')),
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    output_json TEXT,
    confidence_score REAL,
    error_message TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_plan_steps_job_status ON plan_steps(job_id, status);
CREATE INDEX IF NOT EXISTS idx_plan_steps_job_index ON plan_steps(job_id, step_index);

-- ============================================================================
-- TABLE 3: specialist_executions
-- Granular input/output traces and citation records from vertical domain agents
-- ============================================================================
CREATE TABLE IF NOT EXISTS specialist_executions (
    execution_id TEXT PRIMARY KEY,
    step_id TEXT NOT NULL REFERENCES plan_steps(step_id) ON DELETE CASCADE,
    specialist_name TEXT NOT NULL,
    input_payload TEXT NOT NULL,
    output_payload TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    confidence_score REAL NOT NULL,
    duration_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_specialist_step ON specialist_executions(step_id);

-- ============================================================================
-- TABLE 4: idempotency_ledger
-- Cryptographic ledger preventing duplicate execution of non-reversible actions
-- ============================================================================
CREATE TABLE IF NOT EXISTS idempotency_ledger (
    idempotency_key TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    action_type TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('IN_PROGRESS', 'COMMITTED', 'FAILED')),
    result_payload TEXT,
    executed_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_idempotency_job ON idempotency_ledger(job_id);

-- ============================================================================
-- TABLE 5: action_audit_log
-- Immutable, append-only compliance audit trail for all system state changes
-- ============================================================================
CREATE TABLE IF NOT EXISTS action_audit_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    action_tier INTEGER NOT NULL CHECK(action_tier IN (1, 2, 3)),
    actor_type TEXT NOT NULL CHECK(actor_type IN ('CONDUCTOR', 'SPECIALIST', 'HUMAN_USER', 'SYSTEM')),
    actor_id TEXT NOT NULL,
    event_data TEXT NOT NULL,
    virtual_date TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_audit_log_job_time ON action_audit_log(job_id, created_at);

-- ============================================================================
-- TABLE 6: project_artifacts
-- Deliverables generated during job execution (Bid matrices, POs, Transmittals)
-- ============================================================================
CREATE TABLE IF NOT EXISTS project_artifacts (
    artifact_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_id TEXT REFERENCES plan_steps(step_id) ON DELETE SET NULL,
    artifact_type TEXT NOT NULL CHECK(artifact_type IN ('BID_LEVELING_MATRIX', 'PURCHASE_ORDER_PACKAGE', 'VENDOR_TRANSMITTAL', 'CPM_FLOAT_REPORT', 'SPEC_COMPLIANCE_MATRIX')),
    title TEXT NOT NULL,
    file_path TEXT,
    content_json TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'application/json',
    sha256_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_artifacts_job ON project_artifacts(job_id);

-- ============================================================================
-- TABLE 7: virtual_clock_events
-- Discrete timeline events queued for future simulated calendar timestamps
-- ============================================================================
CREATE TABLE IF NOT EXISTS virtual_clock_events (
    event_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    scheduled_virtual_time TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('VENDOR_EMAIL_RECEIVED', 'SUPPLY_CHAIN_LEAD_TIME_SLIP', 'MISSING_DOCUMENT_NOTICE', 'SUBMITTAL_VARIANCE_DISCOVERED')),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'PROCESSED', 'CANCELLED')),
    processed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_virtual_events_time_status ON virtual_clock_events(scheduled_virtual_time, status);

-- ============================================================================
-- TABLE 8: human_approvals
-- Mandatory gates for Tier 3 non-reversible contractual actions
-- ============================================================================
CREATE TABLE IF NOT EXISTS human_approvals (
    approval_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_id TEXT NOT NULL REFERENCES plan_steps(step_id) ON DELETE CASCADE,
    action_type TEXT NOT NULL,
    action_tier INTEGER NOT NULL DEFAULT 3,
    proposed_payload_json TEXT NOT NULL,
    risk_level TEXT NOT NULL CHECK(risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'APPROVED', 'REJECTED', 'MODIFIED')),
    approval_token TEXT NOT NULL UNIQUE,
    decided_by TEXT,
    decision_reason TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_approvals_job_status ON human_approvals(job_id, status);
CREATE INDEX IF NOT EXISTS idx_approvals_token ON human_approvals(approval_token);

-- ============================================================================
-- Schema Migrations Table
-- ============================================================================
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES (1);
"""


def get_db_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Return a configured SQLite connection with WAL mode and PRAGMA directives.

    Args:
        db_path: Path to SQLite database file. Defaults to AMBER_DB_PATH or 'data/amber_state.db'.
                 Can be ':memory:' for transient unit tests.
    """
    path_str = db_path or DEFAULT_DB_PATH
    if path_str != ":memory:":
        parent_dir = Path(path_str).parent
        parent_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path_str, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row

    # Execute mandatory PRAGMA directives from docs/DATABASE.md
    cursor = conn.cursor()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.execute("PRAGMA temp_store = MEMORY;")
    cursor.execute("PRAGMA encoding = 'UTF-8';")

    if path_str != ":memory:":
        cursor.execute("PRAGMA journal_mode = WAL;")
        cursor.execute("PRAGMA synchronous = NORMAL;")
        cursor.execute("PRAGMA cache_size = -64000;")

    cursor.close()
    return conn


@contextlib.contextmanager
def transaction_context(conn: sqlite3.Connection) -> Generator[sqlite3.Cursor, None, None]:
    """Provide a transactional cursor context that commits on success and rolls back on failure."""
    cursor = conn.cursor()
    try:
        yield cursor
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.error(f"Transaction rolled back due to error: {exc}")
        raise
    finally:
        cursor.close()


def init_db(db_path: Optional[str] = None) -> None:
    """Initialize database tables, indices, and schema migrations."""
    conn = get_db_connection(db_path)
    try:
        conn.executescript(DDL_STATEMENTS)
        conn.commit()
        logger.info(f"Database successfully initialized at {db_path or DEFAULT_DB_PATH}")
    finally:
        conn.close()


def verify_db_integrity(db_path: Optional[str] = None) -> bool:
    """Run PRAGMA integrity_check to verify database file health."""
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA integrity_check;")
        result = cursor.fetchone()
        status = result[0] if result else "unknown"
        return status.lower() == "ok"
    finally:
        conn.close()


def run_wal_checkpoint(db_path: Optional[str] = None, mode: str = "TRUNCATE") -> bool:
    """Execute a WAL checkpoint to flush journal back to the main database file."""
    allowed_modes = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
    mode_clean = mode.strip().upper()
    if mode_clean not in allowed_modes:
        raise ValueError(f"Invalid WAL checkpoint mode '{mode}'. Allowed: {allowed_modes}")
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(f"PRAGMA wal_checkpoint({mode_clean});")
        res = cursor.fetchone()
        cursor.close()
        return res is not None and res[0] == 0
    finally:
        conn.close()


def vacuum_db(db_path: Optional[str] = None) -> bool:
    """Rebuild database file, repacking it into a minimal amount of disk space."""
    conn = get_db_connection(db_path)
    try:
        conn.execute("VACUUM;")
        return True
    finally:
        conn.close()
