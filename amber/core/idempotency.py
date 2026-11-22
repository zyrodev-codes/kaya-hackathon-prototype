"""Cryptographic Idempotency Ledger for Amber Computer.

Guarantees zero-duplicate side-effects (e.g. duplicate PO dispatches or vendor emails)
using SHA-256 hashed action keys and SQLite atomic ledger claims per docs/DATABASE.md.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from typing import Any, Dict, Optional, Tuple

from amber.core.models import IdempotencyRecord, current_iso_time

logger = logging.getLogger("amber.core.idempotency")


class IdempotencyConflictError(Exception):
    """Raised when an operation with the same key is already committed or in progress."""
    pass


def compute_payload_hash(payload: Any) -> str:
    """Compute SHA-256 hash of a deterministic JSON serialization of payload."""
    if isinstance(payload, str):
        serialized = payload.strip()
    elif isinstance(payload, (dict, list)):
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    else:
        serialized = str(payload)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_idempotency_key(action_type: str, target_entity_id: str, payload: Any) -> Tuple[str, str]:
    """Generate SHA-256 idempotency key: SHA256(action_type + target_id + payload_hash).

    Returns:
        Tuple of (idempotency_key, payload_hash)
    """
    p_hash = compute_payload_hash(payload)
    key_material = f"{action_type.strip().upper()}:{target_entity_id.strip()}:{p_hash}"
    idem_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
    return idem_key, p_hash


def check_idempotency(conn: sqlite3.Connection, idempotency_key: str) -> Optional[IdempotencyRecord]:
    """Query the idempotency ledger for an existing record by key."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT idempotency_key, job_id, action_type, target_entity_id, payload_hash, status, result_payload, executed_at
        FROM idempotency_ledger
        WHERE idempotency_key = ?
        """,
        (idempotency_key,),
    )
    row = cursor.fetchone()
    cursor.close()
    if not row:
        return None
    return IdempotencyRecord(
        idempotency_key=row["idempotency_key"],
        job_id=row["job_id"],
        action_type=row["action_type"],
        target_entity_id=row["target_entity_id"],
        payload_hash=row["payload_hash"],
        status=row["status"],
        result_payload=row["result_payload"],
        executed_at=row["executed_at"],
    )


def claim_idempotency_slot(
    conn: sqlite3.Connection,
    idempotency_key: str,
    job_id: str,
    action_type: str,
    target_entity_id: str,
    payload_hash: str,
) -> bool:
    """Attempt an atomic claim on the idempotency ledger with 'IN_PROGRESS' status.

    Returns:
        True if successfully claimed.
    Raises:
        IdempotencyConflictError if already COMMITTED or IN_PROGRESS.
    """
    cursor = conn.cursor()
    try:
        # Check existing key
        cursor.execute(
            "SELECT status FROM idempotency_ledger WHERE idempotency_key = ?",
            (idempotency_key,),
        )
        existing = cursor.fetchone()
        if existing:
            status = existing["status"]
            if status == "COMMITTED":
                raise IdempotencyConflictError(
                    f"Action '{action_type}' on '{target_entity_id}' has already been COMMITTED."
                )
            elif status == "IN_PROGRESS":
                raise IdempotencyConflictError(
                    f"Action '{action_type}' on '{target_entity_id}' is currently IN_PROGRESS."
                )
            else:
                # If previously FAILED, allow re-claiming
                cursor.execute(
                    """
                    UPDATE idempotency_ledger
                    SET status = 'IN_PROGRESS', job_id = ?, executed_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (job_id, current_iso_time(), idempotency_key),
                )
                conn.commit()
                return True

        # Insert new IN_PROGRESS claim
        cursor.execute(
            """
            INSERT INTO idempotency_ledger (
                idempotency_key, job_id, action_type, target_entity_id, payload_hash, status, executed_at
            ) VALUES (?, ?, ?, ?, ?, 'IN_PROGRESS', ?)
            """,
            (idempotency_key, job_id, action_type, target_entity_id, payload_hash, current_iso_time()),
        )
        conn.commit()
        return True
    finally:
        cursor.close()


def commit_idempotency(
    conn: sqlite3.Connection,
    idempotency_key: str,
    result_payload: Any,
) -> None:
    """Commit an in-progress idempotency claim with cached result payload."""
    serialized = (
        result_payload
        if isinstance(result_payload, str)
        else json.dumps(result_payload, sort_keys=True)
    )
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE idempotency_ledger
        SET status = 'COMMITTED',
            result_payload = ?,
            executed_at = ?
        WHERE idempotency_key = ?
        """,
        (serialized, current_iso_time(), idempotency_key),
    )
    conn.commit()
    cursor.close()
    logger.info(f"Idempotency key committed: {idempotency_key}")


def fail_idempotency(
    conn: sqlite3.Connection,
    idempotency_key: str,
    error_message: Optional[str] = None,
) -> None:
    """Mark an idempotency slot as FAILED so it can be re-evaluated or retried."""
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE idempotency_ledger
        SET status = 'FAILED',
            result_payload = ?
        WHERE idempotency_key = ?
        """,
        (json.dumps({"error": error_message or "Execution failed"}), idempotency_key),
    )
    conn.commit()
    cursor.close()
    logger.warning(f"Idempotency key failed: {idempotency_key}")
