# 🏗️ Amber Computer: The Devin for Construction

> **Kaya Hackathon — Track 01: Amber General Intelligence (AGI) / Breadth**  
> *An autonomous, long-horizon engineering orchestrator for general contractors, data center builders, and construction project engineers.*

[![Python 3.11 | 3.12 | 3.13](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI%200.115-009688.svg)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/Protocol-FastMCP%202.0-orange.svg)](https://github.com/jlowin/fastmcp)
[![SQLite WAL](https://img.shields.io/badge/Database-SQLite%20WAL%20Persistence-lightgrey.svg)](https://sqlite.org/)
[![Tests Passing](https://img.shields.io/badge/Tests-113%2F113%20Passing%20(100%25)-brightgreen.svg)](tests/)
[![Security Certified](https://img.shields.io/badge/Security-STRIDE%20%26%204%20Pillars%20Verified-blueviolet.svg)](docs/SECURITY.md)

---

## Table of Contents
1. [The Goal](#1-the-goal-detailed-problem-breakdown)
2. [The Solution & Requirement Fulfillment](#2-the-solution--how-it-fulfills-the-goal-in-every-sense)
3. [User Guide & Workstation Manual](#3-user-guide--workstation-manual)
   - [Launching the Workstation](#31-launching-the-workstation)
   - [Top Navigation Bar & Global Controls](#32-top-navigation-bar--global-controls)
   - [Page 1: Workspace View (Execution Journey & Deliverables)](#33-page-1-workspace-view-execution-journey--deliverables)
   - [Tier 3 Human Approval Gate Modal](#34-tier-3-human-approval-gate-modal)
   - [Page 2: Project Documents View](#35-page-2-project-documents-view)
   - [Page 3: Audit & Compliance View](#36-page-3-audit--compliance-view)
   - [Page 4: Evaluation Sandbox View](#37-page-4-evaluation-sandbox-view)
   - [Connecting Amber Computer to any AI via FastMCP](#38-connecting-amber-computer-to-any-ai-via-fastmcp)
4. [Section for Techies (In-Depth Architecture, Codebase & Data)](#4-section-for-techies-in-depth-architecture-codebase--data)
   - [End-to-End System Topology](#41-end-to-end-system-topology)
   - [Directory Structure & File Inventory](#42-directory-structure--file-inventory)
   - [Construction Benchmark Data Layout](#43-construction-benchmark-data-layout)
   - [Core Subsystems & Code Breakdown](#44-core-subsystems--code-breakdown)
   - [AI Models, Economics & Token Latency Profile](#45-ai-models-economics--token-latency-profile)
   - [Automated Verification & Test Execution](#46-automated-verification--test-execution)

---

## 1. The Goal

Commercial construction and hyperscale data center projects do not conclude in a single chat prompt or a 30-second interaction. They unfold over **weeks, months, and multi-day time steps** across fragmented, multi-format artifacts: dense CSI MasterFormat specifications, unformatted vendor cut-sheets, messy submittal registers, Primavera P6 CPM network schedules, and erratic email chains.

When equipment lead times slip or submittals are delayed, Project Engineers (PEs) and Assistant Project Managers (APMs) lose dozens of hours manually correlating specs, chasing vendors, leveling commercial bids, and recalculating schedule float.

The objective of **Track 01: Amber General Intelligence (AGI) / Breadth** was to build **"The Devin for Construction"**—an autonomous engineering agent that takes broad, high-stakes construction directives in natural English and executes them end-to-end. Specifically, the goal required:

* **Goal 1: Natural English Ingestion for Complex Construction Directives**: The agent must accept real-world construction goals (e.g. *"Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"* or *"Buy out the 480V low-voltage switchgear package for Project Alpha by 2027-03-15 within budget"*).
* **Goal 2: Autonomous Dynamic Long-Horizon Planning**: Decompose complex directives into an ordered Directed Acyclic Graph (DAG) of actionable execution steps with explicit dependencies.
* **Goal 3: Grounded Reasoning Across Multi-Format Construction Data**: Ingest, parse, and reason over real CSI Division 26 specifications, submittal registers, multi-vendor bids, Primavera P6 CPM schedule networks, and simulated project inboxes.
* **Goal 4: Specialized Vertical Agent Swarm**: Coordinate specialized engineering agents rather than relying on a single generic LLM:
  * *Submittal Tracker Specialist* (delinquency calculations, schedule exposure).
  * *Spec Compliance & Drawing Inspector* (clause-by-clause CSI audit, electrical parameters).
  * *Bid Leveling & Scope Analyst* (equalizing quotes, identifying exclusions, normalization to FOB Jobsite).
  * *CPM Schedule Forecaster* (lead-time slip analysis, Critical Path Method forward/backward pass).
* **Goal 5: Deterministic Disagreement & Conflict Resolution**: Intelligently adjudicate disputes when specialists conflict (e.g. the lowest-cost vendor proposes equipment that violates specification or has an excessive lead time that turns total float negative).
* **Goal 6: Human-in-the-Loop Safeguards for Non-Reversible Actions**: Strictly prohibit autonomous execution of binding commitments (issuing formal Purchase Orders, sending contractual transmittals). The agent must halt and mandate cryptographically verified human approval before executing any Tier 3 action.
* **Goal 7: Multi-Day Persistence & Zero-Duplicate Crash Resilience**: Enable simulation of project days (waiting for vendor replies) and survive unexpected process termination (SIGKILL) without losing execution state or issuing duplicate orders upon restart.
* **Goal 8: Interoperability via Model Context Protocol (FastMCP)**: Provide a production-grade FastMCP server exposing both callable tools and standardized project resources so external AI agents (like Claude Desktop or ecosystem agents) can invoke Amber Computer.
* **Goal 9: Zero-Hallucination Grounding & Quantitative Confidence**: Require verbatim source citations (document, page, paragraph) with SHA-256 integrity hashes for all extracted engineering facts, accompanied by rigorous mathematical confidence scoring.
* **Goal 10: Model Cost Transparency & Offline Jobsite Operation**: Document model selection, token economics, latency profiles, and provide an air-gapped, zero-cost deterministic fallback for offline jobsite trailers.

---

## 2. The Solution & How It Fulfills the Goal in Every Sense

Amber Computer fulfills every requirement through a hybrid architecture combining strategic LLM conductor orchestration, deterministic Python graph solvers, a durable SQLite WAL state machine, and a zero-slop enterprise mission control interface.

```mermaid
flowchart TD
    User["Project Engineer / External Agent (MCP Client)"] --> Gateway["FastAPI Gateway / FastMCP Server (/mcp/sse, stdio)"]
    Gateway --> Conductor["The Conductor (Strategic Orchestrator & Planner)"]
    
    subgraph Specialists["Vertical Domain Specialists Swarm"]
        SpecSub["Submittal Tracker Specialist"]
        SpecCSI["Spec Compliance & Drawing Inspector"]
        SpecBid["Bid Leveling & Scope Analyst"]
        SpecCPM["CPM Schedule Forecaster (NetworkX Engine)"]
    end
    
    Conductor --> Specialists
    Specialists --> MCDA["Lexicographic MCDA Conflict Arbiter<br/>(1. Code/Spec > 2. Schedule Float > 3. Cost)"]
    MCDA --> Gate{"Tier 3 Action Gate?"}
    
    Gate -- "Non-Reversible (PO, External Email)" --> Human["Human-in-the-Loop Approval Modal<br/>(HMAC-SHA256 Token)"]
    Gate -- "Autonomous (Read/Internal)" --> Ledger["Cryptographic Audit Ledger (SHA-256)"]
    Human -- "Approved & Dispatched" --> Ledger
    
    Ledger --> WAL[("SQLite WAL State Machine<br/>(data/amber_state.db)")]
    WAL --> Sim["Multi-Day Discrete Event Simulator<br/>(Virtual Clock & Delayed Mailbox)"]
    
    WAL --> UI["Mission Control Workstation UI<br/>(Vanilla ES6 • Multi-View • WebSockets)"]
```

### Requirement Fulfillment Matrix

| Requirement | How Amber Computer Fulfills It | Verified In |
| :--- | :--- | :--- |
| **1. Any Job in Plain English** | Conductor decomposes freeform text into a dynamic 7-step DAG with explicit Action Tiers and inputs. | `tests/test_requirements_and_e2e.py` |
| **2. Orchestrating Specialists** | 4 vertical specialist modules execute discrete domain functions with Pydantic v2 schemas and JSON validation. | `tests/test_specialists_and_conductor.py` |
| **3. Disagreement Resolution** | Lexicographic MCDA: Disqualifies Eaton (65 kAIC fails 100 kAIC spec) despite lowest base price; awards Schneider (\$385k, 20w, 100 kAIC). | `amber/conductor/mcda.py` |
| **4. Work Across Days** | Discrete Event Simulator with virtual clock (`advance_time(+7d)`) and delayed mailbox event queue. | `amber/core/simulator.py` |
| **5. Crash & Restart Resilience** | SQLite Write-Ahead Logging (`amber_state.db`) + SHA-256 idempotency ledger; zero duplicated actions on restart. | `amber/core/state_machine.py` |
| **6. Non-Reversible Action Gate** | 3-tier action boundary. Tier 3 halts execution; requires HMAC-SHA256 digital token; blocks token replay attacks. | `tests/test_security_and_guardrails.py` |
| **7. FastMCP Standard Protocol** | Exposes 9 registered domain tools and 5 standardized `amber://` resources over stdio and HTTP SSE. | `amber/mcp/server.py` |
| **8. Zero-Hallucination Citations** | Verbatim substring matching, SHA-256 snippet hashing; ungrounded claims penalized as `UNVERIFIED_IN_CONTEXT`. | `amber/core/source_attribution.py` |
| **9. Quantitative Confidence** | Composite formula $C = 0.40G + 0.30S + 0.20V - 0.10P$; PERT 3-point lead-time envelopes. | `amber/core/confidence.py` |
| **10. Zero-Slop Enterprise UI** | Multi-view layout (Workspace, Documents, Audit Log, Sandbox), 100% vector SVG icons (0 emojis), dark/light modes. | `amber/ui/` |

---

## 3. User Guide & Workstation Manual

### 3.1 Launching the Workstation

1. Open PowerShell or a terminal in the project directory:
   ```powershell
   cd e:\kaya-hackathon
   ```
2. Start the unified workstation:
   ```powershell
   python main.py
   ```
3. Open your browser to **[http://localhost:8000](http://localhost:8000)**.

---

### 3.2 Top Navigation Bar & Global Controls

The fixed 48px header provides global workstation controls with zero horizontal scrolling:

* **Brand & Project Pill** (`Project Alpha`): Displays the active construction project.
* **View Navigation Tabs**:
  * **Workspace (`Alt+1`)**: The primary execution workstation (DAG, thought stream, deliverables workbench).
  * **Documents (`Alt+2`)**: Full-screen reader for specifications, submittals, vendor bids, and CPM schedules.
  * **Audit Log (`Alt+3`)**: Transaction audit journal tracking all committed actions and cryptographic tokens.
  * **Sandbox (`Alt+4`)**: Evaluation harness for time-travel stepping and process crash resilience verification.
* **Workstation Operating SOP Button (`Operating SOP`)**: Toggles a drawer containing quick-reference standard operating procedures.
* **Live Connection Dot**: Indicates real-time WebSocket connectivity (`STREAM: CONNECTED`).
* **Evaluation Sandbox Toggle (`[🏢 Production]` vs `[🧪 Sandbox]`)**: Toggles the development evaluation ribbon.
* **Theme Toggle (Sun/Moon)**: Switches between dark mode (deep slate `#0B0F19`) and light mode (high-glare trailer `#F9FAFB`).

---

### 3.3 Page 1: Workspace View (Execution Journey & Deliverables)

The Workspace View is split into a balanced two-column engineering layout:

#### Left Column: Execution Journey (42% Width)
* **Command Hero & Prompt Input Bar**:
  * Freeform prompt field (*"Tell Amber what you need on the project today..."*).
  * **Execute Directive (`Run Autonomous Agent`)**: Submits the natural language prompt to the Conductor.
  * **Quick Workflow Templates**:
    1. `480V Switchgear Buyout`: Loads the full switchgear procurement scenario (\$600k budget, 2027-03-15 target).
    2. `Chase Late Submittals`: Scans registers for submittals >7 days overdue and drafts vendor transmittals.
    3. `Spec Compliance Audit`: Audits Division 26 CSI specifications against vendor equipment cuts.
* **Execution Plan & DAG Pane**:
  * Interactive tree showing each planned step (e.g. `STEP-001`, `STEP-002`).
  * Step status indicators: `PENDING` (Grey), `IN_PROGRESS` (Amber pulse), `COMPLETED` (Green check), `WAITING_APPROVAL` (Red badge).
  * Displays action safety classification (`Tier 1: Read`, `Tier 2: Internal`, `Tier 3: External Gated`).
* **Agent Reasoning & Thought Stream Pane**:
  * Real-time streaming log of the Conductor and domain specialists.
  * Executive summaries displayed by default in human-friendly domain language.
  * Expandable `<details>` accordions contain technical JSON payloads, parameter extractions, and model confidence breakdowns.

#### Right Column: Deliverables Workbench (58% Width)
Contains 5 dedicated, high-density tabs that display synthesized engineering deliverables:
1. **Bid Leveling Matrix Tab**:
   * Comparative side-by-side analysis of vendor bids (Schneider Electric, Eaton Corporation, Siemens Energy).
   * Displays Base Bid, FOB adjustments, seismic kit adders, freight terms, and normalized total cost.
   * Highlights the winning award based on Lexicographic MCDA rules.
2. **Spec Compliance Matrix Tab**:
   * Clause-by-clause audit of 7 critical electrical parameters: Voltage, Phase, Short-Circuit AIC Rating, Busbar Material, Breaker Mounting, Enclosure Rating, Seismic Certification.
   * Displays Pass/Fail status and exact verbatim clause citations (e.g., `CSI 26 24 19 Part 2.1.B`).
3. **CPM Float Report Tab**:
   * Network schedule impact table linking vendor fabrication lead times to the Primavera P6 CPM network.
   * Highlights Total Float ($TF$) and flags negative float milestones (`CRITICAL_PATH_DELAY`).
4. **Staged PO Package Tab**:
   * Preview of the complete purchase order package (PO-104) staged for vendor release.
   * Summarizes commercial terms, liquidated damage protections, and required submittal dates.
5. **Submittal Transmittal Tab**:
   * Automated transmittal notices generated for late subcontractors, citing days delinquent and required action dates.

---

### 3.4 Tier 3 Human Approval Gate Modal

When an autonomous workflow reaches a non-reversible action (such as issuing a \$385,000 Purchase Order or dispatching external vendor transmittals), **the engine physically halts** and stages the **Tier 3 Human Approval Modal**:

* **Financial Summary Cards**:
  * **Approved PO Value**: `$385,000.00`
  * **Budget Variance**: `-$40,000.00 Under Budget` (9.4% contingency saved)
  * **Critical Path Float**: `+14 Days Float Safe` (Lead time: 20 Weeks)
* **Staged Outgoing Payload & Ledger Impact**:
  * Lists exact external side-effects (Vendor dispatch to Dave Miller, Master Submittal Log update, CPM schedule activity progression).
* **Cryptographic Audit Token**:
  * Displays the verification token (`AUTH-SEC-...` / dynamic HMAC hash).
* **Engineer Decision Notes / Instructions**:
  * Text area where the Project Manager or Professional Engineer (PE) enters concurrence notes or change-order references.
* **Action Buttons**:
  * **Reject & Abort**: Rejects the staged commitment, cancels the action, and logs rejection in the audit trail.
  * **Approve & Dispatch (`Ctrl+Enter`)**: Signs the action with an HMAC-SHA256 digital token, dispatches the order to the vendor, commits the transaction to the SQLite WAL ledger, and closes the modal permanently.
* **Dismissal Flexibility**: If the user closes the modal via `&times;` or Escape, background polling **does not** spam or re-open the popup. An amber `Action Required: Staged Approval` banner remains accessible in the header whenever the user is ready.

---

### 3.5 Page 2: Project Documents View

Accessible via the `Documents` tab or `Alt+2`:
* Displays full-screen rendered views of all project documents without leaving the workstation:
  * **CSI Division 26 24 19 Specification**: Full contract specification for Low-Voltage Switchgear.
  * **Submittal Register**: Master submittal schedule with tracking status, revision numbers, and overdue days.
  * **Vendor Bids & Proposals**: Quotations and cut-sheets from Schneider Electric, Eaton, and Siemens.
  * **Master CPM Network Schedule**: Primavera P6 activity relationships, early/late dates, and floats.
  * **Project Mailbox**: Incoming and outgoing project correspondence.

---

### 3.6 Page 3: Audit & Compliance View

Accessible via the `Audit Log` tab or `Alt+3`:
* **Transaction Audit Journal KPI Ribbon**:
  * Displays live database health (`Transaction Audit Journal: COMMITTED`, `Verified Synchronized • Zero Latency`).
  * Real-time stream telemetry: `STREAM: CONNECTED (Active)`.
* **Immutable Audit Ledger Table**:
  * Every single action executed by specialists or approved by humans is logged with:
    * **Timestamp**: ISO-8601 UTC timestamp.
    * **Event Type**: `JOB_PLANNED`, `SPEC_AUDIT_COMPLETED`, `TIER3_APPROVAL_STAGED`, `TIER3_APPROVAL_COMMITTED`, `VIRTUAL_CLOCK_ADVANCED`.
    * **Transaction ID / Audit Key**: Cryptographic reference hash.
    * **Status**: `COMMITTED` (Green badge).
    * **Action Record / Verification Token**: Serialized payload digest and approval token.

---

### 3.7 Page 4: Evaluation Sandbox View

Accessible via the `Sandbox` tab or `Alt+4` (or by appending `?sandbox=true` to the URL):
* **Virtual Calendar Time-Travel Stepper**:
  * Advance the simulation clock by `+1 Day`, `+3 Days`, or `+7 Days`.
  * Simulates the arrival of delayed vendor emails (e.g., Sarah Jenkins submitting updated shop drawings) and dequeues them into the active project mailbox.
* **Process Crash & Ledger State Recovery Test**:
  * Click **Simulate Server Crash**: Simulates process termination (SIGKILL).
  * Memory state is cleared, and the engine automatically rehydrates active jobs, completed steps, and staged approvals from SQLite WAL (`RESTORED FROM LEDGER (VERIFIED)`).
  * Demonstrates that zero duplicate actions occur.

---

### 3.8 Connecting Amber Computer to any AI via FastMCP

Amber Computer exposes a native **Model Context Protocol (FastMCP 2.0)** interface supporting JSON-RPC 2.0 communication over both **Standard I/O (stdio)** and **HTTP Server-Sent Events (SSE)**.

```mermaid
flowchart LR
    AI["External AI Agent<br/>(Claude Desktop, Cursor, Custom Agent)"] <-->|"FastMCP (stdio / SSE)"| MCP["Amber FastMCP Server<br/>(amber/mcp/server.py)"]
    MCP <--> AmberCore["Amber Computer Core Engine<br/>(Planner, Specialists, DB)"]
```

#### Connecting to Claude Desktop (stdio)
Add the following configuration to your `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "amber-computer": {
      "command": "python",
      "args": ["-m", "amber.mcp.server"],
      "cwd": "e:\\kaya-hackathon"
    }
  }
}
```

#### Connecting to External Frameworks via HTTP SSE
When Amber Computer is running (`python main.py`), the FastMCP SSE endpoint is live at:
```
http://localhost:8000/mcp/sse
```

#### Available FastMCP Tools:
1. `amber_plan_job`: Ingests a plain English goal and outputs an ordered execution DAG.
2. `amber_execute_step`: Executes a specific DAG step using the assigned domain specialist.
3. `amber_track_submittals`: Scans registers for overdue items (>7 days) and drafts transmittals.
4. `amber_audit_spec`: Audits vendor cut-sheets against CSI Division 26 specifications.
5. `amber_level_bids`: Normalizes vendor proposals to FOB Jobsite terms and equalizes scope gaps.
6. `amber_forecast_schedule`: Computes PERT 3-point lead-time ranges and runs CPM forward/backward passes.
7. `amber_advance_simulation`: Advances the virtual project calendar by $N$ days and dequeues arriving communications.
8. `amber_approve_action`: Submits an HMAC-SHA256 token to authorize a Tier 3 gated commitment.
9. `amber_get_job_status`: Retrieves the active DAG, step states, artifacts, and thought logs.

#### Available FastMCP Resources:
* `amber://jobs/{job_id}`: Full serialized job execution state.
* `amber://audit_log/{job_id}`: Immutable audit trail for a job.
* `amber://submittals`: Master submittal register.
* `amber://spec/262419`: CSI Division 26 24 19 contract specification text.
* `amber://bids`: Raw vendor bids and scope matrices.

---

## 4. Section for Techies (In-Depth Architecture, Codebase & Data)

### 4.1 End-to-End System Topology

Amber Computer is built on a clean layered architecture with physical boundaries between API routing, orchestration, specialist reasoning, and data persistence:

```
[ Web Browser (Vanilla ES6) ]  <--->  [ Nginx Proxy / HTTP & WebSocket (/api/v1/ws) ]
[ External AI (Claude Desktop) ] <---> [ FastMCP Server (stdio & /mcp/sse) ]
                                      |
                     +----------------+----------------+
                     | FastAPI Gateway (amber/api/server.py) |
                     +----------------+----------------+
                                      |
             +------------------------v------------------------+
             | Conductor Orchestrator (amber/conductor/orchestrator.py) |
             | - Dynamic DAG Planner (planner.py)              |
             | - Lexicographic MCDA Conflict Arbiter (mcda.py) |
             | - Quantitative Confidence Evaluator (confidence.py)|
             +------------------------+------------------------+
                                      |
       +-----------------+------------+------------+-----------------+
       |                 |                         |                 |
+------v------+   +------v------+           +------v------+   +------v------+
|  Submittal  |   |    Spec     |           |     Bid     |   |     CPM     |
|   Tracker   |   | Compliance  |           |   Leveling  |   |  Schedule   |
| Specialist  |   |  Inspector  |           |   Analyst   |   |  Forecaster |
+------+------+   +------+------+           +------+------+   +------+------+
       |                 |                         |                 |
       +-----------------+------------+------------+-----------------+
                                      |
                     +----------------v----------------+
                     | Durable Service (amber/core/service.py) |
                     | - Source Attribution Engine (source_attribution.py) |
                     | - Discrete Event Simulator (simulator.py) |
                     +----------------+----------------+
                                      |
         +----------------------------+----------------------------+
         |                                                         |
+--------v-------------------------+             +-----------------v-----------------+
| SQLite WAL Engine (amber/core/db.py) |             | SHA-256 Idempotency Ledger        |
| - Relational Tables & Checkpoints  |             | (amber/core/idempotency.py)       |
| - File: data/amber_state.db        |             | - Zero Duplicate Side Effects     |
+----------------------------------+             +-----------------------------------+
```

---

### 4.2 Directory Structure & File Inventory

```
e:\kaya-hackathon\
├── amber/                              # Core Application Package
│   ├── api/
│   │   ├── __init__.py                 # API package exports
│   │   └── server.py                   # FastAPI REST API, WebSockets, /favicon.ico, static serving
│   ├── conductor/
│   │   ├── __init__.py                 # Conductor exports
│   │   ├── mcda.py                     # Lexicographic Multi-Criteria Decision Analysis engine
│   │   ├── orchestrator.py             # AmberConductor autonomous loop, thought streaming, approval gates
│   │   └── planner.py                  # JobPlanner dynamic DAG generation, Action Tier classification
│   ├── core/
│   │   ├── __init__.py                 # Core package exports
│   │   ├── confidence.py               # Composite confidence scoring formula (0.40G + 0.30S + 0.20V - 0.10P)
│   │   ├── cpm_engine.py               # NetworkX forward/backward pass, total float, slippage forecast
│   │   ├── db.py                       # SQLite connection pool, WAL mode, PRAGMA checks, table DDL
│   │   ├── idempotency.py              # SHA-256 slot reservation and duplicate execution prevention
│   │   ├── models.py                   # Pydantic v2 domain schemas (Job, PlanStep, Execution, Approvals)
│   │   ├── service.py                  # AmberService singleton bridging state machine, conductor & simulator
│   │   ├── simulator.py                # DiscreteEventSimulator, virtual clock (+1d/+3d/+7d), priority queue
│   │   ├── source_attribution.py       # Verbatim snippet extraction, SHA-256 checksums, unverified fallback
│   │   └── state_machine.py            # JobStateMachine durable transitions, atomic step commit, crash recovery
│   ├── mcp/
│   │   ├── __init__.py                 # MCP exports
│   │   └── server.py                   # FastMCP 2.0 implementation with 9 tools and 5 amber:// resources
│   ├── specialists/
│   │   ├── __init__.py                 # Specialist exports
│   │   ├── base.py                     # BaseSpecialist abstract class, model calling, deterministic fallback
│   │   ├── bid_analyst.py              # BidProcurementAnalyst: 3-way bid leveling, FOB normalization
│   │   ├── schedule_forecaster.py      # CPMScheduleForecaster: PERT 3-point lead times, CPM slippage
│   │   ├── spec_inspector.py           # SpecComplianceSpecialist: Division 26 clause audit, injection defense
│   │   └── submittal_tracker.py        # SubmittalTrackerSpecialist: Delinquency tracking, transmittal drafts
│   └── ui/
│       ├── app.js                      # Vanilla ES6 client: WebSocket auto-reconnect, view router, modals
│       ├── index.html                  # Multi-view workstation HTML structure with inline SVG icons
│       └── style.css                   # Enterprise design tokens, dark/light themes, 48px fixed header
├── data/                               # Durable Data & Benchmark Datasets
│   ├── amber_state.db                  # Embedded SQLite WAL database
│   └── benchmark_data/                 # Ground truth construction datasets
│       ├── master_cpm_schedule.json    # Primavera P6 CPM activity network
│       ├── project_mailbox.json        # Seeded inbox with future delayed replies
│       ├── spec_26_24_19_switchgear.json# Complete CSI Division 26 24 19 specification
│       ├── submittal_log_project_alpha.json# 15 submittals with vendor assignments & lead times
│       └── vendor_bids_switchgear.json # 3 vendor quotations (Schneider, Eaton, Siemens)
├── deploy/                             # Infrastructure Configuration
│   └── nginx/
│       └── amber_workstation.conf      # Production Nginx reverse proxy with WebSocket proxying & rate limits
├── DEPLOYMENT_HANDOFF/                 # Turnkey Production Deployment Runbooks
├── docs/                               # Comprehensive Engineering Documentation Suite
├── tests/                              # Automated Test Suite (113 Tests, 100% Passing)
│   ├── audit_user_facing_copy.py       # Static scanner verifying zero route leaks or database engine jargon
│   ├── browser_inspection.py           # Physical Chrome browser E2E inspection runner
│   ├── live_console_network_audit.py   # Playwright telemetry auditor capturing console errors & network requests
│   ├── test_api_and_mcp.py             # REST API, WebSocket, and FastMCP protocol tests
│   ├── test_benchmark_data.py          # Data validation tests for benchmark JSONs
│   ├── test_core_engine.py             # State machine, CPM engine, idempotency, and simulator tests
│   ├── test_requirements_and_e2e.py    # End-to-end verification of all 25 Functional Requirements
│   ├── test_security_and_guardrails.py # 19 dedicated security tests (SQLi, prompt injection, traversal, HMAC)
│   ├── test_specialists_and_conductor.py# Specialist execution, MCDA arbitration, and DAG planning tests
│   └── test_ui_workstation.py          # UI DOM elements, design tokens, and anti-slop tests
├── docker-compose.yml                  # Container orchestration specification
├── Dockerfile                          # Multi-stage non-root production container
├── LOCAL_TESTING.md                    # Turnkey local acceptance guide for CTO
├── main.py                             # Unified CLI entrypoint (`--benchmark`, `--mcp-stdio`, server)
├── pyproject.toml                      # Build metadata and dependency specifications
└── requirements.txt                    # Pinned Python package dependencies
```

---

### 4.3 Construction Benchmark Data Layout

All benchmark files reside in `data/benchmark_data/`:

* **`spec_26_24_19_switchgear.json`**:
  * Formal CSI MasterFormat Division 26 specification (`Low-Voltage Switchgear`).
  * Contains clause-by-clause contract requirements across Part 1 (General), Part 2 (Products), and Part 3 (Execution).
  * Specifies electrical ratings: `480V, 3-phase, 4-wire`, `100 kAIC minimum short-circuit interrupting rating`, `100% silver-plated or tin-plated copper busbar`, `drawout circuit breakers`, `NEMA 1 indoor gasketed enclosure`, and `IBC / OSHPD seismic certification`.
* **`vendor_bids_switchgear.json`**:
  * 3 competing equipment manufacturer bids:
    1. **Schneider Electric (Model QED-6)**: Base bid `$385,000`, 20-week lead time, 100 kAIC, copper busbar, drawout breakers, seismic certified, FOB Jobsite. (100% compliant).
    2. **Eaton Corporation (Model Magnum DS)**: Base bid `$320,000`, 30-week lead time, 65 kAIC (substandard variance), aluminum busbar (substandard variance), fixed breakers. (Fails technical spec).
    3. **Siemens Energy (Model Type R)**: Base bid `$360,000`, 22-week lead time, 100 kAIC, copper busbar, but excludes seismic mounting kit (`+$18,000` scope gap) and FOB Factory (`+$7,000` freight). Equalized total: `$385,000`.
* **`master_cpm_schedule.json`**:
  * Master schedule network exported from Primavera P6.
  * Contains activities, durations, early start/finish dates, late start/finish dates, and predecessor/successor dependencies.
  * Switchgear delivery milestone (`ACT-130`) requires delivery by Day 154 to prevent negative total float.
* **`submittal_log_project_alpha.json`**:
  * Register of 15 commercial submittals (concrete, structural steel, switchgear, air handling units, fire protection).
  * Contains expected approval dates, days delinquent, vendor contact emails, and schedule criticality.
* **`project_mailbox.json`**:
  * Seeded project communications inbox containing initial RFIs and vendor submittal transmissions.
  * Contains queued delayed responses (e.g. Day +3 vendor submittal transmittals) dequeued by the Discrete Event Simulator.

---

### 4.4 Core Subsystems & Code Breakdown

#### 1. Conductor & Lexicographic MCDA (`amber/conductor/`)
* **`JobPlanner` (`planner.py`)**:
  * Translates natural language directives into ordered `PlanStep` models.
  * Categorizes each step into Action Tiers:
    * `Tier 1: Read-Only` (Spec parsing, submittal scanning, CPM calculations).
    * `Tier 2: Internal Reversible` (Staging local drafts, saving checkpoints).
    * `Tier 3: External Gated` (Dispatching signed POs, sending vendor transmittals).
* **`MCDAConflictResolver` (`mcda.py`)**:
  * Adjudicates trade-offs using strict lexicographical ordering:
    $$\text{Priority 1 (Life-Safety and Spec Compliance)} \succ \text{Priority 2 (Schedule Float Feasibility)} \succ \text{Priority 3 (Commercial Cost)}$$
  * Evaluates vendor bids. Eaton is immediately disqualified in Priority 1 due to the 65 kAIC variance and aluminum busbar. Siemens and Schneider pass Priority 1 and Priority 2; Schneider wins in Priority 3 due to equalized cost (\$385k vs \$385k) and superior 20-week lead time (+14 days float).
* **`AmberConductor` (`orchestrator.py`)**:
  * Coordinates execution loop, dispatches steps to vertical specialists, streams thought traces over WebSockets, and enforces the Tier 3 HMAC approval gate.

#### 2. Deterministic CPM Engine (`amber/core/cpm_engine.py`)
* Implements the Critical Path Method using `networkx.DiGraph`.
* Computes Early Dates, Late Dates, Total Float ($TF = LS - ES$), and Free Float ($FF$).
* Evaluates vendor lead times against required delivery milestones; flags any lead time causing $TF < 0$ as `CRITICAL_PATH_DELAY`. Runs in `<15ms` with zero LLM API cost.

#### 3. Durable State Machine & Idempotency (`amber/core/`)
* **`db.py`**: Initializes SQLite in `WAL` (Write-Ahead Logging) mode with `PRAGMA synchronous = NORMAL`, enforcing ACID transactions and foreign key constraints.
* **`state_machine.py`**: Manages step state transitions (`PENDING` $\to$ `IN_PROGRESS` $\to$ `COMPLETED` / `WAITING_FOR_APPROVAL`). On unexpected termination, reads SQLite WAL and rehydrates state instantly.
* **`idempotency.py`**: Computes deterministic SHA-256 idempotency keys:
  $$\text{Key} = \text{SHA256}(\text{job\_id} \mathbin{\Vert} \text{step\_id} \mathbin{\Vert} \text{action\_type} \mathbin{\Vert} \text{payload})$$
  Ensures that even if an execution step or crash recovery is re-triggered, external actions (emails, POs) are committed exactly once.

#### 4. Grounding & Attribution (`amber/core/source_attribution.py`)
* Extracts exact verbatim text spans from source documents.
* Computes a SHA-256 snippet hash for every extracted engineering claim.
* If a specialist extracts a parameter not verifiable in the source text, it is tagged `UNVERIFIED_IN_CONTEXT` with a confidence deduction.

#### 5. Confidence (`amber/specialists/confidence.py`)
* Every step gets a four-factor score, measured from what the step actually did (no constants):
  $$\text{Score} = 0.40 G + 0.30 S + 0.20 V - 0.10 P$$
  * $G$ grounding: verified citations ÷ citations in the output. The conductor re-checks every quote against the project documents, so one tampered quote lowers $G$.
  * $S$ consensus: mean of the independent checks that were run (1 = agree, 0.5 = partly, 0 = conflict). The decision step checks the audit, the schedule and the cost analyst against each other and lists any disagreement a rule resolved.
  * $V$ verification: required values found ÷ required values (for example 11 of 12 specification requirements stated by the bid).
  * $P$ penalty: scope gaps, ambiguities, unstated or unverified values ÷ the items they could apply to.
* The raw counts behind each factor are stored in `confidence_breakdown.signals`, so a reader can see where a number came from. The highest possible score is 0.90.
* If $\text{Score} < 0.75$, the Conductor escalates the decision for human review.

#### 6. Discrete Event Simulator (`amber/core/simulator.py`)
* Maintains a virtual project calendar.
* Manages a priority queue of scheduled events. Advancing time (`advance_time(days=3)`) dequeues delayed vendor replies and commits state changes to the SQLite ledger.

---

### 4.5 AI Models, Economics & Token Latency Profile

Amber Computer utilizes a hybrid model architecture designed for cost efficiency and offline trailer deployment:

| Tier / Function | Recommended Production Model | Input / Output Cost (1M Tokens) | Average Latency | Operational Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 1: Conductor & Synthesis** | Claude 3.5 Sonnet / GPT-4o | \$3.00 in / \$15.00 out | 1.8s – 3.2s | High-level planning, MCDA trade-offs |
| **Tier 2: Extraction & Audits** | Claude 3.5 Haiku / GPT-4o-mini | \$0.25 in / \$1.25 out | 0.5s – 1.0s | Spec parsing, submittal audit |
| **Tier 3: Graph Mathematics** | Deterministic Python (NetworkX) | **\$0.00** | **<15ms** | CPM forward/backward pass, float calculations |
| **Tier 4: Air-Gapped / Jobsite** | Llama 3.3 70B / Qwen 2.5 32B (Ollama) | **\$0.00 (Self-Hosted)** | 1.2s – 2.5s | 100% offline jobsite trailer operation |

#### Cost per Autonomous Job Run
* **Scenario A (480V Switchgear Buyout & PO Package)**: **~\$0.48 – \$1.14 USD**
* **Scenario B (Submittal Chase & Mailbox Stepping)**: **~\$0.22 – \$0.48 USD**
* *Deterministic Fallback*: Runs completely **free (\$0.00)** with zero API keys required.

---

### 4.6 Automated Verification & Test Execution

Amber Computer maintains a comprehensive automated test suite of **113 tests passing 100%**:

```powershell
# 1. Run the master test suite
python -m pytest -v --timeout=30

# 2. Run the autonomous benchmark verification suite
python main.py --benchmark

# 3. Run the static copy audit (verifies 0 route leaks or database engine jargon)
python tests/audit_user_facing_copy.py

# 4. Run the live browser telemetry test (verifies 0 console errors & clean WebSockets)
python tests/live_console_network_audit.py
```

#### Test Suite Breakdown:
* `tests/test_requirements_and_e2e.py` (25 tests): 100% verification of all 25 Functional Requirements.
* `tests/test_security_and_guardrails.py` (19 tests): SQL injection, prompt injection, path traversal, HMAC replay.
* `tests/test_core_engine.py` (22 tests): SQLite WAL persistence, idempotency, CPM engine, and simulator.
* `tests/test_specialists_and_conductor.py` (10 tests): Specialists, MCDA arbitration, DAG planning.
* `tests/test_api_and_mcp.py` (15 tests): FastAPI REST endpoints, WebSockets, and FastMCP tools.
* `tests/test_ui_workstation.py` (11 tests): UI tokens, anti-slop rules, DOM components, and view routing.
* `tests/test_benchmark_data.py` (11 tests): Benchmark dataset integrity and schema validation.

---
*Developed with rigorous software engineering discipline by the Zyrodev Engineering Team for the Kaya Hackathon.*
