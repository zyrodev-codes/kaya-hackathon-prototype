"""Test suite for Amber specialists and the Conductor, run against the Project Alpha sample data.

Expected values are read from ``data/projects/project-alpha/`` at test time (see tests/alpha_data.py),
so a change in the data changes both the answer and the expectation.

Verifies:
- Citation hashing and verification, and the four-factor confidence formula.
- Submittal tracker: strictly-greater-than threshold, citations, transmittal drafts.
- Spec compliance audit: numeric comparison, per-requirement citations that verify against the source text.
- Bid leveling: priced options added, unpriced spec gaps reported, totals computed from the bids.
- Schedule forecaster: PERT distribution and float computed from the bids' lead times.
- Planner (deterministic templates): plan shape, parsed budget/date/threshold, no invented defaults.
- MCDA: lexicographic arbitration, NO_AWARD when nobody qualifies.
- Conductor loop: orchestration, Tier 3 gate enforcement, confidence guardrail (driven through SQLite).
"""

import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import pytest

from flow_helpers import approval_card, make_job, q, statuses, tool_output
from llm_fakes import NoLLM

from tests.alpha_data import (
    ALPHA, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, BID_SEISMIC_EXCLUDED, BIDS, PKG,
    PROMPT_PROCUREMENT, PROMPT_SUBMITTALS, base_price, leveled_total, option_price,
)
from amber.specialists.base import CitationSpan, ConfidenceBreakdown
from amber.specialists.submittal_tracker import SubmittalTrackerSpecialist, SubmittalTrackerOutput
from amber.specialists.spec_inspector import SpecComplianceSpecialist, SpecComplianceAuditOutput
from amber.specialists.bid_analyst import BidLevelingSpecialist, BidLevelingOutput
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist, ScheduleForecastOutput
from amber.conductor.llm_planner import Planner
from amber.conductor.mcda import MCDAConflictResolver


def _all_audits(inspector):
    return {b: inspector.run({"bid_id": b}) for b in BIDS}


class TestAmberSpecialistsAndConductor(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = os.path.join(self.tmp.name, "conductor.db")

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _plan(prompt):
        out = Planner.plan(prompt, project=ALPHA, llm=NoLLM())
        assert out.status == "PLANNED", out.reason
        return out.plan

    def test_01_citation_span_hashing_and_verification(self):
        snippet = "All main and feeder circuit breakers shall have a minimum symmetrical interrupting capacity of 100 kAIC at 480 volts."
        cit = CitationSpan.create(
            document_id="DOC-X", document_title="Section.pdf", page_number=7, section_code="Part 2.2.C", verbatim_snippet=snippet,
        )
        self.assertEqual(len(cit.snippet_hash), 64)
        self.assertTrue(cit.verify_against_text("General Requirements. Part 2.2.C: " + snippet + " End of clause."))
        self.assertFalse(cit.verify_against_text("Unrelated document text."))

    def test_02_confidence_breakdown_formula(self):
        cb_high = ConfidenceBreakdown.calculate(1.0, 1.0, 1.0, 0.0)
        self.assertEqual(cb_high.composite_score, 0.90)
        self.assertEqual(cb_high.action_advisory, "AUTONOMOUS_EXECUTION_ALLOWED")
        cb_mid = ConfidenceBreakdown.calculate(0.90, 0.80, 0.90, 0.10)
        self.assertEqual(cb_mid.composite_score, 0.77)
        self.assertEqual(cb_mid.action_advisory, "ADVISORY_WARNING_FLAGGED")
        cb_low = ConfidenceBreakdown.calculate(0.60, 0.50, 0.50, 0.40)
        self.assertLess(cb_low.composite_score, 0.75)
        self.assertEqual(cb_low.action_advisory, "MANDATORY_HUMAN_ESCALATION")

    def test_03_submittal_tracker_delinquency_and_transmittals(self):
        today = ALPHA.baseline_date
        res = SubmittalTrackerSpecialist(force_offline=True).run({"current_date": today, "threshold_days": 7})
        self.assertIsInstance(res, SubmittalTrackerOutput)
        rows = ALPHA.submittal_doc()["submittals"]
        self.assertEqual(res.scanned_count, len(rows))

        # Expected set recomputed from the data: unsubmitted, not approved/under review, strictly more than 7 days late
        from datetime import date
        expected = {
            r["submittal_id"] for r in rows
            if not r["actual_submission_date"] and r["review_status"] not in ("Approved", "Under_Review")
            and (date.fromisoformat(today) - date.fromisoformat(r["scheduled_submission_date"])).days > 7
        }
        self.assertEqual({i.submittal_id for i in res.overdue_items}, expected)
        self.assertEqual(res.overdue_count, len(expected))

        crit = next(i for i in res.overdue_items if i.critical_path_impact)
        self.assertGreater(res.critical_late_count, 0)
        self.assertIn("Row", crit.citation.table_row_col)
        # the citation's quote exists in the canonical rendering of the log row
        self.assertIn(crit.submittal_id, crit.citation.verbatim_snippet)

        self.assertEqual(len(res.staged_transmittals), len(expected))
        t = res.staged_transmittals[0]
        self.assertTrue(t.requires_tier_3_gate)
        self.assertIn("Overdue submittal", t.subject_line)

    def test_03b_exactly_at_threshold_is_not_overdue(self):
        """'More than a week late' means strictly more than 7 days."""
        late_boundary = next(r for r in ALPHA.submittal_doc()["submittals"] if r["submittal_id"] == "SUB-26-005")
        from datetime import date, timedelta
        on_day_7 = (date.fromisoformat(late_boundary["scheduled_submission_date"]) + timedelta(days=7)).isoformat()
        ids_day_7 = {i.submittal_id for i in SubmittalTrackerSpecialist(force_offline=True).run(
            {"current_date": on_day_7, "threshold_days": 7}).overdue_items}
        ids_day_8 = {i.submittal_id for i in SubmittalTrackerSpecialist(force_offline=True).run(
            {"current_date": (date.fromisoformat(on_day_7) + timedelta(days=1)).isoformat(), "threshold_days": 7}).overdue_items}
        self.assertNotIn("SUB-26-005", ids_day_7)
        self.assertIn("SUB-26-005", ids_day_8)

    def test_04_spec_compliance_pass_and_fail(self):
        inspector = SpecComplianceSpecialist(force_offline=True)
        ok = inspector.run({"bid_id": BID_FULLY_COMPLIANT})
        self.assertIsInstance(ok, SpecComplianceAuditOutput)
        self.assertTrue(ok.overall_compliant)
        self.assertEqual(ok.critical_failure_count, 0)

        bad = inspector.run({"bid_id": BID_LOW_PRICE_UNSAFE})
        self.assertFalse(bad.overall_compliant)
        failed = {p.parameter_name: p for p in bad.parameter_evaluations if not p.is_compliant}
        aic = next(p for n, p in failed.items() if "Interrupting" in n)
        offered = BIDS[BID_LOW_PRICE_UNSAFE]["parameters"]["interrupting_rating_kaic"]["value"]
        required = next(r["required_value"] for r in ALPHA.requirements(PKG) if r["parameter_key"] == "interrupting_rating_kaic")
        self.assertIn(f"{offered:g}", aic.vendor_offered)
        self.assertIn(f"{required:g}", aic.discrepancy_explanation)     # message uses the real numbers, not a canned string
        self.assertEqual(aic.severity_if_failed, "LIFE_SAFETY_CRITICAL")
        self.assertTrue(any("Ground Bus" in n for n in failed))
        self.assertGreaterEqual(bad.critical_failure_count, 2)

        # every citation carries a 64-char hash and the quote exists in the cited source text
        spec = ALPHA.spec(PKG)
        for p in bad.parameter_evaluations:
            self.assertEqual(len(p.spec_citation.snippet_hash), 64)
            req = next(r for r in ALPHA.requirements(PKG) if r["label"] == p.parameter_name)
            para = ALPHA.spec_paragraph_text(spec, req["article_code"], req["paragraph_index"])
            self.assertTrue(p.spec_citation.verify_against_text(para))
            self.assertTrue(p.vendor_citation.verify_against_text(ALPHA.bid_page_text(BIDS[BID_LOW_PRICE_UNSAFE], p.vendor_citation.page_number)))

    def test_04b_unknown_bid_is_an_error_not_a_guess(self):
        from amber.data.project_store import ProjectDataError
        with self.assertRaises(ProjectDataError):
            SpecComplianceSpecialist(force_offline=True).run({"bid_id": "no-such-bid"})
        with self.assertRaises(ProjectDataError):          # partial names must not match
            SpecComplianceSpecialist(force_offline=True).run({"vendor_name": "Halcyon"})

    def test_05_bid_leveling_scope_adjustments(self):
        res = BidLevelingSpecialist(force_offline=True).run({})
        self.assertIsInstance(res, BidLevelingOutput)
        self.assertEqual(res.bids_evaluated_count, len(BIDS))
        self.assertEqual(res.allocated_budget_usd, PKG["budget_usd"])       # budget comes from project.json

        by_id = {b.bid_id: b for b in res.normalized_bids}
        for bid_id in BIDS:
            self.assertAlmostEqual(by_id[bid_id].adjusted_total_usd, leveled_total(bid_id))

        seismic = next(a for a in by_id[BID_SEISMIC_EXCLUDED].scope_adjustments if "seismic" in a.adjustment_title.lower())
        self.assertEqual(seismic.amount_usd, option_price(BID_SEISMIC_EXCLUDED, "seismic_anchorage_kit_included"))
        self.assertTrue(seismic.citation.verify_against_text(ALPHA.bid_page_text(BIDS[BID_SEISMIC_EXCLUDED], seismic.citation.page_number)))

        # the cheapest raw bid has failures it does not price, so its total is understated and it is not "best value"
        cheapest = min(BIDS, key=base_price)
        self.assertEqual(cheapest, BID_LOW_PRICE_UNSAFE)
        self.assertEqual(res.lowest_cost_vendor, BIDS[cheapest]["vendor_name"])
        self.assertTrue(by_id[cheapest].unpriced_spec_gaps)
        self.assertNotEqual(res.best_value_vendor, res.lowest_cost_vendor)
        self.assertEqual(res.best_value_vendor, BIDS[BID_FULLY_COMPLIANT]["vendor_name"])

    def test_05b_budget_override_changes_outputs(self):
        res = BidLevelingSpecialist(force_offline=True).run({"budget_usd": 300000.0})
        for b in res.normalized_bids:
            self.assertEqual(b.variance_vs_budget_usd, b.adjusted_total_usd - 300000.0)
            self.assertFalse(b.is_within_budget)

    def test_06_schedule_forecaster_float_from_the_cpm_network(self):
        order, need = PKG["target_order_date"], PKG["required_on_site_date"]
        res = ScheduleForecasterSpecialist(force_offline=True).run({})
        self.assertIsInstance(res, ScheduleForecastOutput)
        self.assertEqual(res.planned_order_date, order)
        self.assertEqual(res.required_on_site_date, need)
        # Hand calculation (details in tests/test_forecaster_cpm.py): the chain float changes one-for-one with the fabrication duration.
        sched = ALPHA.schedule_doc()
        fab = next(a for a in sched["activities"] if a["activity_id"] == PKG["cpm_fabrication_activity_id"])
        chain = next(a for a in sched["activities"] if a["activity_id"] == PKG["cpm_delivery_activity_id"])
        for ev in res.vendor_evaluations:
            bid = next(b for b in BIDS.values() if b["vendor_name"] == ev.vendor_name)
            weeks = bid["lead_time_weeks"]["most_likely"]
            self.assertEqual(ev.total_float_remaining_days, chain["total_float"] - (weeks * 7 - fab["duration_days"]))

        # a later order date shrinks float by exactly the delay, and can flip a vendor to CRITICAL_PATH_DELAY
        late = ScheduleForecasterSpecialist(force_offline=True).run({"planned_order_date": "2027-06-01"})
        self.assertTrue(any(e.schedule_feasibility == "CRITICAL_PATH_DELAY" for e in late.vendor_evaluations))
        self.assertTrue(res.p6_schedule_citation.verbatim_snippet.startswith("Activity "))

    def test_07_planner_scenarios_a_and_b(self):
        plan_a = self._plan(PROMPT_SUBMITTALS)
        self.assertEqual(plan_a.template, "submittal_chase")
        self.assertEqual(plan_a.steps[0].tool, "track_submittals")
        self.assertEqual(plan_a.steps[0].inputs, {"threshold_days": 7})        # "a week", parsed from the prompt
        gate = next(s for s in plan_a.steps if s.kind == "approval_gate")
        self.assertEqual(gate.tier, 3)
        self.assertEqual(plan_a.step(gate.gate_for).tool, "send_email")
        self.assertTrue(any("taken from the request" in a for a in plan_a.assumptions))

        plan_b = self._plan(PROMPT_PROCUREMENT)
        self.assertEqual(plan_b.template, "buyout")
        by_tool = {s.tool: s for s in plan_b.steps}
        self.assertEqual(by_tool["level_bids"].inputs["budget_usd"], 425000.0)  # "$425,000" parsed, not defaulted
        self.assertEqual(by_tool["forecast_schedule"].inputs["order_deadline_date"], "2027-03-15")
        self.assertEqual(plan_b.parsed_constraints["package_id"], PKG["package_id"])
        self.assertEqual(plan_b.steps[0].tool, "find_package")
        self.assertEqual(by_tool["select_vendor"].tier, 1)
        self.assertEqual(by_tool["create_po"].tier, 3)
        self.assertIn("GATE-" + by_tool["create_po"].step_id, [s.step_id for s in plan_b.steps])

    def test_07b_planner_parses_budget_suffixes_and_falls_back_to_project(self):
        def level_inputs(prompt):
            return next(s for s in self._plan(prompt).steps if s.tool == "level_bids").inputs

        self.assertEqual(level_inputs("Order the switchgear within $425k")["budget_usd"], 425000.0)
        self.assertEqual(level_inputs("Order the switchgear within budget $1.2m")["budget_usd"], 1200000.0)
        no_budget = self._plan("Order the switchgear")
        self.assertNotIn("budget_usd", next(s for s in no_budget.steps if s.tool == "level_bids").inputs)
        self.assertTrue(any("project record" in a for a in no_budget.assumptions))

    def test_08_mcda_conflict_resolution(self):
        inspector = SpecComplianceSpecialist(force_offline=True)
        audits = _all_audits(inspector)
        bid_leveling = BidLevelingSpecialist(force_offline=True).run({})
        sched = ScheduleForecasterSpecialist(force_offline=True).run({})
        arb = MCDAConflictResolver.resolve_tradeoffs(spec_audits=audits, bid_leveling=bid_leveling, schedule_forecast=sched)

        self.assertEqual(arb.award_status, "AWARDED")
        self.assertEqual(arb.winning_bid_id, min(
            (b for b in BIDS if audits[b].overall_compliant), key=leveled_total))
        self.assertEqual(arb.total_approved_amount_usd, leveled_total(arb.winning_bid_id))
        unsafe = next(d for d in arb.disqualified_candidates if d.bid_id == BID_LOW_PRICE_UNSAFE)
        self.assertEqual(unsafe.disqualifying_specialist, "spec_inspector")
        self.assertIn("Priority 1 Failure", unsafe.disqualification_reason)
        self.assertNotIn("kAIC, copper bus, NEMA 3R", arb.arbitration_rationale)  # rationale is generated, not canned

    def test_08b_no_award_when_nobody_fits(self):
        """Checklist 1.5: if every bid is disqualified, nothing is invented."""
        audits = _all_audits(SpecComplianceSpecialist(force_offline=True))
        bid_leveling = BidLevelingSpecialist(force_offline=True).run({"budget_usd": 300000.0})
        sched = ScheduleForecasterSpecialist(force_offline=True).run({})
        arb = MCDAConflictResolver.resolve_tradeoffs(spec_audits=audits, bid_leveling=bid_leveling, schedule_forecast=sched, budget_usd=300000.0)
        self.assertEqual(arb.award_status, "NO_AWARD")
        self.assertIsNone(arb.winning_vendor)
        self.assertIsNone(arb.winning_bid_id)
        self.assertIsNone(arb.total_approved_amount_usd)
        self.assertIsNone(arb.confirmed_lead_time_weeks)
        self.assertEqual(len(arb.disqualified_candidates), len(BIDS))
        self.assertLess(arb.decision_confidence, 0.75)
        self.assertTrue(arb.escalation_options)
        self.assertNotIn("BID-UNKNOWN", arb.model_dump_json())

    def test_09_conductor_full_orchestration_and_gate_enforcement(self):
        cond = make_job(self.db, PROMPT_PROCUREMENT)
        run = cond.run_until_blocked("JOB-1")
        self.assertEqual(run.job_status, "WAITING_FOR_APPROVAL")
        st = statuses(cond)
        self.assertEqual(st["GATE-S7"], "WAITING_APPROVAL")
        self.assertEqual(st["S7"], "PENDING")
        self.assertEqual(q(self.db, "SELECT COUNT(*) FROM purchase_orders")[0][0], 0)

        card = approval_card(self.db)
        self.assertEqual(q(self.db, "SELECT action_type FROM human_approvals")[0][0], "create_po")
        arb = tool_output(cond, "select_vendor")
        self.assertEqual(card["vendor"], arb["winning_vendor"])                    # not a hardcoded vendor
        self.assertEqual(card["total_amount_usd"], arb["total_approved_amount_usd"])
        self.assertEqual(card["budget_allocated_usd"], 425000.0)

        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
        self.assertEqual(statuses(cond)["GATE-S7"], "COMPLETED")
        done = cond.run_until_blocked("JOB-1")
        self.assertEqual(done.job_status, "COMPLETED")
        self.assertEqual(statuses(cond)["S7"], "COMPLETED")
        self.assertGreater(q(self.db, "SELECT COUNT(*) FROM idempotency_ledger")[0][0], 0)
        self.assertGreater(q(self.db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'THOUGHT'")[0][0], 5)
        self.assertGreater(q(self.db, "SELECT COUNT(*) FROM action_audit_log")[0][0], 5)
        # steps record the time they really took
        for s in cond.steps("JOB-1"):
            if s.status == "COMPLETED" and not s.is_gate:
                self.assertIsNotNone(q(self.db, "SELECT duration_ms FROM plan_steps WHERE step_id = ?", s.step_id)[0][0])

    def test_09b_budget_too_small_ends_waiting_human_without_a_purchase_order(self):
        cond = make_job(self.db, "Get the 480 V switchgear package ordered by 2027-03-15 within budget $300,000.")
        run = cond.run_until_blocked("JOB-1")
        self.assertEqual(run.job_status, "WAITING_HUMAN")
        st = statuses(cond)
        self.assertEqual(st["S5"], "WAITING_HUMAN")
        for sid in ("S6", "S7", "GATE-S7"):
            self.assertEqual(st[sid], "PENDING")        # nothing downstream ran
        self.assertEqual(q(self.db, "SELECT COUNT(*) FROM purchase_orders")[0][0], 0)
        self.assertEqual(q(self.db, "SELECT COUNT(*) FROM human_approvals")[0][0], 0)
        self.assertEqual(q(self.db, "SELECT COUNT(*) FROM escalations")[0][0], 1)
        self.assertEqual(q(self.db, "SELECT escalation_type FROM escalations")[0][0], "NO_AWARD")

    def test_10_confidence_escalation_guardrail(self):
        from amber.tools import get_registry

        cond = make_job(self.db, PROMPT_PROCUREMENT)
        spec = get_registry().get("spec_audit")
        original = spec.handler

        def unsure(ctx, inp):
            res = original(ctx, inp)
            res.confidence = 0.65
            return res

        with mock.patch.object(spec, "handler", unsure):
            cond.tick("JOB-1")                    # S1 find_package
            res = cond.tick("JOB-1")              # S2 spec_audit
        self.assertEqual(res.action, "WAITING_HUMAN")
        self.assertEqual(statuses(cond)["S2"], "WAITING_HUMAN")
        self.assertEqual(q(self.db, "SELECT confidence_score FROM plan_steps WHERE step_id = 'S2'")[0][0], 0.65)
        kinds = [json.loads(r[0])["thought_type"] for r in q(self.db, "SELECT event_data FROM action_audit_log WHERE event_type = 'THOUGHT'")]
        self.assertIn("ESCALATION", kinds)
        self.assertEqual(q(self.db, "SELECT escalation_type FROM escalations")[0][0], "LOW_CONFIDENCE")

    def test_11_submittal_job_runs_to_gate_with_real_data(self):
        cond = make_job(self.db, PROMPT_SUBMITTALS)
        run = cond.run_until_blocked("JOB-1")
        self.assertEqual(run.job_status, "WAITING_FOR_APPROVAL")
        out = tool_output(cond, "track_submittals")
        card = approval_card(self.db)
        vendors = {i["responsible_vendor"] for i in out["overdue_items"]}
        self.assertEqual(card["transmittal_count"], len(vendors))                 # one email per vendor
        self.assertEqual({r["vendor"] for r in card["recipients"]}, vendors)
        self.assertIn("matches", tool_output(cond, "match_vendor_replies"))


class TestDualProjectSpecialistsAndConductor:
    """Parametrized specialist & MCDA checks over both project-alpha and project-beta via tests/project_oracle.py."""

    @pytest.mark.parametrize("project_id", ["project-alpha", "project-beta"])
    def test_specialists_and_mcda_against_oracle(self, project_id):
        from tests.project_oracle import load_oracle

        oracle = load_oracle(project_id)

        inspector = SpecComplianceSpecialist(force_offline=True)
        audits = {
            bid_id: inspector.run({"bid_id": bid_id, "project_id": project_id})
            for bid_id in oracle.bids
        }
        for bid_id in oracle.bids:
            assert audits[bid_id].overall_compliant is oracle.spec_priority_passed(bid_id)

        leveling = BidLevelingSpecialist(force_offline=True).run({"project_id": project_id})
        assert leveling.bids_evaluated_count == len(oracle.bids)
        assert leveling.allocated_budget_usd == oracle.budget_usd
        by_id = {b.bid_id: b for b in leveling.normalized_bids}
        for bid_id in oracle.bids:
            assert by_id[bid_id].adjusted_total_usd == pytest.approx(oracle.leveled_total(bid_id))

        sched = ScheduleForecasterSpecialist(force_offline=True).run({"project_id": project_id})
        assert sched.planned_order_date == oracle.target_order_date
        for ev in sched.vendor_evaluations:
            bid_id = next(bid for bid, b in oracle.bids.items() if b["vendor_name"] == ev.vendor_name)
            assert ev.total_float_remaining_days == oracle.expected_remaining_float_days(bid_id)

        arb = MCDAConflictResolver.resolve_tradeoffs(spec_audits=audits, bid_leveling=leveling, schedule_forecast=sched)
        winner_id = oracle.expected_winner_bid_id()
        assert winner_id is not None
        assert arb.award_status == "AWARDED"
        assert arb.winning_bid_id == winner_id
        assert arb.winning_vendor == oracle.bids[winner_id]["vendor_name"]
        assert arb.total_approved_amount_usd == pytest.approx(oracle.leveled_total(winner_id))


if __name__ == "__main__":
    unittest.main()
