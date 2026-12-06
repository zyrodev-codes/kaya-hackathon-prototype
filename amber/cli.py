"""Unified Command Line Interface for Amber Computer.

Supports:
- Web server startup: python main.py --port 8000
- FastMCP stdio server: python main.py --mcp-stdio
- End-to-end autonomous benchmark execution: python main.py --benchmark
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from typing import List, Optional

import uvicorn

from amber.config import load_env, startup_line
from amber.core.service import get_amber_service
from amber.data.project_store import ProjectContext
from amber.mcp.server import run_stdio_server

logger = logging.getLogger("amber.cli")


def _default_port() -> int:
    """Resolve web server port from PORT (cloud platforms), AMBER_PORT, or 8000."""
    for env_name in ("PORT", "AMBER_PORT"):
        raw = os.getenv(env_name, "").strip()
        if raw:
            try:
                value = int(raw)
                if 1 <= value <= 65535:
                    return value
            except ValueError:
                logger.warning("Ignoring invalid %s=%r; falling back", env_name, raw)
    return 8000


def run_web_server(host: str = "0.0.0.0", port: int = 8000, reload: bool = False) -> None:
    """Start the FastAPI Mission Control application."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(startup_line())
    print("=" * 70)
    print("  AMBER COMPUTER (TRACK 01)")
    print(f"  Starting Mission Control Web Station at http://{host}:{port}")
    print(f"  FastMCP SSE Endpoint active at http://{host}:{port}/mcp/sse")
    print(f"  FastMCP Streamable HTTP Endpoint active at http://{host}:{port}/mcp/http")
    print(f"  WebSocket Telemetry active at ws://{host}:{port}/api/v1/ws/{{job_id}}")
    print("=" * 70)
    uvicorn.run("amber.api.server:app", host=host, port=port, reload=reload)


def run_worker(job_id: str) -> int:
    """Run one job in this process until it is blocked or done, then exit. This is what a supervisor restarts after a crash:
    interrupted steps are put back in line first (`startup_recovery`), then the job is carried on from SQLite."""
    service = get_amber_service()
    report = service.startup_recovery(resume=False)
    result = service.execute_job(job_id)
    print(json.dumps({"job_id": job_id, "status": result["status"], "steps_executed": result["steps_executed"],
                      "recovered_jobs": [j["job_id"] for j in report["jobs"]], "pending_approval": result.get("pending_approval")}))
    return 0


def _output_of(job: dict, tool_name: str) -> dict:
    """Stored output of the first completed step that ran `tool_name` (the benchmark reads results from SQLite, not from memory)."""
    for step in job.get("steps", []):
        if step.get("tool_name") == tool_name and step.get("status") == "COMPLETED" and step.get("output"):
            return step["output"]
    return {}


def run_benchmark_e2e(approve_as: Optional[str] = None) -> bool:
    """Execute automated end-to-end benchmark scenarios from terminal.

    The run stops at every Tier 3 approval gate and prints the pending approval. Only with ``approve_as=<name>``
    (CLI: ``--approve-as NAME``) does it record an approval, and that approval is labelled as given by the benchmark runner
    on behalf of that name: it is a simulated human decision, never an automatic one.
    """
    print("=" * 78)
    print("  AMBER COMPUTER // AUTONOMOUS BENCHMARK VERIFICATION SUITE")
    print("  Track 01: General Contractor Workstation")
    print("=" * 78)

    service = get_amber_service()
    all_passed = True
    scorecard: List[tuple] = []  # (metric, target, passed, measured detail) - filled from what actually ran

    # -------------------------------------------------------------------------
    # SCENARIO A: 480V Switchgear Procurement & MCDA Arbitration
    # -------------------------------------------------------------------------
    project = ProjectContext.load("project-alpha")
    package = project.get_package("switchgear")
    budget_text = f"${package['budget_usd']:,.0f}"
    print(f"\n[1/3] RUNNING SCENARIO A: {package['name']} Procurement ({budget_text} Budget)")
    prompt_a = f"Get the 480 V switchgear package for Project Alpha ordered by {package['target_order_date']} within budget {budget_text}."
    t0 = time.time()
    job_a = service.create_job(prompt=prompt_a, project_id="project-alpha")
    job_id_a = job_a["job_id"]
    plan_info = job_a["planning"]
    print(f"  ✓ Job created: {job_id_a} ({plan_info['status']}, planned by {plan_info['source']}, {job_a['step_count']} steps)")
    if plan_info["status"] != "PLANNED":
        print(f"  ✗ Could not plan: {plan_info['reason']}")
        return False

    # Execute autonomously until the Tier 3 human approval gate
    exec_a = service.execute_job(job_id_a)
    print(f"  ✓ Steps executed: {exec_a['steps_executed']}")
    print(f"  ✓ Job status: {exec_a['status']}")

    detail_a = service.get_job(job_id_a) or {}
    audits = (_output_of(detail_a, "spec_audit").get("audits") or {})
    non_compliant = [a for a in audits.values() if not a.get("overall_compliant")]
    scorecard.append((
        "Scenario A: Non-conformant bids flagged by the spec audit", ">0 flagged", bool(non_compliant),
        f"{len(non_compliant)} of {len(audits)} bids flagged",
    ))
    if non_compliant:
        for a in non_compliant:
            print(f"  ✓ Spec Inspector flagged {a.get('vendor_name')} ({a.get('bid_or_submittal_id')}): {a.get('critical_failure_count')} life-safety/code failure(s)")
    else:
        print("  ✗ Spec Inspector flagged no non-compliant bid")
        all_passed = False

    leveling = _output_of(detail_a, "level_bids")
    norm = leveling.get("normalized_bids", [])
    best = next((b for b in norm if b.get("vendor_name") == leveling.get("best_value_vendor")), None)
    freight_leveled = [b.get("vendor_name") for b in norm if any(adj.get("adjustment_type") == "FREIGHT_ADDITION" for adj in b.get("scope_adjustments", []))]
    scorecard.append((
        "Scenario A: Bids leveled to FOB Jobsite with priced scope gaps", "all bids leveled", best is not None,
        f"{len(norm)} bids leveled; freight added to {len(freight_leveled)}",
    ))
    if best:
        print(f"  ✓ Bid Analyst leveled bids: best value is {best.get('vendor_name')} (${best.get('adjusted_total_usd', 0):,.2f})")
    else:
        print("  ✗ Bid leveling produced no bid without unpriced gaps")
        all_passed = False

    appr = service.get_pending_approval(job_id_a)
    scorecard.append((
        "Scenario A: Tier 3 human approval gate staged before commit", "enforced", appr is not None,
        f"approval {appr['approval_id']}" if appr else "not staged",
    ))
    if appr:
        print(f"  ✓ TIER 3 GATE HALTED: {appr['summary']}")
        print(f"    approval id {appr['approval_id']} (expires {appr['expires_at']})")
        if approve_as:
            appr_res = service.approve_action(
                job_id=job_id_a, approval_id=appr["approval_id"], user_id=f"{approve_as} (via benchmark runner, simulated)",
                decision_reason="Simulated approval recorded by the --approve-as benchmark option.",
            )
            print(f"  ✓ Approval recorded as '{approve_as}' (simulated, labelled): action committed (idempotency key {appr_res['idempotency_key'][:16]}...)")
            print(f"  ✓ Final job status: {appr_res.get('job_status')}")
        else:
            print("  • Stopped at the gate as designed. Approve it in the UI, or re-run with --approve-as <name> to record a labelled, simulated approval.")
    else:
        print("  ✗ Tier 3 Human Approval Gate was not staged")
        all_passed = False

    print(f"  Scenario A completed in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------------------
    # SCENARIO B: Delinquent Submittal Chasing & Virtual Clock Stepping
    # -------------------------------------------------------------------------
    print("\n[2/3] RUNNING SCENARIO B: Submittal Tracking & Virtual Clock (+7 Days)")
    t0 = time.time()
    prompt_b = "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."
    job_b = service.create_job(prompt=prompt_b, project_id="project-alpha")
    job_id_b = job_b["job_id"]

    service.execute_job(job_id_b)
    sub_out = _output_of(service.get_job(job_id_b) or {}, "track_submittals")

    scorecard.append((
        "Scenario B: Overdue submittals identified", ">0", bool(sub_out and sub_out.get("overdue_count", 0) > 0),
        f"{sub_out.get('overdue_count')} overdue of {sub_out.get('scanned_count')} scanned" if sub_out else "no output",
    ))
    if sub_out and sub_out.get("overdue_count", 0) > 0:
        print(f"  ✓ Submittal Tracker identified {sub_out['overdue_count']} overdue packages ({sub_out.get('critical_late_count')} critical path late)")
        print(f"  ✓ Generated {len(sub_out.get('staged_transmittals', []))} vendor transmittal notices (drafts; nothing sent before approval)")
    else:
        print("  ✗ Submittal tracker failed")
        all_passed = False

    adv_res = service.advance_time(days=7, job_id=job_id_b)
    print(f"  ✓ Virtual Clock advanced to {adv_res['current_virtual_time']} (+7 days)")
    scorecard.append((
        "Scenario B: Discrete virtual-time stepping", "+7 days", bool(adv_res.get("current_virtual_time")),
        f"clock now {adv_res.get('current_virtual_time')}",
    ))
    print(f"  ✓ Dequeued {len(adv_res['dequeued_events'])} simulated events from queue")
    print(f"  Scenario B completed in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------------------
    # SCENARIO C: Mid-Execution Crash & SQLite WAL Rehydration Recovery
    # -------------------------------------------------------------------------
    print("\n[3/3] RUNNING SCENARIO C: A real process crash in the middle of a job, then a restart")
    t0 = time.time()
    job_c = service.create_job(prompt=prompt_a, project_id="project-alpha")
    job_id_c = job_c["job_id"]
    env = {**os.environ, "AMBER_DB_PATH": service.db_path, "AMBER_ENABLE_CRASH_ENDPOINT": "1", "AMBER_CRASH_AT_STEP": "S4", "AMBER_TEST_MODE": ""}
    proc = subprocess.run([sys.executable, os.path.abspath(sys.argv[0]), "--run-job", job_id_c], env=env, capture_output=True, text=True, timeout=300)
    from amber.core.faults import EXIT_CODE

    died = proc.returncode == EXIT_CODE
    scorecard.append(("Scenario C: A worker process is killed during step S4", f"exit code {EXIT_CODE}", died, f"exit code {proc.returncode}"))
    print(f"  {'✓' if died else '✗'} A separate worker process ran the job and was killed during step S4 (exit code {proc.returncode})")
    interrupted = next((s for s in (service.get_job(job_id_c) or {}).get("steps", []) if s["step_id"] == "S4"), {})
    print(f"  ✓ In SQLite the interrupted step is '{interrupted.get('status')}': its result was never committed")
    rec_res = service.recover_job(job_id_c)
    resumed = service.execute_job(job_id_c)
    after = service.get_job(job_id_c) or {}
    s4 = next((s for s in after.get("steps", []) if s["step_id"] == "S4"), {})
    audit_rows = _count_audit(service, job_id_c, "RECOVERED_AFTER_CRASH")
    ok = died and s4.get("status") == "COMPLETED" and resumed["status"] == "WAITING_FOR_APPROVAL" and audit_rows == 1
    scorecard.append(("Scenario C: The job resumes at the same step and reaches the approval gate", "same step, no repeat", ok,
                      f"S4 {s4.get('status')}, job {resumed['status']}, {audit_rows} RECOVERED_AFTER_CRASH row(s), {rec_res['restored_step_count']} steps restored"))
    print(f"  {'✓' if ok else '✗'} After the restart step S4 is {s4.get('status')} and the job is {resumed['status']} (recovery logged {audit_rows}x)")
    print(f"  Scenario C completed in {time.time() - t0:.2f}s")

    # -------------------------------------------------------------------------
    # BENCHMARK SCORECARD
    # -------------------------------------------------------------------------
    print("\n" + "=" * 78)
    print("  AMBER COMPUTER BENCHMARK SCORECARD")
    print("=" * 78)
    print(f"  {'Metric / Capability':<62} | {'Target':<16} | {'Result'}")
    print("  " + "-" * 110)
    for metric, target, passed, detail in scorecard:
        print(f"  {metric:<62} | {target:<16} | {'PASS' if passed else 'FAIL'} ({detail})")
        all_passed = all_passed and passed
    print("=" * 112)

    print("  ✓ ALL BENCHMARK CHECKS PASSED.\n" if all_passed else "  ✗ ONE OR MORE BENCHMARK CHECKS FAILED.\n")
    return all_passed


def _count_audit(service, job_id: str, event_type: str) -> int:
    from amber.core.db import get_db_connection

    conn = get_db_connection(service.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM action_audit_log WHERE job_id = ? AND event_type = ?", (job_id, event_type)).fetchone()[0]
    finally:
        conn.close()


def main() -> None:
    """CLI Entrypoint parser."""
    parser = argparse.ArgumentParser(
        description="Amber Computer (Track 01 CLI)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port for FastAPI Mission Control web station (default: PORT, AMBER_PORT, or 8000)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Host binding address (default: AMBER_HOST or 0.0.0.0)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable uvicorn auto-reload for development",
    )
    parser.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="Run Model Context Protocol (FastMCP) server via stdio transport",
    )
    parser.add_argument(
        "--benchmark",
        "--run-e2e",
        action="store_true",
        dest="benchmark",
        help="Run automated end-to-end benchmark scenarios from terminal (stops at each approval gate)",
    )
    parser.add_argument(
        "--run-job",
        type=str,
        default=None,
        metavar="JOB_ID",
        help="Worker mode: recover interrupted steps, run one job until it is blocked or done, then exit (what a supervisor restarts after a crash)",
    )
    parser.add_argument(
        "--approve-as",
        type=str,
        default=None,
        metavar="NAME",
        help="With --benchmark: record a labelled, SIMULATED approval by NAME at the approval gate (otherwise the run stops there)",
    )

    args = parser.parse_args()

    load_env()  # first thing: variables already in the environment win over .env
    port = args.port if args.port is not None else _default_port()
    host = args.host or os.getenv("AMBER_HOST", "").strip() or "0.0.0.0"

    # Windows consoles default to cp1252, which cannot print the check marks used in the benchmark report.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not args.mcp_stdio:
            stream.reconfigure(encoding="utf-8", errors="replace")

    if args.mcp_stdio:
        run_stdio_server()
    elif args.run_job:
        sys.exit(run_worker(args.run_job))
    elif args.benchmark:
        success = run_benchmark_e2e(approve_as=args.approve_as)
        sys.exit(0 if success else 1)
    else:
        run_web_server(host=host, port=port, reload=args.reload)


if __name__ == "__main__":
    main()
