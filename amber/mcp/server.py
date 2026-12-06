"""Model Context Protocol (FastMCP) Server for Amber Computer.

Exposes domain tools and grounded project resources to autonomous agents
(Claude Desktop, Amber Conductor, and external tool orchestrators)
per docs/API_CONTRACT.md Section 5.

Supports both stdio transport (CLI) and SSE transport (HTTP).
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict, List, Optional

from mcp.server.mcpserver import MCPServer as FastMCP   # mcp 2.x (pinned in requirements.txt); mcp 1.x called it mcp.server.fastmcp.FastMCP

from amber.core.db import get_db_connection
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
    instructions="Amber Computer - Construction Intelligence Workstation MCP Server (Track 01)",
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


@mcp_server.tool(name="amber_get_approval_card", description=(
    "Read the approval card of the Tier 3 action that is waiting for a person in one job: what will happen, to whom, the amount, the schedule effect, the sources, "
    "the confidence, the alternatives that were rejected and the exact payload. It does NOT contain the human approval code; the person reads that in the workstation."))
def amber_get_approval_card(job_id: str) -> Dict[str, Any]:
    service = get_amber_service()
    try:
        card = service.get_pending_approval(job_id, include_code=False)
    except StateMachineError as exc:
        return {"success": False, "error_type": type(exc).__name__, "error": str(exc)}
    if card is None:
        return {"success": True, "data": None, "note": "No approval is waiting in this job."}
    return {"success": True, "data": card,
            "next": "Show this to the person. To record their decision call amber_approve_action with the human approval code they read in the Amber workstation."}


@mcp_server.tool(name="amber_approve_action", description=(
    "Record a HUMAN's decision on one Tier 3 approval (a purchase order or an e-mail that cannot be undone). You cannot decide this yourself: "
    "the person must read the 6-character human approval code in the approval card of the Amber workstation and give it to you. "
    "Without the right code the call is refused and logged. Give the exact job_id and approval_id, and the name of the person in decided_by."))
def amber_approve_action(
    job_id: str,
    approval_id: str,
    decision: str,
    human_code: str = "",
    decided_by: str = "",
    notes: str = "",
) -> Dict[str, Any]:
    """Records a person's decision. Needs the human approval code; the signing token is server-side only."""
    service = get_amber_service()
    try:
        result = service.approve_action(job_id=job_id, approval_id=approval_id, action=decision, user_id=decided_by, decision_reason=notes,
                                        human_code=human_code, require_code=True)
    except StateMachineError as exc:
        return {"success": False, "error_type": type(exc).__name__, "error": str(exc),
                "hint": "Ask the person for the human approval code shown in the approval card, then call again."}
    return {
        "success": True,
        "data": result,
    }


@mcp_server.tool(name="amber_list_escalations", description=(
    "List the questions Amber asked a person in one job (low confidence, a disagreement between two readings, missing documents, a failing tool...). "
    "Each has the blocker, the evidence with citations, the confidence breakdown and the options; every option says what will happen and one is recommended."))
def amber_list_escalations(job_id: str, status: str = "OPEN") -> Dict[str, Any]:
    service = get_amber_service()
    try:
        return {"success": True, "data": service.get_escalations(job_id, status or None)}
    except StateMachineError as exc:
        return {"success": False, "error_type": type(exc).__name__, "error": str(exc)}


@mcp_server.tool(name="amber_answer_escalation", description=(
    "Answer one escalation of one job with an option_id from amber_list_escalations (or a decision it offers), and optionally a value (the reply, or the text that "
    "completes a request that could not be planned). This is NOT an approval of a purchase or an e-mail, so you may do it when the person told you what to answer; "
    "say who in answered_by. Your call is logged as made through MCP."))
def amber_answer_escalation(job_id: str, escalation_id: str, answered_by: str, option_id: str = "", decision: str = "", value: str = "") -> Dict[str, Any]:
    service = get_amber_service()
    try:
        return {"success": True, "data": service.answer_escalation(job_id, escalation_id, answered_by, option_id=option_id or None, decision=decision or None,
                                                                   value=value or None, via="MCP")}
    except StateMachineError as exc:
        return {"success": False, "error_type": type(exc).__name__, "error": str(exc)}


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
