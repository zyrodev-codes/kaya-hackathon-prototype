/**
 * Amber Computer — Mission Control Web Application
 * Track 01: Amber General Intelligence
 * 
 * High-performance vanilla ES6 module orchestrating:
 * - Real-time WebSocket event streaming with HTTP polling fallback
 * - Long-horizon Execution DAG state machine
 * - Transparent agent thought streams and tool invocation traces
 * - Interactive multi-format artifact workbench (Specs, Submittals, Bids, CPM Gantt, Mailbox)
 * - Strict Human Approval Gate with digital HMAC tokens and payload diffs
 * - Multi-day simulation time-stepper (+1d, +3d, +7d)
 * - Instant crash rehydration from SQLite WAL ledger
 * - Interactive grounded source citation navigation
 */

// ============================================================================
// 1. Benchmark & Domain State Data
// ============================================================================

// No scripted project data lives in this file: every panel is filled from the API.

// ============================================================================
// 2. Application State Store
// ============================================================================

class WorkstationStore {
  constructor() {
    this.currentProject = "—";
    this.virtualDay = 0;
    this.virtualDate = new Date("2027-02-01T08:00:00Z");
    this.activeScenario = "procure";
    this.activeJobId = null;          // set when a job is started
    this.job = null;                 // GET /api/v1/jobs/{id}
    this.stepOutputs = {};           // step_id -> GET /api/v1/jobs/{id}/steps/{step_id}
    this.lastJournalSeq = 0;
    this.llmCalls = [];
    this.usage = null;
    this.journal = null;
    this.projectId = null;
    this.projects = [];
    this.docs = [];
    this.sourceRefs = [];
    this.messages = [];
    this.escalations = [];
    this.schedule = null;
    this.confidenceScore = null;      // set from the job / approval card; null shows "—"
    this.scheduleFloatDays = null;
    this.tokensConsumed = 0;
    this.runCostUSD = 0;
    this.activeFilter = "all";
    this.autoScroll = true;

    // Active collections
    this.submittals = [];
    this.mailbox = [];
    this.cpmActivities = [];
    this.auditLedger = [];

    // Current DAG Steps
    this.dagSteps = [];

    // Stream entries
    this.streamEntries = [];

    // Pending Tier 3 Approval Gate
    this.stagedApproval = { id: null, humanCode: null, isStaged: false, card: null };   // filled from the server

    // Track handled approvals to prevent duplicate gate triggers
    this.handledApprovalIds = new Set();
  }


}

const store = new WorkstationStore();

// ============================================================================
// 3. UI Controller & DOM Binding
// ============================================================================

class AmberMissionControlUI {
  constructor() {
    this.dom = {
      // Header
      simDayBadge: document.getElementById("sim-day-badge"),
      simVirtualDate: document.getElementById("sim-virtual-date"),
      btnSimReset: document.getElementById("btn-sim-reset"),
      btnSimStep1: document.getElementById("btn-sim-step-1"),
      btnSimStep3: document.getElementById("btn-sim-step-3"),
      btnSimStep7: document.getElementById("btn-sim-step-7"),
      btnCrashTest: document.getElementById("btn-crash-test"),
      btnSopToggle: document.getElementById("btn-sop-toggle") || document.getElementById("btn-guide-toggle"),
      btnGuideToggle: document.getElementById("btn-sop-toggle") || document.getElementById("btn-guide-toggle"),
      btnGuideClose: document.getElementById("btn-guide-close"),
      testingGuideBanner: document.getElementById("testing-guide-banner"),
      btnMcpConnect: document.getElementById("btn-mcp-connect"),
      btnMcpClose: document.getElementById("btn-mcp-close"),
      mcpModalOverlay: document.getElementById("mcp-modal-overlay"),
      mcpHttpUrl: document.getElementById("mcp-http-url"),
      mcpSseUrl: document.getElementById("mcp-sse-url"),
      mcpSnippetHttp: document.getElementById("mcp-snippet-http"),
      mcpSnippetSse: document.getElementById("mcp-snippet-sse"),
      mcpTabHttp: document.getElementById("mcp-tab-http"),
      mcpTabSse: document.getElementById("mcp-tab-sse"),
      btnCopyMcpHttp: document.getElementById("btn-copy-mcp-http"),
      btnCopyMcpSse: document.getElementById("btn-copy-mcp-sse"),
      btnCopyMcpSnippet: document.getElementById("btn-copy-mcp-snippet"),
      btnTestMcpLive: document.getElementById("btn-test-mcp-live"),
      mcpLiveStatus: document.getElementById("mcp-live-status"),
      confidenceFill: document.getElementById("confidence-meter-fill"),
      confidenceScore: document.getElementById("confidence-score-val"),
      scheduleRiskBadge: document.getElementById("schedule-risk-badge"),
      scheduleRiskText: document.getElementById("schedule-risk-text"),
      btnThemeToggle: document.getElementById("btn-theme-toggle"),
      btnHeaderModeToggle: document.getElementById("btn-header-mode-toggle"),
      btnFooterModeToggle: document.getElementById("btn-footer-mode-toggle"),
      headerModeText: document.getElementById("header-mode-text"),
      footerModeText: document.getElementById("footer-mode-text"),
      sandboxEvalBar: document.getElementById("sandbox-eval-bar"),
      prodSystemTime: document.getElementById("prod-system-time"),

      // Command Ribbon
      btnScenarioSubmittals: document.getElementById("btn-scenario-submittals"),
      btnScenarioProcure: document.getElementById("btn-scenario-procure"),
      btnScenarioAudit: document.getElementById("btn-scenario-audit"),
      promptForm: document.getElementById("prompt-form"),
      promptInput: document.getElementById("prompt-input"),
      btnRunPrompt: document.getElementById("btn-run-prompt"),
      btnStagedApprovalBanner: document.getElementById("btn-staged-approval-banner"),

      // Left Pane
      dagProgressBadge: document.getElementById("dag-progress-badge"),
      dagOverallStatus: document.getElementById("dag-overall-status"),
      dagTimeEst: document.getElementById("dag-time-est"),
      dagStepsList: document.getElementById("dag-steps-list"),

      // Center Pane
      streamEntriesList: document.getElementById("stream-entries-list"),
      filterButtons: document.querySelectorAll("#specialist-filter-group .filter-btn"),
      chkAutoScroll: document.getElementById("chk-autoscroll"),
      btnClearStream: document.getElementById("btn-clear-stream"),
      btnJumpLatest: document.getElementById("btn-jump-latest"),

      // Right Pane
      workbenchTabButtons: document.querySelectorAll(".workbench-tab-btn"),
      workbenchTabPanels: document.querySelectorAll(".workbench-tab-content"),
      activeArtifactBadge: document.getElementById("active-artifact-badge"),
      submittalSearch: document.getElementById("submittal-search"),
      submittalStatusChips: document.querySelectorAll(".status-chip-btn"),
      submittalsTableBody: document.getElementById("submittals-table-body"),
      specViewerCard: document.getElementById("spec-viewer-card"),
      bidMatrixContainer: document.getElementById("bid-matrix-container"),
      cpmGanttWrapper: document.getElementById("cpm-gantt-wrapper"),
      mailboxContainer: document.getElementById("mailbox-container"),
      tabCountSubmittals: document.getElementById("tab-count-submittals"),
      tabCountMailbox: document.getElementById("tab-count-mailbox"),
      tabBadgeCpm: document.getElementById("tab-badge-cpm"),

      // Human Approval Modal
      modalOverlay: document.getElementById("approval-modal-overlay"),
      btnModalClose: document.getElementById("btn-modal-close"),
      btnModalApprove: document.getElementById("btn-modal-approve"),
      btnModalReject: document.getElementById("btn-modal-reject"),
      modalActionSummary: document.getElementById("modal-action-summary"),
      modalPoValue: document.getElementById("modal-po-value"),
      modalVariance: document.getElementById("modal-variance"),
      modalFloat: document.getElementById("modal-float"),
      modalHmacToken: document.getElementById("modal-hmac-token"),
      approvalFeedbackText: document.getElementById("approval-feedback-text"),

      // Telemetry & Notifications
      walTxBadge: document.getElementById("ledger-tx-badge") || document.getElementById("wal-tx-badge"),
      wsConnectionStatus: document.getElementById("ws-connection-status"),
      tokenCountBadge: document.getElementById("token-count-badge"),
      costBadge: document.getElementById("cost-badge"),
      toastContainer: document.getElementById("toast-container")
    };

    this.workstationMode = "production"; // "production" | "sandbox"
    this.ws = null;
    this.wsReconnectAttempts = 0;
    this.pollTimer = null;

    let savedApprovals = [];
    try {
      savedApprovals = JSON.parse(localStorage.getItem("amber_handled_approvals") || "[]");
    } catch (_) {}
    this.handledApprovalIds = new Set(Array.isArray(savedApprovals) ? savedApprovals : []);
    this.modalDismissedByUser = false;
  }

  async init() {
    this.bindEvents();
    this.bindSourcePanel();
    await this.initWorkstationMode();
    this.initActiveView();
    this.startClockTicker();
    this.renderAll();
    this.populateInitialThoughtStream();
    await this.loadProjectContext();
    const resumed = await this.restoreActiveJob();
    this.showToast(resumed ? `Back on job ${resumed}.` : "Amber Workstation ready. Start a job to see the agent work.", "success");
  }

  // A reload must not lose the job being watched: its id is kept in this browser and read back from the server
  rememberActiveJob() {
    try {
      if (store.activeJobId) localStorage.setItem("amber_active_job", JSON.stringify({ job_id: store.activeJobId, project_id: store.projectId }));
      else localStorage.removeItem("amber_active_job");
    } catch (_) {}
  }

  async restoreActiveJob() {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem("amber_active_job") || "null"); } catch (_) {}
    if (!saved || !saved.job_id || saved.project_id !== store.projectId) return null;
    let res;
    try {
      res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(saved.job_id)}`, { timeoutMs: 4000 });
    } catch (_) {
      return null;       // the server is unreachable or no longer knows the job: start clean, the saved id stays for the next try
    }
    if (!res || !res.success || !res.data || res.data.job_id !== saved.job_id) {
      try { localStorage.removeItem("amber_active_job"); } catch (_) {}
      return null;
    }
    store.activeJobId = saved.job_id;
    store.stepOutputs = {};
    store.lastJournalSeq = 0;
    store.journal = null;
    store.usage = null;
    this.connectWebSocket(store.activeJobId);
    this.startPolling(store.activeJobId);
    await this.refreshJob();
    return saved.job_id;
  }

  // --------------------------------------------------------------------------
  // Workstation Mode Management (Production vs Evaluation Sandbox)
  // --------------------------------------------------------------------------
  async initWorkstationMode() {
    let querySandbox = false;
    let queryProd = false;
    try {
      const urlParams = new URLSearchParams(window.location.search);
      querySandbox = urlParams.get("sandbox") === "true" ||
                     urlParams.get("mode") === "eval" ||
                     urlParams.get("mode") === "sandbox";
      queryProd = urlParams.get("mode") === "prod" ||
                  urlParams.get("mode") === "production";
    } catch (_) {}

    let savedMode = null;
    try {
      savedMode = localStorage.getItem("amber_workstation_mode");
    } catch (_) {}

    let serverEnableDevTools = false;
    try {
      const res = await this.apiFetch("/api/v1/config", { timeoutMs: 2500 });
      if (res && res.data) {
        serverEnableDevTools = Boolean(res.data.enable_dev_tools);
      }
    } catch (_) {
      // Offline or standalone fallback
    }

    let resolvedMode = "production";
    if (queryProd) {
      resolvedMode = "production";
    } else if (querySandbox || serverEnableDevTools) {
      resolvedMode = "sandbox";
    } else if (savedMode === "sandbox") {
      resolvedMode = "sandbox";
    } else {
      resolvedMode = "production";
    }

    this.setWorkstationMode(resolvedMode, false);
  }

  setWorkstationMode(mode, notify = true) {
    this.workstationMode = mode;
    try {
      localStorage.setItem("amber_workstation_mode", mode);
    } catch (_) {}

    const isSandbox = (mode === "sandbox");
    if (document.body) {
      document.body.classList.toggle("sandbox-mode", isSandbox);
      document.body.classList.toggle("production-mode", !isSandbox);
    }

    const prodSvg = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect width="16" height="20" x="4" y="2" rx="2" ry="2"/><path d="M9 22v-4h6v4"/><path d="M8 6h.01"/><path d="M16 6h.01"/><path d="M8 10h.01"/><path d="M16 10h.01"/><path d="M8 14h.01"/><path d="M16 14h.01"/></svg>`;
    const sandboxSvg = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10 2v7.31"/><path d="M14 9.3V1.99"/><path d="M8.5 2h7"/><path d="M14 9.3a6.5 6.5 0 1 1-4 0"/></svg>`;

    const headerIcon = document.getElementById("header-mode-icon");
    if (headerIcon) {
      headerIcon.innerHTML = isSandbox ? sandboxSvg : prodSvg;
    }
    const footerIcon = document.getElementById("footer-mode-icon");
    if (footerIcon) {
      footerIcon.innerHTML = isSandbox ? sandboxSvg : prodSvg;
    }

    if (this.dom.headerModeText) {
      this.dom.headerModeText.textContent = isSandbox ? "Sandbox" : "Production";
    }
    if (this.dom.footerModeText) {
      this.dom.footerModeText.textContent = isSandbox ? "Evaluation Sandbox" : "Production Mode";
    }
    if (this.dom.btnHeaderModeToggle) {
      this.dom.btnHeaderModeToggle.classList.toggle("sandbox-active", isSandbox);
      this.dom.btnHeaderModeToggle.title = isSandbox
        ? "Evaluation Sandbox Active: Dev tools & time-travel enabled. Click to switch to Production Mode."
        : "Production Mode Active: Dev tools hidden. Click to enable Evaluation Sandbox.";
    }
    if (this.dom.btnFooterModeToggle) {
      this.dom.btnFooterModeToggle.classList.toggle("sandbox-active", isSandbox);
      this.dom.btnFooterModeToggle.title = isSandbox
        ? "Evaluation Sandbox Active. Click to switch to Production Mode."
        : "Production Mode Active. Click to enable Evaluation Sandbox.";
    }

    if (!isSandbox && this.activeView === "sandbox") this.switchView("workspace");

    if (notify) {
      if (isSandbox) {
        this.showToast("Evaluation Sandbox Activated: Crash Test & Time Steppers enabled", "info");
      } else {
        this.showToast("Production Mode Activated: Enterprise clean view (Dev tools hidden)", "success");
      }
    }
  }

  toggleWorkstationMode() {
    const nextMode = (this.workstationMode === "sandbox") ? "production" : "sandbox";
    this.setWorkstationMode(nextMode, true);
  }

  switchView(viewName) {
    const validViews = ["workspace", "documents", "audit", "sandbox"];
    if (!validViews.includes(viewName)) return;
    // the Sandbox page holds the crash button, which kills the real server: it exists only in sandbox mode
    if (viewName === "sandbox" && this.workstationMode !== "sandbox") viewName = "workspace";

    this.activeView = viewName;
    const appRoot = document.getElementById("app-root");
    if (appRoot) {
      appRoot.setAttribute("data-active-view", viewName);
    }

    // Update navigation tab states
    document.querySelectorAll(".view-nav-btn").forEach(btn => {
      const isActive = (btn.getAttribute("data-view-target") === viewName);
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
    });

    // Toggle DOM panels
    const views = {
      workspace: document.getElementById("view-workspace"),
      documents: document.getElementById("view-documents"),
      audit: document.getElementById("view-audit"),
      sandbox: document.getElementById("view-sandbox")
    };

    Object.entries(views).forEach(([vKey, el]) => {
      if (el) {
        const isCurrent = (vKey === viewName);
        el.classList.toggle("active-view", isCurrent);
        el.style.display = isCurrent ? "flex" : "none";
      }
    });

    // Refresh view data when activated
    if (viewName === "documents") {
      this.renderFullDocumentsView();
    } else if (viewName === "audit") {
      this.renderFullAuditView();
    } else if (viewName === "sandbox") {
      this.renderFullSandboxView();
    }

    try {
      localStorage.setItem("amber_active_view", viewName);
    } catch (_) {}
  }

  initActiveView() {
    let savedView = "workspace";
    try {
      savedView = localStorage.getItem("amber_active_view") || "workspace";
    } catch (_) {}
    this.switchView(savedView);
  }

  switchFullDocTab(targetTab) {
    document.querySelectorAll(".full-doc-tab-btn").forEach(btn => {
      const isActive = (btn.dataset.docTarget === targetTab);
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
    });
    if (targetTab === "sources") this.renderDocumentsBrowser();
    const panels = {
      sources: document.getElementById("full-panel-sources"),
      submittals: document.getElementById("full-panel-submittals"),
      spec: document.getElementById("full-panel-spec"),
      bids: document.getElementById("full-panel-bids"),
      cpm: document.getElementById("full-panel-cpm"),
      mailbox: document.getElementById("full-panel-mailbox")
    };
    Object.entries(panels).forEach(([key, el]) => {
      if (el) {
        const isCurrent = (key === targetTab);
        el.classList.toggle("active", isCurrent);
        el.style.display = isCurrent ? "flex" : "none";
      }
    });
  }

  renderFullDocumentsView() {
    this.renderSubmittalsTable();
    this.renderSpecViewer();
    this.renderBidMatrix();
    this.renderCpmGantt();
    this.renderMailbox();
  }

  renderFullAuditView() {
    this.renderAuditLedger();
  }

  renderFullSandboxView() {
    this.updateVirtualDateDisplay();
  }

  startClockTicker() {
    const updateClock = () => {
      if (!this.dom.prodSystemTime) return;
      const now = new Date();
      const dateStr = now.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
      const timeStr = now.toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit", timeZoneName: "short" });  // the computer's own time zone
      this.dom.prodSystemTime.textContent = `${dateStr} • ${timeStr}`;
    };
    updateClock();
    setInterval(updateClock, 30000);
  }

  // --------------------------------------------------------------------------
  // Event Listeners
  // --------------------------------------------------------------------------
  bindEvents() {
    // Theme Toggle
    this.dom.btnThemeToggle.addEventListener("click", () => this.toggleTheme());

    // Workstation Mode Toggles (Header & Footer)
    if (this.dom.btnHeaderModeToggle) {
      this.dom.btnHeaderModeToggle.addEventListener("click", () => this.toggleWorkstationMode());
    }
    if (this.dom.btnFooterModeToggle) {
      this.dom.btnFooterModeToggle.addEventListener("click", () => this.toggleWorkstationMode());
    }

    // Simulation Steppers (Double-submit protected)
    if (this.dom.btnSimReset) this.dom.btnSimReset.addEventListener("click", () => this.advanceSimulation(0, true));
    if (this.dom.btnSimStep1) this.dom.btnSimStep1.addEventListener("click", () => this.advanceSimulation(1));
    if (this.dom.btnSimStep3) this.dom.btnSimStep3.addEventListener("click", () => this.advanceSimulation(3));
    if (this.dom.btnSimStep7) this.dom.btnSimStep7.addEventListener("click", () => this.advanceSimulation(7));

    // Crash Test Button (Double-submit protected)
    if (this.dom.btnCrashTest) this.dom.btnCrashTest.addEventListener("click", () => this.simulateCrashAndRestart());
    const btnInject = document.getElementById("btn-inject-failure");
    if (btnInject) btnInject.addEventListener("click", () => this.injectToolFailure());

    // Quick Workflow Launchers & Prompt Submissions (Double-submit protected)
    if (this.dom.btnScenarioSubmittals) {
      this.dom.btnScenarioSubmittals.addEventListener("click", () => {
        this.dom.btnScenarioSubmittals.classList.add("active");
        if (this.dom.btnScenarioProcure) this.dom.btnScenarioProcure.classList.remove("active");
        if (this.dom.btnScenarioAudit) this.dom.btnScenarioAudit.classList.remove("active");
        const p = "Audit project submittal register, detect delinquent items >7 days late, and draft chase notices to responsible vendors.";
        this.dom.promptInput.value = p;
        this.runPromptJob(p, "submittals");
      });
    }

    if (this.dom.btnScenarioProcure) {
      this.dom.btnScenarioProcure.addEventListener("click", () => {
        this.dom.btnScenarioProcure.classList.add("active");
        if (this.dom.btnScenarioSubmittals) this.dom.btnScenarioSubmittals.classList.remove("active");
        if (this.dom.btnScenarioAudit) this.dom.btnScenarioAudit.classList.remove("active");
        const p = "Get the 480 V switchgear package for Project Alpha ordered within budget $425k; verify submittals & schedule float impact.";
        this.dom.promptInput.value = p;
        this.runPromptJob(p, "procure");
      });
    }

    if (this.dom.btnScenarioAudit) {
      this.dom.btnScenarioAudit.addEventListener("click", () => {
        this.dom.btnScenarioAudit.classList.add("active");
        if (this.dom.btnScenarioProcure) this.dom.btnScenarioProcure.classList.remove("active");
        if (this.dom.btnScenarioSubmittals) this.dom.btnScenarioSubmittals.classList.remove("active");
        const p = "Cross-examine CSI Division 26 24 19 specifications against vendor shop drawings and report compliance deviations.";
        this.dom.promptInput.value = p;
        this.runPromptJob(p, "procure");
      });
    }

    // Prompt Form Submit
    this.dom.promptForm.addEventListener("submit", (e) => {
      e.preventDefault();
      this.runPromptJob(this.dom.promptInput.value);
    });

    // Specialist Stream Filter Buttons
    this.dom.filterButtons.forEach(btn => {
      btn.addEventListener("click", () => {
        this.dom.filterButtons.forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        store.activeFilter = btn.dataset.filter;
        this.filterThoughtStream();
      });
    });

    // Auto-scroll toggle & Jump to latest
    this.dom.chkAutoScroll.addEventListener("change", (e) => {
      store.autoScroll = e.target.checked;
    });
    this.dom.btnJumpLatest.addEventListener("click", () => {
      this.dom.streamEntriesList.scrollTop = this.dom.streamEntriesList.scrollHeight;
    });
    this.dom.btnClearStream.addEventListener("click", () => {
      store.streamEntries = [];
      this.dom.streamEntriesList.innerHTML = `<div style="text-align:center; padding:24px; color:var(--text-muted); font-size:11px;">Stream cleared. Ready for next agent trace.</div>`;
    });

    // Right Pane Tab Navigation
    this.dom.workbenchTabButtons.forEach(btn => {
      btn.addEventListener("click", () => {
        const tabId = btn.dataset.tab;
        this.activateTab(tabId);
      });
    });

    // Submittal Search & Status Filter
    this.dom.submittalSearch.addEventListener("input", () => {
      const full = document.getElementById("full-submittal-search");
      if (full) full.value = this.dom.submittalSearch.value;
      this.renderSubmittalsTable();
    });
    this.dom.submittalStatusChips.forEach(chip => {
      chip.addEventListener("click", () => {
        // the Workbench and the Documents page each have a row of filter buttons; both rows show the same choice
        this.dom.submittalStatusChips.forEach(c => c.classList.toggle("active", c.dataset.status === chip.dataset.status));
        this.renderSubmittalsTable();
      });
    });

    // Multi-View Navigation Switcher (Workspace, Documents, Audit, Sandbox)
    document.querySelectorAll(".view-nav-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const viewTarget = btn.dataset.viewTarget;
        if (viewTarget) this.switchView(viewTarget);
      });
    });

    // View 2: Full Document Sub-Tabs
    document.querySelectorAll(".full-doc-tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.docTarget;
        if (target) this.switchFullDocTab(target);
      });
    });

    // View 2: Full Submittal Search
    const fullSubSearch = document.getElementById("full-submittal-search");
    if (fullSubSearch) {
      fullSubSearch.addEventListener("input", () => {
        this.dom.submittalSearch.value = fullSubSearch.value;
        this.renderSubmittalsTable();
      });
    }

    // View 3: Copy Audit Log Button
    const btnCopyAudit = document.getElementById("btn-copy-audit-log");
    if (btnCopyAudit) {
      btnCopyAudit.addEventListener("click", () => {
        navigator.clipboard.writeText(JSON.stringify(store.auditLedger, null, 2))
          .then(() => this.showToast("Full audit ledger JSON copied to clipboard", "success"))
          .catch(() => this.showToast("Audit ledger exported", "info"));
      });
    }

    // View 4: Sandbox View Controls
    const btnSimResetV4 = document.getElementById("btn-sim-reset-v4");
    if (btnSimResetV4) btnSimResetV4.addEventListener("click", () => this.advanceSimulation(0, true));
    const btnSimStep1V4 = document.getElementById("btn-sim-step-1-v4");
    if (btnSimStep1V4) btnSimStep1V4.addEventListener("click", () => this.advanceSimulation(1));
    const btnSimStep3V4 = document.getElementById("btn-sim-step-3-v4");
    if (btnSimStep3V4) btnSimStep3V4.addEventListener("click", () => this.advanceSimulation(3));
    const btnSimStep7V4 = document.getElementById("btn-sim-step-7-v4");
    if (btnSimStep7V4) btnSimStep7V4.addEventListener("click", () => this.advanceSimulation(7));
    const btnCrashTestV4 = document.getElementById("btn-crash-test-v4");
    if (btnCrashTestV4) btnCrashTestV4.addEventListener("click", () => this.simulateCrashAndRestart());
    const btnSandboxSwitchProd = document.getElementById("btn-sandbox-switch-prod");
    if (btnSandboxSwitchProd) {
      btnSandboxSwitchProd.addEventListener("click", () => {
        this.setWorkstationMode("production", true);
        this.switchView("workspace");
      });
    }

    // Interactive Testing Guide Toggle
    if (this.dom.btnGuideToggle) {
      this.dom.btnGuideToggle.addEventListener("click", () => this.toggleTestingGuide());
    }
    if (this.dom.btnGuideClose) {
      this.dom.btnGuideClose.addEventListener("click", () => this.toggleTestingGuide(false));
    }
    if (this.dom.btnMcpConnect) {
      this.dom.btnMcpConnect.addEventListener("click", () => this.toggleMcpGuide());
    }
    if (this.dom.btnMcpClose) {
      this.dom.btnMcpClose.addEventListener("click", () => this.toggleMcpGuide(false));
    }
    if (this.dom.mcpModalOverlay) {
      this.dom.mcpModalOverlay.addEventListener("click", (e) => {
        if (e.target === this.dom.mcpModalOverlay) this.toggleMcpGuide(false);
      });
    }
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && this.dom.mcpModalOverlay && this.dom.mcpModalOverlay.classList.contains("open")) {
        this.toggleMcpGuide(false);
      }
    });
    if (this.dom.mcpTabHttp) {
      this.dom.mcpTabHttp.addEventListener("click", () => this._switchMcpTab("http"));
    }
    if (this.dom.mcpTabSse) {
      this.dom.mcpTabSse.addEventListener("click", () => this._switchMcpTab("sse"));
    }
    if (this.dom.btnCopyMcpHttp && this.dom.mcpHttpUrl) {
      this.dom.btnCopyMcpHttp.addEventListener("click", () => this.copyMcpText(this.dom.mcpHttpUrl.textContent, "Streamable HTTP MCP URL"));
    }
    if (this.dom.btnCopyMcpSse && this.dom.mcpSseUrl) {
      this.dom.btnCopyMcpSse.addEventListener("click", () => this.copyMcpText(this.dom.mcpSseUrl.textContent, "SSE MCP URL"));
    }
    if (this.dom.btnCopyMcpSnippet) {
      this.dom.btnCopyMcpSnippet.addEventListener("click", () => {
        const useSse = this.dom.mcpTabSse && this.dom.mcpTabSse.classList.contains("active");
        const el = useSse ? this.dom.mcpSnippetSse : this.dom.mcpSnippetHttp;
        if (el) this.copyMcpText(el.textContent, useSse ? "Claude Desktop config" : "Remote MCP config");
      });
    }
    if (this.dom.btnTestMcpLive) {
      this.dom.btnTestMcpLive.addEventListener("click", () => this.testLiveMcpConnection());
    }

    // Staged Approval Pulsing Banner Trigger
    if (this.dom.btnStagedApprovalBanner) {
      this.dom.btnStagedApprovalBanner.addEventListener("click", () => {
        this.openApprovalGateModal();
      });
    }

    window.addEventListener("keydown", (e) => {
      // Multi-View Shortcuts
      if (e.altKey) {
        if (e.key === "1") {
          e.preventDefault();
          this.switchView("workspace");
        } else if (e.key === "2") {
          e.preventDefault();
          this.switchView("documents");
        } else if (e.key === "3") {
          e.preventDefault();
          this.switchView("audit");
        } else if (e.key === "4") {
          e.preventDefault();
          this.switchView("sandbox");
        } else if (e.key === "l" || e.key === "L") {
          e.preventDefault();
          this.switchView(this.activeView === "audit" ? "workspace" : "audit");
        }
      }
      // Ctrl+Enter for Approval Modal
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        if (this.dom.modalOverlay.classList.contains("open")) {
          e.preventDefault();
          this.dom.btnModalApprove.click();
        }
      }
      // Escape closes modal cleanly and suppresses automatic polling popups
      if (e.key === "Escape" && this.dom.modalOverlay.classList.contains("open")) {
        this.dismissApprovalModalByUser();
      }
    });

    // Modal Action Buttons
    this.dom.btnModalClose.addEventListener("click", () => {
      this.dismissApprovalModalByUser();
    });
    this.dom.btnModalReject.addEventListener("click", () => {
      this.handleApprovalDecision(false);
    });
    this.dom.btnModalApprove.addEventListener("click", () => {
      this.handleApprovalDecision(true);
    });
  }

  // --------------------------------------------------------------------------
  // Anti-Slop Double-Submit Protection & Async Button Lock
  // --------------------------------------------------------------------------
  async withButtonLock(buttons, asyncFn) {
    const btnList = (Array.isArray(buttons) ? buttons : [buttons]).filter(Boolean);
    if (btnList.some(b => b.disabled)) {
      return; // Debounce: Already in-flight
    }
    btnList.forEach(b => {
      b.disabled = true;
      b.classList.add("opacity-50", "cursor-not-allowed");
    });
    try {
      return await asyncFn();
    } finally {
      btnList.forEach(b => {
        b.disabled = false;
        b.classList.remove("opacity-50", "cursor-not-allowed");
      });
    }
  }

  // --------------------------------------------------------------------------
  // Live REST API Client Helper
  // --------------------------------------------------------------------------
  async apiFetch(endpoint, options = {}) {
    const protocol = window.location.protocol.startsWith("http") ? window.location.protocol : "http:";
    const host = window.location.host || "localhost:8000";
    const baseUrl = `${protocol}//${host}`;
    const url = `${baseUrl}${endpoint.startsWith('/') ? endpoint : '/' + endpoint}`;

    const headers = {
      "Content-Type": "application/json",
      ...(options.headers || {})
    };

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), options.timeoutMs || 8000);

    try {
      const res = await fetch(url, {
        ...options,
        headers,
        signal: controller.signal
      });
      clearTimeout(timeout);
      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const body = await res.json();
          detail = body?.error?.detail || body?.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      return await res.json();
    } catch (err) {
      clearTimeout(timeout);
      throw err;
    }
  }

  // --------------------------------------------------------------------------
  // WebSocket Connection & Real-Time Sync
  // --------------------------------------------------------------------------
  connectWebSocket(targetJobId) {
    if (this.ws) {
      try {
        this.ws.close();
      } catch (_) {}
      this.ws = null;
    }
    const jobId = targetJobId || store.activeJobId;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.host || "localhost:8000";
    const wsUrl = `${protocol}//${host}/api/v1/ws/${jobId}`;

    try {
      this.ws = new WebSocket(wsUrl);

      this.ws.onopen = () => {
        this.wsReconnectAttempts = 0;
        this.dom.wsConnectionStatus.innerHTML = "STREAM: CONNECTED (Active)";
        this.dom.wsConnectionStatus.style.color = "var(--success-text)";
        this.ws.send(JSON.stringify({ action: "SUBSCRIBE", job_id: jobId }));
      };

      this.ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          this.handleServerEvent(msg);
        } catch (err) {
          console.warn("WebSocket message parse error:", err);
        }
      };

      this.ws.onclose = () => {
        this.dom.wsConnectionStatus.innerHTML = "WS: STANDALONE ENGINE (Auto-reconnecting)";
        this.dom.wsConnectionStatus.style.color = "var(--amber-primary)";
        this.scheduleWsReconnect(jobId);
      };

      this.ws.onerror = () => {
        this.dom.wsConnectionStatus.innerHTML = "WS: STANDALONE FALLBACK ACTIVE";
        this.dom.wsConnectionStatus.style.color = "var(--text-muted)";
      };
    } catch (e) {
      this.dom.wsConnectionStatus.innerHTML = "WS: STANDALONE FALLBACK ACTIVE";
      this.dom.wsConnectionStatus.style.color = "var(--text-muted)";
    }
  }

  scheduleWsReconnect(jobId) {
    if (this.wsReconnectAttempts < 5) {
      this.wsReconnectAttempts++;
      setTimeout(() => this.connectWebSocket(jobId || store.activeJobId), 3000 * this.wsReconnectAttempts);
    }
  }

  startPolling(jobId) {
    this.stopPolling();
    const targetJobId = jobId || store.activeJobId;
    this.refreshJob();
    this.pollTimer = setInterval(async () => {
      try {
        const job = await this.refreshJob();
        if (!job) return;
        if (job.status === "COMPLETED" || job.status === "FAILED" || job.status === "CANCELLED") {
          this.stopPolling();
        }
        if (job.status === "WAITING_FOR_APPROVAL" && !this.modalDismissedByUser) {
          const pendingRes = await this.apiFetch(`/api/v1/jobs/${targetJobId}/approvals/pending`, { timeoutMs: 2500 });
          const p = pendingRes && pendingRes.success ? pendingRes.data : null;
          if (p && !this.handledApprovalIds.has(p.approval_id) && !this.dom.modalOverlay.classList.contains("open")) {
            this.openApprovalGateModal();
          }
        }
      } catch (_) {}
    }, 4000);
  }

  // --------------------------------------------------------------------------
  // The live job: everything below is read from the server
  // --------------------------------------------------------------------------
  stepStatusForUi(status) {
    const map = { COMPLETED: "completed", RUNNING: "running", WAITING_APPROVAL: "waiting-approval", WAITING_HUMAN: "waiting-approval", FAILED: "failed", SKIPPED: "skipped" };
    return map[status] || "pending";
  }

  async refreshJob() {
    if (!store.activeJobId) return null;
    const jobId = store.activeJobId;
    let res;
    try {
      res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}`, { timeoutMs: 4000 });
    } catch (err) {
      return null;
    }
    if (!res || !res.success || !res.data || jobId !== store.activeJobId) return null;
    const job = res.data;
    store.job = job;
    if (job.virtual_clock_date) {
      store.virtualDate = new Date(job.virtual_clock_date);
    }
    store.tokensConsumed = job.total_tokens_consumed || 0;
    store.runCostUSD = job.total_cost_usd || 0;
    store.dagSteps = (job.steps || []).map(st => ({
      id: st.step_id,
      title: st.title,
      specialist: st.assigned_specialist || "conductor",
      tier: st.tier || 1,
      status: this.stepStatusForUi(st.status),
      rawStatus: st.status,
      duration: st.duration_ms != null ? (st.duration_ms / 1000).toFixed(1) + "s" : "",
      desc: st.summary || st.description || "",
      tool: st.tool_name,
      confidence: st.confidence_score
    }));
    const scored = (job.steps || []).filter(st => typeof st.confidence_score === "number" && st.status === "COMPLETED");
    store.confidenceScore = scored.length ? Math.round(100 * Math.min(...scored.map(st => st.confidence_score))) : null;
    // outputs of the steps the panels need (read once a step is completed)
    for (const st of job.steps || []) {
      if (st.status === "COMPLETED" && ["level_bids", "spec_audit", "forecast_schedule", "select_vendor", "search_documents", "report"].includes(st.tool_name) && !store.stepOutputs[st.step_id]) {
        try {
          const d = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/steps/${encodeURIComponent(st.step_id)}`, { timeoutMs: 6000 });
          if (d && d.success) store.stepOutputs[st.step_id] = d.data;
        } catch (_) {}
      }
    }
    const award = Object.values(store.stepOutputs).find(o => o.tool_name === "select_vendor");
    if (award && award.output && typeof award.output.projected_float_days === "number") store.scheduleFloatDays = award.output.projected_float_days;
    try {
      const esc = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/escalations?status=OPEN`, { timeoutMs: 4000 });
      store.escalations = esc && esc.success ? esc.data : [];
    } catch (_) { store.escalations = []; }
    try {
      const u = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/usage`, { timeoutMs: 4000 });
      store.usage = u && u.success ? u.data : null;
    } catch (_) { store.usage = null; }
    await this.refreshJournal(jobId);
    await this.loadMessages();
    this.renderAll();
    return job;
  }

  async refreshJournal(jobId) {
    let res;
    try {
      res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/journal`, { timeoutMs: 6000 });
    } catch (_) { return; }
    if (!res || !res.success || !res.data || jobId !== store.activeJobId) return;
    const entries = res.data.entries || [];
    store.llmCalls = res.data.llm_calls || [];
    store.journal = res.data;
    store.flaggedMessages = new Set(entries.filter(en => en.event === "SUSPECTED_PROMPT_INJECTION").map(en => en.data && en.data.event_id).filter(Boolean));
    store.auditLedger = entries.map(e => ({
      timestamp: (e.timestamp || "").slice(11, 19),
      type: e.event,
      key: e.step_id || e.actor_id || "",
      status: e.event === "SUSPECTED_PROMPT_INJECTION" ? "FLAGGED" : "COMMITTED",
      payload: e.summary || ""
    }));
    for (const e of entries) {
      if (e.seq > store.lastJournalSeq) {
        store.lastJournalSeq = e.seq;
        const flagged = e.event === "SUSPECTED_PROMPT_INJECTION";
        this.addThoughtCard({
          time: (e.timestamp || "").slice(11, 19),
          agent: "conductor",
          agentLabel: flagged ? "SECURITY" : (e.actor_id || "Conductor"),
          thought: `<strong>${this.escapeHtml(e.event)}</strong>${e.step_id ? " · " + this.escapeHtml(e.step_id) : ""}${e.summary ? ": " + this.escapeHtml(e.summary) : ""}`,
          tool: null,
          citations: []
        });
      }
    }
  }

  journalGroup(event) {
    if (/^(PLAN_|JOB_|REPLAN)/.test(event)) return "plan";
    if (/^(STEP_|ACTION_)/.test(event)) return "steps";
    if (/^APPROVAL_/.test(event)) return "approvals";
    if (/^(EVENT_|SUSPECTED_)/.test(event)) return "events";
    if (/^ESCALATION_/.test(event)) return "questions";
    return "faults";
  }

  renderJournal() {
    const host = document.getElementById("journal-timeline");
    if (!host) return;
    const j = store.journal;
    const md = document.getElementById("btn-journal-md");
    const js = document.getElementById("btn-journal-json");
    if (md && js) {
      const base = store.activeJobId ? `/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/journal/export` : "#";
      md.href = store.activeJobId ? `${base}?format=md` : "#";
      js.href = store.activeJobId ? `${base}?format=json` : "#";
    }
    if (!j) { host.textContent = "Run a job to see its journal."; return; }
    const e = t => this.escapeHtml(t == null ? "" : t);
    const filter = this.journalFilter || "all";
    const labels = { all: "All", plan: "Plan", steps: "Steps", approvals: "Approvals", events: "Events", questions: "Questions", faults: "Crashes, duplicates, faults" };
    const bySpec = {};
    for (const c of j.specialist_calls || []) bySpec[c.step_id] = c;
    const llmByStep = {};
    for (const c of j.llm_calls || []) (llmByStep[c.step_id] = llmByStep[c.step_id] || []).push(c);
    const rows = (j.entries || []).filter(en => filter === "all" || this.journalGroup(en.event) === filter).map(en => {
      const spec = en.event === "STEP_COMPLETED" || en.event === "STEP_FAILED" ? bySpec[en.step_id] : null;
      const llm = en.event === "STEP_COMPLETED" ? (llmByStep[en.step_id] || []) : [];
      const detail = spec ? ` · ${e(spec.specialist)}/${e(spec.tool)}${spec.confidence != null ? " · confidence " + Math.round(spec.confidence * 100) + "%" : ""} · ${e(spec.duration_ms)} ms${spec.citations ? " · " + spec.citations + " citations" : ""}${llm.length ? " · " + llm.map(c => `${e(c.provider)}/${e(c.model)} ${c.input_tokens}+${c.output_tokens} tok $${(c.cost_usd_billed ?? 0).toFixed(4)}`).join(", ") : ""}` : "";
      const colour = this.journalGroup(en.event) === "faults" || en.event === "SUSPECTED_PROMPT_INJECTION" || /FAILED|REJECTED|INVALIDATED/.test(en.event) ? "var(--risk-text)" : "var(--text-primary)";
      return `<div style="display:flex; gap:8px; padding:4px 0; border-bottom:1px solid var(--border-color, #2a3344);">
        <span class="mono" style="min-width:64px; color:var(--text-muted);">${e((en.timestamp || "").slice(11, 19))}</span>
        <span class="mono" style="min-width:56px; color:var(--text-muted);">${e((en.virtual_date || "").slice(0, 10))}</span>
        <strong style="min-width:190px; color:${colour};">${e(en.event)}</strong>
        <span>${en.step_id ? `<code>${e(en.step_id)}</code> ` : ""}${e(en.summary)}${detail}</span></div>`;
    }).join("");
    host.innerHTML = `<div style="margin-bottom:6px;">${Object.entries(labels).map(([k, v]) => `<button type="button" class="filter-btn journal-filter ${k === filter ? "active" : ""}" data-filter="${k}">${e(v)}</button>`).join(" ")}
      <span style="color:var(--text-muted); margin-left:8px;">${j.totals.entries} rows · ${j.totals.specialist_calls} specialist calls (${j.totals.failed_calls} failed) · ${j.totals.llm_calls} model calls</span></div>${rows || "<div>No rows in this group.</div>"}`;
    host.querySelectorAll(".journal-filter").forEach(b => b.addEventListener("click", () => { this.journalFilter = b.dataset.filter; this.renderJournal(); }));
  }

  renderFooter() {
    const el = document.getElementById("run-footer");
    if (!el) return;
    const u = store.usage;
    if (!store.job || !u) { el.textContent = "No job yet."; return; }
    if (!u.llm_used) { el.textContent = `Job ${store.job.job_id}: ${u.statement}`; return; }
    const roles = Object.entries(u.models_by_role).map(([r, m]) => `${r}: ${m.join(", ")}`).join(" · ");
    el.textContent = `${u.providers.join(", ")} · ${roles} · ${u.calls} call(s)${u.failed_calls ? " (" + u.failed_calls + " failed)" : ""} · ${u.input_tokens} in / ${u.output_tokens} out tokens · ${(u.latency_ms_total / 1000).toFixed(1)} s total, ${u.latency_ms_p50 ?? "—"} ms median · billed $${(u.cost_usd_billed ?? 0).toFixed(4)} (list price $${(u.cost_usd_list_price ?? 0).toFixed(4)}) · ${u.cache_hits} cache hit(s)`;
  }

  async loadProjects() {
    try {
      const res = await this.apiFetch("/api/v1/projects", { timeoutMs: 6000 });
      store.projects = res.data || [];
    } catch (err) {
      this.showToast(`Could not list the projects: ${err.message || err}`, "danger");
      return;
    }
    if (!store.projectId && store.projects.length) store.projectId = (store.projects.find(p => p.project_id === "project-alpha") || store.projects[0]).project_id;
    const sel = document.getElementById("project-select");
    if (sel) {
      sel.innerHTML = store.projects.map(p => `<option value="${this.escapeHtml(p.project_id)}"${p.project_id === store.projectId ? " selected" : ""}>${this.escapeHtml(p.project_name)}</option>`).join("");
      if (!sel.dataset.bound) {
        sel.dataset.bound = "1";
        sel.addEventListener("change", async () => {
          this.stopPolling();
          store.projectId = sel.value;
          store.activeJobId = null; store.job = null; store.stepOutputs = {}; store.dagSteps = []; store.journal = null; store.usage = null;
          store.escalations = []; store.lastJournalSeq = 0; store.auditLedger = [];
          this.rememberActiveJob();
          this.populateInitialThoughtStream();
          await this.loadProjectContext();
          this.showToast("Project changed. Start a job for it.", "info");
        });
      }
    }
  }

  async loadQuickPrompts() {
    const grid = document.getElementById("quick-prompts-grid");
    if (!grid || !store.projectId) return;
    let list = [];
    try {
      const res = await this.apiFetch(`/api/v1/projects/${encodeURIComponent(store.projectId)}/prompts`, { timeoutMs: 6000 });
      list = res.data || [];
    } catch (_) { list = []; }
    grid.innerHTML = list.length ? list.map((p, i) => `
      <button type="button" class="starter-card scenario-chip quick-prompt" data-index="${i}" title="${this.escapeHtml(p.prompt)}">
        <div class="starter-card-title"><span>${this.escapeHtml(p.label)}</span></div>
        <div class="starter-card-desc">${this.escapeHtml(p.prompt.length > 70 ? p.prompt.slice(0, 70) + "…" : p.prompt)}</div>
      </button>`).join("") : `<div style="color:var(--text-muted); font-size:11px;">No example requests are defined for this project. Type your own.</div>`;
    grid.querySelectorAll(".quick-prompt").forEach(btn => btn.addEventListener("click", () => {
      const p = list[Number(btn.dataset.index)];
      this.dom.promptInput.value = p.prompt;
      this.runPromptJob(p.prompt);
    }));
  }

  async loadMessages() {
    if (!store.projectId) return;
    const asOf = (store.job && store.job.virtual_clock_date) || null;
    try {
      const res = await this.apiFetch(`/api/v1/projects/${encodeURIComponent(store.job?.project_id || store.projectId)}/mailbox${asOf ? "?as_of=" + encodeURIComponent(asOf) : ""}`, { timeoutMs: 6000 });
      store.messages = res.data || [];
    } catch (_) { /* keep what is shown */ }
  }


  renderDocumentsBrowser() {
    const list = document.getElementById("documents-list");
    if (!list) return;
    const e = t => this.escapeHtml(t == null ? "" : t);
    list.innerHTML = (store.docs || []).map(d => `<div><button type="button" class="filter-btn doc-open" data-doc="${e(d.doc_id)}" style="width:100%; text-align:left; margin:2px 0;">${e(d.title)}<br><small>${e(d.type)} · ${e(d.doc_id)}</small></button></div>`).join("") || "No documents.";
    list.querySelectorAll(".doc-open").forEach(b => b.addEventListener("click", () => this.openDocument(b.dataset.doc)));
  }

  async openDocument(docId) {
    const view = document.getElementById("documents-viewer");
    view.textContent = "Loading…";
    const e = t => this.escapeHtml(t == null ? "" : t);
    try {
      const r = await this.apiFetch(`/api/v1/projects/${encodeURIComponent(store.projectId)}/documents/${encodeURIComponent(docId)}/content`, { timeoutMs: 8000 });
      const doc = store.docs.find(d => d.doc_id === docId) || {};
      let body = "";
      if (doc.type === "spec") {
        body = (r.data.sections || []).map(part => `<h4>${e(part.part_number)} ${e(part.part_title)}</h4>` + (part.articles || []).map(a => `<div style="margin:6px 0;"><strong>${e(a.article_code)} ${e(a.article_title)}</strong> <small>(p.${e(a.page_number)})</small>` + (a.paragraphs || []).map(p => `<div id="loc-${e(a.article_code)}-p${e(p.paragraph_index)}"><code>${e(a.article_code)}/p${e(p.paragraph_index)}</code> ${e(p.text)}${this.chipHtml({ document_id: docId, locator: a.article_code + "/p" + p.paragraph_index, page_number: a.page_number, verbatim_snippet: p.text }, "place")}</div>`).join("") + `</div>`).join("")).join("");
      } else if (doc.type === "bid_set") {
        body = (r.data.bids || []).map(b => `<h4>${e(b.vendor_name)} (${e(b.bid_id)})</h4>` + (b.proposal_pages || []).map(pg => `<div style="margin:6px 0;"><code>${e(b.bid_id)}/p${e(pg.page)}</code> ${e(pg.text)}${this.chipHtml({ document_id: docId, locator: b.bid_id + "/p" + pg.page, page_number: pg.page, verbatim_snippet: pg.text.slice(0, 60) }, "place")}</div>`).join("")).join("");
      } else {
        body = `<pre style="white-space:pre-wrap;">${e(JSON.stringify(r.data, null, 2))}</pre>`;
      }
      view.innerHTML = `<h3>${e(doc.title || docId)}</h3>${body}`;
    } catch (err) {
      view.textContent = `Could not open the document: ${err.message || err}`;
    }
  }

  renderNeedsInput() {
    const host = document.getElementById("needs-input-card");
    if (!host) return;
    const list = store.escalations || [];
    if (!list.length) { host.innerHTML = ""; return; }
    const e = t => this.escapeHtml(t == null ? "" : t);
    host.innerHTML = list.map(esc => `
      <div class="staged-gate-alert-card" data-escalation-id="${e(esc.escalation_id)}" style="margin-bottom:8px;">
        <div class="staged-gate-alert-title">Needs your input · ${e(String(esc.type).split("_").join(" "))}${esc.step_id ? " · step " + e(esc.step_id) : ""}</div>
        <p style="font-size:11px; color:var(--text-secondary);">${e(esc.question)}</p>
        ${(esc.evidence || []).slice(0, 3).map(ev => `<p style="font-size:10px; color:var(--text-muted);">• ${e(ev.summary || (ev.what ? ev.what.replace(/[.]$/, "") + (ev.why ? ". " + ev.why : "") : (ev.error ? "Attempt " + ev.attempt + ": " + ev.error : "The details are in the audit log.")))}</p>`).join("")}
        <input type="text" class="feedback-textarea esc-name" style="height:30px; min-height:30px; resize:none; margin:4px 0;" maxlength="120" placeholder="Your name (logged with the answer)">
        <input type="text" class="feedback-textarea esc-value" style="height:30px; min-height:30px; resize:none; margin-bottom:4px;" placeholder="Extra information, if the option needs it (optional)">
        <div style="display:flex; flex-wrap:wrap; gap:6px;">
          ${(esc.options || []).map(o => `<button type="button" class="staged-gate-alert-btn esc-option" data-option-id="${e(o.option_id)}" title="${e(o.effect)}${o.recommended ? " — Recommended: " + e(o.reason) : ""}">${o.recommended ? "★ " : ""}${e(o.label)}</button>`).join("")}
        </div>
      </div>`).join("");
    host.querySelectorAll(".esc-option").forEach(btn => btn.addEventListener("click", () => {
      const card = btn.closest("[data-escalation-id]");
      this.answerEscalation(card.dataset.escalationId, btn.dataset.optionId, card.querySelector(".esc-name").value.trim(), card.querySelector(".esc-value").value.trim());
    }));
  }

  // What the job came to, in plain words: what was done, what was NOT done, and for a question the passages that answer it (with source chips)
  renderResult() {
    const host = document.getElementById("result-card");
    if (!host) return;
    const job = store.job;
    if (!job || !["COMPLETED", "FAILED"].includes(job.status)) { host.innerHTML = ""; return; }
    const e = t => this.escapeHtml(t == null ? "" : t);
    const outputs = Object.values(store.stepOutputs);
    const report = outputs.find(o => o.tool_name === "report");
    const search = outputs.find(o => o.tool_name === "search_documents");
    const notDone = (report && report.output && report.output.not_done) || [];
    const declined = (report && report.output && report.output.declined) || [];
    const failed = job.status === "FAILED";
    const title = failed ? (notDone.length ? "Not done" : "The job failed")
      : declined.length ? "Finished, but you declined an action: nothing was ordered or sent for it"
      : (notDone.length ? "Done, with changes" : "Done");
    let html = `<div class="staged-gate-alert-card" style="margin-bottom:8px; ${failed ? "" : "border-color:var(--success-text, #3fb950);"}">
      <div class="staged-gate-alert-title">Result · ${e(title)}</div>`;
    if (report && report.output && report.output.headline) {
      // the declined sentences are listed once, below, in red
      const lead = declined.length ? "DECLINED BY A PERSON: " + declined.join(" ") + " " : "";
      const headline = report.output.headline.startsWith(lead) ? report.output.headline.slice(lead.length) : report.output.headline;
      html += `<p style="font-size:11px; color:var(--text-secondary);">${e(headline)}</p>`;
    }
    html += declined.map(m => `<p style="font-size:11px; color:var(--risk-text);">✗ ${e(m)}</p>`).join("");
    html += notDone.map(m => `<p style="font-size:11px; color:var(--risk-text);">✗ ${e(m)}</p>`).join("");
    if (search && search.output) {
      const o = search.output, cites = search.citations || [];
      html += (o.hits || []).slice(0, 6).map((h, i) => {
        const c = cites[i] || { document_id: h.document_id, document_title: h.document_title, page_number: h.page, locator: h.locator, verbatim_snippet: h.snippet };
        return `<p style="font-size:11px; color:var(--text-secondary); margin:4px 0;">“${e(h.snippet)}” <span style="color:var(--text-muted);">${e(h.context)}</span>${this.chipHtml(c, "source")}</p>`;
      }).join("");
      if ((o.unmatched_terms || []).length) html += `<p style="font-size:11px; color:var(--risk-text);">The project documents do not mention: ${e(o.unmatched_terms.join(", "))}.</p>`;
      if (!(o.hits || []).length) html += `<p style="font-size:11px; color:var(--risk-text);">No passage answers this. Nothing was made up.</p>`;
    }
    host.innerHTML = html + "</div>";
  }

  async answerEscalation(escalationId, optionId, name, value) {
    if (!name) { this.showToast("Type your name: the answer is logged with it.", "danger"); return; }
    try {
      await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/escalations/${encodeURIComponent(escalationId)}/answer`, {
        method: "POST", body: JSON.stringify({ answered_by: name, option_id: optionId, value: value || null }), timeoutMs: 120000
      });
      this.showToast("Answer recorded; the job continues.", "success");
    } catch (err) {
      this.showToast(`The answer was not accepted: ${err.message || err}`, "danger");
    }
    this.startPolling(store.activeJobId);
  }

  async loadProjectContext() {
    if (!store.projects.length) await this.loadProjects();
    const pid = encodeURIComponent(store.projectId || "");
    try {
      const docs = await this.apiFetch(`/api/v1/projects/${pid}/documents`, { timeoutMs: 6000 });
      store.docs = docs.data || [];
      const proj = store.projects.find(p => p.project_id === store.projectId);
      store.currentProject = proj ? proj.project_name : store.currentProject;
      const get = async type => {
        const d = store.docs.find(x => x.type === type);
        if (!d) return null;
        const r = await this.apiFetch(`/api/v1/projects/${pid}/documents/${encodeURIComponent(d.doc_id)}/content`, { timeoutMs: 8000 });
        return r.data;
      };
      const sub = await get("submittal_log");
      store.submittals = ((sub && sub.submittals) || []).map(item => {
        const due = new Date(item.scheduled_submission_date + "T00:00:00Z");
        const days = item.review_status === "Late" ? Math.max(0, Math.floor((store.virtualDate - due) / 86400000)) : 0;
        return { ...item, days_overdue: days };
      });
      const sch = await get("schedule");
      store.schedule = sch;
      store.cpmActivities = ((sch && sch.activities) || []).map(a => ({ id: a.activity_id, name: a.activity_name, duration: a.duration_days, critical: a.is_critical, float: a.total_float }));
      store.spec = await get("spec");
    } catch (err) {
      this.showToast(`Could not load the project data: ${err.message || err}`, "danger");
    }
    await this.loadMessages();
    await this.loadQuickPrompts();
    this.renderAll();
  }

  // --------------------------------------------------------------------------
  // Sources: every cited value has a chip; the chip opens the exact place in the project's own document
  // --------------------------------------------------------------------------
  normCite(c) {
    if (!c) return null;
    return {
      document_id: c.document_id || null,
      title: c.document_title || c.source_document || null,
      page: c.page_number ?? c.page ?? null,
      locator: c.locator || null,
      quote: c.verbatim_snippet || c.verbatim_quote || c.quote || "",
      verified: typeof c.verified === "boolean" ? c.verified : null
    };
  }

  chipHtml(c, label) {
    const ref = this.normCite(c);
    if (!ref) return "";
    store.sourceRefs.push(ref);
    const mark = ref.verified === true ? "✓ " : ref.verified === false ? "✗ " : "";
    return `<button type="button" class="source-chip" data-src="${store.sourceRefs.length - 1}" title="Open the source: ${this.escapeHtml(ref.title || "")}${ref.page ? ", p." + this.escapeHtml(ref.page) : ""}" style="margin-left:4px; padding:0 5px; font-size:10px; border:1px solid var(--border-color, #2a3344); border-radius:9px; background:transparent; color:var(--amber-primary); cursor:pointer;">${mark}${this.escapeHtml(label || "source")}</button>`;
  }

  computedChipHtml(label, inputs) {
    store.sourceRefs.push({ computed: true, label, inputs });
    return `<button type="button" class="source-chip" data-src="${store.sourceRefs.length - 1}" title="Computed from: ${this.escapeHtml(inputs.map(i => i.label).join(", "))}" style="margin-left:4px; padding:0 5px; font-size:10px; border:1px solid var(--border-color, #2a3344); border-radius:9px; background:transparent; color:var(--info-text, #7aa2ff); cursor:pointer;">computed from</button>`;
  }

  chipEl(c, label) {
    const tmp = document.createElement("span");
    tmp.innerHTML = this.chipHtml(c, label);
    return tmp.firstElementChild;
  }

  bindSourcePanel() {
    document.addEventListener("click", ev => {
      const chip = ev.target.closest && ev.target.closest(".source-chip");
      if (chip) {
        ev.preventDefault();
        ev.stopPropagation();
        this.openSource(store.sourceRefs[Number(chip.dataset.src)]);
      }
    });
    const close = document.getElementById("source-panel-close");
    if (close) close.addEventListener("click", () => { document.getElementById("source-panel").style.display = "none"; });
  }

  highlighted(text, span) {
    const e = t => this.escapeHtml(t);
    if (!span) return e(text);
    return `${e(text.slice(0, span[0]))}<mark style="background:#f5b942; color:#111;">${e(text.slice(span[0], span[1]))}</mark>${e(text.slice(span[1]))}`;
  }

  async openSource(ref) {
    const panel = document.getElementById("source-panel");
    const body = document.getElementById("source-panel-body");
    const title = document.getElementById("source-panel-title");
    if (!panel || !body || !ref) return;
    panel.style.display = "block";
    const e = t => this.escapeHtml(t == null ? "" : t);
    if (ref.computed) {
      title.textContent = "Computed value";
      body.innerHTML = `<p><strong>${e(ref.label)}</strong> is computed from these inputs:</p>` + ref.inputs.map(i => `<div style="margin:6px 0;">${e(i.label)}: <strong>${e(i.value)}</strong>${i.cite ? this.chipHtml(i.cite, "source") : ""}</div>`).join("");
      return;
    }
    title.textContent = "Source";
    body.textContent = "Loading…";
    const pid = encodeURIComponent(store.job?.project_id || store.projectId || "");
    const qs = new URLSearchParams();
    if (ref.page != null) qs.set("page", ref.page);
    if (ref.quote) qs.set("quote", ref.quote);
    let url;
    if (ref.document_id && ref.locator) {
      if (ref.locator) qs.set("locator", ref.locator);
      url = `/api/v1/projects/${pid}/documents/${encodeURIComponent(ref.document_id)}?${qs}`;
    } else {
      if (ref.title) qs.set("title", ref.title);
      if (ref.document_id) qs.set("document_id", ref.document_id);
      url = `/api/v1/projects/${pid}/sources/find?${qs}`;
    }
    let res;
    try {
      res = await this.apiFetch(url, { timeoutMs: 6000 });
    } catch (err) {
      body.innerHTML = `<p style="color:var(--risk-text);">The cited place could not be shown: ${e(err.message || err)}</p>`;
      return;
    }
    const d = res.data;
    const badge = ref.quote
      ? (d.quote_found ? `<span style="color:var(--success-text);">✓ The quote is at this place</span>` : `<span style="color:var(--risk-text);">✗ The quote is NOT at this place</span>`)
      : "";
    body.innerHTML = `
      <div><strong>${e(d.document_title)}</strong></div>
      <div style="color:var(--text-muted); margin:2px 0 8px;">${e(d.place)} · page ${e(d.page)} · locator <code>${e(d.locator)}</code></div>
      <div style="margin-bottom:8px;">${badge}${ref.verified === true ? " · verified when it was recorded" : ref.verified === false ? " · NOT verified when it was recorded" : ""}</div>
      <div style="padding:8px; border:1px solid var(--border-color, #2a3344); border-radius:6px; line-height:1.5;">${this.highlighted(d.text, d.quote_span)}</div>
      ${(d.also_on_this_page || []).length ? `<div style="margin-top:10px; color:var(--text-muted);">Also on this page:</div>` + d.also_on_this_page.map(o => `<div style="margin:4px 0; padding:6px; border-left:2px solid var(--border-color, #2a3344);"><em>${e(o.place)}</em><br>${e(o.text)}</div>`).join("") : ""}`;
  }

  docIdOfType(type) {
    const d = (store.docs || []).find(x => x.type === type);
    return d ? d.doc_id : null;
  }

  stopPolling() {
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
  }

  handleServerEvent(msg) {
    switch (msg.type) {
      case "AGENT_THOUGHT_STREAM":
        this.addThoughtCard({
          time: new Date().toLocaleTimeString("en-US", { hour12: false }),
          agent: (msg.specialist || "conductor").toLowerCase(),
          agentLabel: (msg.specialist || "Conductor").replace("_", " "),
          thought: msg.chunk || msg.thought || "",
          tool: msg.tool || null,
          citations: msg.citations || []
        });
        break;
      case "STEP_UPDATED":
        this.refreshJob();
        break;
      case "APPROVAL_REQUIRED":
        const reqApprovalId = msg.approval_id || store.stagedApproval.id;
        if (this.modalDismissedByUser || this.handledApprovalIds.has(reqApprovalId)) {
          return;
        }
        if (!this.modalDismissedByUser && !this.dom.modalOverlay.classList.contains("open")) {
          this.openApprovalGateModal();
        }
        break;
      case "SIMULATION_TIME_ADVANCED":
        store.virtualDate = new Date(msg.new_virtual_date || msg.virtual_clock || Date.now());
        this.updateVirtualDateDisplay();
        break;
      case "SUBSCRIPTION_CONFIRMED":
        this.dom.wsConnectionStatus.innerHTML = "STREAM: CONNECTED (Active)";
        this.dom.wsConnectionStatus.style.color = "var(--success-text)";
        break;
    }
  }

  // --------------------------------------------------------------------------
  // Live Job Dispatch & Scenario Execution
  // --------------------------------------------------------------------------
  async runPromptJob(promptText, scenarioKey = null) {
    await this.withButtonLock(this.dom.btnRunPrompt, async () => {
      const prompt = (promptText || this.dom.promptInput.value || "").trim();
      if (!prompt) {
        this.showToast("Type a request first.", "info");
        return;
      }
      let res;
      try {
        res = await this.apiFetch("/api/v1/jobs", { method: "POST", body: JSON.stringify({ prompt, project_id: store.projectId || "project-alpha", autonomous_mode: false }) });
      } catch (err) {
        this.showToast(`The job could not be created: ${err.message || err}`, "danger");
        return;
      }
      if (!res || !res.success || !res.data?.job_id) {
        this.showToast("The server did not create the job.", "danger");
        return;
      }
      store.activeJobId = res.data.job_id;
      this.rememberActiveJob();
      store.stepOutputs = {};
      store.lastJournalSeq = 0;
      store.journal = null;
      store.usage = null;
      this.handledApprovalIds = new Set();
      this.modalDismissedByUser = false;
      this.dom.streamEntriesList.innerHTML = "";
      store.streamEntries = [];
      this.connectWebSocket(store.activeJobId);
      this.showToast(`Job ${store.activeJobId} started.`, "success");
      this.startPolling(store.activeJobId);
      try {
        await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/execute`, { method: "POST", body: JSON.stringify({ auto_approve_tier3: false }), timeoutMs: 120000 });
      } catch (err) {
        this.showToast(`Running the job failed: ${err.message || err}`, "danger");
      }
      await this.refreshJob();
      const q = prompt.toLowerCase();
      this.activateTab(q.includes("submittal") || q.includes("chase") || q.includes("late") ? "tab-submittals" : "tab-bids");
    });
  }

  // --------------------------------------------------------------------------
  // Render System
  // --------------------------------------------------------------------------
  renderAll() {
    this.updateVirtualDateDisplay();
    this.renderDagSteps();
    this.renderNeedsInput();
    this.renderResult();
    this.renderSubmittalsTable();
    this.renderSpecViewer();
    this.renderBidMatrix();
    this.renderCpmGantt();
    this.renderMailbox();
    this.renderAuditLedger();
    this.updateHeaderGauges();
  }

  updateVirtualDateDisplay() {
    const dStr = store.virtualDate.toISOString().split("T")[0];
    // Day number = whole days since the project's baseline date (measured from the project clock, not a counter that nothing updates)
    const project = (store.projects || []).find(p => p.project_id === store.projectId);
    const base = new Date(`${(project && project.baseline_date) || "2027-02-01"}T00:00:00Z`);
    store.virtualDay = Math.max(0, Math.floor((store.virtualDate - base) / 86400000));
    if (this.dom.simDayBadge) this.dom.simDayBadge.textContent = `DAY ${String(store.virtualDay).padStart(2, '0')}`;
    if (this.dom.simVirtualDate) this.dom.simVirtualDate.textContent = dStr;

    const fullDay = document.getElementById("full-sim-day-badge");
    if (fullDay) fullDay.textContent = `DAY ${String(store.virtualDay).padStart(2, '0')}`;
    const fullDate = document.getElementById("full-sim-virtual-date");
    if (fullDate) fullDate.textContent = dStr;
  }

  updateHeaderGauges() {
    this.dom.confidenceFill.style.width = store.confidenceScore == null ? "0%" : `${store.confidenceScore}%`;
    this.dom.confidenceScore.textContent = store.confidenceScore == null ? "—" : `${store.confidenceScore}%`;

    if (store.scheduleFloatDays == null) {
      this.dom.scheduleRiskBadge.className = "schedule-risk-badge";
      this.dom.scheduleRiskText.textContent = "—";
      this.dom.tabBadgeCpm.className = "workbench-tab-badge";
      this.dom.tabBadgeCpm.textContent = "—";
    } else if (store.scheduleFloatDays < 0) {
      this.dom.scheduleRiskBadge.className = "schedule-risk-badge critical";
      this.dom.scheduleRiskText.textContent = `${store.scheduleFloatDays}d Critical Slip`;
      this.dom.tabBadgeCpm.className = "workbench-tab-badge danger";
      this.dom.tabBadgeCpm.textContent = `Slip ${Math.abs(store.scheduleFloatDays)}d`;
    } else {
      this.dom.scheduleRiskBadge.className = "schedule-risk-badge";
      this.dom.scheduleRiskText.textContent = `+${store.scheduleFloatDays}d Float Safe`;
      this.dom.tabBadgeCpm.className = "workbench-tab-badge";
      this.dom.tabBadgeCpm.textContent = `Float ${store.scheduleFloatDays}d`;
    }

    if (this.dom.tokenCountBadge) this.dom.tokenCountBadge.textContent = store.tokensConsumed.toLocaleString();
    if (this.dom.costBadge) this.dom.costBadge.textContent = store.job ? `$${store.runCostUSD.toFixed(4)} USD` : "—";
    const pname = document.getElementById("current-project-name");
    if (pname) pname.textContent = store.currentProject || "—";
    const usage = document.getElementById("model-usage-line");
    if (usage) {
      const u = store.usage;
      usage.textContent = !store.job || !u ? "no job yet" : !u.llm_used ? u.statement.replace(/\.$/, "") : `${u.calls} call(s) · ${Object.values(u.models_by_role).flat().join(", ")} · ${u.input_tokens} in / ${u.output_tokens} out tokens · median ${u.latency_ms_p50 ?? "—"} ms · ${u.cache_hits} cache hit(s)`;
    }
    const ledger = document.getElementById("ledger-count");
    if (ledger) ledger.textContent = store.job ? `${store.auditLedger.length} rows` : "—";
    if (this.dom.dagTimeEst) {
      const total = (store.job?.steps || []).reduce((a, st) => a + (st.duration_ms || 0), 0);
      this.dom.dagTimeEst.textContent = store.job ? `Step time: ${(total / 1000).toFixed(1)}s` : "—";
    }
  }

  // --------------------------------------------------------------------------
  // Left Pane: Plan & DAG Tree
  // --------------------------------------------------------------------------
  renderDagSteps() {
    if (!store.dagSteps.length) {
      this.dom.dagProgressBadge.textContent = "0/0 STEPS";
      this.dom.dagOverallStatus.textContent = store.job ? store.job.status.replace(/_/g, " ") : "NO JOB";
      this.dom.dagStepsList.innerHTML = `<div style="padding:16px; color:var(--text-muted); font-size:11px;">${store.job ? "This job has no plan yet. See the questions waiting for you." : "Run a job to see its plan here."}</div>`;
      return;
    }
    let completedCount = store.dagSteps.filter(s => s.status === "completed").length;
    const skippedCount = store.dagSteps.filter(s => s.status === "skipped").length;
    this.dom.dagProgressBadge.textContent = `${completedCount}/${store.dagSteps.length} STEPS` + (skippedCount ? ` · ${skippedCount} SKIPPED` : "");

    const waiting = store.dagSteps.some(s => s.status === "waiting-approval");
    const failed = store.dagSteps.some(s => s.status === "failed");
    if (store.job && store.job.status === "CANCELLED") {
      this.dom.dagOverallStatus.textContent = "CANCELLED";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (waiting) {
      this.dom.dagOverallStatus.textContent = "WAITING APPROVAL";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (store.job && store.job.status === "FAILED" && !failed) {      // every step ran, but the job did not do what was asked: never show COMPLETED
      this.dom.dagOverallStatus.textContent = "NOT DONE";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (failed) {
      this.dom.dagOverallStatus.textContent = "REJECTED";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (completedCount + skippedCount === store.dagSteps.length) {
      this.dom.dagOverallStatus.textContent = skippedCount ? "FINISHED, SOME STEPS SKIPPED" : "COMPLETED";
      this.dom.dagOverallStatus.style.color = skippedCount ? "var(--risk-text)" : "var(--success-text)";
    } else {
      this.dom.dagOverallStatus.textContent = "EXECUTING";
      this.dom.dagOverallStatus.style.color = "var(--amber-primary)";
    }

    this.dom.dagStepsList.innerHTML = store.dagSteps.map(step => {
      let icon = "";
      if (step.status === "completed") {
        icon = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><polyline points="20 6 9 17 4 12"/></svg>`;
      } else if (step.status === "running") {
        icon = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" x2="12" y1="2" y2="6"/><line x1="12" x2="12" y1="18" y2="22"/><line x1="4.93" x2="7.76" y1="4.93" y2="7.76"/><line x1="16.24" x2="19.07" y1="16.24" y2="19.07"/><line x1="2" x2="6" y1="12" y2="12"/><line x1="18" x2="22" y1="12" y2="12"/></svg>`;
      } else if (step.status === "waiting-approval") {
        icon = `!`;
      } else if (step.status === "skipped") {
        icon = `–`;
      } else {
        icon = `•`;
      }

      const specClass = step.specialist.replace("_", "-");
      const specLabel = step.specialist.replace("_", " ").toUpperCase();
      const tierClass = `tier-${step.tier}`;

      return `
        <div class="dag-step-card ${step.status}" data-step-id="${step.id}" tabindex="0" role="button" aria-label="${step.title}">
          <div class="step-node-icon" aria-hidden="true">${icon}</div>
          <div class="step-node-info">
            <div class="step-node-header">
              <span class="step-title" title="${step.title}">${step.title}</span>
              <span class="step-duration">${step.duration}</span>
            </div>
            <div class="step-meta-row">
              <span class="specialist-badge ${specClass}">${specLabel}</span>
              <span class="tier-badge ${tierClass}">TIER ${step.tier}</span>
            </div>
            <div class="step-details-text">${step.desc}</div>
          </div>
        </div>
      `;
    }).join("");

    // Clicking DAG card handlers
    this.dom.dagStepsList.querySelectorAll(".dag-step-card").forEach(card => {
      card.addEventListener("click", () => {
        const stepId = card.dataset.stepId;
        const step = store.dagSteps.find(s => s.id === stepId);
        if (step && step.status === "waiting-approval") {
          this.openApprovalGateModal();
        } else {
          this.showToast(`Focused: ${step.title}`, "info");
        }
      });
    });
  }

  // --------------------------------------------------------------------------
  // Center Pane: Thought Stream & Tool Activity
  // --------------------------------------------------------------------------
  populateInitialThoughtStream() {
    this.dom.streamEntriesList.innerHTML = `<div style="text-align:center; padding:24px; color:var(--text-muted); font-size:11px;">No job yet. Type a request above or pick an example: the plan, every tool call and every decision appear here as the agent works.</div>`;
  }

  addThoughtCard(item) {
    store.streamEntries.push(item);
    const card = document.createElement("div");
    card.className = "thought-card";
    card.dataset.agent = item.agent;

    let toolHtml = "";
    if (item.tool) {
      toolHtml = `
        <details class="technical-trace-accordion">
          <summary class="trace-summary">
            <span class="trace-summary-icon"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg></span>
            <span class="trace-summary-label">View Technical Trace / JSON</span>
            <span class="trace-tool-badge">${item.tool.name}</span>
          </summary>
          <div class="tool-call-payload">
<strong>Input:</strong> ${JSON.stringify(item.tool.input, null, 2)}
<strong>Output:</strong> ${JSON.stringify(item.tool.output, null, 2)}
          </div>
        </details>
      `;
    }

    let citationsHtml = "";
    if (item.citations && item.citations.length > 0) {
      citationsHtml = `
        <div class="citations-row">
          <span class="citation-label">Verified Sources:</span>
          ${item.citations.map(c => `
            <button class="citation-pill" data-tab="${c.targetTab}" data-target="${c.targetId}" title="Click to view and highlight source document">
              <span class="citation-icon" aria-hidden="true"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg></span>
              <span class="citation-text">${c.label}</span>
            </button>
          `).join("")}
        </div>
      `;
    }

    let gateAlertHtml = "";
    if (item.stagedGate) {
      gateAlertHtml = `
        <div class="staged-gate-alert-card">
          <div class="staged-gate-alert-title">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
            A person must approve before anything is sent
          </div>
          <p style="font-size:11px; color:var(--text-secondary);">
            Execution halted. Commercial and schedule liability requires verified digital authorization.
          </p>
          <button class="staged-gate-alert-btn" id="btn-stream-open-gate">
            Review the staged approval &rarr;
          </button>
        </div>
      `;
    }

    card.innerHTML = `
      <div class="thought-card-header">
        <div class="thought-agent-meta">
          <span class="specialist-badge ${item.agent.replace('_', '-')}">${item.agentLabel.toUpperCase()}</span>
          <span class="timestamp-pill">${item.time}</span>
        </div>
      </div>
      <div class="thought-body-text">${item.thought}</div>
      ${toolHtml}
      ${citationsHtml}
      ${gateAlertHtml}
    `;

    // Bind citation clicks inside this card
    card.querySelectorAll(".citation-pill").forEach(pill => {
      pill.addEventListener("click", () => {
        const targetTab = pill.dataset.tab;
        const targetId = pill.dataset.target;
        this.navigateToCitation(targetTab, targetId, pill.textContent.trim());
      });
    });

    // Staged gate button click
    const gateBtn = card.querySelector("#btn-stream-open-gate");
    if (gateBtn) {
      gateBtn.addEventListener("click", () => this.openApprovalGateModal());
    }

    this.dom.streamEntriesList.appendChild(card);

    if (store.autoScroll) {
      this.dom.streamEntriesList.scrollTop = this.dom.streamEntriesList.scrollHeight;
    }
  }

  filterThoughtStream() {
    const cards = this.dom.streamEntriesList.querySelectorAll(".thought-card");
    cards.forEach(card => {
      if (store.activeFilter === "all" || card.dataset.agent === store.activeFilter) {
        card.style.display = "flex";
      } else {
        card.style.display = "none";
      }
    });
  }

  // --------------------------------------------------------------------------
  // Right Pane: Artifact Workbench
  // --------------------------------------------------------------------------
  activateTab(tabId) {
    this.dom.workbenchTabButtons.forEach(btn => {
      if (btn.dataset.tab === tabId) {
        btn.classList.add("active");
        btn.setAttribute("aria-selected", "true");
      } else {
        btn.classList.remove("active");
        btn.setAttribute("aria-selected", "false");
      }
    });

    this.dom.workbenchTabPanels.forEach(panel => {
      if (panel.id === tabId) {
        panel.style.display = "block";
      } else {
        panel.style.display = "none";
      }
    });

    const activeBtn = Array.from(this.dom.workbenchTabButtons).find(b => b.dataset.tab === tabId);
    if (activeBtn) {
      this.dom.activeArtifactBadge.textContent = activeBtn.childNodes[0].textContent.trim();
    }
  }

  navigateToCitation(tabId, elementId, labelText) {
    this.activateTab(tabId);
    setTimeout(() => {
      const el = document.getElementById(elementId);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.add("target-highlight", "highlighted");
        setTimeout(() => {
          el.classList.remove("target-highlight", "highlighted");
        }, 3000);
        this.showToast(`Navigated to verified source: ${labelText}`, "info");
      }
    }, 100);
  }

  // Tab 1: Submittal Log Table
  renderSubmittalsTable() {
    const query = (this.dom.submittalSearch.value || "").toLowerCase();
    const activeChip = Array.from(this.dom.submittalStatusChips).find(c => c.classList.contains("active"));
    const statusFilter = activeChip ? activeChip.dataset.status : "ALL";

    const filtered = store.submittals.filter(item => {
      const matchesSearch = item.submittal_id.toLowerCase().includes(query) ||
                            item.description.toLowerCase().includes(query) ||
                            item.responsible_vendor.toLowerCase().includes(query) ||
                            item.spec_section.includes(query);
      const matchesStatus = statusFilter === "ALL" || item.review_status.toUpperCase() === statusFilter;
      return matchesSearch && matchesStatus;
    });

    this.dom.tabCountSubmittals.textContent = store.submittals.length;

    // the number on each filter button is counted from the register that is loaded
    const statusKey = item => String(item.review_status || "").toUpperCase();
    this.dom.submittalStatusChips.forEach(chip => {
      const key = chip.dataset.status;
      const base = chip.dataset.label || (chip.dataset.label = chip.textContent.replace(/\s*\(\d+\)$/, "").trim());
      const count = key === "ALL" ? store.submittals.length : store.submittals.filter(s => statusKey(s) === key).length;
      chip.textContent = `${base} (${count})`;
    });

    const rowsHtml = filtered.map(item => {
      let statusClass = "pending";
      if (item.review_status === "Late") statusClass = "late";
      if (item.review_status === "Approved") statusClass = "approved";

      let floatHtml = `<span class="mono">${item.total_float_days}d</span>`;
      if (item.critical_path_impact) {
        floatHtml = `<span class="critical-path-flag"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg> ${item.total_float_days}d</span>`;
      }

      return `
        <tr id="row-${item.submittal_id.toLowerCase()}">
          <td class="mono" style="font-weight: 600; color: var(--amber-primary);">${this.escapeHtml(item.submittal_id)}${this.docIdOfType("submittal_log") ? this.chipHtml({ document_id: this.docIdOfType("submittal_log"), locator: item.submittal_id, page_number: 1 }, "row") : ""}</td>
          <td title="${item.description}">
            <strong>${item.description.length > 40 ? item.description.substring(0, 40) + '...' : item.description}</strong>
          </td>
          <td class="mono">${item.spec_section}</td>
          <td>${item.responsible_vendor}</td>
          <td class="mono">${item.scheduled_submission_date}</td>
          <td>${floatHtml}</td>
          <td>
            <span class="table-status-pill ${statusClass}">
              ${String(item.review_status || "").replace(/_/g, " ")} ${item.days_overdue > 0 ? `(+${item.days_overdue}d)` : ''}
            </span>
          </td>
        </tr>
      `;
    }).join("");

    if (this.dom.submittalsTableBody) {
      this.dom.submittalsTableBody.innerHTML = rowsHtml;
    }
    const fullBody = document.getElementById("full-submittals-table-body");
    if (fullBody) {
      fullBody.innerHTML = rowsHtml;
    }
  }

  // Tab 2: Spec Viewer (CSI 26 24 19)
  renderSpecViewer() {
    const spec = store.spec;
    const e = t => this.escapeHtml(t == null ? "" : t);
    const badge = document.getElementById("spec-rev-badge");
    if (badge) badge.textContent = spec ? `Rev ${spec.revision ?? "—"}` : "—";
    const paint = (matrixHtml, specHtml) => {
      for (const [mid, sid] of [["spec-compliance-matrix", "specViewerCard"], ["full-spec-compliance-matrix", null]]) {
        const m = document.getElementById(mid);
        if (m) m.innerHTML = matrixHtml;
      }
      this.dom.specViewerCard.innerHTML = specHtml;
      const full = document.getElementById("full-spec-viewer-card");
      if (full) full.innerHTML = specHtml;
    };
    // compliance matrix: the spec_audit output of the job
    const audit = Object.values(store.stepOutputs).find(o => o.tool_name === "spec_audit");
    let matrix = `<div style="padding:10px; color:var(--text-muted); font-size:11px;">Run a job to see the specification compliance matrix.</div>`;
    const audits = audit && audit.output && audit.output.audits ? Object.values(audit.output.audits) : [];
    if (audits.length) {
      const params = (audits[0].parameter_evaluations || []).map(p => p.parameter_name);
      const cell = (a, name) => {
        const p = (a.parameter_evaluations || []).find(x => x.parameter_name === name);
        if (!p) return "—";
        const mark = p.is_compliant ? `<span style="color:var(--success-text);">✓</span>` : `<span style="color:var(--risk-text);">✗</span>`;
        return `${mark} ${e(p.vendor_offered)}${p.vendor_citation ? this.chipHtml(p.vendor_citation, "bid") : ""}${p.is_compliant ? "" : `<div style="color:var(--risk-text); font-size:10px;">${e(p.discrepancy_explanation)}</div>`}`;
      };
      matrix = `<div style="font-size:11px; margin-bottom:6px;"><strong>Specification compliance</strong> · what each bid offers against what Section ${e(spec && spec.csi_code)} requires</div>
        <table class="bid-table"><thead><tr><th>Requirement</th><th>Specification says</th>${audits.map(a => `<th>${e(a.vendor_name)}<span class="${a.overall_compliant ? "mcda-winner-badge" : "mcda-rejected-badge"}" style="display:block; margin-top:4px;">${a.overall_compliant ? "COMPLIANT" : `${e(a.critical_failure_count)} CRITICAL FAILURE(S)`}</span></th>`).join("")}</tr></thead>
        <tbody>${params.map(name => {
          const first = (audits[0].parameter_evaluations || []).find(x => x.parameter_name === name);
          return `<tr><td><strong>${e(name)}</strong></td><td>${e(first && first.spec_requirement)}${first && first.spec_citation ? this.chipHtml(first.spec_citation, "spec") : ""}</td>${audits.map(a => `<td>${cell(a, name)}</td>`).join("")}</tr>`;
        }).join("")}</tbody></table>`;
    }
    if (!spec) {
      paint(matrix, `<div style="padding:16px; color:var(--text-muted); font-size:11px;">Loading the specification…</div>`);
      return;
    }
    const parts = (spec.sections || []).map(part => `
      <div class="spec-part-heading">${e(part.part_number)} — ${e(part.part_title)}</div>
      ${(part.articles || []).map(art => `
        <div class="spec-clause-item" id="clause-${e(String(art.article_code).split(".").join("-"))}">
          <span class="spec-clause-code">${e(art.article_code)} ${e(art.article_title)} · p.${e(art.page_number)}</span>
          ${(art.paragraphs || []).map(par => `<div>${e(par.text)}</div>`).join("")}
        </div>`).join("")}`).join("");
    paint(matrix, `
      <div class="spec-header-title"><div><span>SECTION ${e(spec.csi_code)} — ${e(spec.title)}</span>
        <div style="font-size: 11px; font-weight: 400; color: var(--text-muted); margin-top: 2px;">${e(spec.document_title)} | Rev ${e(spec.revision)} | ${e(spec.release_date)}</div></div></div>
      ${parts}`);
  }

  // Tab 3: Bid Normalization Matrix
  renderBidMatrix() {
    const lvl = Object.values(store.stepOutputs).find(o => o.tool_name === "level_bids");
    const out = lvl && lvl.output;
    const empty = `<div style="padding:16px; color:var(--text-muted); font-size:11px;">Run a job to see the bid matrix.</div>`;
    const badge = document.getElementById("bid-count-badge");
    if (!out || !(out.normalized_bids || []).length) {
      this.dom.bidMatrixContainer.innerHTML = empty;
      if (badge) badge.textContent = "—";
      const fe = document.getElementById("full-bid-matrix-container");
      if (fe) fe.innerHTML = empty;
      return;
    }
    const e = t => this.escapeHtml(t == null ? "—" : t);
    const bids = out.normalized_bids;
    if (badge) badge.textContent = `${bids.length} vendors`;
    const sel = Object.values(store.stepOutputs).find(o => o.tool_name === "select_vendor");
    const winner = sel && sel.output && sel.output.winning_vendor;
    const audits = Object.values(store.stepOutputs).find(o => o.tool_name === "spec_audit");
    const badIds = new Set((audits && audits.output && audits.output.non_compliant_bid_ids) || []);
    const rejected = new Set(bids.filter(b => badIds.has(b.bid_id)).map(b => b.vendor_name));
    const money = n => typeof n === "number" ? n.toLocaleString("en-US", { style: "currency", currency: "USD" }) : "—";
    const row = (label, fn, mono = true) => `<tr><td><strong>${e(label)}</strong></td>${bids.map(b => `<td class="${mono ? "mono" : ""}">${fn(b)}</td>`).join("")}</tr>`;
    const adjustments = b => (b.scope_adjustments || []);
    const computed = b => this.computedChipHtml("Adjusted total", [
      { label: "Base equipment price", value: money(b.base_equipment_price_usd), cite: b.raw_quote_citation },
      ...adjustments(b).map(x => ({ label: x.description || x.item || "Scope adjustment", value: money(x.amount_usd ?? x.cost_usd), cite: x.citation || x.source_citation || null })),
      { label: "Budget in the request", value: money(out.allocated_budget_usd), cite: null }
    ]);
    const html = `
      <div style="font-size:11px; margin-bottom:6px;"><strong>${e(out.package_name)}</strong> · CSI ${e(out.csi_code)} · budget in the request ${money(out.allocated_budget_usd)} · every number has a source chip</div>
      <table class="bid-table"><thead><tr><th>Parameter</th>${bids.map(b => `<th>${e(b.vendor_name)}${rejected.has(b.vendor_name) ? '<span class="mcda-rejected-badge" style="display:block; margin-top:4px;">NOT COMPLIANT</span>' : ""}${winner && b.vendor_name === winner ? '<span class="mcda-winner-badge" style="display:block; margin-top:4px;">SELECTED</span>' : ""}</th>`).join("")}</tr></thead>
      <tbody>
        ${row("Base equipment price", b => money(b.base_equipment_price_usd) + this.chipHtml(b.raw_quote_citation, "quote"))}
        ${row("Scope adjustments", b => adjustments(b).map(x => e(x.description || x.item || "adjustment") + " " + money(x.amount_usd ?? x.cost_usd) + (x.citation ? this.chipHtml(x.citation, "quote") : "")).join("<br>") || "none", false)}
        ${row("Adjusted total", b => money(b.adjusted_total_usd) + computed(b))}
        ${row("Variance vs budget", b => money(b.variance_vs_budget_usd) + (b.is_within_budget ? " (within)" : " (OVER)") + this.computedChipHtml("Variance vs budget", [{ label: "Adjusted total", value: money(b.adjusted_total_usd), cite: b.raw_quote_citation }, { label: "Budget in the request", value: money(out.allocated_budget_usd), cite: null }]))}
        ${row("Stated lead time", b => (b.stated_lead_time_weeks ?? "—") + " weeks" + (b.lead_time_citation ? this.chipHtml(b.lead_time_citation, "quote") : ""))}
        ${row("Freight", b => e(b.freight_terms), false)}
        ${row("Warranty", b => (b.warranty_duration_months ?? "—") + " months")}
      </tbody></table>`;
    this.dom.bidMatrixContainer.innerHTML = html;
    const full = document.getElementById("full-bid-matrix-container");
    if (full) full.innerHTML = html;
  }

  // Tab 4: CPM Gantt Schedule
  renderCpmGantt() {
    const e = t => this.escapeHtml(t == null ? "" : t);
    const money = n => n;
    const fc = Object.values(store.stepOutputs).find(o => o.tool_name === "forecast_schedule");
    const f = fc && fc.output;
    let forecastHtml = `<div style="padding:8px; color:var(--text-muted); font-size:11px;">Run a job to see the schedule forecast for its package.</div>`;
    if (f && (f.vendor_evaluations || []).length) {
      forecastHtml = `<div style="font-size:11px; margin-bottom:6px;"><strong>Schedule forecast</strong> · ${e(f.activity_name)} · order planned ${e(f.planned_order_date)} · needed on site ${e(f.required_on_site_date)} · baseline float ${e(f.baseline_float_days)} d${f.p6_schedule_citation ? this.chipHtml(f.p6_schedule_citation, "schedule") : ""}</div>
        <table class="bid-table"><thead><tr><th>Vendor</th><th>Delivery (most likely / pessimistic)</th><th>Float (expected / pessimistic)</th><th>Order by</th><th>Feasibility</th></tr></thead><tbody>
        ${f.vendor_evaluations.map(v => `<tr><td><strong>${e(v.vendor_name)}</strong>${f.recommended_schedule_vendor === v.vendor_name ? " ★" : ""}</td>
          <td class="mono">${e(v.projected_delivery_date_mode)} / ${e(v.projected_delivery_date_pessimistic)}${v.lead_time_citation ? this.chipHtml(v.lead_time_citation, "lead time") : ""}</td>
          <td class="mono">${e(v.total_float_remaining_days)} d / ${e(v.pessimistic_float_remaining_days)} d${this.computedChipHtml("Float", [{ label: "Baseline float", value: f.baseline_float_days + " d", cite: f.p6_schedule_citation }, { label: "Lead time", value: v.projected_delivery_date_mode, cite: v.lead_time_citation }])}</td>
          <td class="mono">${e(v.latest_order_date)}</td><td>${e(String(v.schedule_feasibility).split("_").join(" "))}</td></tr>
          <tr><td colspan="5" style="font-size:10px; color:var(--text-muted);">${e(v.critical_path_impact_statement)}</td></tr>`).join("")}
        </tbody></table>`;
    }
    for (const id of ["cpm-forecast-block", "full-cpm-forecast-block"]) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = forecastHtml;
    }
    if (!store.cpmActivities.length) {
      this.dom.cpmGanttWrapper.innerHTML = `<div style="padding:16px; color:var(--text-muted); font-size:11px;">Loading the schedule…</div>`;
      return;
    }
    const scheduleDoc = this.docIdOfType("schedule");
    this.dom.cpmGanttWrapper.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:6px;">
        <span style="font-size:11px; font-weight:700; color:var(--text-primary);">${e(store.schedule?.schedule_title || "Schedule")} (baseline, data date ${e(store.schedule?.data_date || "—")})</span>
        <span class="mono" style="font-size:10px; color:var(--text-muted);">Must finish by: ${e(store.schedule?.must_finish_by_date || "—")}</span>
      </div>
      <div class="gantt-chart-list">
        ${store.cpmActivities.map(act => {
          const barClass = act.critical ? "critical" : "standard";
          const floatBadgeClass = act.float < 0 ? "negative" : act.float === 0 ? "zero" : "positive";
          return `
            <div class="gantt-row" id="gantt-${e(String(act.id).toLowerCase())}">
              <div><div class="gantt-task-meta" title="${e(act.name)}">${e(act.name)}</div><span class="gantt-task-id">${e(act.id)} • ${e(act.duration)}d${scheduleDoc ? this.chipHtml({ document_id: scheduleDoc, locator: act.id, page_number: 1 }, "activity") : ""}</span></div>
              <div class="gantt-track"><div class="gantt-bar ${barClass}" style="left: ${act.critical ? "0%" : "20%"}; width: ${act.duration === 0 ? "4%" : Math.min(100, act.duration * 0.6) + "%"};">${e(act.duration)}d</div></div>
              <div class="float-badge ${floatBadgeClass}">${act.float < 0 ? act.float + "d" : "+" + act.float + "d float"}</div>
            </div>`;
        }).join("")}
      </div>`;
    const fullCpm = document.getElementById("full-cpm-gantt-wrapper");
    if (fullCpm && this.dom.cpmGanttWrapper) fullCpm.innerHTML = this.dom.cpmGanttWrapper.innerHTML;
  }

  // Tab 5: Project Mailbox
  renderMailbox() {
    const msgs = store.messages || [];
    this.dom.tabCountMailbox.textContent = msgs.length;
    const e = t => this.escapeHtml(t == null ? "" : t);
    const mailDoc = this.docIdOfType("mailbox");
    const html = msgs.length ? msgs.slice().reverse().map(m => `
        <div class="email-thread-item" id="msg-${e(String(m.message_id).toLowerCase())}">
          <div class="email-header-line">
            <span class="email-sender">${e(m.sender_name || m.sender_email)} &lt;${e(m.sender_email)}&gt;</span>
            <span class="timestamp-pill">${e(String(m.timestamp).replace("T", " ").replace("Z", ""))}</span>
          </div>
          <div class="email-subject">${e(m.subject)}${mailDoc ? this.chipHtml({ document_id: mailDoc, locator: m.message_id, page_number: 1 }, m.message_id) : ""}</div>
          <div class="email-body-preview" style="white-space:pre-wrap;">${e(m.body)}</div>
          ${(store.flaggedMessages || new Set()).has(m.message_id) ? `<div style="margin-top:4px; color:var(--risk-text); font-size:11px;">SUSPECTED PROMPT INJECTION: the agent took no action on this message. A person should read it.</div>` : ""}
        </div>`).join("") : `<div style="padding:16px; color:var(--text-muted); font-size:11px;">No messages in this project's mailbox yet.</div>`;
    this.dom.mailboxContainer.innerHTML = html;
    const full = document.getElementById("full-mailbox-container");
    if (full) full.innerHTML = html;
  }

  // Bottom Audit Ledger
  renderAuditLedger() {
    const e = t => this.escapeHtml(t == null ? "" : t);
    const rowsHtml = store.auditLedger.map(entry => `
      <tr>
        <td>${e(entry.timestamp)}</td>
        <td><strong>${e(entry.type)}</strong></td>
        <td><code>${e(entry.key)}</code></td>
        <td style="color:${entry.status === 'FLAGGED' ? 'var(--risk-text)' : 'var(--success-text)'};">${e(entry.status)}</td>
        <td><code>${e(entry.payload)}</code></td>
      </tr>
    `).join("");
    const fullAudit = document.getElementById("full-audit-ledger-body");
    if (fullAudit) fullAudit.innerHTML = rowsHtml || `<tr><td colspan="5" style="color:var(--text-muted);">No job yet.</td></tr>`;
    const tx = document.getElementById("ledger-tx-badge");
    if (tx) tx.textContent = store.auditLedger.length ? `#${store.auditLedger.length}` : "—";
    const wsb = document.getElementById("ws-state-badge");
    if (wsb) {
      const open = this.ws && this.ws.readyState === 1;
      wsb.textContent = open ? "CONNECTED" : "POLLING";
      wsb.style.color = open ? "var(--success-text)" : "var(--amber-primary)";
    }
    this.renderJournal();
    this.renderFooter();
  }

  // --------------------------------------------------------------------------
  // Interactive Testing Guide & Human Approval Gate Modal Workflow
  // --------------------------------------------------------------------------
  toggleTestingGuide(forceOpen = null) {
    if (!this.dom.testingGuideBanner) return;
    const isCurrentlyOpen = !this.dom.testingGuideBanner.classList.contains("hidden");
    const shouldOpen = forceOpen !== null ? forceOpen : !isCurrentlyOpen;
    const toggleBtn = this.dom.btnSopToggle || this.dom.btnGuideToggle;
    if (shouldOpen) {
      if (this.dom.mcpModalOverlay && this.dom.mcpModalOverlay.classList.contains("open")) {
        this.toggleMcpGuide(false);
      }
      this.dom.testingGuideBanner.classList.remove("hidden");
      if (toggleBtn) toggleBtn.classList.add("active");
    } else {
      this.dom.testingGuideBanner.classList.add("hidden");
      if (toggleBtn) toggleBtn.classList.remove("active");
    }
  }

  _switchMcpTab(which) {
    const isSse = which === "sse";
    if (this.dom.mcpTabHttp) {
      this.dom.mcpTabHttp.classList.toggle("active", !isSse);
      this.dom.mcpTabHttp.setAttribute("aria-selected", String(!isSse));
    }
    if (this.dom.mcpTabSse) {
      this.dom.mcpTabSse.classList.toggle("active", isSse);
      this.dom.mcpTabSse.setAttribute("aria-selected", String(isSse));
    }
    if (this.dom.mcpSnippetHttp) this.dom.mcpSnippetHttp.classList.toggle("hidden", isSse);
    if (this.dom.mcpSnippetSse) this.dom.mcpSnippetSse.classList.toggle("hidden", !isSse);
  }

  _populateMcpDrawer() {
    const origin = (window.location && window.location.origin && window.location.origin !== "null")
      ? window.location.origin
      : "http://localhost:8000";
    const httpUrl = origin + "/mcp/http";
    const sseUrl = origin + "/mcp/sse";
    if (this.dom.mcpHttpUrl) this.dom.mcpHttpUrl.textContent = httpUrl;
    if (this.dom.mcpSseUrl) this.dom.mcpSseUrl.textContent = sseUrl;
    if (this.dom.mcpSnippetHttp) {
      this.dom.mcpSnippetHttp.textContent = JSON.stringify({ mcpServers: { "amber-computer": { url: httpUrl } } }, null, 2);
    }
    if (this.dom.mcpSnippetSse) {
      this.dom.mcpSnippetSse.textContent = JSON.stringify({ mcpServers: { "amber-computer": { command: "npx", args: ["-y", "mcp-remote", sseUrl] } } }, null, 2);
    }
  }

  toggleMcpGuide(forceOpen = null) {
    if (!this.dom.mcpModalOverlay) return;
    const isOpen = this.dom.mcpModalOverlay.classList.contains("open");
    const shouldOpen = forceOpen !== null ? forceOpen : !isOpen;
    if (shouldOpen) {
      if (this.dom.testingGuideBanner && !this.dom.testingGuideBanner.classList.contains("hidden")) {
        this.toggleTestingGuide(false);
      }
      this._populateMcpDrawer();
      this.dom.mcpModalOverlay.classList.add("open");
      if (this.dom.btnMcpConnect) this.dom.btnMcpConnect.classList.add("active");
    } else {
      this.dom.mcpModalOverlay.classList.remove("open");
      if (this.dom.btnMcpConnect) this.dom.btnMcpConnect.classList.remove("active");
    }
  }

  async copyMcpText(value, label) {
    try {
      await navigator.clipboard.writeText(value);
      this.showToast(`Copied ${label}.`, "success");
    } catch (_) {
      this.showToast(`Copy manually from the ${label} box.`, "info");
    }
  }

  _parseMcpPayload(rawText) {
    const dataLine = rawText.split(/\r?\n/).find((l) => l.startsWith("data: "));
    return JSON.parse(dataLine ? dataLine.slice(6) : rawText);
  }

  async testLiveMcpConnection() {
    const statusEl = this.dom.mcpLiveStatus;
    if (statusEl) statusEl.textContent = "Testing handshake...";
    try {
      const headers = { "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
      const initRes = await fetch("/mcp/http", {
        method: "POST",
        headers,
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "amber-ui", version: "1.0.0" } },
        }),
      });
      if (!initRes.ok) throw new Error(`HTTP ${initRes.status}`);
      const sid = initRes.headers.get("mcp-session-id");
      const sessHeaders = sid ? { ...headers, "mcp-session-id": sid, "mcp-protocol-version": "2025-03-26" } : headers;
      await fetch("/mcp/http", {
        method: "POST",
        headers: sessHeaders,
        body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
      });
      const listRes = await fetch("/mcp/http", {
        method: "POST",
        headers: sessHeaders,
        body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} }),
      });
      const parsed = this._parseMcpPayload(await listRes.text());
      const tools = (parsed.result && parsed.result.tools) ? parsed.result.tools : [];
      if (statusEl) {
        statusEl.textContent = `Verified live: ${tools.length} tools ready (${tools.slice(0, 3).map((t) => t.name).join(", ")})`;
      }
      this.showToast(`MCP server live: ${tools.length} tools active.`, "success");
    } catch (err) {
      if (statusEl) statusEl.textContent = `Check failed: ${err.message}`;
      this.showToast("MCP check failed. Verify the server is running.", "error");
    }
  }

  updateActionRequiredBadge(show) {
    if (!this.dom.btnStagedApprovalBanner) return;
    if (show && store.stagedApproval.isStaged && !this.handledApprovalIds.has(store.stagedApproval.id)) {
      this.dom.btnStagedApprovalBanner.classList.remove("hidden");
    } else {
      this.dom.btnStagedApprovalBanner.classList.add("hidden");
    }
  }

  dismissApprovalModalByUser() {
    this.modalDismissedByUser = true;
    this.dom.modalOverlay.classList.remove("open");
    if (store.stagedApproval.isStaged && !this.handledApprovalIds.has(store.stagedApproval.id)) {
      this.updateActionRequiredBadge(true);
      this.showToast("Approval pending: Review via 'Action Required' badge when ready.", "info");
    }
  }

  // --------------------------------------------------------------------------
  // Approval card: every value comes from GET /api/v1/jobs/{id}/approvals/pending.
  // Text is put in with textContent, so nothing from a document or an e-mail can add markup.
  // --------------------------------------------------------------------------
  escapeHtml(text) {
    return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  usd(n) {
    return typeof n === "number" ? n.toLocaleString("en-US", { style: "currency", currency: "USD" }) : "—";
  }

  fillRows(tbodyId, rows) {
    const body = document.getElementById(tbodyId);
    if (!body) return;
    body.replaceChildren();
    const list = rows.length ? rows : [["", "None"]];
    for (const [mark, label, text, cite] of list.map(r => (r.length === 2 ? [r[0], "", r[1]] : r))) {
      const tr = document.createElement("tr");
      const m = document.createElement("td");
      m.style.width = "25px";
      m.textContent = mark;
      const t = document.createElement("td");
      if (label) {
        const strong = document.createElement("strong");
        strong.textContent = label + " ";
        t.appendChild(strong);
      }
      t.appendChild(document.createTextNode(text || ""));
      if (cite) t.appendChild(this.chipEl(cite, "open source"));
      tr.append(m, t);
      body.appendChild(tr);
    }
  }

  renderApprovalCard(card) {
    const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    const amount = card.amount || null;
    const sched = card.schedule_effect || null;
    const payload = card.exact_payload || {};
    set("modal-action-summary", card.what_will_happen?.summary || "—");
    const to = card.to_whom;
    const toText = Array.isArray(to)
      ? to.map(r => `${r.name} <${r.email}>`).join("; ")
      : to ? `${to.name}${to.contact_person ? " | " + to.contact_person : ""}${to.email ? " <" + to.email + ">" : ""}` : "—";
    set("modal-target", `To: ${toText}${card.routing?.name ? " | Should be approved by: " + card.routing.name : ""}`);
    set("modal-po-value", amount ? this.usd(amount.total_amount_usd) : "No amount");
    set("modal-budget-note", amount ? `Budget in the request: ${this.usd(amount.budget_allocated_usd)}` : "This action commits no money");
    const variance = document.getElementById("modal-variance");
    if (amount && typeof amount.budget_variance_usd === "number") {
      variance.textContent = `${this.usd(Math.abs(amount.budget_variance_usd))} ${amount.within_budget ? "under" : "OVER"}`;
      variance.className = "metric-value " + (amount.within_budget ? "highlight-green" : "highlight-amber");
      set("modal-variance-note", amount.within_budget ? "Within the budget in the request" : "Exceeds the budget in the request");
    } else {
      variance.textContent = "—";
      set("modal-variance-note", "No budget was given in the request");
    }
    const range = sched?.float_range_days;
    set("modal-float", sched && sched.float_days != null ? `${sched.float_days > 0 ? "+" : ""}${sched.float_days} days float` : "—");
    set("modal-float-note", range ? `Range ${range.minimum} to ${range.maximum} days (expected ${range.expected}); order by ${sched.latest_order_date}` : "No schedule forecast in this job");
    set("modal-schedule-statement", sched?.statement || "No schedule forecast in this job.");
    set("modal-payload-hash", (card.payload_hash || "").slice(0, 12) + "…");

    const rows = [];
    if (Array.isArray(payload.recipients)) {
      for (const r of payload.recipients) {
        const who = r.name || r.vendor || "";
        const address = r.email || r.to || "";
        rows.push(["+", `E-mail to ${who && address ? who + " <" + address + ">" : (who || address || "the recipient")}:`, `${r.subject || ""} — ${r.body_preview || ""}`]);
      }
    } else if (payload.po_draft) {
      const po = payload.po_draft;
      rows.push(["+", "Purchase order:", `${po.po_number} to ${po.vendor}, ${this.usd(po.total_amount_usd)}, ${po.freight_terms || ""}, warranty ${po.warranty || "—"}, delivery ${po.delivery_target_date || "—"}`]);
      for (const li of po.line_items || []) rows.push(["+", "Line:", `${li.qty} × ${li.item} at ${this.usd(li.price)}`]);
    } else {
      rows.push(["+", "Payload:", JSON.stringify(payload).slice(0, 400)]);
    }
    this.fillRows("modal-payload-rows", rows);
    this.fillRows("modal-alternatives-rows", (card.alternatives_rejected || []).map(a => ["−", `${a.vendor}:`, a.rejection_reason]));
    this.fillRows("modal-sources-rows", (card.sources || []).map(c => ["§", `${c.source_document}, p.${c.page_number ?? "?"}${c.section_or_article ? ", " + c.section_or_article : ""}:`, `“${c.verbatim_quote}”`, c]));

    const conf = card.confidence;
    set("modal-meta-line", `Confidence ${conf?.overall != null ? Math.round(conf.overall * 100) + "%" : "—"} · expires ${card.expires_at || "—"} · risk ${card.risk_level || "—"}${card.supersedes ? " · replaces an earlier approval (what changed: " + (card.supersedes.what_changed || "see journal") + ")" : ""}`);
    if (conf?.overall != null) {
      store.confidenceScore = Math.round(conf.overall * 100);
    }
    if (sched && sched.float_days != null) {
      store.scheduleFloatDays = sched.float_days;
    }
    this.updateHeaderGauges();
    this.dom.modalHmacToken.textContent = card.human_code || "—";
    store.stagedApproval = { id: card.approval_id, humanCode: card.human_code || null, isStaged: true, card };
  }

  async openApprovalGateModal() {
    let card = null;
    try {
      const res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/approvals/pending`, { timeoutMs: 4000 });
      card = res && res.success ? res.data : null;
    } catch (err) {
      this.showToast(`Could not load the approval: ${err.message || err}`, "danger");
      return;
    }
    if (!card) {
      this.showToast("Nothing is waiting for approval in this job.", "info");
      this.updateActionRequiredBadge(false);
      return;
    }
    this.modalDismissedByUser = false;
    this.updateActionRequiredBadge(false);
    this.renderApprovalCard(card);
    this.dom.modalOverlay.classList.add("open");
    const body = this.dom.modalOverlay.querySelector(".modal-body-content");
    if (body) body.scrollTop = 0;
  }

  async handleApprovalDecision(isApproved) {
    const modalButtons = [this.dom.btnModalApprove, this.dom.btnModalReject];
    await this.withButtonLock(modalButtons, async () => {
      const feedback = this.dom.approvalFeedbackText.value.trim();
      const nameInput = document.getElementById("approval-decided-by");
      const decidedBy = nameInput ? nameInput.value.trim() : "";
      const approvalId = store.stagedApproval?.id;
      if (!approvalId) {
        this.showToast("There is no staged approval to decide.", "danger");
        return;
      }
      if (!decidedBy) {
        this.showToast("Type your name: the decision is logged with it.", "danger");
        return;
      }
      if (!isApproved && !feedback) {
        this.showToast("Say why you reject: a note is required.", "danger");
        return;
      }
      let res;
      try {
        res = await this.apiFetch(
          `/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/approvals/${encodeURIComponent(approvalId)}/decision`,
          { method: "POST", body: JSON.stringify({ decision: isApproved ? "APPROVE" : "REJECT", notes: feedback, decided_by: decidedBy }) }
        );
      } catch (err) {
        this.showToast(`The server did not accept the decision: ${err.message || err}`, "danger");
        return;                                    // the modal stays open: nothing was decided
      }
      this.modalDismissedByUser = true;
      this.handledApprovalIds.add(approvalId);
      try { localStorage.setItem("amber_handled_approvals", JSON.stringify(Array.from(this.handledApprovalIds))); } catch (_) {}
      store.stagedApproval.isStaged = false;
      this.updateActionRequiredBadge(false);
      this.dom.modalOverlay.classList.remove("open");
      this.dom.approvalFeedbackText.value = "";
      const status = res?.data?.job_status || res?.data?.status || "";
      this.showToast(isApproved ? `Approved by ${decidedBy}. The server ran the action${status ? " (job " + status + ")" : ""}.` : `Rejected by ${decidedBy}.`, isApproved ? "success" : "danger");
      this.addThoughtCard({
        time: new Date().toLocaleTimeString("en-US", { hour12: false }),
        agent: "conductor",
        agentLabel: "Conductor",
        thought: `<strong>${isApproved ? "APPROVED" : "REJECTED"}</strong> by ${this.escapeHtml(decidedBy)}. Approval <code>${approvalId}</code> is recorded on the server${feedback ? "; note: " + this.escapeHtml(feedback) : ""}.`,
        tool: null,
        citations: []
      });
      this.startPolling(store.activeJobId);        // the job, its steps and the journal are re-read from the server
      this.renderAll();
    });
  }

  // --------------------------------------------------------------------------
  // Simulation Stepper: Multi-Day Time Advance (+1d, +3d, +7d, Reset)
  // --------------------------------------------------------------------------
  async advanceSimulation(days, reset = false) {
    const stepperButtons = [this.dom.btnSimReset, this.dom.btnSimStep1, this.dom.btnSimStep3, this.dom.btnSimStep7];
    await this.withButtonLock(stepperButtons, async () => {
      if (reset) {
        this.showToast("The clock belongs to the job: start a new job to begin again from the baseline date.", "info");
        return;
      }
      if (!store.activeJobId) {
        this.showToast("Start a job first: the clock moves for a job.", "info");
        return;
      }
      let res;
      try {
        res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/advance-time`, { method: "POST", body: JSON.stringify({ days: days, days_to_advance: days }), timeoutMs: 120000 });
      } catch (err) {
        this.showToast(`The clock could not be advanced: ${err.message || err}`, "danger");
        return;
      }
      const data = (res && res.data) || {};
      const when = data.current_virtual_time ? new Date(data.current_virtual_time) : store.virtualDate;
      for (const h of data.handled_events || []) {
        this.addThoughtCard({
          time: new Date().toLocaleTimeString("en-US", { hour12: false }), agent: "conductor",
          agentLabel: h.suspected_prompt_injection ? "SECURITY" : "Conductor",
          thought: `<strong>${this.escapeHtml(h.event_id)}</strong> (${this.escapeHtml(h.event_type)}): ${this.escapeHtml(h.summary || h.outcome)}`, tool: null, citations: []
        });
      }
      store.virtualDate = when;
      this.showToast(`Clock +${days} day(s): ${(data.handled_events || []).length} event(s) handled.`, "info");
      await this.loadProjectContext();
      await this.refreshJob();
      this.startPolling(store.activeJobId);
    });
  }

  // --------------------------------------------------------------------------
  // Crash & Restart Agent Test (Ledger Recovery)
  // --------------------------------------------------------------------------
  async injectToolFailure() {
    if (!store.activeJobId) { this.showToast("Start a job first.", "info"); return; }
    const pending = (store.job?.steps || []).filter(st => st.status === "PENDING" && st.tool_name && st.kind !== "approval_gate");
    const tool = pending.length ? pending[0].tool_name : null;
    if (!tool) { this.showToast("No step is waiting to run in this job, so there is nothing to make fail.", "info"); return; }
    try {
      const res = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/inject-failure`, { method: "POST", body: JSON.stringify({ tool, times: 5 }) });
      this.showToast(`The next 5 calls of ${tool} will fail. Run or advance the job: it retries 3 times, then asks you.`, "info");
      if (res && res.success) await this.refreshJob();
    } catch (err) {
      this.showToast(`Not available here: ${err.message || err}`, "danger");
    }
  }

  async simulateCrashAndRestart() {
    await this.withButtonLock(this.dom.btnCrashTest, async () => {
      if (!store.activeJobId) {
        this.showToast("Start a job first.", "info");
        return;
      }
      let recover;
      try {
        await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/simulate-crash?allow_sandbox=true`, { method: "POST" });
        recover = await this.apiFetch(`/api/v1/jobs/${encodeURIComponent(store.activeJobId)}/recover`, { method: "POST", timeoutMs: 60000 });
      } catch (err) {
        this.showToast(`The crash test is not available here: ${err.message || err}`, "danger");
        return;
      }
      this.dom.walTxBadge.textContent = recover && recover.success ? "RECOVERED FROM THE DATABASE" : "RECOVERY FAILED";
      await this.refreshJob();
      this.showToast("The job was recovered from the database; the journal shows what ran again and what did not.", recover && recover.success ? "success" : "danger");
    });
  }

  // --------------------------------------------------------------------------
  // Scenario Execution
  // --------------------------------------------------------------------------
  executeScenario(scenarioKey, liveMode = false) {
    this.activateTab(scenarioKey === "submittals" ? "tab-submittals" : "tab-bids");
  }

  // --------------------------------------------------------------------------
  // Theme Switching
  // --------------------------------------------------------------------------
  toggleTheme() {
    const html = document.documentElement;
    const isDark = html.getAttribute("data-theme") !== "light";
    const nextTheme = isDark ? "light" : "dark";
    html.setAttribute("data-theme", nextTheme);
    this.showToast(`Theme switched to: ${nextTheme === 'dark' ? 'Industrial Dark' : 'Trailer High-Glare Light'}`, "info");
  }

  // --------------------------------------------------------------------------
  // Toast Notifications
  // --------------------------------------------------------------------------
  showToast(message, type = "info") {
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.innerHTML = `
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg>
      <span>${message}</span>
    `;
    this.dom.toastContainer.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateX(20px)";
      setTimeout(() => toast.remove(), 250);
    }, 3500);
  }
}

// Initialize on DOMContentLoaded
document.addEventListener("DOMContentLoaded", () => {
  const app = new AmberMissionControlUI();
  app.init();
  window.amberApp = app; // Expose for verification/testing
});
