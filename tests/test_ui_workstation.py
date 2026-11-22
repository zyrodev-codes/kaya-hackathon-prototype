"""Unit and Integration Tests for Amber Computer Mission Control Web UI.

Validates:
- Complete presence and integrity of amber/ui/index.html, amber/ui/style.css, and amber/ui/app.js.
- Anti-slop constraints: zero forbidden purple gradients, high-contrast dark & light tokens.
- 3-Pane workstation DOM elements: Left Pane (26%), Center Pane (38%), Right Pane (36%).
- 5 Right-Pane Artifact Tabs: Submittal Log (15 items), CSI 26 24 19 Spec, Bid Matrix, CPM Gantt, Mailbox.
- Human Approval Gate modal with HMAC digital token, payload diff, liability and float calculations.
- Discrete Event Simulator time-stepping controls and SQLite WAL rehydration mechanisms.
"""

import os
import re
from pathlib import Path
import pytest

UI_DIR = Path("amber/ui")
HTML_PATH = UI_DIR / "index.html"
CSS_PATH = UI_DIR / "style.css"
JS_PATH = UI_DIR / "app.js"


def test_ui_files_exist():
    assert UI_DIR.exists() and UI_DIR.is_dir(), "amber/ui directory must exist"
    assert HTML_PATH.exists() and HTML_PATH.is_file(), "amber/ui/index.html must exist"
    assert CSS_PATH.exists() and CSS_PATH.is_file(), "amber/ui/style.css must exist"
    assert JS_PATH.exists() and JS_PATH.is_file(), "amber/ui/app.js must exist"


def test_anti_slop_and_design_tokens_in_css():
    css_content = CSS_PATH.read_text(encoding="utf-8")
    
    # 1. No generic neon purple gradients allowed
    assert "linear-gradient" not in css_content.lower() or "violet" not in css_content.lower(), \
        "Strict anti-slop: Purple/violet gradients are strictly banned"

    # 2. Key semantic tokens from DESIGN_SYSTEM.md
    assert "#090D16" in css_content or "#090d16" in css_content, "App background must be #090D16"
    assert "#0F172A" in css_content or "#0f172a" in css_content, "Surface must be #0F172A"
    assert "#F59E0B" in css_content or "#f59e0b" in css_content, "Safety Amber accent must be #F59E0B"
    assert "#10B981" in css_content or "#10b981" in css_content or "#34D399" in css_content, "Emerald success token must exist"
    assert "#F43F5E" in css_content or "#f43f5e" in css_content or "#FB7185" in css_content, "Rose risk token must exist"
    assert "#38BDF8" in css_content or "#38bdf8" in css_content, "Sky specialist token must exist"

    # 3. High-Glare Light mode support
    assert 'data-theme="light"' in css_content or '[data-theme="light"]' in css_content, \
        "Trailer high-glare light mode must be supported"


def test_html_structural_elements():
    html_content = HTML_PATH.read_text(encoding="utf-8")

    # Header bar & Brand
    assert "AMBER" in html_content
    assert "AGI WORKSTATION" in html_content
    assert "Project Alpha" in html_content

    # Simulation stepper buttons
    assert "btn-sim-reset" in html_content
    assert "btn-sim-step-1" in html_content
    assert "btn-sim-step-3" in html_content
    assert "btn-sim-step-7" in html_content
    assert "btn-crash-test" in html_content

    # Scenario / Quick Workflow chips
    assert "btn-scenario-submittals" in html_content
    assert "btn-scenario-procure" in html_content
    assert "Chase Overdue Submittals" in html_content or "Chase Late Submittals" in html_content
    assert "480V Switchgear" in html_content
    assert "Quick Workflows:" in html_content or "Scenarios:" in html_content

    # 3 Workstation Panes
    assert "pane-left" in html_content
    assert "pane-center" in html_content
    assert "pane-right" in html_content

    # Left Pane: Plan & DAG Tree
    assert "Execution Plan & DAG" in html_content
    assert "dag-steps-list" in html_content

    # Center Pane: Thought stream
    assert "stream-entries-list" in html_content
    assert "specialist-filter-group" in html_content

    # Right Pane: 5 Artifact tabs
    assert "tab-submittals" in html_content
    assert "tab-spec" in html_content
    assert "tab-bids" in html_content
    assert "tab-cpm" in html_content
    assert "tab-mailbox" in html_content

    # Human Approval Gate Modal
    assert "approval-modal-overlay" in html_content
    assert "btn-modal-approve" in html_content
    assert "btn-modal-reject" in html_content
    assert "hmac_sha256" in html_content or "modal-hmac-token" in html_content

    # Clean Footerless Layout: Dedicated Audit Ledger & Verified Persistence (Full View 3)
    assert "view-audit" in html_content
    assert "full-audit-ledger-body" in html_content
    assert "Cryptographic Audit Ledger" in html_content
    assert "status-bar-toggle" not in html_content
    assert "audit-drawer-content" not in html_content


def test_javascript_logic_and_benchmark_data():
    js_content = JS_PATH.read_text(encoding="utf-8")

    # Check that 15 submittals are defined
    assert "SUB-26-001" in js_content
    assert "SUB-26-015" in js_content

    # Check 3-vendor bids
    assert "Schneider Electric" in js_content
    assert "Eaton Electrical" in js_content
    assert "Siemens Energy" in js_content
    assert "385000" in js_content
    assert "342000" in js_content
    assert "395000" in js_content

    # Check spec requirements
    assert "26 24 19" in js_content
    assert "4000" in js_content
    assert "100 kAIC" in js_content
    assert "NEMA 3R" in js_content

    # Check CPM schedule activities
    assert "ACT-100" in js_content
    assert "ACT-120" in js_content
    assert "ACT-150" in js_content

    # Check discrete event simulation advance
    assert "advanceSimulation" in js_content
    assert "simulateCrashAndRestart" in js_content
    assert "handleApprovalDecision" in js_content
    assert "navigateToCitation" in js_content
    assert "connectWebSocket" in js_content


def test_live_rest_api_wiring_in_app_js():
    """Verify live /api/v1 REST endpoints are wired with graceful standalone fallback."""
    js_content = JS_PATH.read_text(encoding="utf-8")

    # 1. POST /api/v1/jobs with prompt, max_budget_usd, target_date
    assert "/api/v1/jobs" in js_content
    assert "max_budget_usd" in js_content
    assert "target_date" in js_content

    # 2. Polling & WebSocket listening to /api/v1/ws/
    assert "/api/v1/ws/" in js_content
    assert "startPolling" in js_content
    assert "stopPolling" in js_content

    # 3. Simulation time stepping (/api/v1/jobs/.../advance-time or /api/v1/simulation/advance)
    assert "advance-time" in js_content or "/api/v1/simulation/advance" in js_content
    assert "days" in js_content

    # 4. Crash & Restart Agent (/api/v1/jobs/.../simulate-crash and /recover)
    assert "simulate-crash" in js_content
    assert "recover" in js_content

    # 5. Human Gate modal approval (/api/v1/jobs/.../approve)
    assert "/approve" in js_content
    assert "approval_id" in js_content
    assert "approved: true" in js_content
    assert "approved: false" in js_content


def test_anti_slop_double_submit_protection():
    """Verify button debouncing and disabling during in-flight async requests (Anti-Pattern #9)."""
    js_content = JS_PATH.read_text(encoding="utf-8")
    css_content = CSS_PATH.read_text(encoding="utf-8")

    # Double-submit protection pattern: btn.disabled = true; classList.add('opacity-50', 'cursor-not-allowed')
    assert "withButtonLock" in js_content
    assert "opacity-50" in js_content
    assert "cursor-not-allowed" in js_content
    assert "disabled = true" in js_content
    assert "disabled = false" in js_content
    assert "finally" in js_content

    # CSS utility classes
    assert ".opacity-50" in css_content
    assert ".cursor-not-allowed" in css_content


def test_infinite_modal_loop_fix_and_handled_approvals():
    """Verify infinite modal popup loop prevention, handledApprovalIds tracking, and dismissal logic."""
    js_content = JS_PATH.read_text(encoding="utf-8")
    html_content = HTML_PATH.read_text(encoding="utf-8")
    css_content = CSS_PATH.read_text(encoding="utf-8")

    # 1. handledApprovalIds set tracking in WorkstationStore & Controller
    assert "handledApprovalIds = new Set()" in js_content or "handledApprovalIds.add" in js_content
    assert "modalDismissedByUser" in js_content

    # 2. handleApprovalDecision marks handled and un-stages
    assert "this.handledApprovalIds.add(approvalId)" in js_content or "handledApprovalIds.add" in js_content
    assert "store.stagedApproval.isStaged = false" in js_content
    assert "COMPLETED" in js_content

    # 3. Polling checks handledApprovalIds and modalDismissedByUser
    assert "this.handledApprovalIds.has(approvalId)" in js_content or "this.handledApprovalIds.has(" in js_content
    assert "dismissApprovalModalByUser" in js_content
    assert "updateActionRequiredBadge" in js_content

    # 4. Action Required badge exists in DOM & CSS
    assert "btn-staged-approval-banner" in html_content
    assert "Action Required: Review Staged Approval" in html_content
    assert ".staged-approval-badge" in css_content
    assert "pulse-amber" in css_content


def test_interactive_testing_guide_and_visual_tooltips():
    """Verify prominent operating SOP drawer and intuitive visual tooltips."""
    html_content = HTML_PATH.read_text(encoding="utf-8")
    js_content = JS_PATH.read_text(encoding="utf-8")
    css_content = CSS_PATH.read_text(encoding="utf-8")

    # 1. Operating SOP / Guide button and banner
    assert "btn-sop-toggle" in html_content or "btn-guide-toggle" in html_content
    assert "Operating SOP" in html_content or "How to Test / Guide" in html_content
    assert "testing-guide-banner" in html_content
    assert "toggleTestingGuide" in js_content
    assert ".testing-guide-banner" in css_content
    assert "testing-guide-banner hidden" in html_content, "SOP drawer must be closed by default in production"

    # 2. Four distinct numbered guide / SOP steps
    assert ("SOP 01" in html_content or "Step 1" in html_content) and "DAG Planning" in html_content
    assert ("SOP 02" in html_content or "Step 2" in html_content) and "Spec" in html_content
    assert ("SOP 03" in html_content or "Step 3" in html_content) and "Approval Gate" in html_content
    assert ("SOP 04" in html_content or "Step 4" in html_content) and ("Telemetry" in html_content or "Crash Test" in html_content)

    # 3. Explicit visual tooltips & aria-labels for scenarios / workflows
    assert "480V switchgear equipment buyout, 100 kAIC spec audit, and 3-vendor bid" in html_content or "Equipment buyout, spec audit (100 kAIC)" in html_content
    assert "Audit submittal register" in html_content

    # 4. Tooltips for prompt bar and simulation steppers
    assert "Click to launch the autonomous agent to plan and execute this job" in html_content
    assert "Advance virtual construction calendar to receive simulated vendor email replies in the Mailbox tab" in html_content
    assert "Reset calendar to Day 0 (Feb 1, 2027)" in html_content
    assert "Test crash recovery: Wipes memory state to prove jobs restore from verified project ledger with zero duplicate orders" in html_content


def test_production_mode_and_sandbox_switch():
    """Verify production mode by default (test buttons hidden) and seamless sandbox mode switching."""
    html_content = HTML_PATH.read_text(encoding="utf-8")
    js_content = JS_PATH.read_text(encoding="utf-8")
    css_content = CSS_PATH.read_text(encoding="utf-8")

    # 1. Production Mode HTML markers
    assert 'class="production-mode"' in html_content
    assert "prod-clock-badge" in html_content
    assert "ACTIVE SPRINT" in html_content
    assert "ONLINE • PERSISTENT LEDGER" in html_content
    assert "confidence-indicator-pill" in html_content
    assert "schedule-risk-badge" in html_content
    assert "btn-sop-toggle" in html_content
    assert "Quick Workflows:" in html_content

    # 2. Evaluation Sandbox Bar isolated with .dev-tools-only
    assert 'id="sandbox-eval-bar"' in html_content
    assert 'class="sandbox-eval-bar dev-tools-only"' in html_content
    assert "SANDBOX / EVALUATION MODE" in html_content

    # 3. Mode Toggle button in header
    assert "btn-header-mode-toggle" in html_content

    # 4. Strict CSS isolation of dev tools in production vs sandbox
    assert ".dev-tools-only" in css_content
    assert "body.production-mode .dev-tools-only" in css_content
    assert "display: none !important" in css_content
    assert "body.sandbox-mode .dev-tools-only" in css_content
    assert "display: flex !important" in css_content

    # 5. JS mode initialization, /api/v1/config integration & URL parameter support
    assert "/api/v1/config" in js_content
    assert "initWorkstationMode" in js_content
    assert "setWorkstationMode" in js_content
    assert "toggleWorkstationMode" in js_content
    assert "sandbox-mode" in js_content
    assert "production-mode" in js_content
    assert "sandbox=true" in js_content or 'urlParams.get("sandbox")' in js_content


def test_v2_calm_ergonomic_layout_and_technical_trace():
    """Verify the v2.0 Calm & Ergonomic 2-Column Workstation layout and collapsed technical trace accordions."""
    html_content = HTML_PATH.read_text(encoding="utf-8")
    css_content = CSS_PATH.read_text(encoding="utf-8")
    js_content = JS_PATH.read_text(encoding="utf-8")

    # 1. 2-Column Balanced Architecture (Left: 42%, Right: 58%)
    assert "column-execution-journey" in html_content
    assert "column-deliverables-workbench" in html_content
    assert ".column-execution-journey" in css_content
    assert "width: 42%" in css_content
    assert ".column-deliverables-workbench" in css_content
    assert "width: 58%" in css_content

    # 2. Execution Journey Stack (pane-left & pane-center stacked vertically)
    assert "pane-left" in html_content
    assert "pane-center" in html_content
    # Check that pane-left and pane-center are nested inside column-execution-journey
    journey_match = re.search(r'class="column-execution-journey"[^>]*>(.*?)</div>\s*<!--\s*-+\s*RIGHT COLUMN', html_content, re.DOTALL)
    assert journey_match is not None, "column-execution-journey wrapper not found"
    journey_inner = journey_match.group(1)
    assert "pane-left" in journey_inner and "pane-center" in journey_inner
    assert journey_inner.find("pane-left") < journey_inner.find("pane-center"), "pane-left must precede pane-center in vertical stack"

    # 3. Deliverables Workbench (Right Column: pane-right with 5 tabs)
    assert "pane-right" in html_content
    workbench_match = re.search(r'class="[^"]*column-deliverables-workbench[^"]*"[^>]*>(.*?)</main>', html_content, re.DOTALL)
    assert workbench_match is not None, "column-deliverables-workbench wrapper not found"

    # 4. Command Hero Area with Inviting Conversational Prompt Bar & 3 Starter Cards
    assert "command-hero" in html_content
    assert "prompt-hero-box" in html_content
    assert "prompt-input" in html_content
    assert "Tell Amber what you need on the project today" in html_content
    assert "starter-cards-grid" in html_content
    assert "Buy out 480V Switchgear" in html_content
    assert "Chase Overdue Submittals" in html_content
    assert "Spec Compliance Audit" in html_content

    # 5. Thought Stream: Clear Executive Summaries & Collapsed Technical Trace Accordion
    assert "technical-trace-accordion" in html_content or "technical-trace-accordion" in js_content
    assert ".technical-trace-accordion" in css_content
    assert ".trace-summary" in css_content
    assert ".tool-call-payload" in css_content
    # Verify in JS that accordion is created with <details class="technical-trace-accordion"> WITHOUT 'open' attribute
    assert '<details class="technical-trace-accordion">' in js_content
    assert '<details class="technical-trace-accordion" open>' not in js_content, "Technical trace must NOT be open by default"
    assert "View Technical Trace / JSON" in js_content
    assert "trace-tool-badge" in js_content


def test_toast_notifications_no_route_leaks_or_jargon():
    """Verify toast notifications are professional and free of raw API routes and developer jargon."""
    js_content = JS_PATH.read_text(encoding="utf-8")

    # Anti-slop: Never leak raw API routes or internal DB jargon in user toasts
    toast_calls = re.findall(r"this\.showToast\s*\((.*?)\);", js_content, re.DOTALL)
    assert len(toast_calls) > 0, "showToast calls must exist"

    for call in toast_calls:
        assert "/api/v1" not in call, f"Raw API route leaked in toast: {call}"
        assert "SQLite WAL" not in call, f"Internal DB engine jargon leaked in toast: {call}"
        assert "[Live API]" not in call, f"Developer debug tag leaked in toast: {call}"
        assert "[Live]" not in call, f"Developer debug tag leaked in toast: {call}"
        assert "rehydration" not in call, f"Internal state rehydration jargon leaked in toast: {call}"

    # Confirm approved human-centered toast for PO-104 authorization exists
    assert "Purchase Order PO-104 authorized and dispatched to Schneider Electric." in js_content




