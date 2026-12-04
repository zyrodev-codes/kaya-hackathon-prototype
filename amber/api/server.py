"""FastAPI REST and WebSocket Application for Amber Computer.

Track 01: Devin for Construction (Amber General Intelligence).
Exposes:
- OpenAPI 3.1 REST API at /api/v1
- Real-time Bidirectional WebSocket at /api/v1/ws/{job_id}
- FastMCP SSE endpoint at /mcp/sse
- Mission Control Web Station static files mounted at /
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from unittest.mock import MagicMock

# Graceful loopback handling for restricted sandboxes on Windows
if sys.platform == "win32":
    try:
        from asyncio.proactor_events import BaseProactorEventLoop
        def _make_self_pipe_sandboxed(self):
            m = MagicMock()
            m.fileno.return_value = -1
            self._ssock = m
            self._csock = m
            self._internal_fds = 0
        BaseProactorEventLoop._make_self_pipe = _make_self_pipe_sandboxed
        BaseProactorEventLoop._close_self_pipe = lambda self: None
        BaseProactorEventLoop._loop_self_reading = lambda self, f=None: None
        BaseProactorEventLoop._write_to_self = lambda self: None
    except Exception:
        pass

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
import mimetypes
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from amber.core.db import (
    DEFAULT_DB_PATH,
    get_db_connection,
    run_wal_checkpoint,
    verify_db_integrity,
)
from amber.core.models import (
    ErrorResponse,
    JobCreateRequest,
    RFC7807Error,
    SimulationAdvanceRequest,
    StandardResponse,
    current_iso_time,
)
from amber.core.service import get_amber_service
from amber.core.state_machine import StateMachineError
from amber.mcp.server import mcp_server

logger = logging.getLogger("amber.api.server")

# Project directories
BASE_DIR = Path(__file__).resolve().parent.parent.parent
UI_DIR = BASE_DIR / "amber" / "ui"
UI_DIR.mkdir(parents=True, exist_ok=True)

# Environment configuration
AMBER_ENV = os.getenv("AMBER_ENV", "production")
ENABLE_DEV_TOOLS = os.getenv("ENABLE_DEV_TOOLS", "false").lower() in ("true", "1")

# Create FastAPI app
app = FastAPI(
    title="Amber Computer - Devin for Construction API",
    description="Mission Control Backend providing Autonomous Construction Workflow Orchestration, FastMCP, and Real-time WebSockets.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Enable CORS for local workstation and web clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =============================================================================
# RFC 7807 Exception Handlers
# =============================================================================

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Format HTTP exceptions into standard RFC 7807 error envelopes."""
    code_map = {
        400: "INVALID_INPUT_SCHEMA",
        403: "APPROVAL_REQUIRED",
        404: "RESOURCE_NOT_FOUND",
        409: "IDEMPOTENCY_CONFLICT",
        422: "GROUNDING_DEFICIT",
        428: "PRECONDITION_REQUIRED",
        500: "INTERNAL_ENGINE_ERROR",
    }
    error_code = code_map.get(exc.status_code, "API_ERROR")
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": {
                "type": f"https://ambercomputer.io/errors/{error_code}",
                "title": exc.detail if isinstance(exc.detail, str) else "Request Processing Failed",
                "status": exc.status_code,
                "code": error_code,
                "detail": str(exc.detail),
                "instance": request.url.path,
                "invalid_params": [],
                "remediation": "Review documentation or retry with valid inputs.",
            },
        },
    )


@app.exception_handler(StateMachineError)
async def state_machine_exception_handler(request: Request, exc: StateMachineError):
    """Format domain state machine errors."""
    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "error": {
                "type": "https://ambercomputer.io/errors/STATE_MACHINE_ERROR",
                "title": "Invalid Workflow State Transition",
                "status": 400,
                "code": "STATE_MACHINE_ERROR",
                "detail": str(exc),
                "instance": request.url.path,
                "invalid_params": [],
                "remediation": "Check step dependencies or verification tokens.",
            },
        },
    )


# =============================================================================
# WebSocket Connection Manager
# =============================================================================

class ConnectionManager:
    """Manages active WebSockets and dispatches events by job_id."""

    def __init__(self):
        self.active_connections: Dict[str, Set[WebSocket]] = {}
        self.global_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket, job_id: str):
        await websocket.accept()
        if job_id not in self.active_connections:
            self.active_connections[job_id] = set()
        self.active_connections[job_id].add(websocket)
        self.global_connections.add(websocket)
        logger.info(f"WebSocket client connected to job '{job_id}'")

    def disconnect(self, websocket: WebSocket, job_id: str):
        if job_id in self.active_connections:
            self.active_connections[job_id].discard(websocket)
            if not self.active_connections[job_id]:
                del self.active_connections[job_id]
        self.global_connections.discard(websocket)
        logger.info(f"WebSocket client disconnected from job '{job_id}'")

    async def broadcast_to_job(self, job_id: str, message: Dict[str, Any]):
        targets = list(self.active_connections.get(job_id, set())) + list(self.global_connections)
        seen = set()
        for ws in targets:
            if ws in seen:
                continue
            seen.add(ws)
            try:
                await ws.send_text(json.dumps(message))
            except Exception as e:
                logger.debug(f"Failed to send to websocket: {e}")

    def sync_broadcast(self, job_id: str, message: Dict[str, Any]):
        """Synchronous hook for AmberService thought emissions."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.broadcast_to_job(job_id, message))
        except RuntimeError:
            pass


ws_manager = ConnectionManager()

# Hook service thought streams into WebSocket manager
service = get_amber_service()
service.register_ws_listener(ws_manager.sync_broadcast)


# =============================================================================
# Helper Function for Standard Response Envelope
# =============================================================================

def standard_envelope(data: Any, status_code: int = 200, virtual_clock: Optional[str] = None) -> JSONResponse:
    """Wrap output in docs/API_CONTRACT.md standard success envelope."""
    now_iso = current_iso_time()
    v_clock = virtual_clock or service.get_simulation_state().get("current_virtual_time", service._default_virtual_date())
    return JSONResponse(
        status_code=status_code,
        content={
            "success": True,
            "data": data,
            "meta": {
                "timestamp": now_iso,
                "request_id": f"req-{os.urandom(8).hex()}",
                "virtual_clock": v_clock,
            },
        },
    )


# =============================================================================
# REST Endpoints: System Configuration & Environment
# =============================================================================

@app.get("/api/v1/config")
async def get_system_config():
    """Retrieve system configuration, environment mode, and active project metadata."""
    env = os.getenv("AMBER_ENV", "production")
    enable_dev_tools = os.getenv("ENABLE_DEV_TOOLS", "false").lower() in ("true", "1", "yes")
    return standard_envelope({
        "env": env,
        "environment": env,
        "version": "1.0.0",
        "enable_dev_tools": enable_dev_tools,
        "project_id": "proj-alpha-hyperscale",
        "project_name": "Project Alpha (Hyperscale Facility)",
        "active_phase": "Construction Phase 2A - Electrical & Mechanical",
        "features": {
            "wal_persistence": True,
            "cpm_engine": True,
            "human_approval_gate": True,
            "source_grounding": True,
        },
    })


# =============================================================================
# REST Endpoints: Jobs & Execution
# =============================================================================

class JobCreatePayload(BaseModel):
    prompt: str = Field(min_length=5, description="High-level construction directive")
    project_id: str = Field(default="project-alpha")
    initial_virtual_date: Optional[str] = None
    autonomous_mode: bool = False
    max_budget_usd: Optional[float] = None
    target_date: Optional[str] = None


@app.post("/api/v1/jobs", status_code=status.HTTP_202_ACCEPTED)
async def create_job(payload: JobCreatePayload):
    """Create and plan a new construction management job from natural language."""
    result = service.create_job(
        prompt=payload.prompt,
        project_id=payload.project_id,
        initial_virtual_date=payload.initial_virtual_date,
        autonomous_mode=payload.autonomous_mode,
    )
    return standard_envelope(result, status_code=202, virtual_clock=result.get("virtual_clock_date"))


@app.get("/api/v1/jobs")
async def list_jobs(
    status: Optional[str] = Query(None, description="Filter by job status"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    """List construction jobs with optional status filter."""
    result = service.list_jobs(status=status, limit=limit, offset=offset)
    return standard_envelope(result)


@app.get("/api/v1/jobs/{job_id}")
async def get_job_detail(job_id: str):
    """Retrieve full job detail including DAG, steps, and active approval gate."""
    job = service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return standard_envelope(job, virtual_clock=job.get("virtual_clock_date"))


@app.get("/api/v1/jobs/{job_id}/journal")
async def get_job_journal(job_id: str, include_thoughts: bool = Query(default=False)):
    """Everything that was done for the job, in order, read back from SQLite: audit rows, every specialist call (failed ones too) and every model call."""
    journal = service.get_journal(job_id, include_thoughts=include_thoughts)
    if journal is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return standard_envelope(journal)


@app.get("/api/v1/jobs/{job_id}/steps/{step_id}")
async def get_step_detail(job_id: str, step_id: str):
    """Retrieve detailed step information including verifiable citations."""
    step = service.get_step_detail(job_id, step_id)
    if not step:
        raise HTTPException(status_code=404, detail=f"Step '{step_id}' in job '{job_id}' not found")
    return standard_envelope(step)


class ExecuteJobPayload(BaseModel):
    auto_approve_tier3: bool = False
    step_id: Optional[str] = None


@app.post("/api/v1/jobs/{job_id}/execute")
async def execute_job(job_id: str, payload: Optional[ExecuteJobPayload] = None):
    """Advance autonomous execution of the job until next gate or completion."""
    job = service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")

    auto_approve = payload.auto_approve_tier3 if payload else False
    if payload and payload.step_id:
        result = service.execute_single_step(job_id, step_id=payload.step_id, auto_approve_tier3=auto_approve)
    else:
        result = service.execute_job(job_id, auto_approve_tier3=auto_approve)

    return standard_envelope(result)


# =============================================================================
# REST Endpoints: Time Stepping & Simulation
# =============================================================================

class AdvanceTimePayload(BaseModel):
    days_to_advance: Optional[int] = Field(default=None, ge=1, le=365)
    days: Optional[int] = Field(default=None, ge=1, le=365)


@app.post("/api/v1/jobs/{job_id}/advance-time")
async def advance_job_time(job_id: str, payload: Optional[AdvanceTimePayload] = None):
    """Advance virtual simulation clock for this job (+1d, +3d, +7d)."""
    days = 1
    if payload:
        days = payload.days_to_advance or payload.days or 1

    result = service.advance_time(days=days, job_id=job_id)
    return standard_envelope(result, virtual_clock=result.get("current_virtual_time"))


@app.get("/api/v1/simulation/state")
async def get_simulation_state(job_id: Optional[str] = None):
    """Retrieve current virtual simulation time, elapsed days, and pending event count."""
    state = service.get_simulation_state(job_id=job_id)
    return standard_envelope(state, virtual_clock=state.get("current_virtual_time"))


@app.post("/api/v1/simulation/advance")
async def advance_simulation(payload: AdvanceTimePayload):
    """Global virtual calendar step forward."""
    days = payload.days_to_advance or payload.days or 1
    result = service.advance_time(days=days)
    return standard_envelope(result, virtual_clock=result.get("current_virtual_time"))


# =============================================================================
# REST Endpoints: Crash Simulation & WAL Recovery
# =============================================================================

@app.post("/api/v1/jobs/{job_id}/simulate-crash")
async def simulate_crash(job_id: str):
    """Development only: the server process EXITS (os._exit) during the next step of the job, so a real restart can be shown.

    Refused (403) unless the server was started with AMBER_ENABLE_CRASH_ENDPOINT=1. The connection is usually cut by the crash itself; start the
    server again on the same database and the interrupted step is picked up from SQLite (`startup_recovery`)."""
    from amber.core import faults

    if not faults.enabled():
        raise HTTPException(
            status_code=403,
            detail="Crash simulation is switched off. Start the server with AMBER_ENABLE_CRASH_ENDPOINT=1 (development only) to use it.",
        )
    job = service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        result = service.crash_job(job_id)
    except StateMachineError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return standard_envelope(result)


class InjectFailurePayload(BaseModel):
    tool: str
    times: int = Field(default=2, ge=1, le=20)


@app.post("/api/v1/jobs/{job_id}/inject-failure")
async def inject_failure(job_id: str, payload: InjectFailurePayload):
    """Development only: the next `times` calls of `tool` in this job fail (a transient error). The conductor retries with backoff and, when the
    retries run out, asks a human. Refused (403) unless the server was started with AMBER_ENABLE_CRASH_ENDPOINT=1."""
    from amber.core import faults
    from amber.tools import get_registry

    if not faults.enabled():
        raise HTTPException(
            status_code=403,
            detail="Failure injection is switched off. Start the server with AMBER_ENABLE_CRASH_ENDPOINT=1 (development only) to use it.",
        )
    if not service.get_job(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    if not get_registry().has(payload.tool):
        raise HTTPException(status_code=422, detail=f"'{payload.tool}' is not a tool")
    faults.arm_tool_failure(service.db_path, job_id, payload.tool, payload.times, source="inject-failure endpoint")
    return standard_envelope({"job_id": job_id, "armed": {"tool": payload.tool, "times": payload.times}})


@app.on_event("startup")
async def recover_interrupted_jobs() -> None:
    """A server that starts finds the jobs a dead one left behind (steps RUNNING), puts them back in line and carries on (4.5)."""
    if os.getenv("AMBER_TEST_MODE") == "1":
        return
    try:
        report = service.startup_recovery()
        if report["jobs"]:
            logger.info("recovered %d job(s) after start: %s", len(report["jobs"]), [j["job_id"] for j in report["jobs"]])
    except Exception as exc:   # a broken old job must not stop the server from starting
        logger.error("startup recovery failed: %s", exc)


@app.post("/api/v1/jobs/{job_id}/recover")
async def recover_job(job_id: str):
    """Rehydrate execution state from SQLite WAL without duplicate actions."""
    try:
        result = service.recover_job(job_id)
        return standard_envelope(result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Recovery failed: {e}")


# =============================================================================
# REST Endpoints: Human Approval Gate (Tier 3 Non-Reversible Actions)
# =============================================================================

class ApprovalActionPayload(BaseModel):
    action: Optional[str] = Field(default=None, description="APPROVE, REJECT, or MODIFY")
    approval_token: Optional[str] = Field(default=None, description="HMAC digital approval token")
    token: Optional[str] = Field(default=None, description="Alias for approval_token")
    approved: Optional[bool] = Field(default=None, description="Boolean flag (true=APPROVE, false=REJECT)")
    comments: Optional[str] = Field(default=None, description="User comments or notes")
    user_id: Optional[str] = Field(default="pe-marcus-vance")
    decision_reason: Optional[str] = Field(default=None)
    approval_id: Optional[str] = None
    step_id: Optional[str] = None


@app.get("/api/v1/jobs/{job_id}/approvals/pending")
async def get_pending_approval(job_id: str):
    """Retrieve staged approval packet for Tier 3 operation."""
    packet = service.get_pending_approval(job_id)
    return standard_envelope(packet)


@app.post("/api/v1/jobs/{job_id}/approve")
async def approve_job_action(job_id: str, payload: ApprovalActionPayload):
    """Approve or reject Tier 3 gated action with HMAC token."""
    try:
        resolved_token = (payload.approval_token or payload.token or "").strip()
        if not resolved_token:
            raise HTTPException(status_code=403, detail="Cryptographic approval token is required.")
        resolved_action = payload.action or ("APPROVE" if payload.approved is not False else "REJECT")
        resolved_reason = payload.decision_reason or payload.comments or ("Approved." if resolved_action == "APPROVE" else "Rejected by user.")
        result = service.approve_action(
            job_id=job_id,
            approval_token=resolved_token,
            approval_id=payload.approval_id,
            step_id=payload.step_id,
            action=resolved_action,
            user_id=payload.user_id or "pe-marcus-vance",
            decision_reason=resolved_reason,
        )
        return standard_envelope(result)
    except StateMachineError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.post("/api/v1/jobs/{job_id}/approvals/{approval_id}/action")
async def submit_approval_decision(
    job_id: str,
    approval_id: str,
    payload: ApprovalActionPayload,
):
    """RFC-compliant submission endpoint matching docs/API_CONTRACT.md Section 3.3.2."""
    try:
        resolved_token = payload.approval_token or payload.token or ""
        resolved_action = payload.action or ("APPROVE" if payload.approved is not False else "REJECT")
        resolved_reason = payload.decision_reason or payload.comments or ("Approved." if resolved_action == "APPROVE" else "Rejected by user.")
        result = service.approve_action(
            job_id=job_id,
            approval_token=resolved_token,
            approval_id=approval_id,
            step_id=payload.step_id,
            action=resolved_action,
            user_id=payload.user_id or "pe-marcus-vance",
            decision_reason=resolved_reason,
        )
        return standard_envelope(result)
    except StateMachineError as e:
        raise HTTPException(status_code=403, detail=str(e))


# =============================================================================
# REST Endpoints: Deliverables, Artifacts & Benchmark Datasets
# =============================================================================

@app.get("/api/v1/artifacts/{job_id}")
async def get_job_artifacts(job_id: str):
    """Retrieve generated submittal reports, bid matrices, and Gantt charts."""
    if ".." in job_id or "/" in job_id or "\\" in job_id:
        raise HTTPException(status_code=400, detail="Invalid job_id: Path traversal characters not permitted")
    artifacts = service.get_artifacts(job_id)
    return standard_envelope(artifacts)


@app.get("/api/v1/tools")
async def list_tools():
    """Read-only catalogue of everything the agent can do: name, safety tier, description, input schema, output fields."""
    from amber.tools import get_registry

    return standard_envelope({"tools": get_registry().describe_all()})


@app.get("/api/v1/benchmark/{dataset_name}")
async def get_benchmark_dataset(dataset_name: str):
    """Retrieve raw benchmark datasets (specs, submittal logs, vendor bids, CPM schedule)."""
    if ".." in dataset_name or "/" in dataset_name or "\\" in dataset_name:
        raise HTTPException(status_code=400, detail="Invalid dataset_name: Path traversal characters not permitted")
    try:
        data = service.get_benchmark_dataset(dataset_name)
        return standard_envelope(data)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail=f"Benchmark dataset '{dataset_name}' not found")


# Context endpoints matching docs/API_CONTRACT.md Section 3.5
@app.get("/api/v1/context/specs/{spec_code}")
async def get_context_spec(spec_code: str, part: Optional[str] = None):
    data = service.get_benchmark_dataset("spec_26_24_19_switchgear")
    return standard_envelope(data)


@app.get("/api/v1/context/submittals")
async def get_context_submittals(status: Optional[str] = None, division: Optional[str] = None):
    data = service.get_benchmark_dataset("submittal_log_project_alpha")
    return standard_envelope(data)


@app.get("/api/v1/context/schedule")
async def get_context_schedule():
    data = service.get_benchmark_dataset("master_cpm_schedule")
    return standard_envelope(data)


# =============================================================================
# Health Check & Diagnostic
# =============================================================================

def check_websocket_support() -> Dict[str, Any]:
    """Inspect runtime environment for RFC 6455 WebSocket protocol engine."""
    has_websockets = importlib.util.find_spec("websockets") is not None
    has_wsproto = importlib.util.find_spec("wsproto") is not None
    return {
        "supported": has_websockets or has_wsproto,
        "library": "websockets" if has_websockets else ("wsproto" if has_wsproto else None),
        "protocol": "rfc6455",
        "endpoint": "/api/v1/ws/{job_id}",
    }


@app.get("/health")
async def health_check():
    """System health check, SQLite WAL status, simulation clock, and WebSocket diagnostic."""
    db_ok = verify_db_integrity(service.db_path)
    sim_state = service.get_simulation_state()
    ws_diag = check_websocket_support()
    return {
        "status": "healthy" if db_ok else "degraded",
        "service": "amber-computer",
        "version": "1.0.0",
        "database": {
            "healthy": db_ok,
            "engine": "sqlite3",
            "journal_mode": "WAL",
            "path": service.db_path,
        },
        "simulation": {
            "virtual_clock": sim_state.get("current_virtual_time"),
            "pending_events": sim_state.get("pending_events_count", 0),
        },
        "websocket": ws_diag,
        "timestamp": current_iso_time(),
    }


# =============================================================================
# WebSocket Endpoint & HTTP Fallback
# =============================================================================

@app.get("/api/v1/ws/{job_id}")
async def websocket_http_fallback(job_id: str, request: Request):
    """Graceful HTTP fallback diagnostic if client accesses WebSocket endpoint via standard HTTP.

    Returns RFC 7231 / RFC 6455 compliant 426 Upgrade Required error with diagnostic guidance.
    """
    ws_support = check_websocket_support()
    return JSONResponse(
        status_code=426,
        headers={"Upgrade": "websocket", "Connection": "Upgrade"},
        content={
            "success": False,
            "error": {
                "type": "https://ambercomputer.io/errors/UPGRADE_REQUIRED",
                "title": "WebSocket Upgrade Required",
                "status": 426,
                "code": "UPGRADE_REQUIRED",
                "detail": (
                    f"Endpoint '/api/v1/ws/{job_id}' is a real-time bidirectional WebSocket stream. "
                    f"Connect using ws:// or wss:// protocol with 'Upgrade: websocket' headers."
                ),
                "instance": request.url.path,
                "diagnostics": {
                    "websocket_support": ws_support,
                    "target_job_id": job_id,
                    "alternative_transports": {
                        "fastmcp_sse": "/mcp/sse",
                        "polling": f"/api/v1/jobs/{job_id}",
                    },
                },
                "remediation": f"Initiate WebSocket handshake at ws://{request.headers.get('host', '127.0.0.1:8000')}/api/v1/ws/{job_id}",
            },
        },
    )


@app.websocket("/api/v1/ws/{job_id}")
async def websocket_job_stream(websocket: WebSocket, job_id: str):
    """Stream live agent thoughts, plan step transitions, approval alerts, and virtual clock updates."""
    await ws_manager.connect(websocket, job_id)
    try:
        # Initial greeting / subscription ack
        await websocket.send_text(
            json.dumps({
                "type": "SUBSCRIPTION_CONFIRMED",
                "job_id": job_id,
                "timestamp": current_iso_time(),
                "message": f"Subscribed to real-time telemetry for job {job_id}",
            })
        )

        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
                action = msg.get("action", "").upper()
                if action == "PING":
                    await websocket.send_text(json.dumps({"type": "PONG", "timestamp": current_iso_time()}))
                elif action == "SUBSCRIBE":
                    await websocket.send_text(
                        json.dumps({
                            "type": "SUBSCRIPTION_CONFIRMED",
                            "job_id": msg.get("job_id", job_id),
                            "timestamp": current_iso_time(),
                        })
                    )
            except Exception:
                pass
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, job_id)
    except Exception as e:
        logger.debug(f"WebSocket closed with exception: {e}")
        ws_manager.disconnect(websocket, job_id)


# =============================================================================
# Mounts & Static UI Station
# =============================================================================

# Mount MCP SSE application at /mcp
app.mount("/mcp", mcp_server.sse_app())

# Serve Mission Control UI files
@app.get("/", include_in_schema=False)
async def serve_root_ui():
    """Serve Mission Control UI entrypoint."""
    index_file = UI_DIR / "index.html"
    if index_file.exists():
        return Response(content=index_file.read_bytes(), media_type="text/html; charset=utf-8")
    return JSONResponse({"service": "Amber Computer", "ui": "Ready"})


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon():
    """Favicon endpoint returning 204 No Content to avoid browser 404 errors."""
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/{filename:path}", include_in_schema=False)
async def serve_ui_assets(filename: str):
    """Serve CSS, JS, and asset files for Mission Control UI with path traversal protection."""
    if ".." in filename:
        raise HTTPException(status_code=403, detail="Access denied: Path traversal detected")
    file_path = (UI_DIR / filename).resolve()
    if not file_path.is_relative_to(UI_DIR.resolve()):
        raise HTTPException(status_code=403, detail="Access denied: Path traversal detected")
    if file_path.exists() and file_path.is_file():
        mime_type, _ = mimetypes.guess_type(str(file_path))
        return Response(
            content=file_path.read_bytes(),
            media_type=mime_type or "application/octet-stream",
        )
    raise HTTPException(status_code=404, detail="Not Found")
