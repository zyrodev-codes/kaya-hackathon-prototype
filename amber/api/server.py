"""FastAPI REST and WebSocket Application for Amber Computer.

Track 01: Amber General Intelligence.
Exposes:
- OpenAPI 3.1 REST API at /api/v1
- Real-time Bidirectional WebSocket at /api/v1/ws/{job_id}
- FastMCP SSE endpoint at /mcp/sse
- FastMCP Streamable HTTP endpoint at /mcp/http
- Mission Control Web Station static files mounted at /
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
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
from amber.core import job_reports
from amber.core.service import get_amber_service
from amber.data import source_view
from amber.data.project_store import ProjectContext, ProjectDataError, projects_root
from amber.core.state_machine import ApprovalConflict, ApprovalNotFound, EscalationNotFound, StateMachineError
from amber.mcp.server import mcp_server

logger = logging.getLogger("amber.api.server")

# Project directories
BASE_DIR = Path(__file__).resolve().parent.parent.parent
UI_DIR = BASE_DIR / "amber" / "ui"
UI_DIR.mkdir(parents=True, exist_ok=True)

# Environment configuration
AMBER_ENV = os.getenv("AMBER_ENV", "production")
ENABLE_DEV_TOOLS = os.getenv("ENABLE_DEV_TOOLS", "false").lower() in ("true", "1")


def _mcp_bind_host() -> str:
    """Host passed to FastMCP HTTP apps so remote reverse proxies (e.g. Railway) are not rejected."""
    return os.getenv("AMBER_HOST", "0.0.0.0").strip() or "0.0.0.0"


class _MCPStreamableHTTPDispatcher:
    """ASGI dispatcher delegating Streamable HTTP requests to the active lifespan session manager."""

    def __init__(self) -> None:
        self.app = None

    async def __call__(self, scope, receive, send) -> None:
        if self.app is None:
            resp = JSONResponse(
                {"error": "Streamable HTTP MCP session manager is not initialized (server lifespan inactive)."},
                status_code=503,
            )
            await resp(scope, receive, send)
            return
        await self.app(scope, receive, send)


_mcp_http_dispatcher = _MCPStreamableHTTPDispatcher()


@asynccontextmanager
async def _app_lifespan(_fastapi_app: FastAPI):
    """Startup recovery for interrupted jobs + Streamable HTTP MCP session manager lifecycle."""
    if os.getenv("AMBER_TEST_MODE") != "1":
        try:
            report = service.startup_recovery()
            if report["jobs"]:
                logger.info("recovered %d job(s) after start: %s", len(report["jobs"]), [j["job_id"] for j in report["jobs"]])
        except Exception as exc:   # a broken old job must not stop the server from starting
            logger.error("startup recovery failed: %s", exc)

    _mcp_http_dispatcher.app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp/http",
        host=_mcp_bind_host(),
    )
    try:
        async with mcp_server.session_manager.run():
            yield
    finally:
        _mcp_http_dispatcher.app = None


# Create FastAPI app
app = FastAPI(
    title="Amber Computer API",
    description="Mission Control Backend providing Autonomous Construction Workflow Orchestration, FastMCP, and Real-time WebSockets.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=_app_lifespan,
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
    """Wrap output in the standard success envelope."""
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


@app.get("/api/v1/jobs/{job_id}/journal/export")
async def export_job_journal(job_id: str, format: str = Query(default="json", pattern="^(json|md)$")):
    """The journal as a file for the project manager: JSON (every row) or Markdown (readable top to bottom)."""
    journal = service.get_journal(job_id, include_thoughts=False)
    if journal is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    info = job_reports.usage(service.db_path, journal["job_id"])
    if format == "md":
        return Response(content=job_reports.journal_markdown(journal, info), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="journal-{journal["job_id"]}.md"'})
    return Response(content=json.dumps({**journal, "usage": info}, indent=2, default=str), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="journal-{journal["job_id"]}.json"'})


@app.get("/api/v1/jobs/{job_id}/usage")
async def get_job_usage(job_id: str):
    """Models, tokens, latency (total and median per call), billed cost and list-price cost of one job, from its stored model calls."""
    info = job_reports.usage(service.db_path, service._resolve_job_id(job_id) or job_id)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return standard_envelope(info)


def _project_or_404(project_id: str) -> ProjectContext:
    try:
        return ProjectContext.load(project_id)
    except ProjectDataError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/v1/projects")
async def list_projects():
    """The projects on this server (a folder with a project.json under the projects directory)."""
    out = []
    for folder in sorted(p for p in projects_root().iterdir() if (p / "project.json").exists()):
        try:
            ctx = ProjectContext.load(folder.name)
            out.append({"project_id": ctx.project_id, "project_name": ctx.project_name, "baseline_date": ctx.baseline_date,
                        "packages": [{"package_id": k.get("package_id"), "name": k.get("name")} for k in ctx.packages()]})
        except ProjectDataError:
            continue
    return standard_envelope(out)


@app.get("/api/v1/projects/{project_id}/documents")
async def list_project_documents(project_id: str):
    return standard_envelope(source_view.list_documents(_project_or_404(project_id)))


@app.get("/api/v1/projects/{project_id}/documents/{doc_id}/content")
async def get_project_document_content(project_id: str, doc_id: str):
    """The whole document (the project's own JSON file, with agent edits merged where the project store merges them)."""
    project = _project_or_404(project_id)
    try:
        project.document_entry(doc_id)
        data = project.submittal_doc() if project.document_entry(doc_id).get("type") == "submittal_log" else project.document(doc_id)
    except ProjectDataError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return standard_envelope(data)


@app.get("/api/v1/projects/{project_id}/documents/{doc_id}")
async def get_project_document(project_id: str, doc_id: str, locator: Optional[str] = None, page: Optional[int] = None, quote: Optional[str] = None):
    """The cited place of a document with its surrounding text. With `locator` (and optionally `quote`) it is that passage, with the quoted
    words located inside it; without a locator the quote is searched in the document."""
    project = _project_or_404(project_id)
    try:
        return standard_envelope(source_view.source_view(project, document_id=doc_id, locator=locator, page=page, quote=quote))
    except ProjectDataError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/v1/projects/{project_id}/sources/find")
async def find_project_source(project_id: str, quote: str = Query(min_length=3), title: Optional[str] = None, page: Optional[int] = None, document_id: Optional[str] = None):
    """For a citation that carries only the document title, page and quote: find where the quote is in the project's own documents."""
    project = _project_or_404(project_id)
    try:
        return standard_envelope(source_view.source_view(project, document_id=document_id, title=title, page=page, quote=quote))
    except ProjectDataError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/v1/projects/{project_id}/prompts")
async def get_project_prompts(project_id: str):
    """The example requests for this project: the files `scripts/demo_prompts*.json` whose `project_id` matches."""
    _project_or_404(project_id)
    out: List[Dict[str, Any]] = []
    for path in sorted((Path(__file__).resolve().parents[2] / "scripts").glob("demo_prompts*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if doc.get("project_id") == project_id:
            out += [{"id": p["id"], "label": p["label"], "prompt": p["prompt"]} for p in doc.get("prompts", [])]
    return standard_envelope(out)


@app.get("/api/v1/projects/{project_id}/mailbox")
async def get_project_mailbox(project_id: str, as_of: Optional[str] = None):
    """The messages that have arrived in the project's mailbox by `as_of` (an ISO time; default: the project's baseline date), oldest first."""
    project = _project_or_404(project_id)
    cutoff = as_of or f"{project.baseline_date}T23:59:59Z"
    return standard_envelope(project.mailbox_messages(cutoff))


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

class ApprovalDecisionPayload(BaseModel):
    """What the approval card sends. The server-side signing token is never part of it (and never sent to any client)."""

    decision: str = Field(description="APPROVE or REJECT")
    notes: str = Field(default="", description="Why. Required for REJECT, optional for APPROVE. No default text is invented.")
    decided_by: str = Field(min_length=1, max_length=120, description="Who is deciding; stored with the decision and in the audit log.")


def _approval_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApprovalNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ApprovalConflict):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=403, detail=str(exc))


@app.get("/api/v1/jobs/{job_id}/approvals/pending")
async def get_pending_approval(job_id: str):
    """The approval of exactly this job that waits for a human (data: null if none). Carries the human approval code: it is the approval card."""
    if not service.get_job(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return standard_envelope(service.get_pending_approval(job_id))


@app.get("/api/v1/jobs/{job_id}/approvals/{approval_id}")
async def get_approval_card(job_id: str, approval_id: str):
    """One approval in full: what will happen, to whom, amount, schedule effect, sources, confidence, rejected alternatives, exact payload and hash."""
    try:
        return standard_envelope(service.get_approval(job_id, approval_id, include_code=True))
    except StateMachineError as e:
        raise _approval_http_error(e)


@app.post("/api/v1/jobs/{job_id}/approvals/{approval_id}/decision")
async def decide_approval(job_id: str, approval_id: str, payload: ApprovalDecisionPayload):
    """Approve or reject exactly this approval of exactly this job. 404 unknown job/approval, 409 already decided / expired / changed."""
    decision = payload.decision.strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=422, detail="decision must be APPROVE or REJECT")
    if decision == "REJECT" and not payload.notes.strip():
        raise HTTPException(status_code=422, detail="Say why you reject: a note is required for a rejection.")
    if not service.get_job(job_id):
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        result = service.approve_action(job_id=job_id, approval_id=approval_id, action=decision, user_id=payload.decided_by,
                                        decision_reason=payload.notes.strip())
        return standard_envelope(result)
    except StateMachineError as e:
        raise _approval_http_error(e)


# =============================================================================
# REST Endpoints: Escalations ("Needs your input")
# =============================================================================

class EscalationAnswerPayload(BaseModel):
    answered_by: str = Field(min_length=1, max_length=120, description="Who is answering; logged with the answer.")
    option_id: Optional[str] = Field(default=None, description="One of the option ids of the escalation.")
    decision: Optional[str] = Field(default=None, description="Alternative to option_id: retry, accept, skip, abort, use_a, use_b or investigate (must be offered).")
    value: Optional[str] = Field(default=None, description="The reply to a question, or the text that completes a request that could not be planned.")
    inputs: Optional[Dict[str, Any]] = Field(default=None, description="New values for the inputs of the step before it runs again.")


def _escalation_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (EscalationNotFound, ApprovalNotFound)):
        return HTTPException(status_code=404, detail=str(exc))
    if "already" in str(exc):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


@app.get("/api/v1/jobs/{job_id}/escalations")
async def list_escalations(job_id: str, status: Optional[str] = None):
    """Every question the agent asked a person in this job: blocker, evidence with citations, confidence breakdown, options (each mapped to a conductor action, one recommended)."""
    try:
        return standard_envelope(service.get_escalations(job_id, status))
    except StateMachineError as e:
        raise _escalation_http_error(e)


@app.post("/api/v1/jobs/{job_id}/escalations/{escalation_id}/answer")
async def answer_escalation(job_id: str, escalation_id: str, payload: EscalationAnswerPayload):
    """Answer one escalation of exactly this job; the conductor applies the chosen option and the job goes on (`ESCALATION_ANSWERED` in the journal)."""
    try:
        result = service.answer_escalation(job_id, escalation_id, payload.answered_by, option_id=payload.option_id, decision=payload.decision,
                                           value=payload.value, inputs=payload.inputs, via="api")
        return standard_envelope(result)
    except StateMachineError as e:
        raise _escalation_http_error(e)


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
async def get_benchmark_dataset(dataset_name: str, project_id: Optional[str] = None):
    """Retrieve raw benchmark datasets (specs, submittal logs, vendor bids, CPM schedule)."""
    if ".." in dataset_name or "/" in dataset_name or "\\" in dataset_name:
        raise HTTPException(status_code=400, detail="Invalid dataset_name: Path traversal characters not permitted")
    try:
        data = service.get_benchmark_dataset(dataset_name, project_id)
        return standard_envelope(data)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail=f"Benchmark dataset '{dataset_name}' not found")


# Context endpoints
@app.get("/api/v1/context/specs/{spec_code}")
async def get_context_spec(spec_code: str, part: Optional[str] = None, project_id: Optional[str] = None):
    data = service.get_benchmark_dataset("spec", project_id)
    return standard_envelope(data)


@app.get("/api/v1/context/submittals")
async def get_context_submittals(status: Optional[str] = None, division: Optional[str] = None, project_id: Optional[str] = None):
    data = service.get_benchmark_dataset("submittal_log", project_id)
    return standard_envelope(data)


@app.get("/api/v1/context/schedule")
async def get_context_schedule(project_id: Optional[str] = None):
    data = service.get_benchmark_dataset("schedule", project_id)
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
                        "fastmcp_streamable_http": "/mcp/http",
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

# Mount Streamable HTTP exact path before SSE prefix mount so /mcp/http does not hit /mcp
app.add_route("/mcp/http", _mcp_http_dispatcher, methods=["GET", "POST", "DELETE"])
app.mount("/mcp", mcp_server.sse_app(host=_mcp_bind_host()))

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
