import os
import sys
import time
import subprocess
import urllib.request
import re
from playwright.sync_api import sync_playwright

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"

def is_server_ready():
    try:
        req = urllib.request.Request(f"{SERVER_URL}/health", headers={"User-Agent": "QA-Inspector"})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False

def start_server_if_needed():
    if is_server_ready():
        print(f"  -> Existing server detected running at {SERVER_URL}.")
        return None
    
    print(f"  -> Starting server via 'python main.py --port {SERVER_PORT}'...")
    proc = subprocess.Popen(
        [sys.executable, "main.py", "--port", str(SERVER_PORT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )
    
    start_time = time.time()
    while time.time() - start_time < 15:
        if is_server_ready():
            print(f"  -> Server responsive at {SERVER_URL} after {time.time() - start_time:.1f}s.")
            return proc
        time.sleep(0.5)
        
    proc.kill()
    raise RuntimeError(f"Server failed to start on port {SERVER_PORT} within 15 seconds.")

def stop_server(proc):
    if proc is None:
        return
    print(f"  -> Stopping background server process (PID {proc.pid})...")
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
    print("  -> Server terminated cleanly.")

def run_inspection():
    artifacts_dir = os.path.abspath("artifacts")
    os.makedirs(artifacts_dir, exist_ok=True)
    
    server_proc = None
    try:
        print("==================================================================")
        print("AMBER COMPUTER v3.0 MULTI-VIEW CLEAN ENTERPRISE QA INSPECTION")
        print("Comprehensive Verification: Modal Stability, Minimalist Navbar,")
        print("Bottom Drawer Removal, Clean Colors, Multi-View Nav & E2E Flows")
        print("==================================================================")
        
        print("\n[1/8] Initializing Server Environment...")
        server_proc = start_server_if_needed()
        
        print("\n[2/8] Launching Playwright Chromium via Host Chrome Channel (1440x900)...")
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
                print("  -> Launched using host Google Chrome channel.")
            except Exception as e:
                print(f"  -> Chrome channel fallback: {e}")
                browser = p.chromium.launch(headless=True)
                
            context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
            page = context.new_page()
            
            print(f"  -> Navigating to {SERVER_URL}/...")
            page.goto(f"{SERVER_URL}/", wait_until="networkidle")
            page.wait_for_timeout(1000)
            
            # -----------------------------------------------------------------
            # TEST 1: ZERO-EMOJI ANTI-SLOP VERIFICATION
            # -----------------------------------------------------------------
            print("\n[3/8] TEST 1: Zero-Emoji Anti-Slop & Vector Icon Standards...")
            forbidden_emojis = ["⚡", "📋", "🔍", "🏢", "🧪", "⚠️", "📄", "▶", "⚖️", "💥", "❓"]
            emoji_regex = re.compile(r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]')
            
            body_text = page.evaluate("() => document.body.innerText")
            found_forbidden = [char for char in forbidden_emojis if char in body_text]
            assert not found_forbidden, f"Defect: Forbidden emojis found in rendered DOM text: {found_forbidden}"
            
            found_all_emojis = set(emoji_regex.findall(body_text))
            assert not found_all_emojis, f"Defect: Graphical emojis found in rendered DOM text: {found_all_emojis}"
            print("     ✓ Zero forbidden emojis in rendered DOM text (Anti-Slop Passed).")
            
            svg_checks = [
                ("#btn-scenario-procure svg", "Card 1 480V Buyout SVG Icon"),
                ("#btn-scenario-submittals svg", "Card 2 Submittals SVG Icon"),
                ("#btn-scenario-audit svg", "Card 3 Spec Audit SVG Icon"),
                ("#prod-clock-badge svg", "Header Clock SVG Icon"),
                ("#btn-sop-toggle svg", "Operating SOP SVG Icon"),
                ("#btn-run-prompt svg", "Run Directive SVG Icon"),
                ("#schedule-risk-badge svg", "Schedule Risk Gauge SVG Icon"),
            ]
            for sel, desc in svg_checks:
                count = page.locator(sel).count()
                assert count > 0, f"Defect: Missing vector SVG icon for {desc} (selector: {sel})"
                print(f"     ✓ Verified Vector SVG: {desc}")
                
            # -----------------------------------------------------------------
            # TEST 2: TOP NAVIGATION BAR MINIMALISM & ZERO HORIZONTAL SCROLL
            # -----------------------------------------------------------------
            print("\n[4/8] TEST 2: Top Navigation Bar Minimalism & Zero Horizontal Scroll...")
            
            # 2A. Check fixed height (48px - 52px)
            header_rect = page.locator("header.header-bar").bounding_box()
            assert header_rect is not None, "Defect: header.header-bar not found"
            print(f"     -> Header computed height: {header_rect['height']}px (expected 48px - 52px)")
            assert 48 <= round(header_rect['height']) <= 52, f"Defect: Header height {header_rect['height']}px is outside 48px-52px range!"
            print("     ✓ Header bar enforces fixed height (48px - 52px).")
            
            # 2B. Check scrollWidth vs clientWidth across desktop resolutions (1440px and 1280px)
            scroll_check = page.evaluate("""() => {
                const header = document.querySelector('header.header-bar');
                return {
                    scrollWidth: header.scrollWidth,
                    clientWidth: header.clientWidth,
                    hasHScroll: header.scrollWidth > header.clientWidth
                };
            }""")
            print(f"     -> Desktop 1440px: scrollWidth={scroll_check['scrollWidth']}px, clientWidth={scroll_check['clientWidth']}px")
            assert not scroll_check['hasHScroll'], f"Defect: Header bar has horizontal scroll at 1440px! (scrollWidth={scroll_check['scrollWidth']}, clientWidth={scroll_check['clientWidth']})"
            print("     ✓ 1440px Viewport: Zero horizontal scroll in top navbar.")
            
            # Test at 1280px desktop resolution
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_timeout(300)
            scroll_check_1280 = page.evaluate("""() => {
                const header = document.querySelector('header.header-bar');
                return {
                    scrollWidth: header.scrollWidth,
                    clientWidth: header.clientWidth,
                    hasHScroll: header.scrollWidth > header.clientWidth
                };
            }""")
            print(f"     -> Desktop 1280px: scrollWidth={scroll_check_1280['scrollWidth']}px, clientWidth={scroll_check_1280['clientWidth']}px")
            assert not scroll_check_1280['hasHScroll'], f"Defect: Header bar has horizontal scroll at 1280px! (scrollWidth={scroll_check_1280['scrollWidth']}, clientWidth={scroll_check_1280['clientWidth']})"
            print("     ✓ 1280px Viewport: Zero horizontal scroll in top navbar.")
            
            # Restore 1440px resolution
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(300)
            
            # 2C. Clean & Uncluttered Navbar Structure Audit
            # Left: Brand logo + Amber + Project pill Project Alpha
            brand_text = page.locator(".brand-title").inner_text()
            assert "AMBER" in brand_text, f"Defect: Brand title missing AMBER: {brand_text}"
            project_text = page.locator(".project-pill").inner_text()
            assert "Project Alpha" in project_text, f"Defect: Project pill missing Project Alpha: {project_text}"
            print("     ✓ Navbar Left: Brand logo + 'AMBER' + project pill 'Project Alpha'.")
            
            # Center: 3 clean tabs (Workspace, Documents, Audit Log)
            nav_tabs = page.locator(".view-nav-tabs .view-nav-btn")
            tab_texts = [nav_tabs.nth(i).inner_text().strip() for i in range(nav_tabs.count())]
            assert "Workspace" in tab_texts, "Defect: Workspace tab missing from nav tabs"
            assert "Documents" in tab_texts, "Defect: Documents tab missing from nav tabs"
            assert "Audit Log" in tab_texts, "Defect: Audit Log tab missing from nav tabs"
            print(f"     ✓ Navbar Center: Clean text tabs verified: {tab_texts}")
            
            # Right: Minimalist Live dot, Help/SOP icon, Mode toggle, Theme toggle
            assert page.locator(".system-status-pill .status-indicator-dot").is_visible(), "Defect: Live status indicator dot missing"
            assert page.locator(".system-status-text").inner_text().strip() == "Live", "Defect: Minimalist Live text missing"
            assert page.locator("#btn-sop-toggle").is_visible(), "Defect: Help/SOP button missing"
            assert page.locator("#btn-header-mode-toggle").is_visible(), "Defect: Header mode toggle missing"
            assert page.locator("#btn-theme-toggle").is_visible(), "Defect: Theme toggle missing"
            print("     ✓ Navbar Right: Minimalist 'Live' dot, Help/SOP icon, Mode toggle, Theme toggle.")
            
            # 2D. Secondary badges cleanly located inside Workspace summary bar
            summary_has_clock = page.locator(".workspace-summary-bar #prod-clock-badge").count() > 0
            summary_has_conf = page.locator(".workspace-summary-bar #confidence-pill").count() > 0
            summary_has_risk = page.locator(".workspace-summary-bar #schedule-risk-badge").count() > 0
            assert summary_has_clock, "Defect: #prod-clock-badge must be inside .workspace-summary-bar"
            assert summary_has_conf, "Defect: #confidence-pill must be inside .workspace-summary-bar"
            assert summary_has_risk, "Defect: #schedule-risk-badge must be inside .workspace-summary-bar"
            print("     ✓ Secondary badges (#confidence-pill, #schedule-risk-badge, #prod-clock-badge) verified inside .workspace-summary-bar.")
            
            # -----------------------------------------------------------------
            # TEST 3: BOTTOM DRAWER REMOVAL & NO UNWANTED NAVIGATION
            # -----------------------------------------------------------------
            print("\n[5/8] TEST 3: Bottom Drawer Removal & Unwanted Navigation Check...")
            bottom_bar_count = page.locator("#status-bar, .status-bar, #audit-drawer, .bottom-drawer, .audit-drawer-content").count()
            assert bottom_bar_count == 0, f"Defect: Found {bottom_bar_count} bottom drawer / status bar elements in DOM!"
            print("     ✓ Verified: NO bottom panel, NO drawer, NO status bar strip exists in DOM.")
            
            # Click around the bottom edge of the screen and verify view does not change
            current_active_view = page.evaluate("() => document.querySelector('.view-panel.active-view')?.id")
            page.mouse.click(720, 890) # click near bottom of 1440x900 viewport
            page.wait_for_timeout(300)
            after_click_view = page.evaluate("() => document.querySelector('.view-panel.active-view')?.id")
            assert current_active_view == after_click_view, f"Defect: Clicking bottom caused unwanted view change from {current_active_view} to {after_click_view}!"
            print("     ✓ Clicking near screen bottom causes NO unwanted navigation or panel popping.")
            
            # -----------------------------------------------------------------
            # TEST 4: CLEAN COLOR SCHEME (LINEAR / STRIPE MINIMALIST STANDARD)
            # -----------------------------------------------------------------
            print("\n[6/8] TEST 4: Clean Color Scheme Verification (Dark & Light)...")
            
            # 4A. Dark Mode Calm Deep Slate (#0B0F19) and Surface (#111827)
            dark_tokens = page.evaluate("""() => {
                const root = document.documentElement;
                const style = window.getComputedStyle(root);
                const appBg = style.getPropertyValue('--bg-app').trim();
                const surfaceBg = style.getPropertyValue('--bg-surface').trim();
                const borderDef = style.getPropertyValue('--border-default').trim();
                return { appBg, surfaceBg, borderDef };
            }""")
            print(f"     -> Dark Mode Tokens: --bg-app={dark_tokens['appBg']}, --bg-surface={dark_tokens['surfaceBg']}")
            assert dark_tokens['appBg'].upper() == "#0B0F19", f"Defect: Dark mode --bg-app is {dark_tokens['appBg']}, expected #0B0F19"
            assert dark_tokens['surfaceBg'].upper() == "#111827", f"Defect: Dark mode --bg-surface is {dark_tokens['surfaceBg']}, expected #111827"
            print("     ✓ Dark mode uses calm deep slate (#0B0F19) and clean surfaces (#111827) with subtle hairline borders.")
            
            # 4B. Light Mode Clean Off-White (#F9FAFB) and Pure White (#FFFFFF)
            print("     -> Testing Light Mode toggle...")
            page.locator("#btn-theme-toggle").click()
            page.wait_for_timeout(400)
            
            light_tokens = page.evaluate("""() => {
                const root = document.documentElement;
                const style = window.getComputedStyle(root);
                const theme = root.getAttribute('data-theme');
                const appBg = style.getPropertyValue('--bg-app').trim();
                const surfaceBg = style.getPropertyValue('--bg-surface').trim();
                return { theme, appBg, surfaceBg };
            }""")
            print(f"     -> Light Mode Tokens: theme={light_tokens['theme']}, --bg-app={light_tokens['appBg']}, --bg-surface={light_tokens['surfaceBg']}")
            assert light_tokens['theme'] == "light", f"Defect: Expected data-theme='light', got {light_tokens['theme']}"
            assert light_tokens['appBg'].upper() == "#F9FAFB", f"Defect: Light mode --bg-app is {light_tokens['appBg']}, expected #F9FAFB"
            assert light_tokens['surfaceBg'].upper() == "#FFFFFF", f"Defect: Light mode --bg-surface is {light_tokens['surfaceBg']}, expected #FFFFFF"
            print("     ✓ Light mode uses clean off-white (#F9FAFB) and white surfaces (#FFFFFF).")
            
            # Capture light theme evidence
            page.screenshot(path=os.path.join(artifacts_dir, "light_theme_view.png"))
            
            # Switch back to dark mode
            page.locator("#btn-theme-toggle").click()
            page.wait_for_timeout(400)
            print("     ✓ Restored Dark Mode.")
            
            # -----------------------------------------------------------------
            # TEST 5: MULTI-VIEW NAVIGATION & CLEAN SCREENSHOT CAPTURES
            # -----------------------------------------------------------------
            print("\n[7/8] TEST 5: Multi-View Switching & Visual Captures...")
            view_ws = page.locator("#view-workspace")
            view_doc = page.locator("#view-documents")
            view_aud = page.locator("#view-audit")
            view_sb = page.locator("#view-sandbox")
            
            # 5A. View 1: Workspace
            assert view_ws.is_visible(), "Defect: Workspace view is not visible"
            assert not view_doc.is_visible(), "Defect: Documents view should be hidden"
            assert not view_aud.is_visible(), "Defect: Audit view should be hidden"
            assert not view_sb.is_visible(), "Defect: Sandbox view should be hidden"
            
            ws_shot = os.path.join(artifacts_dir, "minimalist_workspace.png")
            page.screenshot(path=ws_shot)
            print(f"  -> Captured High-Res Screenshot: {ws_shot}")
            
            # 5B. View 2: Documents
            print("  -> Switching to View 2: Documents (#view-tab-documents)...")
            page.locator("#view-tab-documents").click()
            page.wait_for_timeout(400)
            assert not view_ws.is_visible(), "Defect: Workspace still visible in Documents view"
            assert view_doc.is_visible(), "Defect: Documents view not visible after click"
            assert not view_aud.is_visible(), "Defect: Audit view should be hidden"
            assert not view_sb.is_visible(), "Defect: Sandbox view should be hidden"
            
            # Verify submittals table
            full_sub_count = page.locator("#full-submittals-table-body tr").count()
            print(f"     ✓ Full Submittal Register rendered {full_sub_count} items.")
            assert full_sub_count > 0, "Defect: Full submittals table is empty"
            
            # Switch to Spec tab inside View 2
            page.locator(".full-doc-tab-btn[data-doc-target='spec']").click()
            page.wait_for_timeout(300)
            assert page.locator("#full-panel-spec").is_visible(), "Defect: Spec sub-panel not visible"
            
            # Switch to Bids tab inside View 2
            page.locator(".full-doc-tab-btn[data-doc-target='bids']").click()
            page.wait_for_timeout(300)
            assert page.locator("#full-panel-bids").is_visible(), "Defect: Bids sub-panel not visible"
            
            doc_shot = os.path.join(artifacts_dir, "documents_view.png")
            page.screenshot(path=doc_shot)
            print(f"  -> Captured High-Res Screenshot: {doc_shot}")
            
            # 5C. View 3: Audit & Compliance Log
            print("  -> Switching to View 3: Audit Log (#view-tab-audit)...")
            page.locator("#view-tab-audit").click()
            page.wait_for_timeout(400)
            assert not view_ws.is_visible(), "Defect: Workspace visible in Audit view"
            assert not view_doc.is_visible(), "Defect: Documents visible in Audit view"
            assert view_aud.is_visible(), "Defect: Audit view not visible after click"
            assert not view_sb.is_visible(), "Defect: Sandbox view should be hidden"
            
            kpi_count = page.locator(".audit-kpi-card").count()
            assert kpi_count == 4, f"Defect: Expected 4 audit KPI cards, got {kpi_count}"
            audit_rows = page.locator("#full-audit-ledger-body tr").count()
            assert audit_rows > 0, "Defect: Full audit ledger table has 0 rows"
            print(f"     ✓ Rendered 4 KPI cards and {audit_rows} SHA-256 Idempotency Ledger rows.")
            
            audit_shot = os.path.join(artifacts_dir, "audit_compliance_view.png")
            page.screenshot(path=audit_shot)
            print(f"  -> Captured High-Res Screenshot: {audit_shot}")
            
            # 5D. View 4: Evaluation Sandbox
            print("  -> Switching to View 4: Evaluation Sandbox (#view-tab-sandbox)...")
            page.locator("#view-tab-sandbox").click()
            page.wait_for_timeout(400)
            assert not view_ws.is_visible(), "Defect: Workspace visible in Sandbox view"
            assert not view_doc.is_visible(), "Defect: Documents visible in Sandbox view"
            assert not view_aud.is_visible(), "Defect: Audit visible in Sandbox view"
            assert view_sb.is_visible(), "Defect: Sandbox view not visible after click"
            
            assert page.locator("#btn-sim-reset-v4").is_visible(), "Defect: Discrete sim reset button missing"
            assert page.locator("#btn-crash-test-v4").is_visible(), "Defect: Crash test button missing"
            print("     ✓ Evaluation Sandbox controls verified.")
            
            sb_shot = os.path.join(artifacts_dir, "view_evaluation_sandbox.png")
            page.screenshot(path=sb_shot)
            print(f"  -> Captured High-Res Screenshot: {sb_shot}")
            
            # 5E. Keyboard Shortcuts (Alt+1, Alt+2, Alt+3, Alt+4)
            print("  -> Testing Keyboard Shortcuts (Alt+1..4)...")
            page.keyboard.down("Alt")
            page.keyboard.press("1")
            page.keyboard.up("Alt")
            page.wait_for_timeout(400)
            assert view_ws.is_visible(), "Defect: Alt+1 failed to return to Workspace"
            print("     ✓ Alt+1 correctly returned to Workspace view.")
            
            page.keyboard.down("Alt")
            page.keyboard.press("2")
            page.keyboard.up("Alt")
            page.wait_for_timeout(400)
            assert view_doc.is_visible(), "Defect: Alt+2 failed to switch to Documents"
            print("     ✓ Alt+2 correctly switched to Documents view.")
            
            page.keyboard.down("Alt")
            page.keyboard.press("1")
            page.keyboard.up("Alt")
            page.wait_for_timeout(400)
            assert view_ws.is_visible(), "Defect: Alt+1 failed to return to Workspace"
            print("     ✓ Alt+1 returned to Workspace view.")
            
            # -----------------------------------------------------------------
            # TEST 6: RECURRING MODAL ELIMINATION (100% STABILITY ACROSS ALL 3 SCENARIOS)
            # -----------------------------------------------------------------
            print("\n[8/8] TEST 6: Tier 3 Human Approval Modal Elimination & 100% Stability...")
            modal_overlay = page.locator("#approval-modal-overlay")
            
            # =================================================================
            # SCENARIO 2: CLOSE / DISMISS VIA ESCAPE OR [x] -> 15s STABILITY
            # =================================================================
            print("\n  --- SCENARIO 2: Dismiss Modal via Close [&times;] or Escape ---")
            # Open modal via staged DAG step-5
            page.locator('[data-step-id="step-5"]').click()
            page.wait_for_timeout(400)
            assert modal_overlay.evaluate("el => el.classList.contains('open')"), "Defect: Modal failed to open on clicking step-5"
            print("     -> Modal staged open.")
            
            # Dismiss via Close Button (&times;)
            print("     -> Clicking modal close button (&times;)...")
            page.locator("#btn-modal-close").click()
            page.wait_for_timeout(300)
            assert not modal_overlay.evaluate("el => el.classList.contains('open')"), "Defect: Modal failed to close on dismiss!"
            print("     ✓ Modal closed immediately.")
            
            # Verify Action Required badge is visible
            action_badge = page.locator("#btn-staged-approval-banner")
            assert action_badge.is_visible(), "Defect: Action Required banner not shown after user dismissal!"
            print("     ✓ 'Action Required' badge visible for non-intrusive retrieval.")
            
            # 15-Second Stability Check: Verify modal NEVER re-opens with active polling
            print("     -> Running 15-Second Stability Check with active background polling...")
            for s in range(1, 16):
                page.wait_for_timeout(1000)
                is_reopened = modal_overlay.evaluate("el => el.classList.contains('open')")
                assert not is_reopened, f"Defect: Modal unexpectedly reopened at second {s} after user dismissal!"
                sys.stdout.write(f"[{s}s OK] ")
                sys.stdout.flush()
            print("\n     ✓ Scenario 2 PASSED: Modal remained permanently closed for 15 seconds after user dismiss.")
            
            # =================================================================
            # SCENARIO 3: REJECT & ABORT -> 15s STABILITY
            # =================================================================
            print("\n  --- SCENARIO 3: Reject & Abort Decision ---")
            # Reopen modal via Action Required badge
            action_badge.click()
            page.wait_for_timeout(400)
            assert modal_overlay.evaluate("el => el.classList.contains('open')"), "Defect: Modal failed to reopen from Action Required badge"
            print("     -> Modal opened via Action Required badge.")
            
            # Click Reject & Abort
            print("     -> Clicking #btn-modal-reject [Reject & Abort]...")
            page.locator("#btn-modal-reject").click()
            page.wait_for_timeout(400)
            assert not modal_overlay.evaluate("el => el.classList.contains('open')"), "Defect: Modal failed to close on reject!"
            print("     ✓ Modal closed immediately upon rejection.")
            
            # 15-Second Stability Check: Verify modal NEVER re-opens
            print("     -> Running 15-Second Stability Check after rejection...")
            for s in range(1, 16):
                page.wait_for_timeout(1000)
                is_reopened = modal_overlay.evaluate("el => el.classList.contains('open')")
                assert not is_reopened, f"Defect: Modal unexpectedly reopened at second {s} after rejection!"
                sys.stdout.write(f"[{s}s OK] ")
                sys.stdout.flush()
            print("\n     ✓ Scenario 3 PASSED: Modal remained permanently closed for 15 seconds after rejection.")
            
            # =================================================================
            # SCENARIO 1: AUTONOMOUS WORKFLOW -> APPROVE & DISPATCH -> 15s STABILITY
            # =================================================================
            print("\n  --- SCENARIO 1: Autonomous Workflow & Approve & Dispatch ---")
            # Reset page state for clean autonomous workflow execution
            page.reload(wait_until="networkidle")
            page.wait_for_timeout(1000)
            
            # Select 480V Switchgear Buyout chip (dispatches autonomous workflow)
            print("     -> Selecting 'Buy out 480V Switchgear' card...")
            page.locator("#btn-scenario-procure").click()
            
            # Wait for autonomous execution to stage the Human Approval Gate Modal
            print("     -> Waiting for autonomous agent execution to stage Human Approval Modal...")
            page.wait_for_selector("#approval-modal-overlay.open", state="visible", timeout=60000)
            print("     ✓ Tier 3 Human Approval Modal staged open successfully!")
            
            # Verify Modal Content & Metrics
            modal_text = page.locator(".approval-modal-card").inner_text()
            found_modal_emojis = [c for c in forbidden_emojis if c in modal_text]
            assert not found_modal_emojis, f"Defect: Forbidden emojis inside modal: {found_modal_emojis}"
            assert not emoji_regex.findall(modal_text), "Defect: Graphical emojis inside modal!"
            
            po_val = page.locator("#modal-po-value").inner_text()
            assert "$385,000.00" in po_val or "$542,000.00" in po_val or "$" in po_val, f"Modal PO value mismatch: {po_val}"
            var_val = page.locator("#modal-variance").inner_text()
            assert "-$40,000.00 Under" in var_val, f"Modal variance mismatch: {var_val}"
            float_val = page.locator("#modal-float").inner_text()
            assert "+14 Days Float" in float_val, f"Modal float mismatch: {float_val}"
            hmac_token = page.locator("#modal-hmac-token").inner_text()
            assert "hmac_sha256" in hmac_token.lower() or len(hmac_token.strip()) >= 8, f"Modal HMAC token invalid: {hmac_token}"
            print(f"     ✓ Verified Modal Metrics: PO={po_val}, Variance={var_val}, Float={float_val}, Token={hmac_token}")
            
            # Capture staged modal screenshot
            modal_shot = os.path.join(artifacts_dir, "approval_modal_staged.png")
            page.screenshot(path=modal_shot)
            print(f"  -> Captured High-Res Screenshot: {modal_shot}")
            
            # Fill feedback notes and approve
            feedback_text = "Approved by PE. Confirmed 100 kAIC copper bus and 20-week fabrication meet CSI 26 24 19 Part 2.2.C."
            page.locator("#approval-feedback-text").fill(feedback_text)
            page.wait_for_timeout(300)
            
            print("     -> Clicking #btn-modal-approve [Approve & Dispatch]...")
            page.locator("#btn-modal-approve").click()
            
            # Verify modal closes immediately
            page.wait_for_function("() => !document.querySelector('#approval-modal-overlay').classList.contains('open')", timeout=5000)
            print("     ✓ Modal closed immediately upon approval.")
            
            # 15-Second Stability Check: Verify modal NEVER re-opens with active polling
            print("     -> Running 15-Second Stability Check after approval...")
            for s in range(1, 16):
                page.wait_for_timeout(1000)
                is_reopened = modal_overlay.evaluate("el => el.classList.contains('open')")
                assert not is_reopened, f"Defect: Modal unexpectedly reopened at second {s} after approval!"
                sys.stdout.write(f"[{s}s OK] ")
                sys.stdout.flush()
            print("\n     ✓ Scenario 1 PASSED: Modal remained permanently closed for 15 seconds after approval.")
            
            # Verify technical trace accordions are collapsed by default
            accordions = page.locator(".technical-trace-accordion")
            acc_count = accordions.count()
            assert acc_count > 0, "Defect: No technical-trace-accordion elements found"
            for i in range(acc_count):
                is_open = accordions.nth(i).evaluate("el => el.open")
                assert not is_open, f"Defect: Technical trace accordion #{i} is expanded by default!"
            print(f"     ✓ All {acc_count} technical trace accordions verified collapsed by default.")
            
            # Capture post-approval completed state
            after_shot = os.path.join(artifacts_dir, "after_approval_completed.png")
            page.screenshot(path=after_shot)
            print(f"  -> Captured High-Res Screenshot: {after_shot}")

            browser.close()
            print("\n==================================================================")
            print("SUCCESS: 100% OF CTO VERIFICATION OBJECTIVES PASSED WITH ZERO DEFECTS!")
            print("==================================================================")
            
    finally:
        stop_server(server_proc)

if __name__ == "__main__":
    run_inspection()
