"""Tier 3 execution: the one place where an irreversible action (send an email or RFI, issue a PO) is performed (Execution_Plan 4.6).

Order of events for every Tier 3 call, after the approval check:

1. compute the idempotency key = SHA-256(action | job | the values of the tool's `idempotency_fields`). It does NOT contain the step id, so a re-plan
   that creates new step ids for the same vendor and purpose gets the same key;
2. key COMMITTED: return the stored result, do nothing, write `DUPLICATE_SUPPRESSED` to the audit log;
3. key IN_PROGRESS (a crash left it): reconcile. If the tool can see the side effect in its own table it is marked COMMITTED and its result returned;
   otherwise the claim is taken over and the action runs again (`ACTION_RECLAIMED` in the audit log);
4. otherwise claim the key, run the handler with the SAME SQLite transaction (`ctx.tx`), then write the ledger COMMITTED, the audit row and the
   side-effect rows with ONE commit. A crash before that commit leaves no side effect at all; after it, everything.

The side-effect tables (`outbox_messages`, `purchase_orders`) also carry `UNIQUE(idempotency_key)` as a second safety net.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Callable, Dict, Optional

from pydantic import BaseModel

from amber.core.db import get_db_connection
from amber.core.idempotency import (
    IdempotencyConflictError,
    check_idempotency,
    claim_idempotency_slot,
    compute_idempotency_key,
    fail_idempotency,
)
from amber.core.models import current_iso_time
from amber.tools.registry import ApprovalRequired, ToolContext, ToolResult, ToolSpec

logger = logging.getLogger("amber.tools.executor")


def identity_value(inputs: Dict[str, Any], path: str) -> Any:
    """Value of a (possibly dotted) input field for the idempotency identity; lists of plain values are sorted."""
    value: Any = inputs
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
        return sorted(value)
    return value


def action_key(spec: ToolSpec, ctx: ToolContext, inputs: Dict[str, Any]) -> str:
    """The idempotency key of this action. Same job + same tool + same identity values = same key, whatever the step id."""
    identity = {"job_id": ctx.job_id, **{f: identity_value(inputs, f) for f in spec.idempotency_fields}}
    return compute_idempotency_key(spec.name, ctx.job_id, identity)[0]


def _audit(conn: sqlite3.Connection, ctx: ToolContext, spec: ToolSpec, event: str, data: Dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) VALUES (?,?,3,?,?,?,?,?)",
        (ctx.job_id, event, "CONDUCTOR", spec.name, json.dumps({"step_id": ctx.step_id, "tool": spec.name, **data}, default=str), ctx.virtual_date, current_iso_time()),
    )


def _mark_committed(conn: sqlite3.Connection, key: str, result: ToolResult) -> None:
    """Ledger COMMITTED + result, without committing (the caller owns the transaction)."""
    conn.execute("UPDATE idempotency_ledger SET status = 'COMMITTED', result_payload = ?, executed_at = ? WHERE idempotency_key = ?",
                 (result.model_dump_json(), current_iso_time(), key))


def execute_t3(spec: ToolSpec, ctx: ToolContext, inp: BaseModel, inputs: Dict[str, Any], run: Callable[[ToolSpec, ToolContext, BaseModel], ToolResult]) -> ToolResult:
    grant = ctx.approval
    if grant is None or grant.tool_name != spec.name or grant.job_id != ctx.job_id or grant.step_id != ctx.step_id:
        raise ApprovalRequired(f"'{spec.name}' is a Tier 3 action and needs a human approval for this exact job and step.")

    identity = {"job_id": ctx.job_id, **{f: identity_value(inputs, f) for f in spec.idempotency_fields}}
    key, payload_hash = compute_idempotency_key(spec.name, ctx.job_id, identity)
    ctx.idempotency_key = key
    conn = get_db_connection(ctx.db_path)
    try:
        existing = check_idempotency(conn, key)

        if existing and existing.status == "COMMITTED":
            with conn:
                _audit(conn, ctx, spec, "DUPLICATE_SUPPRESSED", {"idempotency_key": key, "approval_id": grant.approval_id})
            previous = ToolResult.model_validate_json(existing.result_payload) if existing.result_payload else ToolResult()
            previous.already_done = True
            previous.summary = f"Already done earlier, nothing repeated. {previous.summary}".strip()
            return previous

        if existing and existing.status == "IN_PROGRESS":
            done = _reconcile(spec, ctx, inp, key)
            if done is not None:
                with conn:
                    _mark_committed(conn, key, done)
                    _audit(conn, ctx, spec, "ACTION_RECONCILED", {"idempotency_key": key, "what": "the side effect was already stored; the ledger was brought up to date"})
                done.already_done = True
                done.summary = f"Already done earlier (found after an interruption), nothing repeated. {done.summary}".strip()
                return done
            with conn:    # a crash left the claim and no side effect: take it over and run the action
                conn.execute("UPDATE idempotency_ledger SET executed_at = ?, job_id = ? WHERE idempotency_key = ? AND status = 'IN_PROGRESS'",
                             (current_iso_time(), ctx.job_id, key))
                _audit(conn, ctx, spec, "ACTION_RECLAIMED", {"idempotency_key": key, "what": "an earlier attempt was interrupted before it stored anything"})
        else:
            try:
                claim_idempotency_slot(conn, key, ctx.job_id, spec.name, ctx.job_id, payload_hash)
            except IdempotencyConflictError as exc:
                raise ApprovalRequired(f"'{spec.name}' is already running or done: {exc}") from exc
            except sqlite3.IntegrityError as exc:       # two executors claimed the same key at the same moment: one of them lost
                raise ApprovalRequired(f"'{spec.name}' is already being executed by another worker: {exc}") from exc

        ctx.tx = conn                                    # the handler writes its side effect inside this connection's transaction
        try:
            result = run(spec, ctx, inp)
            result.output.setdefault("idempotency_key", key)
            _mark_committed(conn, key, result)
            _audit(conn, ctx, spec, "ACTION_COMMITTED", {"idempotency_key": key, "approval_id": grant.approval_id, "summary": result.summary})
            conn.commit()                                # side effect + ledger + audit: one commit
            return result
        except BaseException as exc:
            conn.rollback()                              # nothing of the half-done action stays
            if isinstance(exc, Exception):
                fail_idempotency(conn, key, str(exc))
            raise
        finally:
            ctx.tx = None
    finally:
        conn.close()


def _reconcile(spec: ToolSpec, ctx: ToolContext, inp: BaseModel, key: str) -> Optional[ToolResult]:
    """Does the side effect of an IN_PROGRESS action already exist? Only the tool knows where it writes; `None` means no evidence."""
    if spec.reconcile is None:
        return None
    try:
        return spec.reconcile(ctx, inp, key)
    except Exception as exc:  # a failing check must not decide anything: run the action again, the handler is itself repeat-safe
        logger.warning("reconcile of %s failed: %s", spec.name, exc)
        return None
