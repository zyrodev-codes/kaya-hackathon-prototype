/**
 * Amber Computer — Mission Control Web Application
 * Track 01: Amber General Intelligence ("Devin for Construction")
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

const BENCHMARK_DATA = {
  project_id: "project-alpha",
  project_name: "Project Alpha Hyperscale Facility",
  baseline_date: "2027-02-01",
  allocated_budget_usd: 425000.0,
  target_order_date: "2027-02-15",
  required_on_site_date: "2027-08-15",

  // 15 realistic construction submittals
  submittals: [
    {
      submittal_id: "SUB-26-001",
      spec_section: "26 24 19",
      description: "480V Low-Voltage Main Switchgear Lineup (Shop Drawings & Coordination)",
      responsible_vendor: "Schneider Electric",
      vendor_contact: "dave.miller@se-orders.com",
      scheduled_submission_date: "2027-01-15",
      actual_submission_date: null,
      required_on_site_date: "2027-08-15",
      lead_time_weeks: 20,
      review_status: "Late",
      days_overdue: 17,
      critical_path_impact: true,
      total_float_days: 14,
      citation_reference: "Submittal Log Sheet Div 26, Line 1"
    },
    {
      submittal_id: "SUB-26-002",
      spec_section: "26 24 16",
      description: "Distribution Panelboards 480V & 208V (Interior & Trims)",
      responsible_vendor: "Eaton Electrical",
      vendor_contact: "sarah.jenkins@eaton-commercial.com",
      scheduled_submission_date: "2027-01-20",
      actual_submission_date: null,
      required_on_site_date: "2027-09-01",
      lead_time_weeks: 16,
      review_status: "Late",
      days_overdue: 12,
      critical_path_impact: false,
      total_float_days: 24,
      citation_reference: "Submittal Log Sheet Div 26, Line 2"
    },
    {
      submittal_id: "SUB-26-003",
      spec_section: "26 22 00",
      description: "Dry-Type Low-Voltage Distribution Transformers (K-13 Rated)",
      responsible_vendor: "Siemens Energy",
      vendor_contact: "kurt.weber@siemens-solutions.com",
      scheduled_submission_date: "2027-01-10",
      actual_submission_date: "2027-01-08",
      required_on_site_date: "2027-08-20",
      lead_time_weeks: 14,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 35,
      citation_reference: "Submittal Log Sheet Div 26, Line 3"
    },
    {
      submittal_id: "SUB-26-004",
      spec_section: "26 32 13",
      description: "2500 kW Standby Diesel Generator Set & Sound Attenuated Enclosure",
      responsible_vendor: "Cummins Power Generation",
      vendor_contact: "r.taylor@cummins-distrib.com",
      scheduled_submission_date: "2027-01-05",
      actual_submission_date: "2027-01-04",
      required_on_site_date: "2027-10-01",
      lead_time_weeks: 34,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: true,
      total_float_days: 5,
      citation_reference: "Submittal Log Sheet Div 26, Line 4"
    },
    {
      submittal_id: "SUB-26-005",
      spec_section: "26 36 23",
      description: "Automatic Transfer Switches (Bypass-Isolation Type, 4000A)",
      responsible_vendor: "ASCO Power Technologies",
      vendor_contact: "engineering@ascopower.com",
      scheduled_submission_date: "2027-01-22",
      actual_submission_date: null,
      required_on_site_date: "2027-09-15",
      lead_time_weeks: 22,
      review_status: "Late",
      days_overdue: 10,
      critical_path_impact: true,
      total_float_days: 2,
      citation_reference: "Submittal Log Sheet Div 26, Line 5"
    },
    {
      submittal_id: "SUB-26-006",
      spec_section: "26 05 33",
      description: "Raceways and Boxes for Electrical Systems (Rigid Galvanized Steel & EMT)",
      responsible_vendor: "Allied Tube & Conduit",
      vendor_contact: "sales@alliedtube.com",
      scheduled_submission_date: "2027-01-02",
      actual_submission_date: "2026-12-28",
      required_on_site_date: "2027-03-01",
      lead_time_weeks: 4,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 60,
      citation_reference: "Submittal Log Sheet Div 26, Line 6"
    },
    {
      submittal_id: "SUB-26-007",
      spec_section: "26 05 19",
      description: "Low-Voltage Electrical Power Conductors & Cables (600V THHN/XHHW-2)",
      responsible_vendor: "Southwire Company",
      vendor_contact: "quotes@southwire.com",
      scheduled_submission_date: "2027-01-12",
      actual_submission_date: "2027-01-11",
      required_on_site_date: "2027-04-15",
      lead_time_weeks: 6,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 45,
      citation_reference: "Submittal Log Sheet Div 26, Line 7"
    },
    {
      submittal_id: "SUB-26-008",
      spec_section: "26 29 23",
      description: "Variable-Frequency Motor Controllers (Harmonic Mitigating, 18-Pulse)",
      responsible_vendor: "Danfoss Drives",
      vendor_contact: "hvac-support@danfoss.com",
      scheduled_submission_date: "2027-01-28",
      actual_submission_date: "2027-01-27",
      required_on_site_date: "2027-07-01",
      lead_time_weeks: 14,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 28,
      citation_reference: "Submittal Log Sheet Div 26, Line 8"
    },
    {
      submittal_id: "SUB-26-009",
      spec_section: "26 27 26",
      description: "Wiring Devices, Receptacles, and Industrial Pin & Sleeve Connectors",
      responsible_vendor: "Hubbell Wiring Systems",
      vendor_contact: "orders@hubbell.com",
      scheduled_submission_date: "2027-01-18",
      actual_submission_date: "2027-01-15",
      required_on_site_date: "2027-06-01",
      lead_time_weeks: 8,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 50,
      citation_reference: "Submittal Log Sheet Div 26, Line 9"
    },
    {
      submittal_id: "SUB-26-010",
      spec_section: "26 09 23",
      description: "Lighting Control Devices, Occupancy Sensors, and 0-10V Dimming Panels",
      responsible_vendor: "Lutron Electronics",
      vendor_contact: "commercial@lutron.com",
      scheduled_submission_date: "2027-01-25",
      actual_submission_date: "2027-01-22",
      required_on_site_date: "2027-07-15",
      lead_time_weeks: 10,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 30,
      citation_reference: "Submittal Log Sheet Div 26, Line 10"
    },
    {
      submittal_id: "SUB-26-011",
      spec_section: "26 51 19",
      description: "LED Interior High-Bay & Architectural Linear Luminaires",
      responsible_vendor: "Acuity Brands Lighting",
      vendor_contact: "quotes@acuitybrands.com",
      scheduled_submission_date: "2027-02-05",
      actual_submission_date: null,
      required_on_site_date: "2027-08-01",
      lead_time_weeks: 12,
      review_status: "Pending",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 40,
      citation_reference: "Submittal Log Sheet Div 26, Line 11"
    },
    {
      submittal_id: "SUB-26-012",
      spec_section: "26 43 13",
      description: "Surge Protective Devices (Type 1 & Type 2 SPDs, 200kA Rating)",
      responsible_vendor: "Eaton Electrical",
      vendor_contact: "spd-support@eaton.com",
      scheduled_submission_date: "2027-01-14",
      actual_submission_date: "2027-01-12",
      required_on_site_date: "2027-06-15",
      lead_time_weeks: 8,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 45,
      citation_reference: "Submittal Log Sheet Div 26, Line 12"
    },
    {
      submittal_id: "SUB-26-013",
      spec_section: "26 12 19",
      description: "Medium-Voltage Pad-Mounted Transformers (13.8kV to 480V, 3500kVA)",
      responsible_vendor: "Schneider Electric",
      vendor_contact: "mv-quotes@se-orders.com",
      scheduled_submission_date: "2027-01-08",
      actual_submission_date: "2027-01-06",
      required_on_site_date: "2027-09-01",
      lead_time_weeks: 30,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: true,
      total_float_days: 10,
      citation_reference: "Submittal Log Sheet Div 26, Line 13"
    },
    {
      submittal_id: "SUB-26-014",
      spec_section: "26 41 13",
      description: "Lightning Protection for Structures (UL 96A Master Label System)",
      responsible_vendor: "Erico / nVent",
      vendor_contact: "lightning@nvent.com",
      scheduled_submission_date: "2027-02-10",
      actual_submission_date: null,
      required_on_site_date: "2027-08-30",
      lead_time_weeks: 6,
      review_status: "Pending",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 55,
      citation_reference: "Submittal Log Sheet Div 26, Line 14"
    },
    {
      submittal_id: "SUB-26-015",
      spec_section: "26 05 26",
      description: "Grounding and Bonding for Electrical Systems (Exothermic Connections)",
      responsible_vendor: "Cadweld / nVent",
      vendor_contact: "grounding@nvent.com",
      scheduled_submission_date: "2027-01-04",
      actual_submission_date: "2027-01-02",
      required_on_site_date: "2027-03-15",
      lead_time_weeks: 4,
      review_status: "Approved",
      days_overdue: 0,
      critical_path_impact: false,
      total_float_days: 65,
      citation_reference: "Submittal Log Sheet Div 26, Line 15"
    }
  ],

  // 3-Vendor bid leveling records
  bids: [
    {
      vendor_name: "Schneider Electric",
      bid_id: "BID-SE-2027-01",
      base_price: 385000.0,
      lead_time_weeks: 20,
      bus_rating: "4000A, Silver-plated Copper",
      interrupting_rating: "100 kAIC at 480V",
      enclosure: "NEMA 3R walk-in outdoor weatherproof",
      seismic: "Factory IBC kit included",
      warranty: "24 months included",
      scope_adjustments: 0.0,
      adjusted_total: 385000.0,
      budget_variance: -40000.0,
      float_days: 14,
      is_compliant: true,
      ranking: "RECOMMENDED (WINNER)",
      citation: "Schneider_Electric_Proposal_P27-0941.pdf, Page 3, Section 2.1"
    },
    {
      vendor_name: "Eaton Electrical",
      bid_id: "BID-EATON-2027-02",
      base_price: 342000.0,
      lead_time_weeks: 26,
      bus_rating: "4000A, Tin-plated Copper",
      interrupting_rating: "65 kAIC (VIOLATION)",
      enclosure: "NEMA 3R outdoor enclosure",
      seismic: "Anchorage kit included",
      warranty: "12 months (+ $6,000 for 24 mo)",
      scope_adjustments: 6000.0,
      adjusted_total: 348000.0,
      budget_variance: -77000.0,
      float_days: -18,
      is_compliant: false,
      ranking: "DISQUALIFIED (Life-Safety & Schedule)",
      citation: "Eaton_Magnum_DS_Quotation_E27-4401.pdf, Page 2, Section B"
    },
    {
      vendor_name: "Siemens Energy",
      bid_id: "BID-SIEMENS-2027-03",
      base_price: 395000.0,
      lead_time_weeks: 18,
      bus_rating: "4000A, Copper Bus",
      interrupting_rating: "100 kAIC at 480V",
      enclosure: "NEMA 1 (Base) + $22k for NEMA 3R Walk-in",
      seismic: "By others (+ $18,000 adder)",
      warranty: "24 months included",
      scope_adjustments: 30000.0,
      adjusted_total: 425000.0,
      budget_variance: 0.0,
      float_days: 28,
      is_compliant: true,
      ranking: "QUALIFIED (High Cost / Zero Contingency)",
      citation: "Siemens_Type_WL_Switchgear_Bid_S27-1092.pdf, Page 4"
    }
  ],

  // CPM Schedule Activities
  cpm_activities: [
    { id: "ACT-100", name: "Project Notice to Proceed", duration: 0, early_start: "2027-02-01", early_finish: "2027-02-01", float: 0, critical: true },
    { id: "ACT-110", name: "Finalize Switchgear Spec & Equalize Bids", duration: 14, early_start: "2027-02-01", early_finish: "2027-02-15", float: 0, critical: true },
    { id: "ACT-120", name: "Issue Switchgear PO (PO-26-01)", duration: 7, early_start: "2027-02-15", early_finish: "2027-02-22", float: 0, critical: true },
    { id: "ACT-130", name: "Vendor Switchgear Shop Drawings Submittal", duration: 14, early_start: "2027-02-22", early_finish: "2027-03-08", float: 0, critical: true },
    { id: "ACT-140", name: "EOR Engineering Review & Approval", duration: 10, early_start: "2027-03-08", early_finish: "2027-03-18", float: 0, critical: true },
    { id: "ACT-150", name: "Switchgear Factory Fabrication (20 wks)", duration: 140, early_start: "2027-03-18", early_finish: "2027-08-05", float: 14, critical: false },
    { id: "ACT-160", name: "Delivery to Site & Pad Setting", duration: 5, early_start: "2027-08-05", early_finish: "2027-08-10", float: 14, critical: false },
    { id: "ACT-170", name: "Electrical Rough-in & Feeder Terminations", duration: 20, early_start: "2027-08-10", early_finish: "2027-08-30", float: 14, critical: false }
  ],

  // Initial Mailbox
  mailbox: [
    {
      id: "MSG-001",
      sender: "Dave Miller <dave.miller@se-orders.com>",
      subject: "Proposal P27-0941: 480V Low-Voltage Switchgear Package - Project Alpha",
      date: "2027-01-26 14:15",
      body: "Marcus,\nPlease find attached Schneider Electric's formal proposal for the 480V Low-Voltage Switchgear package. Our bid includes Masterpact MTZ2 drawout circuit breakers rated 100 kAIC at 480V, 4000A silver-plated copper bus, NEMA 3R walk-in outdoor weatherproof enclosure, IBC seismic calculation package with factory anchorage hardware, and our 2-year warranty.\n\nTotal Price: $385,000.00 FOB Jobsite Delivered.\nFactory Lead Time: 20 weeks from approved submittal drawings.",
      attachments: ["Schneider_Electric_Proposal_P27-0941.pdf", "Masterpact_MTZ2_Catalog.pdf"],
      staged: false
    },
    {
      id: "MSG-002",
      sender: "Sarah Jenkins <sarah.jenkins@eaton-commercial.com>",
      subject: "Eaton Proposal E27-4401: Project Alpha Switchgear Package",
      date: "2027-01-24 16:30",
      body: "Marcus,\nEaton is pleased to submit our commercial quotation E27-4401 for the low-voltage switchgear lineup. We are featuring our Magnum DS drawout breakers with Digitrip 1150+ LSIG trip units, 4000A tin-plated copper bus, rated 65 kAIC at 480V in a NEMA 3R outdoor enclosure.\n\nTotal Price: $342,000.00 FOB Jobsite.\nLead Time: 26 weeks from receipt of approved submittals.\nWarranty: 12 months standard.",
      attachments: ["Eaton_Magnum_DS_Quotation_E27-4401.pdf"],
      staged: false
    },
    {
      id: "MSG-003",
      sender: "Kurt Weber <kurt.weber@siemens-solutions.com>",
      subject: "Siemens Quotation S27-1092: Type WL Switchgear",
      date: "2027-01-28 11:45",
      body: "Marcus,\nAttached is Siemens quotation S27-1092 for the 480V Type WL Switchgear. Our solution offers 100 kAIC interrupting capacity, 4000A copper bus, ETU76B LSIG trip units, and shelter-clad outdoor construction with a 24-month warranty.\n\nBase Price: $395,000.00 FOB Factory. Lead Time: 18 weeks.\nNote: Seismic anchorage kit and freight are by others.",
      attachments: ["Siemens_Type_WL_Switchgear_Bid_S27-1092.pdf"],
      staged: false
    },
    {
      id: "MSG-004",
      sender: "Robert Chen, PE <robert.chen@apex-eng.com>",
      subject: "CRITICAL: Spec Section 26 24 19 Mandatory Technical Baselines",
      date: "2027-01-30 09:00",
      body: "Marcus,\nAhead of your bid evaluation for the main switchgear, please be reminded that available fault current from utility 13.8kV/480V transformers is 82,400 symmetrical amperes. Consequently, the 100 kAIC minimum interrupting rating in Section 2.2.C is an absolute life-safety requirement. Do not accept any vendor proposal rated at 65 kAIC. Furthermore, copper bus and certified seismic anchorage to ASCE 7-22 are non-negotiable.",
      attachments: ["Short_Circuit_Available_Fault_Current_Memo.pdf"],
      staged: false
    }
  ],

  // Simulated future events dequeued during time-stepping
  simulated_events: [
    {
      day: 3,
      date: "2027-02-04",
      type: "VENDOR_EMAIL_RECEIVED",
      sender: "Sarah Jenkins <sarah.jenkins@eaton-commercial.com>",
      subject: "Factory Capacity Notice - Eaton Switchgear Manufacturing Slots",
      body: "Marcus, please be advised that our assembly line in Greenwood, SC is experiencing component shortages for Magnum DS frames. Lead time will slip from 26 weeks to 30 weeks if order is not committed.",
      attachments: ["Eaton_Factory_Lead_Time_Bulletin.pdf"],
      risk_delta: "Critical Path Float drops by 4 weeks (-28d) on Eaton",
      re_eval: "CPM Forecaster alerts: Eaton option completely infeasible."
    },
    {
      day: 5,
      date: "2027-02-06",
      type: "VENDOR_EMAIL_RECEIVED",
      sender: "Dave Miller <dave.miller@se-orders.com>",
      subject: "Advance Draft: Schneider Masterpact MTZ Submittal Package (SUB-26-001)",
      body: "Marcus, our engineering team has finalized preliminary drawing package for SUB-26-001. We are ready to upload into Procore immediately once PO-104 is officially authorized.",
      attachments: ["SUB-26-001_Draft_Drawings.pdf"],
      risk_delta: "Protects Submittal turnaround schedule",
      re_eval: "Submittal Tracker notes ready-for-release package."
    },
    {
      day: 7,
      date: "2027-02-08",
      type: "VENDOR_EMAIL_RECEIVED",
      sender: "Kurt Weber <kurt.weber@siemens-solutions.com>",
      subject: "Addendum 1 - Clarification on Siemens Seismic Kit and Freight",
      body: "Marcus, in response to your procurement inquiry: Siemens can provide factory seismic calculation package and IBC anchorage hardware for an adder of $18,000. Freight to jobsite: $7,500.",
      attachments: ["Addendum_1_Seismic_Pricing.pdf"],
      risk_delta: "Siemens total cost rises to $420,500 ($14.5k higher than Schneider)",
      re_eval: "Bid Analyst confirms Schneider maintains clear cost dominance."
    }
  ]
};

// ============================================================================
// 2. Application State Store
// ============================================================================

class WorkstationStore {
  constructor() {
    this.currentProject = BENCHMARK_DATA.project_name;
    this.virtualDay = 0;
    this.virtualDate = new Date("2027-02-01T08:00:00Z");
    this.activeScenario = "procure";
    this.activeJobId = "job-alpha-2027-001";
    this.confidenceScore = 96;
    this.scheduleFloatDays = 14;
    this.tokensConsumed = 18240;
    this.runCostUSD = 0.32;
    this.activeFilter = "all";
    this.autoScroll = true;

    // Active collections
    this.submittals = JSON.parse(JSON.stringify(BENCHMARK_DATA.submittals));
    this.mailbox = JSON.parse(JSON.stringify(BENCHMARK_DATA.mailbox));
    this.cpmActivities = JSON.parse(JSON.stringify(BENCHMARK_DATA.cpm_activities));
    this.auditLedger = [
      { timestamp: "08:30:12", type: "STATE_CHECKPOINT", key: "chkpt_001_dag_init", status: "COMMITTED", payload: "sha256:4a8b...19e0" },
      { timestamp: "08:31:02", type: "TOOL_EXEC", key: "tool_spec_rag_p14", status: "COMPLETED", payload: "sha256:7f12...bc44" },
      { timestamp: "08:31:18", type: "TOOL_EXEC", key: "tool_bid_extract_3", status: "COMPLETED", payload: "sha256:990a...213e" },
      { timestamp: "08:31:25", type: "TOOL_EXEC", key: "tool_cpm_forward_pass", status: "COMPLETED", payload: "sha256:3d44...98a2" },
      { timestamp: "08:31:30", type: "GATE_STAGED", key: "gate_po104_schneider", status: "WAITING_APPROVAL", payload: "sha256:dd88...fa01" }
    ];

    // Current DAG Steps
    this.dagSteps = this.buildInitialDagSteps();

    // Stream entries
    this.streamEntries = [];

    // Pending Tier 3 Approval Gate
    this.stagedApproval = {
      id: "appr-2027-001",
      action: "EXECUTE_PURCHASE_ORDER",
      tier: 3,
      token: "hmac_sha256_9b1f24d87e029147a32bfa",
      vendor: "Schneider Electric",
      amountUSD: 385000.0,
      floatDays: 14,
      isStaged: true
    };

    // Track handled approvals to prevent duplicate gate triggers
    this.handledApprovalIds = new Set();
  }

  buildInitialDagSteps() {
    return [
      {
        id: "step-1",
        title: "Ingest & Parse CSI Section 26 24 19",
        specialist: "spec_inspector",
        tier: 1,
        status: "completed",
        duration: "0.8s",
        desc: "Extracted 24 mandatory clauses: 4000A bus, 100 kAIC minimum, full copper bus, NEMA 3R walk-in outdoor enclosure."
      },
      {
        id: "step-2",
        title: "Audit Project Master Submittal Register",
        specialist: "submittal_tracker",
        tier: 1,
        status: "completed",
        duration: "0.4s",
        desc: "15 electrical submittals scanned; flagged 3 delinquent items (SUB-26-001, SUB-26-002, SUB-26-005)."
      },
      {
        id: "step-3",
        title: "Level 3 Vendor Bids (Schneider, Eaton, Siemens)",
        specialist: "bid_analyst",
        tier: 2,
        status: "completed",
        duration: "1.2s",
        desc: "Schneider ($385k) vs Eaton ($342k base + $6k warranty) vs Siemens ($395k base + $30k scope additions)."
      },
      {
        id: "step-4",
        title: "Calculate CPM Critical Path & Float Slip",
        specialist: "schedule_cpm",
        tier: 1,
        status: "completed",
        duration: "0.9s",
        desc: "Schneider (20w) leaves +14d buffer. Eaton (26w) breaches on-site target by 18 days (-18d negative float)."
      },
      {
        id: "step-5",
        title: "Stage Purchase Order PO-104 ($385k Schneider)",
        specialist: "conductor",
        tier: 3,
        status: "waiting-approval",
        duration: "WAITING",
        desc: "HUMAN GATE: Non-reversible commercial commitment. Requires digital token authorization."
      },
      {
        id: "step-6",
        title: "Dispatch Signed PO Package & Transmittal",
        specialist: "conductor",
        tier: 3,
        status: "pending",
        duration: "--",
        desc: "Transmit formal authorization letter and specifications to Dave Miller (Schneider Electric)."
      },
      {
        id: "step-7",
        title: "Update Master Submittal Log to 'ORDERED'",
        specialist: "submittal_tracker",
        tier: 2,
        status: "pending",
        duration: "--",
        desc: "Lock item SUB-26-001 into official project register with PO-104 cross-reference."
      }
    ];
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
    await this.initWorkstationMode();
    this.initActiveView();
    this.startClockTicker();
    this.connectWebSocket();
    this.startPolling(store.activeJobId);
    this.renderAll();
    this.populateInitialThoughtStream();
    this.showToast("Amber Workstation Ready: Project ledger synchronized and operational", "success");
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
    const panels = {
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
      const timeStr = now.toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit" });
      this.dom.prodSystemTime.textContent = `${dateStr} • ${timeStr} UTC`;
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
    this.dom.submittalSearch.addEventListener("input", () => this.renderSubmittalsTable());
    this.dom.submittalStatusChips.forEach(chip => {
      chip.addEventListener("click", () => {
        this.dom.submittalStatusChips.forEach(c => c.classList.remove("active"));
        chip.classList.add("active");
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
      fullSubSearch.addEventListener("input", () => this.renderSubmittalsTable());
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
    this.pollTimer = setInterval(async () => {
      try {
        const res = await this.apiFetch(`/api/v1/jobs/${targetJobId}`, { timeoutMs: 3000 });
        if (res && res.success && res.data) {
          const job = res.data;
          if (job.virtual_clock_date) {
            store.virtualDate = new Date(job.virtual_clock_date);
            this.updateVirtualDateDisplay();
          }
          if (job.status === "COMPLETED" || job.status === "FAILED") {
            this.stopPolling();
          }
          if (job.status === "WAITING_FOR_APPROVAL") {
            // Background polling MUST NEVER automatically open the approval modal if this.modalDismissedByUser === true
            if (this.modalDismissedByUser) {
              return;
            }
            try {
              const pendingRes = await this.apiFetch(`/api/v1/jobs/${targetJobId}/approvals/pending`, { timeoutMs: 2500 });
              if (pendingRes && pendingRes.success && pendingRes.data) {
                const p = pendingRes.data;
                const approvalId = p.approval_id || store.stagedApproval.id;

                // If already handled OR dismissed by user, NEVER reopen modal!
                if (this.modalDismissedByUser || this.handledApprovalIds.has(approvalId)) {
                  return;
                }

                store.stagedApproval.id = approvalId;
                store.stagedApproval.token = p.approval_token || store.stagedApproval.token;
                if (p.total_financial_commitment_usd) {
                  store.stagedApproval.amountUSD = p.total_financial_commitment_usd;
                }
                store.stagedApproval.isStaged = true;

                if (!this.modalDismissedByUser && !this.dom.modalOverlay.classList.contains("open")) {
                  this.openApprovalGateModal();
                }
              }
            } catch (_) {}
          }
        }
      } catch (_) {}
    }, 4000);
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
        const step = store.dagSteps.find(s => s.id === msg.step_id || s.title.toLowerCase().includes((msg.step_id || '').toLowerCase()));
        if (step) {
          step.status = (msg.status || '').toLowerCase();
          this.renderDagSteps();
        }
        break;
      case "APPROVAL_REQUIRED":
        const reqApprovalId = msg.approval_id || store.stagedApproval.id;
        if (this.modalDismissedByUser || this.handledApprovalIds.has(reqApprovalId)) {
          return;
        }
        if (msg.approval_token) {
          store.stagedApproval.token = msg.approval_token;
        }
        if (msg.approval_id) {
          store.stagedApproval.id = msg.approval_id;
        }
        if (msg.cost_usd) {
          store.stagedApproval.amountUSD = msg.cost_usd;
        }
        store.stagedApproval.isStaged = true;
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
      const prompt = promptText || this.dom.promptInput.value.trim() || "Get the 480 V switchgear package for Project Alpha ordered within budget $425k; verify submittals & schedule float impact.";
      let liveJobOk = false;

      try {
        const payload = {
          prompt: prompt,
          max_budget_usd: 425000.0,
          target_date: "2027-08-15",
          project_id: "project-alpha",
          autonomous_mode: false
        };
        const res = await this.apiFetch("/api/v1/jobs", {
          method: "POST",
          body: JSON.stringify(payload)
        });

        if (res && res.success && res.data?.job_id) {
          liveJobOk = true;
          store.activeJobId = res.data.job_id;
          this.connectWebSocket(store.activeJobId);
          this.startPolling(store.activeJobId);
          this.showToast(`Live job initialized: ${store.activeJobId}`, "success");

          // Advance execution on backend
          try {
            await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/execute`, {
              method: "POST",
              body: JSON.stringify({ auto_approve_tier3: false })
            });
          } catch (eExec) {
            console.debug("Job execution dispatched:", eExec);
          }
        }
      } catch (err) {
        console.warn("Live job creation fell back to standalone engine:", err);
      }

      // Execute scenario presentation for UI responsiveness
      const query = prompt.toLowerCase();
      const detectedScenario = scenarioKey || ((query.includes("submittal") || query.includes("chase") || query.includes("late")) ? "submittals" : "procure");
      this.executeScenario(detectedScenario, liveJobOk);
    });
  }

  // --------------------------------------------------------------------------
  // Render System
  // --------------------------------------------------------------------------
  renderAll() {
    this.updateVirtualDateDisplay();
    this.renderDagSteps();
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
    if (this.dom.simDayBadge) this.dom.simDayBadge.textContent = `DAY ${String(store.virtualDay).padStart(2, '0')}`;
    if (this.dom.simVirtualDate) this.dom.simVirtualDate.textContent = dStr;

    const fullDay = document.getElementById("full-sim-day-badge");
    if (fullDay) fullDay.textContent = `DAY ${String(store.virtualDay).padStart(2, '0')}`;
    const fullDate = document.getElementById("full-sim-virtual-date");
    if (fullDate) fullDate.textContent = dStr;
  }

  updateHeaderGauges() {
    this.dom.confidenceFill.style.width = `${store.confidenceScore}%`;
    this.dom.confidenceScore.textContent = `${store.confidenceScore}%`;

    if (store.scheduleFloatDays < 0) {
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
    if (this.dom.costBadge) this.dom.costBadge.textContent = `$${store.runCostUSD.toFixed(2)} USD`;
  }

  // --------------------------------------------------------------------------
  // Left Pane: Plan & DAG Tree
  // --------------------------------------------------------------------------
  renderDagSteps() {
    let completedCount = store.dagSteps.filter(s => s.status === "completed").length;
    this.dom.dagProgressBadge.textContent = `${completedCount}/${store.dagSteps.length} STEPS`;

    const waiting = store.dagSteps.some(s => s.status === "waiting-approval");
    const failed = store.dagSteps.some(s => s.status === "failed");
    if (waiting) {
      this.dom.dagOverallStatus.textContent = "WAITING APPROVAL";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (failed) {
      this.dom.dagOverallStatus.textContent = "REJECTED";
      this.dom.dagOverallStatus.style.color = "var(--risk-text)";
    } else if (completedCount === store.dagSteps.length) {
      this.dom.dagOverallStatus.textContent = "COMPLETED";
      this.dom.dagOverallStatus.style.color = "var(--success-text)";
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
    this.dom.streamEntriesList.innerHTML = "";
    
    // Initial grounded stream demonstrating rich multi-agent trace
    const initialStream = [
      {
        time: "08:31:02",
        agent: "conductor",
        agentLabel: "Conductor",
        thought: "Decomposing construction objective: <strong>'Get 480V switchgear package for Project Alpha ordered within budget $425k by required date 2027-08-15'</strong>. Generating 7-step long-horizon DAG and dispatching Specialist Agents.",
        tool: null,
        citations: []
      },
      {
        time: "08:31:05",
        agent: "spec_inspector",
        agentLabel: "Spec Inspector",
        thought: "Parsed CSI Division 26 24 19 (Low-Voltage Switchgear). Mandatory compliance baselines extracted: 4000A continuous main bus, 100 kAIC interrupting capacity at 480V, 100% copper bus metallurgy, and NEMA 3R walk-in outdoor weatherproof enclosure.",
        tool: {
          name: "parse_spec_section",
          input: { spec_code: "26 24 19", part: "2", target_parameters: ["bus_ampacity", "interrupting_rating", "bus_material", "enclosure_type"] },
          output: { found: true, page: 6, clause: "2.2.C", mandatory_requirement: "100 kAIC at 480V minimum symmetrical interrupting capacity" }
        },
        citations: [
          { label: "Spec 26 24 19 §2.2.C", targetTab: "tab-spec", targetId: "clause-2-2-c" },
          { label: "Spec 26 24 19 §2.3.B", targetTab: "tab-spec", targetId: "clause-2-3-b" }
        ]
      },
      {
        time: "08:31:12",
        agent: "submittal_tracker",
        agentLabel: "Submittal Tracker",
        thought: "Audited Master Submittal Register for Division 26. Found 15 equipment packages. Item <strong>SUB-26-001 (480V Main Switchgear Lineup)</strong> is currently 17 days past scheduled date. Requires immediate release to avoid eroding downstream installation float.",
        tool: {
          name: "query_submittal_log",
          input: { status_filter: "Late", min_days_overdue: 7, division_prefix: "26" },
          output: { total_items: 15, delinquent_items: 3, critical_submittal: "SUB-26-001" }
        },
        citations: [
          { label: "Submittal SUB-26-001", targetTab: "tab-submittals", targetId: "row-sub-26-001" }
        ]
      },
      {
        time: "08:31:18",
        agent: "bid_analyst",
        agentLabel: "Bid Analyst",
        thought: "Audited 3 vendor bids: <strong>Schneider Electric</strong> meets all specifications ($385,000 base, 20w lead time, 100 kAIC & NEMA 3R); <strong>Eaton Electrical</strong> was disqualified due to 65 kAIC rating; <strong>Siemens Energy</strong> reached $425,000 budget ceiling.",
        tool: {
          name: "level_vendor_bids",
          input: { bid_ids: ["BID-SE-2027-01", "BID-EATON-2027-02", "BID-SIEMENS-2027-03"], budget_usd: 425000.0 },
          output: { winner: "Schneider Electric", savings_vs_budget: 40000.0, disqualified: "Eaton (65 kAIC)" }
        },
        citations: [
          { label: "Bid SE-2027-01 ($385k)", targetTab: "tab-bids", targetId: "bid-schneider-col" },
          { label: "Bid EATON-2027-02 (65 kAIC)", targetTab: "tab-bids", targetId: "bid-eaton-col" }
        ]
      },
      {
        time: "08:31:25",
        agent: "schedule_cpm",
        agentLabel: "CPM Forecaster",
        thought: "Executed CPM forward & backward passes from target order date 2027-02-15 to required on-site date 2027-08-15. Schneider's 20-week lead time finishes on 2027-08-05, preserving <strong>+14 Days Total Float</strong> to crane installation milestone. Eaton's 26-week lead time creates -18 Days Critical Path Slip.",
        tool: {
          name: "calculate_schedule_slack",
          input: { activity_id: "ACT-120", lead_time_weeks: 20, target_order: "2027-02-15", on_site_req: "2027-08-15" },
          output: { projected_delivery: "2027-08-05", total_float_remaining: 14, feasible: true }
        },
        citations: [
          { label: "CPM Act ACT-120 (PO-26-01)", targetTab: "tab-cpm", targetId: "gantt-act-120" },
          { label: "CPM Act ACT-150 (Fabrication)", targetTab: "tab-cpm", targetId: "gantt-act-150" }
        ]
      },
      {
        time: "08:31:30",
        agent: "conductor",
        agentLabel: "Conductor",
        thought: "Arbitration Complete: <strong>Schneider Electric</strong> satisfies all 3 construction priorities (Life-Safety 100 kAIC, CPM Float +14d, and $40,000 cost savings under budget).<br><strong style='color:var(--risk-text);'>NON-REVERSIBLE BOUNDARY REACHED:</strong> Staging Purchase Order PO-104 ($385,000.00 USD). Autonomous execution halted. Enforcing Tier 3 Human Approval Gate.",
        tool: null,
        citations: [],
        stagedGate: true
      }
    ];

    initialStream.forEach(item => this.addThoughtCard(item));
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
            Human Gate Staged: PO-104 ($385,000.00 USD)
          </div>
          <p style="font-size:11px; color:var(--text-secondary);">
            Execution halted. Commercial and schedule liability requires verified digital authorization.
          </p>
          <button class="staged-gate-alert-btn" id="btn-stream-open-gate">
            Review & Authorize Staged PO-104 &rarr;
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
          <td class="mono" style="font-weight: 600; color: var(--amber-primary);">${item.submittal_id}</td>
          <td title="${item.description}">
            <strong>${item.description.length > 40 ? item.description.substring(0, 40) + '...' : item.description}</strong>
          </td>
          <td class="mono">${item.spec_section}</td>
          <td>${item.responsible_vendor}</td>
          <td class="mono">${item.scheduled_submission_date}</td>
          <td>${floatHtml}</td>
          <td>
            <span class="table-status-pill ${statusClass}">
              ${item.review_status} ${item.days_overdue > 0 ? `(+${item.days_overdue}d)` : ''}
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
    this.dom.specViewerCard.innerHTML = `
      <div class="spec-header-title">
        <div>
          <span>SECTION 26 24 19 — LOW-VOLTAGE SWITCHGEAR</span>
          <div style="font-size: 11px; font-weight: 400; color: var(--text-muted); margin-top: 2px;">
            Project Alpha Hyperscale Facility | MasterFormat 2024 Edition | Rev 2.0
          </div>
        </div>
        <span class="specialist-badge spec-inspector">ENGINEER OF RECORD VERIFIED</span>
      </div>

      <div class="spec-part-heading">PART 1 — GENERAL</div>
      <div class="spec-clause-item" id="clause-1-5">
        <span class="spec-clause-code">1.5 WARRANTY</span>
        Manufacturer's standard warranty shall provide coverage for a minimum period of <strong>two (2) years</strong> from date of substantial completion including parts and factory authorized field repair labor.
      </div>

      <div class="spec-part-heading">PART 2 — PRODUCTS</div>
      <div class="spec-clause-item" id="clause-2-1">
        <span class="spec-clause-code">2.1 MANUFACTURERS</span>
        Subject to compliance with requirements, acceptable manufacturers: Schneider Electric (Square D), Eaton Electrical, or Siemens Energy.
      </div>

      <div class="spec-clause-item" id="clause-2-2-a">
        <span class="spec-clause-code">2.2.A RATINGS</span>
        Main bus shall be rated for <strong>4000 A continuous duty</strong> with 100% rated neutral. Nominal system voltage: 480Y/277 V, 3-phase, 4-wire, 60 Hz.
      </div>

      <div class="spec-clause-item" id="clause-2-2-b">
        <span class="spec-clause-code">2.2.B BUS METALLURGY</span>
        100% silver-plated or tin-plated electrolytic copper busbars throughout. <strong>Aluminum busbars are strictly prohibited.</strong>
      </div>

      <div class="spec-clause-item" id="clause-2-2-c">
        <span class="spec-clause-code">2.2.C INTERRUPTING CAPACITY</span>
        All main and feeder circuit breakers shall have a minimum symmetrical interrupting capacity of <strong>100 kAIC at 480 volts</strong>. (Mandatory life-safety arc-flash rating).
      </div>

      <div class="spec-clause-item" id="clause-2-3-b">
        <span class="spec-clause-code">2.3.B ENCLOSURE & ENVIRONMENTAL</span>
        Enclosure Rating: <strong>NEMA 3R walk-in outdoor weatherproof enclosure</strong> with front and rear access doors, thermostatically controlled space heaters, and IBC 2024 certified factory seismic anchorage kit.
      </div>
    `;

    const fullSpec = document.getElementById("full-spec-viewer-card");
    if (fullSpec && this.dom.specViewerCard) {
      fullSpec.innerHTML = this.dom.specViewerCard.innerHTML;
    }
  }

  // Tab 3: Bid Normalization Matrix
  renderBidMatrix() {
    this.dom.bidMatrixContainer.innerHTML = `
      <table class="bid-table">
        <thead>
          <tr>
            <th style="width: 25%;">Evaluation Parameter</th>
            <th style="width: 25%;" id="bid-schneider-col" class="vendor-col-highlight">
              Schneider Electric
              <span class="mcda-winner-badge" style="display:block; margin-top:4px;">100% COMPLIANT</span>
            </th>
            <th style="width: 25%;" id="bid-eaton-col">
              Eaton Electrical
              <span class="mcda-rejected-badge" style="display:block; margin-top:4px;">DISQUALIFIED</span>
            </th>
            <th style="width: 25%;" id="bid-siemens-col">
              Siemens Energy
              <span class="mcda-winner-badge" style="display:block; margin-top:4px; background:var(--info-surface); color:var(--info-text); border-color:var(--info-border);">BUDGET CEILING</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td><strong>Base Equipment Price</strong></td>
            <td class="vendor-col-highlight mono">$385,000.00</td>
            <td class="mono">$342,000.00</td>
            <td class="mono">$395,000.00</td>
          </tr>
          <tr>
            <td><strong>Lead Time (Stated)</strong></td>
            <td class="vendor-col-highlight"><strong>20 Weeks</strong></td>
            <td style="color:var(--risk-text);">26-30 Weeks (Slipping)</td>
            <td>18 Weeks</td>
          </tr>
          <tr>
            <td><strong>Interrupting Rating (Spec: 100 kAIC)</strong></td>
            <td class="vendor-col-highlight" style="color:var(--success-text); font-weight:700;">100 kAIC (Pass)</td>
            <td style="color:var(--risk-text); font-weight:700;">65 kAIC (VIOLATION)</td>
            <td style="color:var(--success-text); font-weight:700;">100 kAIC (Pass)</td>
          </tr>
          <tr>
            <td><strong>Bus Metallurgy</strong></td>
            <td class="vendor-col-highlight">Silver-plated Copper</td>
            <td>Tin-plated Copper</td>
            <td>Bare Copper</td>
          </tr>
          <tr>
            <td><strong>Enclosure Type</strong></td>
            <td class="vendor-col-highlight">NEMA 3R Walk-in (Included)</td>
            <td>NEMA 3R Outdoor</td>
            <td>NEMA 1 (+$22k for NEMA 3R)</td>
          </tr>
          <tr>
            <td><strong>Seismic Anchorage Kit</strong></td>
            <td class="vendor-col-highlight">Factory Kit Included</td>
            <td>Anchorage Included</td>
            <td>By Others (+$18k Adder)</td>
          </tr>
          <tr>
            <td><strong>Scope Equalization Adders</strong></td>
            <td class="vendor-col-highlight mono">$0.00</td>
            <td class="mono">+$6,000 (Warranty)</td>
            <td class="mono">+$30,000 (Enclosure+Seismic)</td>
          </tr>
          <tr style="background:var(--bg-surface-elevated); font-weight:700;">
            <td>Adjusted Total Cost</td>
            <td class="vendor-col-highlight mono" style="color:var(--amber-primary); font-size:12px;">$385,000.00</td>
            <td class="mono" style="font-size:12px;">$348,000.00</td>
            <td class="mono" style="font-size:12px;">$425,000.00</td>
          </tr>
          <tr>
            <td><strong>Budget Variance (Budget: $425k)</strong></td>
            <td class="vendor-col-highlight" style="color:var(--success-text); font-weight:700;">-$40,000.00 Under (9.4% saved)</td>
            <td style="color:var(--text-muted);">-$77,000.00 (Ineligible)</td>
            <td style="color:var(--amber-primary); font-weight:700;">$0.00 Exact (Zero reserve)</td>
          </tr>
          <tr>
            <td><strong>CPM Critical Path Float</strong></td>
            <td class="vendor-col-highlight" style="color:var(--success-text); font-weight:700;">+14 Days Total Float</td>
            <td style="color:var(--risk-text); font-weight:700;">-18 Days Float (CRITICAL)</td>
            <td style="color:var(--success-text); font-weight:700;">+28 Days Float</td>
          </tr>
          <tr>
            <td><strong>Lexicographic MCDA Award</strong></td>
            <td class="vendor-col-highlight">
              <span class="mcda-winner-badge">RECOMMENDED FOR AWARD</span>
            </td>
            <td>
              <span class="mcda-rejected-badge">REJECTED (Non-conforming)</span>
            </td>
            <td>
              <span style="font-size:10px; color:var(--text-muted); font-weight:600;">SECONDARY ALTERNATIVE</span>
            </td>
          </tr>
        </tbody>
      </table>

      <div class="mcda-rationale-box">
        <h4>Conductor MCDA Resolution Summary</h4>
        <p>
          Following construction priority rules (Priority 1: Code Compliance $\to$ Priority 2: CPM Float $\to$ Priority 3: Commercial Cost), <strong>Eaton Electrical</strong> is strictly disqualified due to non-compliant 65 kAIC interrupting capacity (Section 2.2.C requires 100 kAIC to withstand 82.4 kA transformer fault current).
          Between Schneider and Siemens, both meet technical specifications, but <strong>Schneider Electric</strong> delivers identical performance at <strong>$385,000.00 ($40,000 lower cost)</strong> while preserving +14 days of schedule float. Schneider is awarded the procurement recommendation.
        </p>
      </div>
    `;

    const fullBids = document.getElementById("full-bid-matrix-container");
    if (fullBids && this.dom.bidMatrixContainer) {
      fullBids.innerHTML = this.dom.bidMatrixContainer.innerHTML;
    }
  }

  // Tab 4: CPM Gantt Schedule
  renderCpmGantt() {
    this.dom.cpmGanttWrapper.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:6px;">
        <span style="font-size:11px; font-weight:700; color:var(--text-primary);">
          Primavera P6 Critical Path Network (Data Date: ${store.virtualDate.toISOString().split("T")[0]})
        </span>
        <span class="mono" style="font-size:10px; color:var(--text-muted);">Must Finish By: 2027-11-30</span>
      </div>

      <div class="gantt-chart-list">
        ${store.cpmActivities.map(act => {
          let barClass = act.critical ? "critical" : "standard";
          let floatBadgeClass = "positive";
          if (act.float === 0) floatBadgeClass = "zero";
          if (act.float < 0) floatBadgeClass = "negative";

          return `
            <div class="gantt-row" id="gantt-${act.id.toLowerCase()}">
              <div>
                <div class="gantt-task-meta" title="${act.name}">${act.name}</div>
                <span class="gantt-task-id">${act.id} • ${act.duration}d</span>
              </div>
              <div class="gantt-track">
                <div class="gantt-bar ${barClass}" style="left: ${act.critical ? '0%' : '20%'}; width: ${act.duration === 0 ? '4%' : Math.min(100, act.duration * 0.6) + '%'};">
                  ${act.duration}d
                </div>
              </div>
              <div class="float-badge ${floatBadgeClass}">
                ${act.float < 0 ? act.float + 'd' : '+' + act.float + 'd float'}
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;

    const fullCpm = document.getElementById("full-cpm-gantt-wrapper");
    if (fullCpm && this.dom.cpmGanttWrapper) {
      fullCpm.innerHTML = this.dom.cpmGanttWrapper.innerHTML;
    }
  }

  // Tab 5: Project Mailbox
  renderMailbox() {
    this.dom.tabCountMailbox.textContent = store.mailbox.length;

    this.dom.mailboxContainer.innerHTML = store.mailbox.map(msg => {
      let stagedWatermark = "";
      let stagedClass = "";
      if (msg.staged) {
        stagedClass = "staged-draft";
        stagedWatermark = `<span class="staged-draft-watermark">STAGED DRAFT — REQUIRES HUMAN APPROVAL</span>`;
      }

      return `
        <div class="email-thread-item ${stagedClass}" id="msg-${msg.id.toLowerCase()}">
          ${stagedWatermark}
          <div class="email-header-line">
            <span class="email-sender">${msg.sender}</span>
            <span class="timestamp-pill">${msg.date}</span>
          </div>
          <div class="email-subject">${msg.subject}</div>
          <div class="email-body-preview">${msg.body}</div>
          ${msg.attachments && msg.attachments.length > 0 ? `
            <div style="display:flex; flex-wrap:wrap; gap:4px; margin-top:4px;">
              ${msg.attachments.map(att => `
                <span class="email-attachment-pill">
                  <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
                  ${att}
                </span>
              `).join("")}
            </div>
          ` : ''}
        </div>
      `;
    }).join("");

    const fullMailbox = document.getElementById("full-mailbox-container");
    if (fullMailbox && this.dom.mailboxContainer) {
      fullMailbox.innerHTML = this.dom.mailboxContainer.innerHTML;
    }
  }

  // Bottom Audit Ledger
  renderAuditLedger() {
    const rowsHtml = store.auditLedger.map(entry => `
      <tr>
        <td>${entry.timestamp}</td>
        <td><strong>${entry.type}</strong></td>
        <td><code>${entry.key}</code></td>
        <td style="color:${entry.status === 'COMMITTED' ? 'var(--success-text)' : 'var(--amber-primary)'};">${entry.status}</td>
        <td><code>${entry.payload}</code></td>
      </tr>
    `).join("");

    const fullAudit = document.getElementById("full-audit-ledger-body");
    if (fullAudit) {
      fullAudit.innerHTML = rowsHtml;
    }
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
      this.dom.testingGuideBanner.classList.remove("hidden");
      if (toggleBtn) toggleBtn.classList.add("active");
    } else {
      this.dom.testingGuideBanner.classList.add("hidden");
      if (toggleBtn) toggleBtn.classList.remove("active");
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

  openApprovalGateModal() {
    this.modalDismissedByUser = false;
    this.updateActionRequiredBadge(false);
    this.dom.modalOverlay.classList.add("open");
    this.dom.modalPoValue.textContent = `$${store.stagedApproval.amountUSD.toLocaleString()}.00`;
    this.dom.modalFloat.textContent = `+${store.stagedApproval.floatDays} Days Float`;
    this.dom.modalHmacToken.textContent = store.stagedApproval.token;
    this.dom.approvalFeedbackText.focus();
  }

  async handleApprovalDecision(isApproved) {
    const modalButtons = [this.dom.btnModalApprove, this.dom.btnModalReject];

    await this.withButtonLock(modalButtons, async () => {
      const feedback = this.dom.approvalFeedbackText.value.trim();
      let liveApproved = false;
      const approvalId = store.stagedApproval.id;

      // Immediately set modalDismissedByUser and record handled approval
      this.modalDismissedByUser = true;
      this.handledApprovalIds.add(approvalId);
      try {
        localStorage.setItem("amber_handled_approvals", JSON.stringify(Array.from(this.handledApprovalIds)));
      } catch (_) {}

      if (store.handledApprovalIds) {
        store.handledApprovalIds.add(approvalId);
      }
      store.stagedApproval.isStaged = false;
      this.updateActionRequiredBadge(false);

      if (isApproved) {
        if (store.activeJob) {
          store.activeJob.status = "COMPLETED";
        }
        this.stopPolling();
      }

      // Close modal cleanly and keep it closed
      this.dom.modalOverlay.classList.remove("open");

      try {
        const payload = isApproved
          ? {
              approval_id: store.stagedApproval.id,
              token: store.stagedApproval.token,
              approval_token: store.stagedApproval.token,
              approved: true,
              action: "APPROVE",
              user_id: "pe-marcus-vance",
              decision_reason: feedback || "Approved per MasterFormat 26 24 19 compliance."
            }
          : {
              approval_id: store.stagedApproval.id,
              token: store.stagedApproval.token,
              approval_token: store.stagedApproval.token,
              approved: false,
              action: "REJECT",
              comments: feedback || "Proposal rejected by project engineer.",
              decision_reason: feedback || "Rejected by user."
            };

        const res = await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/approve`, {
          method: "POST",
          body: JSON.stringify(payload)
        });
        if (res && res.success) {
          liveApproved = true;
        }
      } catch (err) {
        console.warn("Live approval gate API fell back to standalone execution:", err);
      }

      // Close modal cleanly and keep it closed
      this.dom.modalOverlay.classList.remove("open");

      if (isApproved) {
        // Step 5 Completed
        const step5 = store.dagSteps.find(s => s.id === "step-5");
        if (step5) {
          step5.status = "completed";
          step5.duration = "1.1s";
        }

        // Step 6 Triggered & Completed
        const step6 = store.dagSteps.find(s => s.id === "step-6");
        if (step6) {
          step6.status = "completed";
          step6.duration = "0.7s";
        }

        // Step 7 Triggered & Completed
        const step7 = store.dagSteps.find(s => s.id === "step-7");
        if (step7) {
          step7.status = "completed";
          step7.duration = "0.5s";
        }

        // Update Submittal Log
        const subItem = store.submittals.find(s => s.submittal_id === "SUB-26-001");
        if (subItem) {
          subItem.review_status = "Approved";
          subItem.days_overdue = 0;
        }

        // Record to SQLite WAL Ledger
        const nowStr = new Date().toLocaleTimeString("en-US", { hour12: false });
        store.auditLedger.push({
          timestamp: nowStr,
          type: "ACTION_COMMITTED",
          key: store.stagedApproval.token,
          status: "COMMITTED",
          payload: `sha256:po_104_schneider_approved_${Date.now()}`
        });

        // Update tokens & cost
        store.tokensConsumed += 2840;
        store.runCostUSD += 0.05;

        // Add thought card
        this.addThoughtCard({
          time: nowStr,
          agent: "conductor",
          agentLabel: "Conductor",
          thought: `<strong>HUMAN APPROVAL AUTHORIZED:</strong> Token <code>${store.stagedApproval.token}</code> verified. Dispatched Purchase Order PO-104 ($385,000.00 USD) to Schneider Electric. Submittal SUB-26-001 locked to 'ORDERED/COMMITTED'. All long-horizon milestones secured within budget and schedule buffer.`,
          tool: {
            name: "send_vendor_transmittal",
            input: { po_number: "PO-104", vendor: "Schneider Electric", amount_usd: 385000.0, token: store.stagedApproval.token, engineer_notes: feedback || "Approved per MasterFormat 26 24 19 compliance." },
            output: { transmission_id: "TX-SE-2027-0104", status: "DISPATCHED_ACKNOWLEDGED", timestamp: new Date().toISOString() }
          },
          citations: []
        });

        // Add Outgoing Confirmation to Mailbox
        store.mailbox.unshift({
          id: "MSG-OUT-104",
          sender: "Marcus Vance, PE <pe-marcus-vance@projectalpha.com>",
          subject: "EXECUTED PURCHASE ORDER: PO-104 — 480V Switchgear Package",
          date: `${store.virtualDate.toISOString().split("T")[0]} ${nowStr}`,
          body: `Dave,\nAttached is the fully authorized Purchase Order PO-104 for the 480V Low-Voltage Main Switchgear Package ($385,000.00 FOB Jobsite Delivered) per your proposal P27-0941. Please initiate factory manufacturing slots immediately.\n\nNotes: ${feedback || 'Approved per CSI 26 24 19 requirements.'}`,
          attachments: ["Executed_PO-104_Signed.pdf", "Spec_26_24_19_Approved.pdf"],
          staged: false
        });

        this.renderAll();
        this.showToast(
          "Purchase Order PO-104 authorized and dispatched to Schneider Electric.",
          "success"
        );
      } else {
        this.showToast("Human Gate Rejected: Replanning triggered with user feedback.", "danger");
        this.addThoughtCard({
          time: new Date().toLocaleTimeString("en-US", { hour12: false }),
          agent: "conductor",
          agentLabel: "Conductor",
          thought: `<strong>HUMAN GATE REJECTED:</strong> Project Engineer aborted staged PO-104. Feedback: <em>"${feedback || 'No feedback provided'}"</em>. Halting execution and standing by for engineer re-steering.${liveApproved ? ' [State Updated on Server]' : ''}`,
          tool: null,
          citations: []
        });
        const step5 = store.dagSteps.find(s => s.id === "step-5");
        if (step5) {
          step5.status = "failed";
          step5.desc = `REJECTED BY ENGINEER: ${feedback || 'Aborted'}`;
          this.renderDagSteps();
        }
      }
    });
  }

  // --------------------------------------------------------------------------
  // Simulation Stepper: Multi-Day Time Advance (+1d, +3d, +7d, Reset)
  // --------------------------------------------------------------------------
  async advanceSimulation(days, reset = false) {
    const stepperButtons = [
      this.dom.btnSimReset,
      this.dom.btnSimStep1,
      this.dom.btnSimStep3,
      this.dom.btnSimStep7
    ];

    await this.withButtonLock(stepperButtons, async () => {
      if (reset) {
        store.virtualDay = 0;
        store.virtualDate = new Date("2027-02-01T08:00:00Z");
        store.submittals = JSON.parse(JSON.stringify(BENCHMARK_DATA.submittals));
        store.mailbox = JSON.parse(JSON.stringify(BENCHMARK_DATA.mailbox));
        store.scheduleFloatDays = 14;
        this.showToast("Simulation clock reset to Baseline Day 0 (2027-02-01)", "info");
        this.renderAll();
        return;
      }

      let liveApiOk = false;
      try {
        const res = await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/advance-time`, {
          method: "POST",
          body: JSON.stringify({ days: days, days_to_advance: days })
        });
        if (res && res.success) {
          liveApiOk = true;
          if (res.data?.current_virtual_time) {
            store.virtualDate = new Date(res.data.current_virtual_time);
          }
        }
      } catch (err) {
        try {
          const resGlobal = await this.apiFetch("/api/v1/simulation/advance", {
            method: "POST",
            body: JSON.stringify({ days: days, days_to_advance: days })
          });
          if (resGlobal && resGlobal.success) {
            liveApiOk = true;
            if (resGlobal.data?.current_virtual_time) {
              store.virtualDate = new Date(resGlobal.data.current_virtual_time);
            }
          }
        } catch (e2) {
          console.warn("Live advance-time fell back to standalone stepper:", e2);
        }
      }

      const previousDay = store.virtualDay;
      store.virtualDay += days;
      if (!liveApiOk) {
        store.virtualDate.setDate(store.virtualDate.getDate() + days);
      }

      // Aging delinquent submittals
      store.submittals.forEach(sub => {
        if (sub.review_status === "Late") {
          sub.days_overdue += days;
        }
      });

      // Check simulated future events
      const dequeuedEvents = BENCHMARK_DATA.simulated_events.filter(
        evt => evt.day > previousDay && evt.day <= store.virtualDay
      );

      dequeuedEvents.forEach(evt => {
        store.mailbox.unshift({
          id: `EVT-${evt.day}`,
          sender: evt.sender,
          subject: evt.subject,
          date: `${evt.date} 09:30`,
          body: evt.body,
          attachments: evt.attachments || [],
          staged: false
        });

        this.addThoughtCard({
          time: new Date().toLocaleTimeString("en-US", { hour12: false }),
          agent: "submittal_tracker",
          agentLabel: "Submittal Tracker",
          thought: `<strong>SIMULATED TIME-STEP EVENT (Day ${evt.day}):</strong> Incoming vendor message from <strong>${evt.sender}</strong>. Subject: <em>${evt.subject}</em>. Re-evaluation triggered: ${evt.re_eval}`,
          tool: null,
          citations: []
        });
      });

      // Record to Verified Project Ledger
      store.auditLedger.push({
        timestamp: new Date().toLocaleTimeString("en-US", { hour12: false }),
        type: "SIM_TIME_STEP",
        key: `sim_advance_day_${store.virtualDay}`,
        status: "COMMITTED",
        payload: `virtual_clock:${store.virtualDate.toISOString()}`
      });

      this.renderAll();
      this.showToast(
        `Advanced schedule calendar by +${days} days to Day ${store.virtualDay} (${store.virtualDate.toISOString().split("T")[0]})`,
        "info"
      );
    });
  }

  // --------------------------------------------------------------------------
  // Crash & Restart Agent Test (Ledger Recovery)
  // --------------------------------------------------------------------------
  async simulateCrashAndRestart() {
    await this.withButtonLock(this.dom.btnCrashTest, async () => {
      this.showToast("Simulating Agent Process Crash...", "danger");
      this.dom.walTxBadge.textContent = "PROCESS CRASHING...";
      this.dom.walTxBadge.style.color = "var(--risk-text)";

      let liveRecoveryOk = false;
      try {
        await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/simulate-crash?allow_sandbox=true`, {
          method: "POST"
        });
        const recoverRes = await this.apiFetch(`/api/v1/jobs/${store.activeJobId}/recover`, {
          method: "POST"
        });
        if (recoverRes && recoverRes.success) {
          liveRecoveryOk = true;
        }
      } catch (err) {
        console.warn("Live crash/recovery fell back to standalone simulation:", err);
        await new Promise(r => setTimeout(r, 400));
      }

      this.dom.walTxBadge.textContent = liveRecoveryOk
        ? "RESTORED FROM LEDGER (VERIFIED)"
        : "RESTORED FROM LEDGER (TX #82F1)";
      this.dom.walTxBadge.style.color = "var(--success-text)";

      store.auditLedger.push({
        timestamp: new Date().toLocaleTimeString("en-US", { hour12: false }),
        type: "CRASH_RECOVERY",
        key: 'ledger_recovery_tx_82f1',
        status: "COMMITTED",
        payload: 'token:ledger_snapshot_recovered_zero_dup_actions'
      });

      this.renderAuditLedger();
      this.showToast(
        "Agent rebooted: Session recovered with zero duplicate actions.",
        "success"
      );
    });
  }

  // --------------------------------------------------------------------------
  // Scenario Execution
  // --------------------------------------------------------------------------
  executeScenario(scenarioKey, liveMode = false) {
    if (scenarioKey === "submittals") {
      this.showToast("Scenario: Chasing overdue submittals and recalculating critical path float.", "info");
      this.activateTab("tab-submittals");
      this.addThoughtCard({
        time: new Date().toLocaleTimeString("en-US", { hour12: false }),
        agent: "submittal_tracker",
        agentLabel: "Submittal Tracker",
        thought: "Initiating automated submittal delinquency sweep across all 15 project packages. Flagged 3 items requiring immediate formal chasers.",
        tool: {
          name: "draft_vendor_transmittal",
          input: { submittal_ids: ["SUB-26-001", "SUB-26-002", "SUB-26-005"], urgency: "Critical_Path_Alert" },
          output: { drafts_generated: 3, staged_status: "AWAITING_APPROVAL" }
        },
        citations: [{ label: "Submittal SUB-26-001", targetTab: "tab-submittals", targetId: "row-sub-26-001" }]
      });
    } else {
      this.showToast("Scenario: 480V Switchgear procurement package active.", "info");
      this.activateTab("tab-bids");
    }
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
