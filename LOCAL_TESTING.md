# 🧪 Amber Computer: Local Acceptance Testing Guide

> **Target Audience:** CTO, Hackathon Judges, and Reviewing Engineers  
> **Location:** Root directory (`LOCAL_TESTING.md`)  
> **Status:** Production-Ready for Stage 1 Local Verification  

---

## 1. Prerequisites

Before starting, ensure your local development workstation has:
- **Operating System:** Windows 10/11, macOS (Apple Silicon / Intel), or Ubuntu / Debian Linux
- **Python Runtime:** Python **3.11**, **3.12**, or **3.13** (verified on Python 3.13.6)
- **Package Manager:** `pip` or `uv` (recommended for ultra-fast installs)
- **Web Browser:** Any modern browser (Chrome, Edge, Firefox, Safari)
- **Hardware Requirements:** Minimum 2 CPU cores, 2 GB RAM, 500 MB disk space

---

## 2. Environment Setup & Installation

### Step 2.1: Navigate to Workspace
```powershell
cd e:\kaya-hackathon
```

### Step 2.2: Install Python Dependencies
```powershell
# Using pip
pip install -r requirements.txt

# Or using uv (instant)
uv pip install -r requirements.txt
```

### Step 2.3: Environment Configuration (Optional)
The system is pre-configured with zero external dependencies required—all deterministic fallback engines, benchmark datasets, SQLite WAL database, and NetworkX CPM solvers run out-of-the-box.

If you wish to test with live external LLM providers, copy `.env.example` to `.env`:
```powershell
cp .env.example .env
```
And populate your API keys (optional):
```bash
ANTHROPIC_API_KEY="sk-ant-..."
OPENAI_API_KEY="sk-proj-..."
GEMINI_API_KEY="AIzaSy..."
```

---

## 3. Database Initialization

The embedded SQLite database (`data/amber_state.db`) automatically initializes with WAL mode (`PRAGMA journal_mode = WAL`) and table schemas upon first boot.

To pre-initialize or verify the database from the command line:
```powershell
python -c "from amber.core.db import get_db_connection; conn = get_db_connection(); print('Database initialized successfully in WAL mode!')"
```

---

## 4. Verification Pathways

Amber Computer can be verified via **three independent verification pathways**:
1. **Interactive Mission Control Workstation (Web UI)**
2. **Autonomous CLI Benchmark Suite**
3. **Automated Master Test Suite (`pytest`)**
4. **Model Context Protocol (FastMCP) Client Connection**

---

### Pathway A: Interactive Mission Control Workstation (Web UI)

#### 1. Start the Server
```powershell
python main.py
```
*Expected terminal output:*
```
Database successfully initialized at data/amber_state.db
Loaded 4 future simulation events from project_mailbox.json
Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

#### 2. Open the UI
Navigate to **[http://localhost:8000](http://localhost:8000)** in your browser.

#### 3. Verification Steps in the UI:
- **Multi-View Enterprise Architecture (v3.0 Zero-Emoji Standard):**
  1. Notice the sleek, authoritative enterprise layout with clean single-line header:
     - Top Header shows the Amber brand mark, **Project Alpha (Hyperscale Facility)**, production calendar clock (**Active Sprint • Real-Time Calendar**), single-line UTC time, system status (**ONLINE • WAL PERSISTENT**), quantitative confidence score (**CONF: 96%**), schedule float risk badge (**+14d Float Safe**), and workstation mode switch (**`[Production]`**).
     - **4 Dedicated Top-Level Views:**
       * **Workspace** (`Alt+1`): Command Hero directive bar, comfortable Execution Plan & DAG (>260px vertical height), human-readable Agent Reasoning stream (with collapsed technical JSON traces), and Deliverables Workbench.
       * **Project Documents** (`Alt+2`): Full-screen dedicated document repository for Submittal Register (15 items), CSI 26 24 19 Specs, 3-Vendor Matrix, CPM Gantt, and Mailbox.
       * **Audit & Compliance** (`Alt+3`): Full-screen dedicated view for the SHA-256 Idempotency Ledger and SQLite WAL status, completely replacing the former cramped bottom drawer.
       * **Evaluation Sandbox** (`Alt+4`): Dedicated view with virtual calendar controls and SQLite crash rehydration test controls.
     - 100% Zero-Emoji standard: All icons across buttons, badges, and streams are crisp vector SVGs.
     - Command Hero features clean starter cards: **480V Switchgear Buyout**, **Chase Late Submittals**, **Spec Compliance Audit**.
  2. Click **`[Operating SOP]`** in the header to view the Workstation Standard Operating Procedures (SOP) drawer outlining directive intake, spec auditing, Tier 3 approval gates, and telemetry.
- **Execute Quick Workflow 1 (480V Switchgear Buyout):**
  1. Click the starter card: **480V Switchgear Buyout**.
  2. The prompt bar fills with: *"Get the 480 V switchgear package for Project Alpha ordered within budget $425k; verify submittals & schedule float impact."*.
  3. Click **"Run Directive"**.
  4. **Observe the Left Column (Execution Plan & Thought Stream):** The 7-step plan is generated and executes sequentially with clean executive summaries. Click the vector chevron on tool call accordions to inspect technical JSON traces.
  5. **Observe the Right Column (Deliverables Workbench):**
     - Switch to **"CSI 26 24 19 Spec"** tab: View highlighted specification requirements (480V, 3PH 4W, 100 kAIC, NEMA 3R).
     - Switch to **"Bid Matrix"** tab: View normalized quotes (Schneider $385k, Eaton $342k, Siemens $395k). Notice Eaton is flagged non-compliant (65 kAIC vs 100 kAIC required).
     - Switch to **"CPM Gantt"** tab: View activities. Notice Eaton causes a critical path slip of $-70$ days, while Schneider preserves $+14$ days total float.
  6. **Verify the Tier 3 Human Approval Gate:**
     - The workflow pauses at Tier 3 with status `WAITING_FOR_APPROVAL`.
     - The **Human Approval Gate** modal appears displaying PO-104 ($385k), Schneider Electric, +14d float, and HMAC token.
     - You can close the modal with `&times;` or `Escape`: The modal cleanly dismisses and an **Action Required: Review Staged Approval** indicator appears so you can reopen it anytime without recurring popups.
     - Click **"Approve & Dispatch"** (or press `Ctrl+Enter`): The modal permanently commits PO-104, updates step 5 to `completed`, updates the overall status to `COMPLETED`, and never pops up again!
- **Execute Quick Workflow 2 (Chase Overdue Submittals):**
  1. Click **Chase Late Submittals**.
  2. Click **"Run Directive"**.
  3. The Submittal Tracker scans the register, identifies delinquent submittals, and drafts formal vendor transmittals.
- **Test Dedicated Audit & Compliance View:**
  1. Click the **Audit & Compliance** tab in the top header (or press `Alt+3`).
  2. View the full-screen cryptographic SHA-256 Idempotency Ledger and SQLite WAL transaction history.
- **Test Evaluation Sandbox View:**
  1. Click the **Evaluation Sandbox** tab in the top header (or press `Alt+4`).
  2. Advance the virtual calendar (`+1d`, `+3d`, `+7d`) and test the **Crash & Restart** SQLite WAL persistence rehydration.

---

### Pathway B: Autonomous CLI Benchmark Suite

For automated, zero-browser evaluation in terminal:
```powershell
python main.py --benchmark
```

*Expected Terminal Output:*
```
==============================================================================
  AMBER COMPUTER // AUTONOMOUS BENCHMARK VERIFICATION SUITE
  Track 01: Devin for Construction (General Contractor Workstation)
==============================================================================

[1/3] RUNNING SCENARIO A: 480V Switchgear Procurement ($600,000 Budget)
  ✓ Job created: job-project-alpha-...
  ✓ Steps executed: 6
  ✓ Conductor status: WAITING_FOR_APPROVAL
  ✓ Spec Inspector correctly flagged Eaton non-conformance (65 kAIC vs 100 kAIC; 3 failures)
  ✓ Bid Analyst leveled bids: Winner is Schneider Electric ($542,000.00)
  ✓ TIER 3 GATE HALTED: Staged APPR-... with token '...'
  ✓ Human Gate Approved: Action committed (Idempotency Key: c88e7a0e...)
  ✓ Final Job Status: COMPLETED
  Scenario A completed in 0.33s

[2/3] RUNNING SCENARIO B: Submittal Tracking & Virtual Clock (+7 Days)
  ✓ Submittal Tracker identified 4 overdue packages (2 critical path late)
  ✓ Generated 4 vendor transmittal notices
  ✓ Virtual Clock advanced to 2027-02-08T08:00:00Z (+7 days)
  ✓ Dequeued 2 simulated events from queue
  Scenario B completed in 0.25s

[3/3] RUNNING SCENARIO C: Server Crash Simulation & State Rehydration
  ✓ Crash simulated: Server crash simulated. In-memory state destroyed.
  ✓ WAL Rehydration successful: 7 steps restored, 1 idempotency keys verified
  Scenario C completed in 0.16s

==============================================================================
  AMBER COMPUTER BENCHMARK SCORECARD
==============================================================================
  Metric / Capability                           | Target       | Result      
  --------------------------------------------------------------------------
  Scenario A: Spec Non-conformance Detected     | 100%         | PASS (3/3)  
  Scenario A: FOB Jobsite Scope Equalization    | Valid        | PASS        
  Scenario A: Tier 3 Human Approval Cryptographic Gate | Enforced     | PASS        
  Scenario B: Delinquent Submittals Identified  | >0           | PASS (4 late)
  Scenario B: Discrete Virtual Time Stepping    | +7 Days      | PASS        
  Scenario C: Mid-Execution Crash Recovery      | Zero Loss    | PASS (WAL)  
==============================================================================
  ✓ ALL BENCHMARK SCENARIOS PASSED WITH ZERO ERRORS.
```

---

### Pathway C: Full Automated Test Suite (`pytest`)

Execute the complete master test suite (113 tests covering unit, integration, simulation, BDD requirements, security guardrails, Ollama routing, dual-mode calm workstation UI, and FastMCP tools):

```powershell
python -m pytest -v --timeout=30
```

*Expected output:*
```
collected 113 items

tests\test_api_and_mcp.py ..................                             [ 15%]
tests\test_benchmark_data.py .....                                       [ 20%]
tests\test_core_engine.py .............                                  [ 31%]
tests\test_ollama_routing.py .......                                     [ 38%]
tests\test_requirements_and_e2e.py ..............................        [ 64%]
tests\test_security_and_guardrails.py ...................                [ 81%]
tests\test_specialists_and_conductor.py ..........                       [ 90%]
tests\test_ui_workstation.py ...........                                 [100%]

======================= 113 passed in 12.44s ========================
```

---

### Pathway D: FastMCP Client Connection

#### 1. Test via CLI stdio Mode
Run the FastMCP server in stdio mode:
```powershell
python main.py --mcp-stdio
```
Or test tool listing using Python:
```powershell
python -c "import asyncio; from amber.mcp.server import mcp_server; tools = asyncio.run(mcp_server.list_tools()); print(f'Registered {len(tools)} FastMCP tools:', [t.name for t in tools])"
```
*Expected Output:*
```
Registered 19 FastMCP tools: ['amber_plan_job', 'amber_execute_step', 'amber_track_submittals', 'amber_audit_spec', 'amber_level_bids', 'amber_forecast_schedule', 'amber_advance_simulation', 'amber_approve_action', 'amber_get_job_status', ...]
```

#### 2. Test via REST Endpoints (`curl`)
With the server running on port 8000:
```powershell
# Health check
curl http://localhost:8000/health

# Create a job
curl -X POST http://localhost:8000/api/v1/jobs -H "Content-Type: application/json" -d '{\"prompt\": \"Chase late submittals\"}'
```

---

## 5. Expected Behavior & Acceptance Baseline

| Feature / Behavior | Expected Behavior |
| :--- | :--- |
| **Plain English Ingestion** | Decomposes any construction job into a typed DAG of steps. |
| **Tier 3 Action Safety** | Non-reversible actions (`COMMIT_PURCHASE_ORDER`, `SEND_VENDOR_TRANSMITTAL`) **NEVER** execute autonomously. They pause in `WAITING_FOR_APPROVAL` and require valid HMAC-SHA256 signatures. |
| **Eaton Variance Rejection** | Eaton offers the lowest price ($489k) but is disqualified because 65 kAIC fails the 100 kAIC spec requirement and 26-week lead time erodes schedule float by $-70$ days. Schneider Electric ($542k) wins cleanly. |
| **Crash Recovery** | Interrupted jobs resume where they left off; completed steps remain completed; committed idempotency keys reject duplicate dispatches. |
| **Multi-Day Time Stepping** | Advancing the virtual calendar dynamically ages submittals and delivers delayed vendor communications from the project mailbox. |
| **Zero-Hallucination Fallback** | Unverified claims safely return `UNVERIFIED_IN_CONTEXT` with null citations and confidence penalties. |

---

## 6. Known Limitations & Scope Boundaries

1. **Simulated External Services:** Real vendor email transmission and ERP purchase order dispatches are simulated with cryptographic audit records rather than issuing real credit card transactions or live SMTP emails to real electrical manufacturers.
2. **Deterministic Fallback Default:** The system runs by default on a zero-credential, deterministic expert engine so that reviewers and judges can test the full pipeline locally without paying for or configuring third-party LLM API keys. Setting `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` in `.env` activates live model routing.
3. **MasterFormat Scope:** The current benchmark data package features CSI Division 26 (Electrical / Low-Voltage Switchgear 26 24 19). The architecture is generic and extensible to Division 22 (Plumbing), Division 23 (HVAC), Division 03 (Concrete), or Division 05 (Metals).

---

## 7. Troubleshooting & Diagnostic Commands

- **Port 8000 in use?** Run on a different port: `python main.py --port 8080`
- **Database lock or corruption?** Delete `data/amber_state.db*` and restart the server; it will cleanly recreate the database.
- **Run a single test:** `python -m pytest tests/test_security_and_guardrails.py -k "test_pillar1"`

---
*Certified ready for CTO acceptance testing.*
