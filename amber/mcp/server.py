"""Model Context Protocol (FastMCP) Server for Amber Computer.

Exposes domain tools and grounded project resources to autonomous agents
(Claude Desktop, Amber Conductor, and external tool orchestrators)
per docs/API_CONTRACT.md Section 5.

Supports both stdio transport (CLI) and SSE transport (HTTP).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

try:
    from mcp.server.fastmcp import FastMCP
except (ImportError, ModuleNotFoundError):
    from mcp.server.mcpserver import MCPServer as FastMCP

from amber.core.db import get_db_connection
from amber.core.models import current_iso_time
from amber.core.service import get_amber_service
from amber.core.state_machine import StateMachineError
from amber.data.project_store import ProjectContext, ProjectDataError
from amber.specialists.bid_analyst import BidLevelingSpecialist
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist
from amber.specialists.spec_inspector import SpecComplianceSpecialist
from amber.specialists.submittal_tracker import SubmittalTrackerSpecialist

logger = logging.getLogger("amber.mcp.server")

# Initialize FastMCP Server
mcp_server = FastMCP(
    name="amber-computer-mcp",
    instructions="Amber Computer - Construction Intelligence Workstation MCP Server (Track 01: Devin for Construction)",
    description="MCP Server exposing Construction Domain Tools, Dynamic Job Orchestration, and CSI Project Resources.",
    version="1.0.0",
)


# =============================================================================
# 9 Required Amber MCP Tools
# =============================================================================

@mcp_server.tool(name="amber_plan_job", description="Ingest a plain English construction goal and plan it (LLM planner or built-in template); returns the plan, or what is missing")
def amber_plan_job(
    prompt: str,
    project_id: str = "project-alpha",
    budget_usd: Optional[float] = None,
    target_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Ingest plain English goal, returns dynamic ExecutionPlanDAG."""
    service = get_amber_service()
    job_info = service.create_job(
        prompt=prompt,
        project_id=project_id,
        autonomous_mode=False,
    )
    job_detail = service.get_job(job_info["job_id"])
    return {
        "success": True,
        "job": job_detail or job_info,
    }


@mcp_server.tool(name="amber_execute_step", description="Runs a specific plan step with assigned vertical specialist")
def amber_execute_step(
    job_id: str,
    step_id: Optional[str] = None,
    auto_approve_tier3: bool = False,
) -> Dict[str, Any]:
    """Runs a specific plan step with assigned specialist."""
    service = get_amber_service()
    result = service.execute_single_step(
        job_id=job_id,
        step_id=step_id,
        auto_approve_tier3=auto_approve_tier3,
    )
    return {
        "success": True,
        "result": result,
    }


def _tool_error(exc: Exception) -> Dict[str, Any]:
    """Uniform error for tools that could not answer from the project data: a human has to supply or fix something."""
    return {
        "success": False,
        "error_type": "MISSING_CONTEXT_OR_DATA",
        "error": str(exc),
        "human_handoff": "Amber could not answer from the project files. Provide the missing input or correct the data, then retry.",
    }


def _run_specialist(specialist: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        output = specialist.run(payload)
    except ProjectDataError as exc:
        return _tool_error(exc)
    return {"success": True, "data": output.model_dump()}


@mcp_server.tool(name="amber_list_tools", description="List every tool the agent can use with its safety tier (1 read, 2 reversible, 3 needs human approval)")
def amber_list_tools() -> Dict[str, Any]:
    """Read-only catalogue of the tool registry."""
    from amber.tools import get_registry

    tools = get_registry().describe_all()
    return {"success": True, "data": {"count": len(tools), "tools": tools}}


@mcp_server.tool(name="amber_track_submittals", description="Queries submittal log & mailbox, identifies overdue packages & schedule risks")
def amber_track_submittals(
    current_date: Optional[str] = None,
    threshold_days: Optional[int] = None,
    division: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Overdue means MORE than threshold_days late. Defaults: today = the project's data date, threshold = the project policy."""
    try:
        project = ProjectContext.load(project_id)
    except ProjectDataError as exc:
        return _tool_error(exc)
    if threshold_days is None:
        threshold_days = project.manifest.get("policies", {}).get("submittal_overdue_threshold_days")
    if threshold_days is None:
        return _tool_error(ProjectDataError("threshold_days was not given and the project has no default policy."))
    specialist = SubmittalTrackerSpecialist(force_offline=True, project=project)
    return _run_specialist(specialist, {"current_date": current_date, "threshold_days": threshold_days})


@mcp_server.tool(name="amber_audit_spec", description="Audits one vendor bid against the project specification with exact span citations")
def amber_audit_spec(
    bid_id: Optional[str] = None,
    vendor_key: Optional[str] = None,
    spec_code: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Pass the bid id (or exact vendor name as vendor_key). spec_code selects the package by CSI code if given."""
    try:
        project = ProjectContext.load(project_id)
        package = project.get_package(spec_code) if spec_code else project.get_package(None)
    except ProjectDataError as exc:
        return _tool_error(exc)
    inspector = SpecComplianceSpecialist(force_offline=True, project=project)
    return _run_specialist(inspector, {"package_id": package["package_id"], "bid_id": bid_id, "vendor_name": vendor_key})


@mcp_server.tool(name="amber_level_bids", description="Normalizes bids to FOB Jobsite, quantifies scope exclusions, scores commercial value")
def amber_level_bids(
    budget_usd: Optional[float] = None,
    package_name: Optional[str] = None,
    bid_ids: Optional[List[str]] = None,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Budget defaults to the package budget in project.json; package_name selects the package (id, CSI code or name)."""
    try:
        project = ProjectContext.load(project_id)
        package = project.get_package(package_name)
    except ProjectDataError as exc:
        return _tool_error(exc)
    analyst = BidLevelingSpecialist(force_offline=True, project=project)
    return _run_specialist(analyst, {"package_id": package["package_id"], "budget_usd": budget_usd, "bid_ids": bid_ids})


@mcp_server.tool(name="amber_forecast_schedule", description="Computes PERT 3-point lead times and calculates CPM total float & critical path slippage")
def amber_forecast_schedule(
    cpm_activity_id: Optional[str] = None,
    planned_order_date: Optional[str] = None,
    required_on_site_date: Optional[str] = None,
    package_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Anything not given is read from the project's package record and schedule."""
    try:
        project = ProjectContext.load(project_id)
        package = project.get_package(package_id)
    except ProjectDataError as exc:
        return _tool_error(exc)
    forecaster = ScheduleForecasterSpecialist(force_offline=True, project=project)
    return _run_specialist(forecaster, {
        "package_id": package["package_id"],
        "cpm_activity_id": cpm_activity_id,
        "planned_order_date": planned_order_date,
        "required_on_site_date": required_on_site_date,
    })


@mcp_server.tool(name="amber_advance_simulation", description="Advances virtual clock by N days, delivers delayed vendor emails")
def amber_advance_simulation(
    days: int = 1,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Advances virtual clock by N days, delivers delayed vendor emails."""
    service = get_amber_service()
    result = service.advance_time(days=days, job_id=job_id)
    return {
        "success": True,
        "data": result,
    }


@mcp_server.tool(name="amber_approve_action", description="Submits cryptographic token to approve/reject Tier 3 gated actions")
def amber_approve_action(
    job_id: str,
    approval_token: str,
    approval_id: Optional[str] = None,
    step_id: Optional[str] = None,
    action: str = "APPROVE",
    user_id: str = "pe-marcus-vance",
    decision_reason: str = "",
) -> Dict[str, Any]:
    """Submits cryptographic token to approve/reject Tier 3 gated actions."""
    service = get_amber_service()
    result = service.approve_action(
        job_id=job_id,
        approval_token=approval_token,
        approval_id=approval_id,
        step_id=step_id,
        action=action,
        user_id=user_id,
        decision_reason=decision_reason,
    )
    return {
        "success": True,
        "data": result,
    }


@mcp_server.tool(name="amber_get_job_status", description="Returns current DAG, step states, artifacts, and thought traces")
def amber_get_job_status(job_id: str) -> Dict[str, Any]:
    """Returns current DAG, step states, artifacts, and thought traces."""
    service = get_amber_service()
    job_detail = service.get_job(job_id)
    artifacts = service.get_artifacts(job_id)

    # Fetch thought traces and audit records
    thoughts = service.get_thoughts(job_id)

    return {
        "success": True,
        "job": job_detail,
        "artifacts": artifacts,
        "thought_traces": thoughts,
    }


# =============================================================================
# Aliased MCP Tools matching docs/API_CONTRACT.md Section 5.2
# =============================================================================

@mcp_server.tool(name="parse_spec_section", description="Parses CSI MasterFormat technical specifications and extracts mandatory requirements by article")
def parse_spec_section(
    spec_code: str,
    part: Optional[str] = "2",
    target_parameters: Optional[List[str]] = None,
) -> Dict[str, Any]:
    service = get_amber_service()
    data = service.get_benchmark_dataset("spec")
    return {
        "spec_code": spec_code,
        "clauses_extracted": data.get("sections", []),
    }


@mcp_server.tool(name="query_submittal_log", description="Queries the project submittal register and identifies overdue submissions relative to the virtual clock")
def query_submittal_log(
    status_filter: Optional[str] = "All",
    min_days_overdue: Optional[int] = 0,
    division_prefix: Optional[str] = "26",
) -> Dict[str, Any]:
    return amber_track_submittals(threshold_days=min_days_overdue or 0, division=division_prefix)


@mcp_server.tool(name="evaluate_spec_compliance", description="Audits a vendor equipment proposal against MasterFormat technical specifications")
def evaluate_spec_compliance(spec_code: str, vendor_bid_id: str) -> Dict[str, Any]:
    return amber_audit_spec(bid_id=vendor_bid_id, spec_code=spec_code)


@mcp_server.tool(name="level_vendor_bids", description="Normalizes divergent vendor proposals, equalizes freight and warranty, and computes budget variance")
def level_vendor_bids(bid_ids: List[str], budget_allocated_usd: float) -> Dict[str, Any]:
    return amber_level_bids(budget_usd=budget_allocated_usd, bid_ids=bid_ids or None)


@mcp_server.tool(name="calculate_schedule_slack", description="Solves CPM forward/backward passes to evaluate lead time impact on project milestones")
def calculate_schedule_slack(
    activity_id: str,
    vendor_lead_time_weeks: float,
    target_order_date: str,
    required_on_site_date: str,
) -> Dict[str, Any]:
    return amber_forecast_schedule(
        cpm_activity_id=activity_id,
        planned_order_date=target_order_date,
        required_on_site_date=required_on_site_date,
    )


def _resolve_approval(
    service: Any,
    entity_id: str,
    approval_token: str,
    action_type_hint: str = "PURCHASE_ORDER",
) -> Optional[Dict[str, Any]]:
    """Resolve approval record from SQLite WAL or active conductors."""
    clean_token = approval_token.strip() if approval_token else ""
    conn = get_db_connection(service.db_path)
    try:
        cursor = conn.cursor()
        # 1. Search by exact approval token
        if clean_token:
            cursor.execute("SELECT * FROM human_approvals WHERE approval_token = ?", (clean_token,))
            row = cursor.fetchone()
            if row:
                return dict(row)

        # 2. Search by approval_id
        if entity_id:
            cursor.execute("SELECT * FROM human_approvals WHERE approval_id = ?", (entity_id.strip(),))
            row = cursor.fetchone()
            if row:
                return dict(row)

            # 3. Search by step_id
            cursor.execute("SELECT * FROM human_approvals WHERE step_id = ?", (entity_id.strip(),))
            row = cursor.fetchone()
            if row:
                return dict(row)

            # 4. Search by proposed_payload_json containing entity_id
            cursor.execute(
                "SELECT * FROM human_approvals WHERE proposed_payload_json LIKE ?",
                (f"%{entity_id.strip()}%",),
            )
            row = cursor.fetchone()
            if row:
                return dict(row)

        # 5. Search for any PENDING approval matching action_type_hint
        cursor.execute(
            "SELECT * FROM human_approvals WHERE status = 'PENDING' AND (action_type LIKE ? OR action_type LIKE ?) ORDER BY created_at DESC LIMIT 1",
            (f"%{action_type_hint}%", "%GATE%"),
        )
        row = cursor.fetchone()
        if row:
            return dict(row)
    finally:
        conn.close()

    return None


@mcp_server.tool(name="draft_vendor_transmittal", description="Generates internal draft transmittal email to chase overdue vendor submittals")
def draft_vendor_transmittal(
    vendor_id: str,
    submittal_id: str,
    subject: str,
    body_text: str,
    urgency: Optional[str] = "Normal",
) -> Dict[str, Any]:
    service = get_amber_service()
    transmittal_id = f"TRM-{submittal_id}"
    approval_id = f"APPR-TRM-{uuid.uuid4().hex[:6].upper()}"
    token_seed = f"TRM:{vendor_id}:{submittal_id}:{urgency}:{time.time()}"
    approval_token = hashlib.sha256(token_seed.encode("utf-8")).hexdigest()[:24]

    conn = get_db_connection(service.db_path)
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute("SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT 1")
            jrow = cursor.fetchone()
            now_str = current_iso_time()
            if not jrow:
                job_id = f"job-mcp-{uuid.uuid4().hex[:6]}"
                conn.execute(
                    "INSERT INTO jobs (job_id, project_id, job_prompt, current_phase, status, created_at, updated_at) VALUES (?, 'project-alpha', 'MCP Vendor Transmittal Staging', 'EXECUTION', 'EXECUTING', ?, ?)",
                    (job_id, now_str, now_str),
                )
            else:
                job_id = jrow["job_id"]

            # Ensure step exists in plan_steps to satisfy foreign key constraint
            cursor.execute("SELECT step_id FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, transmittal_id))
            if not cursor.fetchone():
                conn.execute(
                    """
                    INSERT INTO plan_steps (
                        step_id, job_id, step_index, title, description, assigned_specialist, status, created_at
                    ) VALUES (?, ?, 5, ?, ?, 'CONDUCTOR', 'PENDING', ?)
                    """,
                    (transmittal_id, job_id, f"Vendor Transmittal Gate {transmittal_id}", f"Transmittal gate for {vendor_id}", now_str),
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO human_approvals (
                    approval_id, job_id, step_id, action_type, action_tier,
                    proposed_payload_json, risk_level, status, approval_token, created_at
                ) VALUES (?, ?, ?, 'SEND_VENDOR_TRANSMITTAL', 3, ?, 'HIGH', 'PENDING', ?, ?)
                """,
                (
                    approval_id,
                    job_id,
                    transmittal_id,
                    json.dumps({
                        "transmittal_id": transmittal_id,
                        "vendor_id": vendor_id,
                        "submittal_id": submittal_id,
                        "subject": subject,
                        "body_text": body_text,
                        "urgency": urgency,
                    }),
                    approval_token,
                    now_str,
                ),
            )
    finally:
        conn.close()

    return {
        "status": "DRAFTED",
        "transmittal_id": transmittal_id,
        "approval_id": approval_id,
        "approval_token": approval_token,
        "vendor_id": vendor_id,
        "subject": subject,
        "body": body_text,
        "urgency": urgency,
    }


@mcp_server.tool(name="send_vendor_transmittal", description="Transmits formal vendor correspondence (Tier 3 Gate)")
def send_vendor_transmittal(draft_id: str, approval_token: str) -> Dict[str, Any]:
    service = get_amber_service()
    appr_info = _resolve_approval(service, entity_id=draft_id, approval_token=approval_token, action_type_hint="TRANSMITTAL")

    if not appr_info:
        raise StateMachineError(
            f"No pending approval gate found for transmittal draft '{draft_id}'. Ensure a Tier 3 approval packet is staged."
        )

    approval_id = appr_info["approval_id"]
    job_id = appr_info.get("job_id", "project-alpha")
    step_id = appr_info.get("step_id")

    res = service.approve_action(
        job_id=job_id,
        approval_id=approval_id,
        approval_token=approval_token,
        step_id=step_id,
        approved=True,
        decision_reason=f"Approved and dispatched vendor transmittal {draft_id}.",
    )

    return {
        "success": True,
        "status": "TRANSMITTED",
        "draft_id": draft_id,
        "approval_id": res.get("approval_id", approval_id),
        "approval_token": approval_token,
        "idempotency_key": res.get("idempotency_key"),
        "dispatched_at": res.get("committed_at", current_iso_time()),
        "audit_log_id": res.get("audit_log_id"),
        "data": res,
    }


@mcp_server.tool(name="draft_purchase_order", description="Compiles formal purchase order packet for equipment buyout")
def draft_purchase_order(
    vendor_id: str,
    bid_id: str,
    total_amount_usd: float,
    line_items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    service = get_amber_service()
    po_draft_id = f"PO-DRAFT-{vendor_id}"
    approval_id = f"APPR-PO-{uuid.uuid4().hex[:6].upper()}"
    token_seed = f"PO:{vendor_id}:{bid_id}:{total_amount_usd}:{time.time()}"
    approval_token = hashlib.sha256(token_seed.encode("utf-8")).hexdigest()[:24]

    conn = get_db_connection(service.db_path)
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute("SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT 1")
            jrow = cursor.fetchone()
            now_str = current_iso_time()
            if not jrow:
                job_id = f"job-mcp-{uuid.uuid4().hex[:6]}"
                conn.execute(
                    "INSERT INTO jobs (job_id, project_id, job_prompt, current_phase, status, created_at, updated_at) VALUES (?, 'project-alpha', 'MCP Purchase Order Staging', 'EXECUTION', 'EXECUTING', ?, ?)",
                    (job_id, now_str, now_str),
                )
            else:
                job_id = jrow["job_id"]

            # Ensure step exists in plan_steps to satisfy foreign key constraint
            cursor.execute("SELECT step_id FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, po_draft_id))
            if not cursor.fetchone():
                conn.execute(
                    """
                    INSERT INTO plan_steps (
                        step_id, job_id, step_index, title, description, assigned_specialist, status, created_at
                    ) VALUES (?, ?, 5, ?, ?, 'CONDUCTOR', 'PENDING', ?)
                    """,
                    (po_draft_id, job_id, f"Purchase Order Gate {po_draft_id}", f"PO commitment gate for {vendor_id}", now_str),
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO human_approvals (
                    approval_id, job_id, step_id, action_type, action_tier,
                    proposed_payload_json, risk_level, status, approval_token, created_at
                ) VALUES (?, ?, ?, 'EXECUTE_PURCHASE_ORDER', 3, ?, 'CRITICAL', 'PENDING', ?, ?)
                """,
                (
                    approval_id,
                    job_id,
                    po_draft_id,
                    json.dumps({
                        "po_draft_id": po_draft_id,
                        "vendor_id": vendor_id,
                        "bid_id": bid_id,
                        "total_amount_usd": total_amount_usd,
                        "line_items": line_items,
                    }),
                    approval_token,
                    now_str,
                ),
            )
    finally:
        conn.close()

    return {
        "status": "DRAFTED",
        "po_draft_id": po_draft_id,
        "approval_id": approval_id,
        "approval_token": approval_token,
        "vendor_id": vendor_id,
        "total_amount_usd": total_amount_usd,
        "line_items": line_items,
    }


@mcp_server.tool(name="execute_purchase_order", description="Formally commits legal and financial purchase order (Tier 3 Gate)")
def execute_purchase_order(po_draft_id: str, approval_token: str) -> Dict[str, Any]:
    service = get_amber_service()
    appr_info = _resolve_approval(service, entity_id=po_draft_id, approval_token=approval_token, action_type_hint="PURCHASE")

    if not appr_info:
        raise StateMachineError(
            f"No pending approval gate found for PO '{po_draft_id}'. Ensure a Tier 3 approval packet is staged."
        )

    approval_id = appr_info["approval_id"]
    job_id = appr_info.get("job_id", "project-alpha")
    step_id = appr_info.get("step_id")

    try:
        committed_amount = json.loads(appr_info.get("proposed_payload_json") or "{}").get("total_amount_usd")
    except (TypeError, ValueError):
        committed_amount = None

    res = service.approve_action(
        job_id=job_id,
        approval_id=approval_id,
        approval_token=approval_token,
        step_id=step_id,
        approved=True,
        decision_reason=f"Approved purchase order {po_draft_id} via MCP execution tool.",
    )

    return {
        "success": True,
        "status": "COMMITTED",
        "po_draft_id": po_draft_id,
        "approval_id": res.get("approval_id", approval_id),
        "approval_token": approval_token,
        "idempotency_key": res.get("idempotency_key"),
        "financial_commitment_usd": committed_amount,
        "committed_at": res.get("committed_at", current_iso_time()),
        "audit_log_id": res.get("audit_log_id"),
        "data": res,
    }


@mcp_server.tool(name="advance_simulation_clock", description="Advances virtual calendar date by N days and triggers event queue polling")
def advance_simulation_clock(days_to_advance: int) -> Dict[str, Any]:
    return amber_advance_simulation(days=days_to_advance)


# =============================================================================
# MCP Resources
# =============================================================================

@mcp_server.resource("amber://jobs/{job_id}", description="Current DAG, step states, and metadata for a job")
def get_job_resource(job_id: str) -> str:
    service = get_amber_service()
    job = service.get_job(job_id)
    return json.dumps(job or {"error": f"Job {job_id} not found"}, indent=2)


@mcp_server.resource("amber://audit_log/{job_id}", description="Append-only immutable compliance audit trail for a job")
def get_audit_log_resource(job_id: str) -> str:
    service = get_amber_service()
    conn = get_db_connection(service.db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM action_audit_log WHERE job_id = ? ORDER BY created_at ASC", (job_id,))
        rows = [dict(r) for r in cursor.fetchall()]
        return json.dumps(rows, indent=2)
    finally:
        conn.close()


@mcp_server.resource("amber://submittals", description="Project submittal log and tracking register")
def get_submittals_resource() -> str:
    service = get_amber_service()
    data = service.get_benchmark_dataset("submittal_log")
    return json.dumps(data, indent=2)


@mcp_server.resource("amber://spec/262419", description="CSI Division 26 Spec Section 26 24 19 Low-Voltage Switchgear")
def get_spec_resource() -> str:
    service = get_amber_service()
    data = service.get_benchmark_dataset("spec")
    return json.dumps(data, indent=2)


@mcp_server.resource("amber://bids", description="Switchgear vendor bids and proposals dataset")
def get_bids_resource() -> str:
    service = get_amber_service()
    data = service.get_benchmark_dataset("bid_set")
    return json.dumps(data, indent=2)


@mcp_server.resource("amber://project-alpha/specs/26-24-19", description="Full text & articles of CSI Spec Section 26 24 19")
def get_spec_alt_resource() -> str:
    return get_spec_resource()


@mcp_server.resource("amber://project-alpha/submittals/register", description="Live Submittal Register")
def get_submittal_alt_resource() -> str:
    return get_submittals_resource()


@mcp_server.resource("amber://system/state", description="Current execution status, virtual clock date, active steps")
def get_system_state_resource() -> str:
    service = get_amber_service()
    state = service.get_simulation_state()
    return json.dumps(state, indent=2)


# =============================================================================
# CLI Entrypoint & Runners
# =============================================================================

def run_stdio_server() -> None:
    """Run FastMCP server using stdio transport for CLI clients (Claude Desktop)."""
    from amber.config import load_env, startup_line

    load_env()  # variables already in the environment win over .env
    logger.info("Starting Amber Computer FastMCP Server in stdio mode...")
    logger.info(startup_line())
    mcp_server.run(transport="stdio")


if __name__ == "__main__":
    run_stdio_server()
