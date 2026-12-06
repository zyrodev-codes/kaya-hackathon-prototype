"""The approval card a person sees before deciding. Everything on it is read from the stored approval and the job's own
step results; nothing is typed in here, so a changed price in the data files changes the card.

`build_view(db_path, row, include_code)` answers one `human_approvals` row as a dict. The human approval code is added only when the caller is the
approval card itself (`include_code=True`: the REST routes behind the UI); the job record, the journal, the WebSocket events and the MCP tools never
carry it, and nothing here ever carries the server-side token.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from amber.core.db import get_db_connection


def _loads(text: Optional[str], default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def _upstream(db_path: Optional[str], job_id: str) -> Dict[str, Dict[str, Any]]:
    """The newest completed step of each tool: {tool: {step_id, confidence, output, meta}} (a re-run after an event replaces the earlier one)."""
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute("SELECT step_id, tool_name, confidence_score, output_json, meta_json FROM plan_steps WHERE job_id = ? AND status = 'COMPLETED' "
                            "ORDER BY step_index", (job_id,)).fetchall()
    finally:
        conn.close()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        out[r["tool_name"]] = {"step_id": r["step_id"], "confidence": r["confidence_score"], "output": _loads(r["output_json"], {}), "meta": _loads(r["meta_json"], {})}
    return out


def _recipient(db_path: Optional[str], job_id: str, payload: Dict[str, Any]) -> Any:
    """Who the action goes to: the vendor's named contact for a PO (from the bid), the listed recipients for e-mails."""
    if payload.get("recipients"):
        return [{"name": r.get("vendor"), "email": r.get("to"), "subject": r.get("subject")} for r in payload["recipients"]]
    bid_id = payload.get("bid_id")
    if not bid_id:
        return None
    conn = get_db_connection(db_path)
    try:
        job = conn.execute("SELECT project_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    try:
        from amber.data.project_store import ProjectContext

        project = ProjectContext.load(job["project_id"] if job else "project-alpha")
        for pkg in project.packages():
            if not pkg.get("bid_doc_id"):
                continue
            for bid in project.bids(pkg):
                if bid["bid_id"] == bid_id:
                    return {"name": bid["vendor_name"], "contact_person": bid.get("contact_person"), "email": bid.get("contact_email")}
    except Exception:    # a card is still useful without the contact
        return {"name": payload.get("vendor")}
    return {"name": payload.get("vendor")}


def build_view(db_path: Optional[str], row: Any, include_code: bool = False) -> Dict[str, Any]:
    from amber.core.signing import approval_code

    payload = _loads(row["proposed_payload_json"], {})
    job_id, approval_id = row["job_id"], row["approval_id"]
    conn = get_db_connection(db_path)
    try:
        gate = conn.execute("SELECT meta_json FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, row["step_id"])).fetchone()
    finally:
        conn.close()
    gate_meta = _loads(gate["meta_json"] if gate else None, {})
    steps = _upstream(db_path, job_id)

    vendor = payload.get("vendor")
    forecast = steps.get("forecast_schedule", {}).get("output", {})
    evaluation = next((e for e in forecast.get("vendor_evaluations", []) if e.get("vendor_name") == vendor), None)
    schedule_effect = None
    if evaluation or payload.get("float_days") is not None:
        schedule_effect = {
            "float_days": payload.get("float_days", (evaluation or {}).get("total_float_remaining_days")),
            "float_range_days": (evaluation or {}).get("float_range_days"),
            "pessimistic_float_days": (evaluation or {}).get("pessimistic_float_remaining_days"),
            "latest_order_date": (evaluation or {}).get("latest_order_date"),
            "lead_time_weeks": payload.get("lead_time_weeks"),
            "statement": (evaluation or {}).get("critical_path_impact_statement"),
            "source": "forecast_schedule step " + steps["forecast_schedule"]["step_id"] if "forecast_schedule" in steps else None,
        }

    selection = steps.get("select_vendor", {})
    confidence: Optional[Dict[str, Any]] = None
    if steps:
        confidence = {
            "overall": selection.get("output", {}).get("decision_confidence", selection.get("confidence")),
            "breakdown": selection.get("output", {}).get("confidence_breakdown") or selection.get("meta", {}).get("confidence_breakdown"),
            "steps": [{"step_id": s["step_id"], "tool": tool, "confidence": s["confidence"]} for tool, s in steps.items() if s["confidence"] is not None],
        }

    rejected = (payload.get("comparison_diff") or {}).get("disqualified_vendors", [])
    budget, variance = payload.get("budget_allocated_usd"), payload.get("budget_variance_usd")
    view: Dict[str, Any] = {
        "approval_id": approval_id, "job_id": job_id, "step_id": row["step_id"], "status": row["status"],
        "action_type": row["action_type"], "action_tier": row["action_tier"], "risk_level": row["risk_level"],
        "what_will_happen": {"action_type": row["action_type"], "summary": payload.get("summary")},
        "to_whom": _recipient(db_path, job_id, payload),
        "amount": {"total_amount_usd": payload.get("total_amount_usd"), "budget_allocated_usd": budget, "budget_variance_usd": variance,
                   "within_budget": (variance is not None and variance <= 0)} if payload.get("total_amount_usd") is not None else None,
        "schedule_effect": schedule_effect,
        "sources": payload.get("verifiable_citations", []),
        "confidence": confidence,
        "alternatives_rejected": rejected,
        "exact_payload": payload, "payload_hash": row["payload_hash"],
        "staged_at": row["created_at"], "expires_at": row["expires_at"],
        "routing": gate_meta.get("routing"), "supersedes": payload.get("supersedes"),
        "decided_by": row["decided_by"], "decision_reason": row["decision_reason"], "decided_at": row["decided_at"],
        # flat fields the workstation already reads
        "summary": payload.get("summary"), "cost_impact_usd": payload.get("total_amount_usd"), "budget_allocated_usd": budget, "budget_variance_usd": variance,
        "schedule_float_impact_days": payload.get("float_days"), "proposed_payload": payload, "comparison_diff": payload.get("comparison_diff"),
        "verifiable_citations": payload.get("verifiable_citations", []),
    }
    if include_code and row["status"] == "PENDING":
        view["human_code"] = approval_code(approval_id, job_id, row["payload_hash"])
        view["human_code_note"] = ("Give this code to an AI assistant only if you want it to record your decision for you (MCP). "
                                   "Approving in this window needs no code.")
    return view
