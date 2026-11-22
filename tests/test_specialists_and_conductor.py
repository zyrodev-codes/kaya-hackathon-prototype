"""Comprehensive test suite for Amber Computer Specialists and Conductor Orchestrator.

Verifies:
- Citation cryptographic hashing and verification.
- Four-factor confidence metric calculation.
- Submittal tracker delinquency and transmittal drafting.
- Spec compliance audit (detecting Eaton 65 kAIC vs 100 kAIC failure).
- Bid leveling and scope gap quantification (Siemens $18k seismic kit).
- Schedule forecaster PERT distributions and negative total float flagging.
- JobPlanner dynamic DAG decomposition for Scenarios A and B.
- MCDA lexicographic conflict arbitration.
- AmberConductor step execution, thought streams, Tier 3 action gating, and idempotency ledger.
"""

import unittest
from amber.specialists.base import CitationSpan, ConfidenceBreakdown
from amber.specialists.submittal_tracker import SubmittalTrackerSpecialist, SubmittalTrackerOutput
from amber.specialists.spec_inspector import SpecComplianceSpecialist, SpecComplianceAuditOutput
from amber.specialists.bid_analyst import BidLevelingSpecialist, BidLevelingOutput
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist, ScheduleForecastOutput
from amber.conductor.planner import JobPlanner
from amber.conductor.mcda import MCDAConflictResolver
from amber.conductor.orchestrator import AmberConductor


class TestAmberSpecialistsAndConductor(unittest.TestCase):

    def setUp(self):
        self.conductor = AmberConductor(force_offline=True)

    def test_01_citation_span_hashing_and_verification(self):
        snippet = "All main and feeder circuit breakers shall have a minimum symmetrical interrupting capacity of 100 kAIC at 480 volts."
        cit = CitationSpan.create(
            document_id="DOC-CSI-262419-REV2",
            document_title="Section 26 24 19 Low-Voltage Switchgear.pdf",
            page_number=7,
            section_code="Part 2.2.C",
            verbatim_snippet=snippet,
        )
        self.assertIsNotNone(cit.snippet_hash)
        self.assertEqual(len(cit.snippet_hash), 64)

        # Verify against matching text
        doc_text = "General Requirements. Part 2.2.C: All main and feeder circuit breakers shall have a minimum symmetrical interrupting capacity of 100 kAIC at 480 volts. End of clause."
        self.assertTrue(cit.verify_against_text(doc_text))

        # Verify against non-matching text
        self.assertFalse(cit.verify_against_text("Unrelated document text."))

    def test_02_confidence_breakdown_formula(self):
        # High confidence case
        cb_high = ConfidenceBreakdown.calculate(grounding_ratio=1.0, specialist_consensus=1.0, parameter_verification_ratio=1.0, ambiguity_penalty=0.0)
        # Expected: 0.40*1.0 + 0.30*1.0 + 0.20*1.0 - 0.10*0.0 = 0.90
        self.assertEqual(cb_high.composite_score, 0.90)
        self.assertEqual(cb_high.action_advisory, "AUTONOMOUS_EXECUTION_ALLOWED")

        # Medium warning case
        cb_mid = ConfidenceBreakdown.calculate(grounding_ratio=0.90, specialist_consensus=0.80, parameter_verification_ratio=0.90, ambiguity_penalty=0.10)
        # Expected: 0.40*0.90 + 0.30*0.80 + 0.20*0.90 - 0.10*0.10 = 0.36 + 0.24 + 0.18 - 0.01 = 0.77
        self.assertEqual(cb_mid.composite_score, 0.77)
        self.assertEqual(cb_mid.action_advisory, "ADVISORY_WARNING_FLAGGED")

        # Escalation case (C < 0.75)
        cb_low = ConfidenceBreakdown.calculate(grounding_ratio=0.60, specialist_consensus=0.50, parameter_verification_ratio=0.50, ambiguity_penalty=0.40)
        # 0.4*0.6 + 0.3*0.5 + 0.2*0.5 - 0.1*0.4 = 0.24 + 0.15 + 0.10 - 0.04 = 0.45
        self.assertLess(cb_low.composite_score, 0.75)
        self.assertEqual(cb_low.action_advisory, "MANDATORY_HUMAN_ESCALATION")

    def test_03_submittal_tracker_delinquency_and_transmittals(self):
        tracker = SubmittalTrackerSpecialist(force_offline=True)
        res = tracker.run({"current_date": "2027-02-08", "threshold_days": 7})

        self.assertIsInstance(res, SubmittalTrackerOutput)
        self.assertGreater(res.scanned_count, 0)
        self.assertGreater(res.overdue_count, 0)
        self.assertGreater(res.critical_late_count, 0)

        # Check Titan Switchgear item
        switchgear_sub = next(i for i in res.overdue_items if "26-24-19" in i.submittal_id)
        self.assertGreater(switchgear_sub.days_overdue, 20)
        self.assertTrue(switchgear_sub.critical_path_impact)
        self.assertIn("Row 4", switchgear_sub.citation.table_row_col)

        # Check staged transmittals
        self.assertGreater(len(res.staged_transmittals), 0)
        t = res.staged_transmittals[0]
        self.assertTrue(t.requires_tier_3_gate)
        self.assertIn("Overdue Submittal Notice", t.subject_line)

    def test_04_spec_compliance_eaton_failure_and_schneider_pass(self):
        inspector = SpecComplianceSpecialist(force_offline=True)

        # Schneider audit
        schneider_res = inspector.run({"vendor_key": "SCHNEIDER"})
        self.assertIsInstance(schneider_res, SpecComplianceAuditOutput)
        self.assertTrue(schneider_res.overall_compliant)
        self.assertEqual(schneider_res.critical_failure_count, 0)

        # Eaton audit - must fail 65 kAIC vs 100 kAIC, Aluminum bus, NEMA 1
        eaton_res = inspector.run({"vendor_key": "EATON"})
        self.assertIsInstance(eaton_res, SpecComplianceAuditOutput)
        self.assertFalse(eaton_res.overall_compliant)
        self.assertGreaterEqual(eaton_res.critical_failure_count, 2)

        failed_params = [p.parameter_name for p in eaton_res.parameter_evaluations if not p.is_compliant]
        self.assertTrue(any("Interrupting Rating" in p for p in failed_params))
        self.assertTrue(any("Busbar Metallurgy" in p for p in failed_params))
        self.assertTrue(any("Enclosure" in p for p in failed_params))

        # Check citations exist and have hashes
        for p in eaton_res.parameter_evaluations:
            self.assertIsNotNone(p.spec_citation.snippet_hash)
            self.assertGreater(len(p.spec_citation.verbatim_snippet), 10)

    def test_05_bid_leveling_scope_adjustments(self):
        analyst = BidLevelingSpecialist(force_offline=True)
        res = analyst.run({"budget_usd": 600000.0})

        self.assertIsInstance(res, BidLevelingOutput)
        self.assertEqual(res.bids_evaluated_count, 3)

        # Verify lowest raw cost vs lowest equalized cost
        self.assertEqual(res.lowest_cost_vendor, "Eaton Electrical")
        self.assertEqual(res.best_value_vendor, "Schneider Electric")

        # Verify Siemens seismic exclusion quantification ($18,000)
        siemens_bid = next(b for b in res.normalized_bids if "Siemens" in b.vendor_name)
        seismic_adj = next(a for a in siemens_bid.scope_adjustments if "Seismic" in a.adjustment_title)
        self.assertEqual(seismic_adj.amount_usd, 18000.0)

        # Verify Schneider equalized total ($542,000)
        schneider_bid = next(b for b in res.normalized_bids if "Schneider" in b.vendor_name)
        self.assertEqual(schneider_bid.adjusted_total_usd, 542000.0)
        self.assertTrue(schneider_bid.is_within_budget)

    def test_06_schedule_forecaster_negative_float(self):
        forecaster = ScheduleForecasterSpecialist(force_offline=True)
        res = forecaster.run({
            "planned_order_date": "2027-02-15",
            "required_on_site_date": "2027-12-15",
        })

        self.assertIsInstance(res, ScheduleForecastOutput)
        self.assertEqual(len(res.vendor_evaluations), 3)

        # Eaton lead time (52 weeks) must produce negative total float (TF < 0)
        eaton_sched = next(e for e in res.vendor_evaluations if "Eaton" in e.vendor_name)
        self.assertLess(eaton_sched.total_float_remaining_days, 0)
        self.assertEqual(eaton_sched.schedule_feasibility, "CRITICAL_PATH_DELAY")

        # Schneider lead time (40 weeks) must produce positive float
        schneider_sched = next(e for e in res.vendor_evaluations if "Schneider" in e.vendor_name)
        self.assertGreater(schneider_sched.total_float_remaining_days, 0)
        self.assertEqual(schneider_sched.schedule_feasibility, "FEASIBLE")

    def test_07_job_planner_scenarios_a_and_b(self):
        # Scenario A: Submittal chase
        plan_a = JobPlanner.plan("Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk")
        self.assertEqual(plan_a.total_steps, 5)
        self.assertEqual(plan_a.steps[0].assigned_specialist, "submittal_tracker")
        self.assertEqual(plan_a.steps[-1].action_tier, "TIER_3_GATE")
        self.assertTrue(plan_a.steps[-1].requires_human_approval)

        # Scenario B: Equipment procurement
        plan_b = JobPlanner.plan("Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000.")
        self.assertEqual(plan_b.total_steps, 7)
        self.assertEqual(plan_b.total_budget_allocated_usd, 600000.0)
        self.assertEqual(plan_b.steps[0].assigned_specialist, "spec_inspector")
        self.assertEqual(plan_b.steps[3].title, "Lexicographic Multi-Criteria Decision Analysis (MCDA)")
        self.assertTrue(plan_b.steps[5].requires_human_approval)

    def test_08_mcda_conflict_resolution(self):
        inspector = SpecComplianceSpecialist(force_offline=True)
        analyst = BidLevelingSpecialist(force_offline=True)
        forecaster = ScheduleForecasterSpecialist(force_offline=True)

        spec_audits = {
            "SCHNEIDER": inspector.run({"vendor_key": "SCHNEIDER"}),
            "EATON": inspector.run({"vendor_key": "EATON"}),
            "SIEMENS": inspector.run({"vendor_key": "SIEMENS"}),
        }
        bid_leveling = analyst.run({"budget_usd": 600000.0})
        sched_forecast = forecaster.run({})

        arbitration = MCDAConflictResolver.resolve_tradeoffs(
            spec_audits=spec_audits,
            bid_leveling=bid_leveling,
            schedule_forecast=sched_forecast,
            budget_usd=600000.0,
        )

        # Schneider must win despite Eaton having lower raw quote
        self.assertEqual(arbitration.winning_vendor, "Schneider Electric")
        self.assertEqual(arbitration.total_approved_amount_usd, 542000.0)
        self.assertGreater(len(arbitration.disqualified_candidates), 0)

        # Eaton must be disqualified by spec_inspector on Life-Safety
        eaton_disq = next(d for d in arbitration.disqualified_candidates if "Eaton" in d.vendor_name)
        self.assertEqual(eaton_disq.disqualifying_specialist, "spec_inspector")
        self.assertIn("Priority 1 Failure", eaton_disq.disqualification_reason)

    def test_09_conductor_full_orchestration_and_gate_enforcement(self):
        conductor = AmberConductor(force_offline=True)
        plan = conductor.plan_job("Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000.")
        self.assertEqual(plan.total_steps, 7)

        # Step through until human gate
        conductor.execute_all(auto_approve_tier3=False)

        # Conductor must halt at STEP-006 (Human Approval Gate)
        step_6 = plan.get_step("STEP-006")
        self.assertIsNotNone(step_6)
        self.assertEqual(step_6.status, "WAITING_APPROVAL")

        status = conductor.get_status()
        self.assertEqual(status["status"], "WAITING_FOR_APPROVAL")
        self.assertEqual(len(conductor.pending_approvals), 1)

        # Retrieve approval packet and token
        appr = conductor.pending_approvals["STEP-006"]
        self.assertEqual(appr.action_type, "COMMIT_PURCHASE_ORDER")
        self.assertIsNotNone(appr.approval_token)

        # Approve step with valid token
        approved = conductor.approve_step("STEP-006", appr.approval_token)
        self.assertTrue(approved)
        self.assertEqual(step_6.status, "COMPLETED")

        # Resume execution for remaining step (STEP-007)
        conductor.execute_all(auto_approve_tier3=True)
        step_7 = plan.get_step("STEP-007")
        self.assertEqual(step_7.status, "COMPLETED")

        # Verify Idempotency ledger has entry
        self.assertGreater(len(conductor.idempotency_ledger), 0)

        # Verify Thought stream and Audit log were populated
        self.assertGreater(len(conductor.thought_stream), 5)
        self.assertGreater(len(conductor.audit_log), 5)

    def test_10_confidence_escalation_guardrail(self):
        conductor = AmberConductor(force_offline=True)
        plan = conductor.plan_job("Evaluate emergency low-confidence package")
        
        # Manually inject low confidence on a step
        step_1 = plan.steps[0]
        original_run = conductor.spec_inspector.run
        
        try:
            # Mock low confidence output
            mock_output = conductor.spec_inspector.run({"vendor_key": "EATON"})
            mock_output.specialist_confidence = 0.65
            conductor.spec_inspector.run = lambda *args, **kwargs: mock_output
            
            res_step = conductor.step()
            self.assertEqual(res_step.status, "BLOCKED")
            self.assertEqual(res_step.confidence_score, 0.65)
            
            # Verify thought stream logged confidence escalation
            thought_types = [t.thought_type for t in conductor.thought_stream]
            self.assertIn("CONFIDENCE_CHECK", thought_types)
        finally:
            conductor.spec_inspector.run = original_run


if __name__ == "__main__":
    unittest.main()
