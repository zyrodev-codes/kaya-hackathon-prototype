"""Tool registry: catalogue, tiers, schemas, enforcement of approvals and idempotency (Execution_Plan 2.2)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from amber.core.db import init_db
from amber.data.project_store import ProjectContext
from amber.tools import ApprovalGrant, ApprovalRequired, ToolContext, get_registry
from amber.tools.registry import load_record_updates
from tests.alpha_data import ALPHA, BIDS, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, PKG

PKG_ID = PKG["package_id"]
REGISTRY = get_registry()

EXPECTED_TIERS = {
    1: {"find_package", "read_spec", "read_bids", "read_submittal_log", "read_schedule", "read_mailbox", "spec_audit", "level_bids",
        "forecast_schedule", "track_submittals", "select_vendor", "match_vendor_replies", "assess_submittal_risk", "ask_human", "report"},
    2: {"update_submittal_log", "record_vendor_update", "draft_email", "draft_chase_emails", "draft_po", "draft_rfi", "create_followup_task"},
    3: {"send_email", "send_rfi", "create_po"},
}


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "reg.db")
    init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO jobs (job_id, job_prompt, status) VALUES ('JOB-T', 'test prompt', 'EXECUTING')")
    conn.commit()
    conn.close()
    return path


def ctx_for(db, step_id="S1", approval=None, upstream=None) -> ToolContext:
    project = ProjectContext.load("project-alpha").with_updates(load_record_updates(db, "project-alpha"))
    return ToolContext(job_id="JOB-T", step_id=step_id, project=project, virtual_date="2027-02-01T08:00:00Z", db_path=db,
                       approval=approval, upstream=upstream or {})


def run(db, name, inputs, **kw):
    return REGISTRY.invoke(name, ctx_for(db, **kw), inputs)


# ----------------------------------------------------------------------------- catalogue
def test_registry_lists_at_least_20_tools_with_valid_schemas():
    assert len(REGISTRY.names()) >= 20
    digest = json.loads(REGISTRY.describe_for_planner())
    assert {d["name"] for d in digest} == set(REGISTRY.names())
    for spec in REGISTRY.all():
        assert spec.description.strip() and len(spec.description) < 700
        assert spec.input_model.model_json_schema() and spec.output_model.model_json_schema()
        assert spec.tier in (1, 2, 3)


def test_tiers_match_the_design_table():
    actual = {t: {s.name for s in REGISTRY.all() if s.tier == t} for t in (1, 2, 3)}
    assert actual == EXPECTED_TIERS


def test_tier3_tools_declare_identity_and_an_approval_card():
    for spec in REGISTRY.all():
        if spec.tier == 3:
            assert spec.idempotency_fields and spec.approval_card


def test_registering_a_tier3_tool_without_idempotency_is_refused():
    from pydantic import BaseModel

    from amber.tools.registry import ToolRegistry, ToolResult, ToolSpec

    class Empty(BaseModel):
        pass

    with pytest.raises(ValueError):
        ToolRegistry().register(ToolSpec(name="x", description="d", tier=3, input_model=Empty, output_model=Empty,
                                         handler=lambda c, i: ToolResult()))


# ----------------------------------------------------------------------------- tier 1 tools work on alpha
def test_every_tier1_tool_runs_on_alpha(db):
    pkg = run(db, "find_package", {"query": "480V switchgear"})
    assert pkg.output["package_id"] == PKG_ID and pkg.escalate is None
    assert run(db, "read_spec", {"package_id": PKG_ID}).output["requirement_count"] == len(ALPHA.requirements(PKG))
    assert run(db, "read_bids", {"package_id": PKG_ID}).output["bid_count"] == len(BIDS)
    assert run(db, "read_submittal_log", {}).output["row_count"] == 15
    sched = run(db, "read_schedule", {})
    assert sched.output["critical_path"] and sched.citations
    assert run(db, "read_mailbox", {}).output["message_count"] >= 1

    audits = run(db, "spec_audit", {"package_id": PKG_ID})
    assert set(audits.output["audits"]) == set(BIDS) and BID_LOW_PRICE_UNSAFE in audits.output["non_compliant_bid_ids"]
    assert audits.confidence is not None and audits.citations
    leveling = run(db, "level_bids", {"package_id": PKG_ID})
    forecast = run(db, "forecast_schedule", {"package_id": PKG_ID})
    arb = run(db, "select_vendor", {"spec_audits": audits.output["audits"], "bid_leveling": leveling.output,
                                    "schedule_forecast": forecast.output})
    assert arb.output["award_status"] == "AWARDED" and arb.output["winning_bid_id"] == BID_FULLY_COMPLIANT

    late = run(db, "track_submittals", {"threshold_days": 7})
    assert late.output["overdue_count"] == 5
    items = late.output["overdue_items"]
    assert run(db, "assess_submittal_risk", {"overdue_items": items}).output["critical_path_late"]
    assert "matches" in run(db, "match_vendor_replies", {"overdue_items": items}).output


def test_unknown_package_is_missing_context_not_a_guess(db):
    res = run(db, "find_package", {"query": "chiller package"})
    assert res.output["found"] is False and res.escalate.escalation_type == "MISSING_CONTEXT"
    assert "chiller" in res.escalate.blocker and res.escalate.options
    gated = run(db, "level_bids", {"package_id": "PKG-DOES-NOT-EXIST"})
    assert gated.escalate and gated.escalate.escalation_type == "MISSING_CONTEXT" and gated.output["status"] == "MISSING_CONTEXT"


def test_tool_inputs_are_validated(db):
    with pytest.raises(Exception):
        run(db, "track_submittals", {"threshold_days": "a lot"})


# ----------------------------------------------------------------------------- tier 2: records and drafts
def test_update_submittal_log_is_recorded_merged_and_the_source_file_is_untouched(db):
    before = ALPHA.submittal_doc()
    res = run(db, "update_submittal_log", {"submittal_id": "SUB-26-001", "field_name": "actual_submission_date",
                                           "new_value": "2027-02-02", "reason": "vendor replied"})
    assert res.output["old_value"] is None
    assert ALPHA.submittal_doc() == before  # source documents stay read-only
    late_after = run(db, "track_submittals", {"threshold_days": 7}).output
    assert "SUB-26-001" not in [i["submittal_id"] for i in late_after["overdue_items"]]
    assert late_after["overdue_count"] == 4
    with pytest.raises(ValueError):
        run(db, "update_submittal_log", {"submittal_id": "SUB-26-001", "field_name": "submittal_id", "new_value": "x", "reason": "no"})
    with pytest.raises(ValueError):
        run(db, "update_submittal_log", {"submittal_id": "SUB-NOPE", "field_name": "review_status", "new_value": "x", "reason": "no"})


def test_drafts_are_idempotent_and_send_is_gated(db):
    first = run(db, "draft_email", {"messages": [{"to": "dana.whitfield@northgate-power.example.com", "subject": "S", "body": "B", "purpose": "p1"}]})
    again = run(db, "draft_email", {"messages": [{"to": "dana.whitfield@northgate-power.example.com", "subject": "S", "body": "B", "purpose": "p1"}]})
    mid = first.output["drafts"][0]["message_id"]
    assert again.output["drafts"][0]["message_id"] == mid and again.output["drafts"][0]["reused"] is True

    with pytest.raises(ApprovalRequired):
        run(db, "send_email", {"message_ids": [mid]})
    wrong_step = ApprovalGrant("A1", "JOB-T", "S-OTHER", "send_email", "tester")
    with pytest.raises(ApprovalRequired):
        run(db, "send_email", {"message_ids": [mid]}, step_id="S9", approval=wrong_step)
    wrong_tool = ApprovalGrant("A1", "JOB-T", "S9", "create_po", "tester")
    with pytest.raises(ApprovalRequired):
        run(db, "send_email", {"message_ids": [mid]}, step_id="S9", approval=wrong_tool)

    ok = ApprovalGrant("A1", "JOB-T", "S9", "send_email", "tester")
    sent = run(db, "send_email", {"message_ids": [mid]}, step_id="S9", approval=ok)
    assert sent.output["sent"] == [mid]
    repeat = run(db, "send_email", {"message_ids": [mid]}, step_id="S9", approval=ok)
    assert repeat.already_done is True  # nothing was repeated
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT status FROM outbox_messages WHERE message_id = ?", (mid,)).fetchone()[0] == "SENT"
    # a re-drafted email to the same recipient and purpose maps to the sent message: cannot be sent twice
    redraft = run(db, "draft_email", {"messages": [{"to": "dana.whitfield@northgate-power.example.com", "subject": "S", "body": "B", "purpose": "p1"}]})
    assert redraft.output["drafts"][0]["message_id"] == mid and redraft.output["drafts"][0]["status"] == "SENT"


def test_chase_emails_are_one_digest_per_vendor_listing_every_late_submittal(db):
    late = run(db, "track_submittals", {"threshold_days": 7}).output
    drafts = run(db, "draft_chase_emails", {"transmittals": late["staged_transmittals"]})
    recipients = {i["vendor_contact_email"] for i in late["overdue_items"]}
    assert len(drafts.output["drafts"]) == len(recipients) < late["overdue_count"]        # fewer emails than late items
    conn = sqlite3.connect(db)
    bodies = {r[0]: r[1] for r in conn.execute("SELECT to_address, body FROM outbox_messages WHERE status = 'DRAFT'")}
    assert set(bodies) == recipients
    assert conn.execute("SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'").fetchone()[0] == 0
    for item in late["overdue_items"]:                       # nothing lost in the merge: every late submittal is in its vendor's email
        assert item["submittal_id"] in bodies[item["vendor_contact_email"]]
    multi = [e for e in recipients if sum(1 for i in late["overdue_items"] if i["vendor_contact_email"] == e) > 1]
    assert multi and all("submittals that have not been received" in bodies[e] for e in multi)
    # drafting again reuses the same drafts (idempotent)
    again = run(db, "draft_chase_emails", {"transmittals": late["staged_transmittals"]})
    assert all(d["reused"] for d in again.output["drafts"])


def test_rfi_quotes_spec_and_bid_text_and_uses_the_project_contact(db):
    vendor = BIDS[BID_FULLY_COMPLIANT]["vendor_name"]
    res = run(db, "draft_rfi", {"package_id": PKG_ID, "topic": "seismic"})
    assert res.output["to"] == ALPHA.person_by_role("Engineer of Record")["email"]
    assert res.output["status"] == "DRAFT" and res.output["evidence"] and res.citations
    page_texts = " ".join(p["text"] for b in BIDS.values() for p in b["proposal_pages"])
    spec_text = json.dumps(ALPHA.spec(PKG))
    for ev in res.output["evidence"]:
        quote = ev["quote"]
        assert quote in page_texts or quote in spec_text
        assert quote in res.output["body"]
    assert vendor  # bids exist
    nothing = run(db, "draft_rfi", {"package_id": PKG_ID, "topic": "helicopter pad"})
    assert nothing.escalate.escalation_type == "MISSING_CONTEXT"
    nobody = run(db, "draft_rfi", {"package_id": PKG_ID, "topic": "seismic", "recipient_role": "Chief Wizard"})
    assert nobody.escalate.escalation_type == "MISSING_CONTEXT"


def test_followup_task_is_recorded(db):
    res = run(db, "create_followup_task", {"title": "Get missing calc", "description": "Ask the vendor", "owner_role": "Project Engineer"})
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM project_record_updates WHERE record_id = ?", (res.output["task_id"],)).fetchone()[0] == 1


# ----------------------------------------------------------------------------- purchase order: draft then gated issue
def _award_inputs(db):
    audits = run(db, "spec_audit", {"package_id": PKG_ID})
    leveling = run(db, "level_bids", {"package_id": PKG_ID})
    forecast = run(db, "forecast_schedule", {"package_id": PKG_ID})
    arb = run(db, "select_vendor", {"spec_audits": audits.output["audits"], "bid_leveling": leveling.output, "schedule_forecast": forecast.output})
    return audits, leveling, forecast, arb


def test_po_is_built_from_the_award_and_issued_exactly_once_after_approval(db):
    audits, leveling, forecast, arb = _award_inputs(db)
    draft = run(db, "draft_po", {"package_id": PKG_ID, "award": arb.output, "bid_leveling": leveling.output})
    po = draft.output
    assert po["bid_id"] == BID_FULLY_COMPLIANT and po["vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]
    assert po["total_amount_usd"] == pytest.approx(sum(l["price"] * l["qty"] for l in po["line_items"]))

    with pytest.raises(ApprovalRequired):
        run(db, "create_po", {"po": po})
    grant = ApprovalGrant("A1", "JOB-T", "S7", "create_po", "tester")
    upstream = {"S1": {"tool": "select_vendor", "output": arb.output}, "S2": {"tool": "level_bids", "output": leveling.output},
                "S3": {"tool": "spec_audit", "output": audits.output}}
    card = REGISTRY.get("create_po").approval_card(ctx_for(db, step_id="S7", upstream=upstream), REGISTRY.get("create_po").input_model(po=po))
    assert card["vendor"] == po["vendor"] and card["total_amount_usd"] == po["total_amount_usd"]
    assert card["budget_allocated_usd"] == PKG["budget_usd"] and card["verifiable_citations"]
    assert [d["vendor"] for d in card["comparison_diff"]["disqualified_vendors"]]

    issued = run(db, "create_po", {"po": po}, step_id="S7", approval=grant)
    assert issued.output["status"] == "ISSUED"
    again = run(db, "create_po", {"po": po}, step_id="S7", approval=grant)
    assert again.already_done
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 1


def test_draft_po_without_an_award_escalates_instead_of_inventing(db):
    audits, leveling, forecast, arb = _award_inputs(db)
    no_award = dict(arb.output, award_status="NO_AWARD", winning_bid_id=None, winning_vendor=None, total_approved_amount_usd=None)
    res = run(db, "draft_po", {"package_id": PKG_ID, "award": no_award, "bid_leveling": leveling.output})
    assert res.escalate.escalation_type == "NO_AWARD"


def test_budget_too_small_gives_no_award_with_options(db):
    audits = run(db, "spec_audit", {"package_id": PKG_ID})
    leveling = run(db, "level_bids", {"package_id": PKG_ID, "budget_usd": 300000})
    forecast = run(db, "forecast_schedule", {"package_id": PKG_ID})
    arb = run(db, "select_vendor", {"spec_audits": audits.output["audits"], "bid_leveling": leveling.output,
                                    "schedule_forecast": forecast.output, "budget_usd": 300000})
    assert arb.output["award_status"] == "NO_AWARD" and arb.escalate.escalation_type == "NO_AWARD" and arb.escalate.options


def test_report_summarises_upstream_results_and_reports_no_ai_use(db):
    upstream = {"S1": {"tool": "track_submittals", "summary": "5 overdue", "confidence": 1.0,
                       "citations": [{"document_title": "Log", "page_number": 1, "section_code": "26", "verbatim_snippet": "Row text"}]}}
    res = run(db, "report", {}, step_id="S9", upstream=upstream)
    assert res.output["goal"] == "test prompt" and res.output["steps"][0]["summary"] == "5 overdue"
    assert res.output["sources"][0]["quote"] == "Row text"
    assert res.output["ai_models"] == [] and "No AI model" in res.output["ai_models_note"]
    assert res.output["total_tokens"] == 0 and res.output["total_cost_usd"] == 0.0


def test_ask_human_pauses_with_the_question(db):
    res = run(db, "ask_human", {"question": "Which vendor?", "options": ["A", "B"]})
    assert res.escalate.escalation_type == "QUESTION" and res.escalate.options == ["A", "B"]


# ----------------------------------------------------------------------------- read-only exposure
async def test_catalogue_is_exposed_over_rest_and_mcp():
    from httpx import ASGITransport, AsyncClient

    from amber.api.server import app
    from amber.mcp.server import amber_list_tools

    names = set(REGISTRY.names())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        body = (await client.get("/api/v1/tools")).json()
    data = body.get("data", body)
    assert {t["name"] for t in data["tools"]} == names
    mcp = amber_list_tools()
    assert mcp["success"] and mcp["data"]["count"] == len(names)
    assert {t["name"] for t in mcp["data"]["tools"] if t["tier"] == 3} == EXPECTED_TIERS[3]


def test_draft_email_never_invents_a_recipient(db):
    res = run(db, "draft_email", {"messages": [{"to": "bids@northgatepower.com", "subject": "S", "body": "B", "purpose": "p"}]})
    assert res.escalate and res.escalate.escalation_type == "MISSING_CONTEXT" and res.output == {}
    assert "bids@northgatepower.com" in res.escalate.blocker and "dana.whitfield@northgate-power.example.com" in res.escalate.question
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM outbox_messages").fetchone()[0] == 0


def test_draft_email_resolves_a_company_or_person_name_to_the_projects_own_address(db):
    for who in ("Northgate Power Systems", "Dana Whitfield", "northgate"):
        res = run(db, "draft_email", {"messages": [{"to": who, "subject": "S", "body": "B", "purpose": "p-" + who}]})
        assert res.output["drafts"][0]["to"] == "dana.whitfield@northgate-power.example.com", who


def test_project_contacts_come_only_from_project_documents():
    from amber.data.project_store import ProjectContext
    project = ProjectContext.load("project-alpha")
    emails = {c["email"] for c in project.contacts()}
    assert {"dana.whitfield@northgate-power.example.com", "sam.okafor@halcyon-electric.example.com", "pm-priya-raman@projectalpha.example.com"} <= emails
    assert all(e.endswith(".example.com") for e in emails)               # fictional data only
    assert project.resolve_contact("Nobody At All")[0] is None


def test_select_vendor_accepts_the_whole_spec_audit_output_as_well_as_its_audits_field(db):
    """A planner that wires the spec_audit output without `path: audits` (a real Gemini plan did) is still understood."""
    from amber.tools.builtin.specialist_tools import SelectVendorInput

    ctx = ctx_for(db)
    audit = REGISTRY.invoke("spec_audit", ctx, {"package_id": PKG_ID})
    leveling = REGISTRY.invoke("level_bids", ctx, {"package_id": PKG_ID})
    forecast = REGISTRY.invoke("forecast_schedule", ctx, {"package_id": PKG_ID})
    base = {"bid_leveling": leveling.output, "schedule_forecast": forecast.output}
    whole = SelectVendorInput.model_validate({**base, "spec_audits": audit.output})
    inner = SelectVendorInput.model_validate({**base, "spec_audits": audit.output["audits"]})
    assert list(whole.spec_audits) == list(inner.spec_audits) == list(audit.output["audits"])
