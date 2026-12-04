"""Database management module for Amber Computer.

Implements SQLite 3 with Write-Ahead Logging (WAL), foreign key enforcement,
safe transaction wrappers, and schema migrations.

Schema version 2 (Execution_Plan tasks 1.7 / 1.8):
- ``plan_steps`` is keyed by ``(job_id, step_id)`` so step IDs such as ``STEP-001``
  can be reused by every job without one job overwriting another.
- Tables that reference a step carry ``job_id`` and use a composite foreign key.
- CHECK constraints that blocked a general agent were removed (specialist names,
  event types, artifact types). Values are validated in Python instead.
- New tables: ``job_plans``, ``llm_calls``, ``escalations``, ``outbox_messages``,
  ``purchase_orders``, ``project_record_updates`` (filled in by later phases).
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, Optional

logger = logging.getLogger("amber.core.db")

DEFAULT_DB_PATH = os.getenv("AMBER_DB_PATH", "data/amber_state.db")

SCHEMA_VERSION = 3

DDL_STATEMENTS = """
-- ============================================================================
-- TABLE 1: jobs
-- Master orchestration entity tracking long-horizon construction jobs
-- ============================================================================
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL DEFAULT 'project-alpha',
    job_prompt TEXT NOT NULL,
    current_phase TEXT NOT NULL DEFAULT 'INGESTION',
    status TEXT NOT NULL CHECK(status IN (
        'PLANNING', 'EXECUTING', 'WAITING_FOR_APPROVAL', 'WAITING_HUMAN', 'WAITING_EVENT',
        'COMPLETED', 'FAILED', 'CANCELLED'
    )),
    virtual_clock_date TEXT NOT NULL DEFAULT '2027-02-01T08:00:00Z',
    plan_version INTEGER NOT NULL DEFAULT 1,
    replan_count INTEGER NOT NULL DEFAULT 0,
    total_tokens_consumed INTEGER NOT NULL DEFAULT 0,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    updated_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_virtual_date ON jobs(virtual_clock_date);

-- ============================================================================
-- TABLE 2: job_plans
-- Every version of a job's plan (version 1 = original, later = re-plans)
-- ============================================================================
CREATE TABLE IF NOT EXISTS job_plans (
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'INITIAL_PLAN',
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    PRIMARY KEY (job_id, version)
);

-- ============================================================================
-- TABLE 3: plan_steps
-- Execution DAG steps decomposed by The Conductor. Step IDs are local to a job.
-- ============================================================================
CREATE TABLE IF NOT EXISTS plan_steps (
    step_id TEXT NOT NULL,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    assigned_specialist TEXT NOT NULL,
    tool_name TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN (
        'PENDING', 'RUNNING', 'COMPLETED', 'WAITING_APPROVAL', 'WAITING_HUMAN', 'WAITING_EVENT',
        'BLOCKED', 'FAILED', 'SKIPPED'
    )),
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    inputs_json TEXT,
    output_json TEXT,
    confidence_score REAL,
    error_message TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
    summary TEXT,
    meta_json TEXT,
    started_at TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    completed_at TEXT,
    PRIMARY KEY (job_id, step_id)
);

CREATE INDEX IF NOT EXISTS idx_plan_steps_job_status ON plan_steps(job_id, status);
CREATE INDEX IF NOT EXISTS idx_plan_steps_job_index ON plan_steps(job_id, step_index);

-- ============================================================================
-- TABLE 4: specialist_executions
-- One row per specialist / tool call: inputs, outputs, citations, real telemetry
-- ============================================================================
CREATE TABLE IF NOT EXISTS specialist_executions (
    execution_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    specialist_name TEXT NOT NULL,
    tool_name TEXT,
    input_payload TEXT NOT NULL,
    output_payload TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    confidence_score REAL,
    duration_ms INTEGER,
    model_id TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    FOREIGN KEY (job_id, step_id) REFERENCES plan_steps(job_id, step_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_specialist_step ON specialist_executions(job_id, step_id);

-- ============================================================================
-- TABLE 5: llm_calls
-- Every real LLM call: provider, model, tokens, latency and cost (no guesses)
-- ============================================================================
CREATE TABLE IF NOT EXISTS llm_calls (
    call_id TEXT PRIMARY KEY,
    job_id TEXT,
    step_id TEXT,
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    latency_ms INTEGER,
    cost_usd_list REAL,
    cost_usd_billed REAL,
    prompt_hash TEXT,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_llm_calls_job ON llm_calls(job_id);

-- ============================================================================
-- TABLE 6: idempotency_ledger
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
-- TABLE 7: action_audit_log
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
-- TABLE 8: project_artifacts
-- Deliverables generated during job execution (artifact_type validated in Python)
-- ============================================================================
CREATE TABLE IF NOT EXISTS project_artifacts (
    artifact_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_id TEXT,
    artifact_type TEXT NOT NULL,
    title TEXT NOT NULL,
    file_path TEXT,
    content_json TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'application/json',
    sha256_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_artifacts_job ON project_artifacts(job_id);

-- ============================================================================
-- TABLE 9: virtual_clock_events
-- Timeline events queued for future simulated dates (event_type validated in Python)
-- ============================================================================
CREATE TABLE IF NOT EXISTS virtual_clock_events (
    event_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    scheduled_virtual_time TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'PROCESSED', 'CANCELLED')),
    processed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_virtual_events_time_status ON virtual_clock_events(scheduled_virtual_time, status);

-- ============================================================================
-- TABLE 10: human_approvals
-- Mandatory gates for Tier 3 non-reversible actions
-- ============================================================================
CREATE TABLE IF NOT EXISTS human_approvals (
    approval_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    action_tier INTEGER NOT NULL DEFAULT 3,
    proposed_payload_json TEXT NOT NULL,
    payload_hash TEXT,
    risk_level TEXT NOT NULL CHECK(risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN (
        'PENDING', 'APPROVED', 'REJECTED', 'MODIFIED', 'EXPIRED', 'INVALIDATED'
    )),
    approval_token TEXT NOT NULL UNIQUE,
    approval_code_hash TEXT,
    expires_at TEXT,
    decided_by TEXT,
    decision_reason TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    FOREIGN KEY (job_id, step_id) REFERENCES plan_steps(job_id, step_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_approvals_job_status ON human_approvals(job_id, status);
CREATE INDEX IF NOT EXISTS idx_approvals_token ON human_approvals(approval_token);

-- ============================================================================
-- TABLE 11: escalations
-- Questions the agent could not answer alone (low confidence, missing context...)
-- ============================================================================
CREATE TABLE IF NOT EXISTS escalations (
    escalation_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    step_id TEXT,
    escalation_type TEXT NOT NULL,
    blocker TEXT NOT NULL,
    question TEXT,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    confidence_json TEXT,
    options_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'ANSWERED', 'CANCELLED')),
    answer_json TEXT,
    answered_by TEXT,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    answered_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_escalations_job_status ON escalations(job_id, status);

-- ============================================================================
-- TABLE 12: outbox_messages
-- Simulated outgoing email / RFI system (DRAFT -> SENT after human approval)
-- ============================================================================
CREATE TABLE IF NOT EXISTS outbox_messages (
    message_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'EMAIL',
    to_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK(status IN ('DRAFT', 'SENT', 'CANCELLED')),
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    sent_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_outbox_job ON outbox_messages(job_id);

-- ============================================================================
-- TABLE 13: purchase_orders
-- Simulated PO register (issued only after human approval)
-- ============================================================================
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    vendor_name TEXT NOT NULL,
    total_amount_usd REAL NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK(status IN ('DRAFT', 'ISSUED', 'CANCELLED')),
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW')),
    issued_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_po_job ON purchase_orders(job_id);

-- ============================================================================
-- TABLE 14: project_record_updates
-- Agent edits to project records (source documents stay read-only)
-- ============================================================================
CREATE TABLE IF NOT EXISTS project_record_updates (
    update_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    record_type TEXT NOT NULL,
    record_id TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    source_ref_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

CREATE INDEX IF NOT EXISTS idx_record_updates_project ON project_record_updates(project_id, record_type, record_id);

-- ============================================================================
-- Schema Migrations Table
-- ============================================================================
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES (1);
INSERT OR IGNORE INTO schema_migrations (version) VALUES (2);
INSERT OR IGNORE INTO schema_migrations (version) VALUES (3);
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

    # Mandatory PRAGMA directives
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


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {r[0] for r in rows}


def _current_schema_version(conn: sqlite3.Connection) -> int:
    """Return the highest applied schema version (0 = empty database)."""
    tables = _existing_tables(conn)
    if not tables:
        return 0
    if "schema_migrations" in tables:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        if row and row[0] is not None:
            return int(row[0])
    # Tables exist but no version marker: treat as the original (v1) schema.
    return 1


def _backup_database(conn: sqlite3.Connection, db_path: str, from_version: int) -> Optional[Path]:
    """Copy the current database to data/backups before a destructive schema reset."""
    if db_path == ":memory:":
        return None
    backup_dir = Path(db_path).parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backup_dir / f"amber_state_v{from_version}_{stamp}.db"
    dest = sqlite3.connect(str(backup_path))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return backup_path


def _reset_schema(conn: sqlite3.Connection) -> None:
    """Drop every table so the current DDL can recreate the schema from scratch."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        for name in sorted(_existing_tables(conn)):
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_2_to_3(conn: sqlite3.Connection) -> None:
    """v3 adds plan_steps.summary, plan_steps.meta_json and escalations.question (additive: no data is lost)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plan_steps)")}
    if "summary" not in cols:
        conn.execute("ALTER TABLE plan_steps ADD COLUMN summary TEXT")
    if "meta_json" not in cols:
        conn.execute("ALTER TABLE plan_steps ADD COLUMN meta_json TEXT")
    esc_cols = {r[1] for r in conn.execute("PRAGMA table_info(escalations)")}
    if "question" not in esc_cols:
        conn.execute("ALTER TABLE escalations ADD COLUMN question TEXT")
    conn.commit()


def init_db(db_path: Optional[str] = None) -> None:
    """Initialize database tables, indices, and schema migrations.

    An older (v1) database is backed up to ``<db dir>/backups/`` and then rebuilt:
    this is a local hackathon database, not production data.
    """
    path_str = db_path or DEFAULT_DB_PATH
    conn = get_db_connection(db_path)
    try:
        version = _current_schema_version(conn)
        if version == 2:
            _migrate_2_to_3(conn)
        elif 0 < version < SCHEMA_VERSION:
            backup = _backup_database(conn, path_str, version)
            logger.warning(
                "Database schema v%s is older than v%s: backed up to %s, then rebuilding.",
                version, SCHEMA_VERSION, backup,
            )
            _reset_schema(conn)
        conn.executescript(DDL_STATEMENTS)
        conn.commit()
        logger.info(f"Database successfully initialized at {path_str}")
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
