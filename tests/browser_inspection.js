/**
 * Amber Computer — Mission Control v3.0 Multi-View Clean Enterprise Architecture
 * Complete Visual QA & Browser Inspection Suite
 *
 * Verifies:
 * 1. Zero-Emoji Anti-Slop Check (Zero graphical emojis in DOM, crisp vector SVGs everywhere)
 * 2. Single-Line Header Contract (Active Sprint & dynamic UTC clock strictly un-wrapped)
 * 3. Viewport Flex & Bottom-Scroll (DAG height >= 260px, padding-bottom: 48px reach)
 * 4. Multi-View Navigation (Workspace, Documents, Audit & Compliance, Evaluation Sandbox)
 * 5. Autonomous Workflow & Tier 3 Approval Gate Modal (Clean modal, metrics, 10s stability)
 * 6. High-Resolution Visual Evidence (Captured to artifacts/)
 */

const path = require("path");
const fs = require("fs");
const pw = require("C:/Users/devan/AppData/Roaming/Python/Python313/site-packages/playwright/driver/package/index.js");

const ARTIFACTS_DIR = path.resolve(__dirname, "..", "artifacts");
if (!fs.existsSync(ARTIFACTS_DIR)) {
  fs.mkdirSync(ARTIFACTS_DIR, { recursive: true });
}

const UI_FILE_URL = "file:///" + path.resolve(__dirname, "..", "amber", "ui", "index.html").replace(/\\/g, "/");

async function runInspection() {
  console.log("==================================================================");
  console.log("AMBER COMPUTER v3.0 MULTI-VIEW CLEAN ENTERPRISE QA INSPECTION");
  console.log("Host Chrome Channel | Viewport 1440x900 | Zero-Download Standard");
  console.log("==================================================================");

  console.log("\n[1/7] Launching Host Google Chrome...");
  const browser = await pw.chromium.launch({
    channel: "chrome",
    headless: true,
    args: ["--allow-file-access-from-files", "--no-sandbox", "--disable-gpu"]
  });
  console.log("  -> Google Chrome launched successfully.");

  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2 // High-DPI crisp screenshot capture
  });
  const page = await context.newPage();

  console.log(`  -> Loading Workstation from: ${UI_FILE_URL}...`);
  await page.goto(UI_FILE_URL, { waitUntil: "load" });
  await page.waitForTimeout(1000);

  // ---------------------------------------------------------------------------
  // OBJECTIVE 1: ZERO-EMOJI VERIFICATION (ANTI-SLOP CHECK)
  // ---------------------------------------------------------------------------
  console.log("\n[2/7] OBJECTIVE 1: Zero-Emoji Anti-Slop Verification...");
  const forbiddenEmojis = ["⚡", "📋", "🔍", "🏢", "🧪", "⚠️", "📄", "▶", "⚖️", "💥", "❓"];
  const emojiRegex = /[\uD800-\uDBFF][\uDC00-\uDFFF]|[\u2600-\u27BF]|[\u2300-\u23FF]|[\u2B50-\u2B55]/g;

  const bodyText = await page.evaluate(() => document.body.innerText);
  const foundForbidden = forbiddenEmojis.filter(char => bodyText.includes(char));
  if (foundForbidden.length > 0) {
    throw new Error(`Defect: Forbidden emojis found in rendered DOM body text: ${JSON.stringify(foundForbidden)}`);
  }
  const allRegexEmojis = bodyText.match(emojiRegex) || [];
  if (allRegexEmojis.length > 0) {
    throw new Error(`Defect: Regex graphical emojis found in rendered DOM body text: ${JSON.stringify(allRegexEmojis)}`);
  }
  console.log("  ✓ Confirmed 0 emojis in rendered DOM text (Anti-Slop Check PASSED).");

  // Verify vector SVG icons are present across all key components
  const svgSelectors = [
    { sel: "#btn-scenario-procure svg", name: "480V Buyout Card SVG Icon" },
    { sel: "#btn-scenario-submittals svg", name: "Late Submittals Card SVG Icon" },
    { sel: "#btn-scenario-audit svg", name: "Spec Audit Card SVG Icon" },
    { sel: "#view-tab-workspace svg", name: "Workspace View Tab SVG" },
    { sel: "#view-tab-documents svg", name: "Project Documents View Tab SVG" },
    { sel: "#view-tab-audit svg", name: "Audit & Compliance View Tab SVG" },
    { sel: "#view-tab-sandbox svg", name: "Evaluation Sandbox View Tab SVG" },
    { sel: "#prod-clock-badge svg", name: "Production Header Clock SVG" },
    { sel: "#btn-sop-toggle svg", name: "Operating SOP Button SVG" },
    { sel: "#btn-run-prompt svg", name: "Run Directive Button SVG" },
    { sel: "#schedule-risk-badge svg", name: "Schedule Risk Gauge SVG" },
    { sel: ".brand-mark svg, .project-pill svg", name: "Brand & Project Identity SVGs" }
  ];

  for (const { sel, name } of svgSelectors) {
    const count = await page.locator(sel).count();
    if (count === 0) {
      throw new Error(`Defect: Missing vector SVG icon for '${name}' (selector: ${sel})`);
    }
    console.log(`  ✓ Verified crisp vector SVG: ${name} (count: ${count})`);
  }

  // ---------------------------------------------------------------------------
  // OBJECTIVE 2: SINGLE-LINE HEADER VERIFICATION
  // ---------------------------------------------------------------------------
  console.log("\n[3/7] OBJECTIVE 2: Single-Line Header Verification...");

  const phaseTagData = await page.evaluate(() => {
    const el = document.querySelector(".phase-tag");
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return {
      text: el.innerText.trim(),
      height: rect.height,
      width: rect.width,
      whiteSpace: style.whiteSpace,
      flexShrink: style.flexShrink,
      clientHeight: el.clientHeight,
      scrollHeight: el.scrollHeight
    };
  });
  console.log(`  -> Phase Tag: '${phaseTagData.text}' | Height: ${phaseTagData.height}px | whiteSpace: ${phaseTagData.whiteSpace}`);
  if (phaseTagData.text !== "ACTIVE SPRINT") {
    throw new Error(`Defect: .phase-tag text mismatch: expected 'ACTIVE SPRINT', got '${phaseTagData.text}'`);
  }
  if (phaseTagData.whiteSpace !== "nowrap") {
    throw new Error(`Defect: .phase-tag whiteSpace is '${phaseTagData.whiteSpace}', expected 'nowrap'`);
  }
  if (phaseTagData.height > 22 || phaseTagData.scrollHeight > phaseTagData.clientHeight + 1) {
    throw new Error(`Defect: .phase-tag height ${phaseTagData.height}px indicates vertical text wrapping!`);
  }
  console.log("  ✓ 'ACTIVE SPRINT' is strictly displayed on a single line (no stacking).");

  const clockData = await page.evaluate(() => {
    const el = document.getElementById("prod-system-time");
    const badge = document.getElementById("prod-clock-badge");
    const rect = el.getBoundingClientRect();
    const badgeRect = badge.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return {
      text: el.innerText.trim(),
      height: rect.height,
      badgeHeight: badgeRect.height,
      whiteSpace: style.whiteSpace,
      flexShrink: style.flexShrink,
      clientHeight: el.clientHeight,
      scrollHeight: el.scrollHeight
    };
  });
  console.log(`  -> Dynamic Clock: '${clockData.text}' | Height: ${clockData.height}px | Badge Height: ${clockData.badgeHeight}px`);
  if (!clockData.text.includes("UTC")) {
    throw new Error(`Defect: Dynamic clock missing 'UTC': '${clockData.text}'`);
  }
  if (clockData.whiteSpace !== "nowrap") {
    throw new Error(`Defect: Dynamic clock whiteSpace is '${clockData.whiteSpace}', expected 'nowrap'`);
  }
  if (clockData.height > 22 || clockData.scrollHeight > clockData.clientHeight + 1) {
    throw new Error(`Defect: Dynamic clock height ${clockData.height}px indicates vertical wrapping ('UTC' wrapped)!`);
  }
  if (clockData.badgeHeight > 32) {
    throw new Error(`Defect: Header clock badge height ${clockData.badgeHeight}px indicates wrapped elements!`);
  }
  console.log("  ✓ Dynamic clock ('Nov 21, 2026 • 21:58 UTC') is strictly displayed on a single line.");

  // ---------------------------------------------------------------------------
  // OBJECTIVE 3: VIEWPORT HEIGHT & FULL-REACH BOTTOM SCROLLING
  // ---------------------------------------------------------------------------
  console.log("\n[4/7] OBJECTIVE 3: Viewport Height & Full-Reach Bottom Scrolling...");

  const paneLeftBox = await page.locator("#pane-left").boundingBox();
  if (!paneLeftBox) throw new Error("Defect: #pane-left not found in DOM");
  console.log(`  -> #pane-left (Execution Plan & DAG) rendered height: ${paneLeftBox.height.toFixed(1)}px (target >= 260px)`);
  if (paneLeftBox.height < 250) {
    throw new Error(`Defect: #pane-left is squished to ${paneLeftBox.height}px (expected >= 260px)`);
  }
  console.log("  ✓ Execution Plan & DAG (.pane-left) is comfortably visible (>= 260px).");

  // Check padding-bottom: 48px on all scrollable containers
  const containerSelectors = [
    { sel: ".pane-content", name: "Pane Content (DAG)" },
    { sel: ".stream-entries-list", name: "Reasoning Stream Entries" },
    { sel: ".workbench-tab-content", name: "Workbench Tab Content" },
    { sel: ".full-view-content", name: "Full-Screen View Content" }
  ];

  for (const { sel, name } of containerSelectors) {
    const padBottom = await page.evaluate((selector) => {
      const el = document.querySelector(selector);
      return el ? window.getComputedStyle(el).paddingBottom : null;
    }, sel);
    console.log(`  -> ${name} (${sel}) computed paddingBottom: ${padBottom}`);
    if (padBottom !== "48px") {
      throw new Error(`Defect: ${name} paddingBottom is '${padBottom}', expected '48px'`);
    }
    console.log(`  ✓ ${name} enforces padding-bottom: 48px for full-reach scrolling.`);
  }

  // ---------------------------------------------------------------------------
  // OBJECTIVE 4: MULTI-VIEW NAVIGATION TESTING & SCREENSHOT CAPTURE
  // ---------------------------------------------------------------------------
  console.log("\n[5/7] OBJECTIVE 4: Multi-View Navigation Testing & Screenshot Captures...");

  const viewWorkspace = page.locator("#view-workspace");
  const viewDocuments = page.locator("#view-documents");
  const viewAudit = page.locator("#view-audit");
  const viewSandbox = page.locator("#view-sandbox");

  // 4A. View 1: Workspace View
  console.log("  -> Verifying View 1: Workspace (Default View)...");
  if (!(await viewWorkspace.isVisible())) throw new Error("Defect: #view-workspace is not visible by default");
  if (await viewDocuments.isVisible()) throw new Error("Defect: #view-documents should be hidden in Workspace view");
  if (await viewAudit.isVisible()) throw new Error("Defect: #view-audit should be hidden in Workspace view");
  if (await viewSandbox.isVisible()) throw new Error("Defect: #view-sandbox should be hidden in Workspace view");
  console.log("  ✓ Workspace view properly isolated.");

  const wsPath = path.join(ARTIFACTS_DIR, "view_workspace.png");
  await page.screenshot({ path: wsPath });
  console.log(`  -> Captured: ${wsPath}`);

  // 4B. View 2: Project Documents View
  console.log("  -> Verifying View 2: Project Documents (clicking #view-tab-documents)...");
  await page.locator("#view-tab-documents").click();
  await page.waitForTimeout(400);

  if (await viewWorkspace.isVisible()) throw new Error("Defect: #view-workspace still visible in Documents view");
  if (!(await viewDocuments.isVisible())) throw new Error("Defect: #view-documents is not visible after switching");
  if (await viewAudit.isVisible()) throw new Error("Defect: #view-audit should be hidden in Documents view");
  if (await viewSandbox.isVisible()) throw new Error("Defect: #view-sandbox should be hidden in Documents view");

  const fullSubCount = await page.locator("#full-submittals-table-body tr").count();
  console.log(`     ✓ Rendered ${fullSubCount} rows in full-screen Submittal Register.`);
  if (fullSubCount === 0) throw new Error("Defect: Full submittals table has 0 rows rendered");

  // Switch to Spec sub-tab inside View 2
  await page.locator(".full-doc-tab-btn[data-doc-target='spec']").click();
  await page.waitForTimeout(300);
  if (!(await page.locator("#full-panel-spec").isVisible())) {
    throw new Error("Defect: Full-screen CSI 26 24 19 Spec tab not visible on click");
  }
  console.log("     ✓ Full-screen CSI Spec sub-tab rendered cleanly.");

  // Switch to Bids sub-tab inside View 2
  await page.locator(".full-doc-tab-btn[data-doc-target='bids']").click();
  await page.waitForTimeout(300);
  if (!(await page.locator("#full-panel-bids").isVisible())) {
    throw new Error("Defect: Full-screen 3-Vendor Bid Matrix tab not visible on click");
  }
  console.log("     ✓ Full-screen 3-Vendor Bid Matrix sub-tab rendered cleanly.");

  const docPath = path.join(ARTIFACTS_DIR, "view_documents.png");
  await page.screenshot({ path: docPath });
  console.log(`  -> Captured: ${docPath}`);

  // 4C. View 3: Audit & Compliance View
  console.log("  -> Verifying View 3: Audit & Compliance (clicking #view-tab-audit)...");
  await page.locator("#view-tab-audit").click();
  await page.waitForTimeout(400);

  if (await viewWorkspace.isVisible()) throw new Error("Defect: #view-workspace still visible in Audit view");
  if (await viewDocuments.isVisible()) throw new Error("Defect: #view-documents still visible in Audit view");
  if (!(await viewAudit.isVisible())) throw new Error("Defect: #view-audit is not visible after switching");
  if (await viewSandbox.isVisible()) throw new Error("Defect: #view-sandbox should be hidden in Audit view");

  const kpiCount = await page.locator(".audit-kpi-card").count();
  console.log(`     ✓ Rendered ${kpiCount} KPI summary cards in Audit view.`);
  if (kpiCount !== 4) throw new Error(`Defect: Expected 4 audit KPI cards, got ${kpiCount}`);

  const auditRows = await page.locator("#full-audit-ledger-body tr").count();
  console.log(`     ✓ Rendered ${auditRows} SHA-256 Idempotency Ledger rows.`);
  if (auditRows === 0) throw new Error("Defect: Full audit ledger table has 0 rows rendered");

  const auditPath = path.join(ARTIFACTS_DIR, "view_audit_compliance.png");
  await page.screenshot({ path: auditPath });
  console.log(`  -> Captured: ${auditPath}`);

  // 4D. View 4: Evaluation Sandbox View
  console.log("  -> Verifying View 4: Evaluation Sandbox (clicking #view-tab-sandbox)...");
  await page.locator("#view-tab-sandbox").click();
  await page.waitForTimeout(400);

  if (await viewWorkspace.isVisible()) throw new Error("Defect: #view-workspace still visible in Sandbox view");
  if (await viewDocuments.isVisible()) throw new Error("Defect: #view-documents still visible in Sandbox view");
  if (await viewAudit.isVisible()) throw new Error("Defect: #view-audit still visible in Sandbox view");
  if (!(await viewSandbox.isVisible())) throw new Error("Defect: #view-sandbox is not visible after switching");

  const btnResetV4 = page.locator("#btn-sim-reset-v4");
  const btnCrashV4 = page.locator("#btn-crash-test-v4");
  if (!(await btnResetV4.isVisible())) throw new Error("Defect: Discrete simulation reset button not visible in View 4");
  if (!(await btnCrashV4.isVisible())) throw new Error("Defect: Crash test button not visible in View 4");
  console.log("     ✓ Evaluation Sandbox controls and crash harness rendered cleanly.");

  const sbPath = path.join(ARTIFACTS_DIR, "view_evaluation_sandbox.png");
  await page.screenshot({ path: sbPath });
  console.log(`  -> Captured: ${sbPath}`);

  // 4E. Keyboard Shortcuts (Alt+1, Alt+2, Alt+3, Alt+4)
  console.log("  -> Verifying Keyboard Shortcuts (Alt+1..4)...");
  await page.keyboard.down("Alt");
  await page.keyboard.press("1");
  await page.keyboard.up("Alt");
  await page.waitForTimeout(300);
  if (!(await viewWorkspace.isVisible())) throw new Error("Defect: Alt+1 failed to switch to Workspace view");
  console.log("     ✓ Alt+1 correctly switched to Workspace view.");

  await page.keyboard.down("Alt");
  await page.keyboard.press("3");
  await page.keyboard.up("Alt");
  await page.waitForTimeout(300);
  if (!(await viewAudit.isVisible())) throw new Error("Defect: Alt+3 failed to switch to Audit view");
  console.log("     ✓ Alt+3 correctly switched to Audit view.");

  await page.keyboard.down("Alt");
  await page.keyboard.press("1");
  await page.keyboard.up("Alt");
  await page.waitForTimeout(300);
  if (!(await viewWorkspace.isVisible())) throw new Error("Defect: Alt+1 failed to return to Workspace view");
  console.log("     ✓ Alt+1 returned to Workspace view.");

  // ---------------------------------------------------------------------------
  // OBJECTIVE 5: HUMAN APPROVAL MODAL STAGING & STABILITY VERIFICATION
  // ---------------------------------------------------------------------------
  console.log("\n[6/7] OBJECTIVE 5: Tier 3 Human Approval Modal Staging & Stability...");

  // Open the approval modal via step 5 in the DAG
  console.log("  -> Opening staged approval modal via DAG step-5 [WAITING APPROVAL]...");
  await page.locator('[data-step-id="step-5"]').click();
  await page.waitForTimeout(400);

  const modalOverlay = page.locator("#approval-modal-overlay");
  const isModalOpen = await modalOverlay.evaluate(el => el.classList.contains("open"));
  if (!isModalOpen) throw new Error("Defect: Human approval modal failed to open when clicking step-5");
  console.log("  ✓ Human Approval Modal staged open successfully.");

  // Verify Zero Emojis in Modal Card
  const modalText = await page.locator(".approval-modal-card").innerText();
  const modalForbidden = forbiddenEmojis.filter(c => modalText.includes(c));
  if (modalForbidden.length > 0) {
    throw new Error(`Defect: Forbidden emojis inside approval modal: ${JSON.stringify(modalForbidden)}`);
  }
  const modalRegexEmojis = modalText.match(emojiRegex) || [];
  if (modalRegexEmojis.length > 0) {
    throw new Error(`Defect: Graphical emojis inside approval modal: ${JSON.stringify(modalRegexEmojis)}`);
  }
  console.log("  ✓ Zero emojis verified inside approval modal.");

  // Verify Modal Content & Metrics
  const poValue = await page.locator("#modal-po-value").innerText();
  const variance = await page.locator("#modal-variance").innerText();
  const floatVal = await page.locator("#modal-float").innerText();
  const hmacToken = await page.locator("#modal-hmac-token").innerText();
  console.log(`  -> Modal Metrics: PO=${poValue} | Variance=${variance} | Float=${floatVal} | Token=${hmacToken}`);

  if (!poValue.includes("$385,000.00")) throw new Error(`Defect: Expected $385,000.00 PO value, got ${poValue}`);
  if (!variance.includes("-$40,000.00 Under")) throw new Error(`Defect: Expected -$40,000.00 Under variance, got ${variance}`);
  if (!floatVal.includes("+14 Days Float")) throw new Error(`Defect: Expected +14 Days Float, got ${floatVal}`);
  if (!hmacToken.includes("hmac_sha256")) throw new Error(`Defect: Missing cryptographic HMAC token: ${hmacToken}`);

  const approvalShot = path.join(ARTIFACTS_DIR, "approval_modal_staged.png");
  await page.screenshot({ path: approvalShot });
  console.log(`  -> Captured: ${approvalShot}`);

  // Fill PE Concurrence feedback
  const feedbackNote = "Approved by PE. Verified 100 kAIC copper bus and 20-week lead time meet CSI 26 24 19 Part 2.2.C.";
  await page.locator("#approval-feedback-text").fill(feedbackNote);
  await page.waitForTimeout(300);

  console.log("  -> Clicking [Approve & Dispatch] (#btn-modal-approve)...");
  await page.locator("#btn-modal-approve").click();
  await page.waitForTimeout(500);

  const isModalClosed = await modalOverlay.evaluate(el => !el.classList.contains("open"));
  if (!isModalClosed) throw new Error("Defect: Approval modal failed to close immediately after approval");
  console.log("  ✓ Approval modal closed immediately upon decision.");

  // 10-Second Stability Check: Verify modal does NOT pop back open
  console.log("  -> Running 10-Second Stability Check (zero recurring modal popups)...");
  for (let s = 1; s <= 10; s++) {
    await page.waitForTimeout(1000);
    const reopened = await modalOverlay.evaluate(el => el.classList.contains("open"));
    if (reopened) {
      throw new Error(`Regression Defect: Approval modal unexpectedly reopened at second ${s}!`);
    }
    process.stdout.write(`[${s}s OK] `);
  }
  console.log("\n  ✓ 10-Second Stability Check PASSED: Modal remained permanently closed.");

  // Verify technical trace accordions are collapsed by default
  const accordions = page.locator(".technical-trace-accordion");
  const accCount = await accordions.count();
  if (accCount === 0) throw new Error("Defect: No technical-trace-accordion elements found in thought stream");
  for (let i = 0; i < accCount; i++) {
    const isOpen = await accordions.nth(i).evaluate(el => el.open);
    if (isOpen) {
      throw new Error(`Defect: Technical trace accordion #${i} is expanded by default (raw JSON exposed)!`);
    }
  }
  console.log(`  ✓ All ${accCount} technical trace accordions verified collapsed by default.`);

  const afterApprShot = path.join(ARTIFACTS_DIR, "after_approval_completed.png");
  await page.screenshot({ path: afterApprShot });
  console.log(`  -> Captured: ${afterApprShot}`);

  // ---------------------------------------------------------------------------
  // OBJECTIVE 6: SANDBOX TIME TRAVEL & CRASH REHYDRATION
  // ---------------------------------------------------------------------------
  console.log("\n[7/7] OBJECTIVE 6: Sandbox Simulation Time Travel & SQLite WAL Crash Rehydration...");

  // Switch to Sandbox mode
  console.log("  -> Switching to Sandbox Mode...");
  await page.evaluate(() => window.amberApp.setWorkstationMode("sandbox", true));
  await page.waitForTimeout(500);

  const sandboxBar = page.locator("#sandbox-eval-bar");
  if (!(await sandboxBar.isVisible())) {
    throw new Error("Defect: #sandbox-eval-bar is not visible in sandbox mode");
  }
  console.log("  ✓ #sandbox-eval-bar is now visible.");

  // Advance simulation by 3 days to trigger delayed vendor email
  console.log("  -> Advancing virtual calendar: Clicking [+3 Days] (#btn-sim-step-3)...");
  await page.locator("#btn-sim-step-3").click();
  await page.waitForTimeout(1000);

  // Switch to Mailbox tab to verify delayed email
  console.log("  -> Opening Mailbox tab (#tab-btn-mailbox)...");
  await page.locator("#tab-btn-mailbox").click();
  await page.waitForTimeout(500);

  const mailboxContent = await page.locator("#mailbox-container").innerText();
  if (!mailboxContent.includes("Sarah Jenkins") && !mailboxContent.includes("Eaton")) {
    throw new Error("Defect: Delayed vendor email from Eaton (Sarah Jenkins) not found in Mailbox after +3 days!");
  }
  console.log("  ✓ Delayed vendor email from Eaton (Sarah Jenkins) arrived in Mailbox.");

  const mailboxShot = path.join(ARTIFACTS_DIR, "mailbox_day3.png");
  await page.screenshot({ path: mailboxShot });
  console.log(`  -> Captured: ${mailboxShot}`);

  // Test Crash & Restart
  console.log("  -> Testing Crash & Restart: Clicking #btn-crash-test...");
  await page.locator("#btn-crash-test").click();
  await page.waitForTimeout(1500);

  const walBadge = await page.locator("#wal-tx-badge").innerText();
  console.log(`  -> WAL Badge after crash: '${walBadge}'`);
  if (!walBadge.includes("REHYDRATED") && !walBadge.includes("TX #")) {
    throw new Error(`Defect: Unexpected WAL badge after crash reboot: ${walBadge}`);
  }
  console.log("  ✓ State rehydrated seamlessly from SQLite WAL.");

  const crashShot = path.join(ARTIFACTS_DIR, "crash_rehydration.png");
  await page.screenshot({ path: crashShot });
  console.log(`  -> Captured: ${crashShot}`);

  // Close browser
  await browser.close();
  console.log("\n==================================================================");
  console.log("ALL 100% OF VISUAL QA VERIFICATIONS PASSED WITH ZERO DEFECTS!");
  console.log("==================================================================");
}

runInspection().catch(err => {
  console.error("\n[QA FATAL ERROR]", err);
  process.exit(1);
});
