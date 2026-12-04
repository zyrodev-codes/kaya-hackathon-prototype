"""Confidence comes from measured signals, not constants (Execution_Plan 3.5). No network."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel

from amber.conductor.mcda import MCDAConflictResolver
from amber.core.db import init_db
from amber.data.citations import spec_locator
from amber.data.project_store import ProjectContext
from amber.specialists.bid_analyst import BidLevelingSpecialist
from amber.specialists.confidence import AGREE, PARTLY_AGREE, completeness, consensus, from_signals, grounding, penalty, scored
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist
from amber.specialists.spec_inspector import SpecComplianceSpecialist
from amber.specialists.submittal_tracker import SubmittalTrackerSpecialist
from amber.tools import get_registry
from amber.tools.registry import ToolContext, ToolResult
from alpha_data import ALPHA, BIDS, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, PKG
from flow_helpers import make_job, q
from test_conductor_loop import custom_registry, make_custom_job
from test_specialists_llm import ReadingLLM, set_item

ROOT = Path(__file__).resolve().parents[1]
PKG_ID = PKG["package_id"]
REQS = ALPHA.requirements(PKG)
REQ = REQS[0]


@pytest.fixture(autouse=True)
def llm_allowed(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")


def good_cite():
    return ALPHA.cite(ALPHA.document_entry(PKG["spec_doc_id"])["doc_id"], REQ["quote"], locator=spec_locator(REQ["article_code"], REQ["paragraph_index"]),
                      page=REQ["page_number"])


def bad_cite():
    return ALPHA.cite(ALPHA.document_entry(PKG["spec_doc_id"])["doc_id"], "A sentence that is not in the specification.",
                      locator=spec_locator(REQ["article_code"], REQ["paragraph_index"]), page=REQ["page_number"])


# ------------------------------------------------------------------------------------------------ the four factors
class TestFactors:
    def test_grounding_is_verified_over_total(self):
        assert grounding([good_cite(), good_cite(), good_cite(), bad_cite()]) == 0.75
        assert grounding([bad_cite()]) == 0.0

    def test_a_tampered_citation_lowers_g_and_the_composite(self):
        clean = from_signals(citations=[good_cite()] * 4, found=4, required=4)
        tampered = from_signals(citations=[good_cite()] * 3 + [bad_cite()], found=4, required=4)
        assert clean.grounding_ratio == 1.0 and tampered.grounding_ratio == 0.75
        assert tampered.composite_score == pytest.approx(clean.composite_score - 0.4 * 0.25, abs=1e-3)
        assert tampered.signals["citations_verified"] == 3 and tampered.signals["citations_total"] == 4

    def test_consensus_is_the_mean_of_the_independent_checks(self):
        assert consensus([AGREE, AGREE]) == 1.0 and consensus([AGREE, PARTLY_AGREE]) == 0.75 and consensus([0.0, AGREE]) == 0.5

    def test_completeness_and_penalty_are_ratios(self):
        assert completeness(9, 12) == 0.75 and completeness(0, 12) == 0.0
        assert penalty(3, 12) == 0.25 and penalty(20, 12) == 1.0

    def test_the_formula_is_the_documented_one(self):
        cb = from_signals(citations=[good_cite(), bad_cite()], checks=[PARTLY_AGREE], found=3, required=4, issues=1, items=4)
        expected = round(0.40 * 0.5 + 0.30 * 0.5 + 0.20 * 0.75 - 0.10 * 0.25, 3)
        assert cb.composite_score == expected

    def test_nothing_to_measure_means_nothing_found_wrong_and_the_basis_is_recorded(self):
        cb = from_signals()
        assert (cb.grounding_ratio, cb.specialist_consensus, cb.parameter_verification_ratio, cb.ambiguity_penalty) == (1.0, 1.0, 1.0, 0.0)
        assert cb.signals["independent_checks"] == 0 and cb.signals["citations_total"] == 0

    def test_scored_gives_toolresult_arguments(self):
        result = ToolResult(output={}, **scored(citations=[good_cite(), bad_cite()]))
        assert result.confidence == result.confidence_breakdown["composite_score"] and result.confidence_breakdown["signals"]["citations_verified"] == 1


# ------------------------------------------------------------------------------------------------ no constants left
def test_no_confidence_value_is_written_as_a_literal_in_the_code():
    offenders = []
    pattern = re.compile(r"(confidence|grounding_ratio|specialist_consensus|parameter_verification_ratio|ambiguity_penalty|calculate)\s*(=|\()\s*-?[0-9]")
    for path in (ROOT / "amber").rglob("*.py"):
        if path.name == "confidence.py" and path.parent.name == "specialists":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if pattern.search(line) and not line.lstrip().startswith("#"):
                offenders.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert offenders == []


# ------------------------------------------------------------------------------------------------ specialists
class TestSpecialistSignals:
    def audit(self, bid_id=BID_FULLY_COMPLIANT, llm=None):
        spec = SpecComplianceSpecialist(force_offline=llm is None, project=ALPHA, llm_client=llm)
        return spec.run({"package_id": PKG_ID, "bid_id": bid_id})

    def test_a_clean_audit_has_every_citation_verified_and_every_value_found(self):
        cb = self.audit().confidence_breakdown
        assert cb.grounding_ratio == 1.0 and cb.parameter_verification_ratio == 1.0 and cb.ambiguity_penalty == 0.0
        assert cb.signals["citations_total"] == cb.signals["citations_verified"] > 0
        assert cb.signals["required_total"] == len(REQS)

    def test_a_value_the_model_could_not_support_lowers_v_and_raises_p(self):
        edit = lambda bid_id, r: set_item(r, "ground_bus_a", value_text=None, quote=None, page=None, not_found_reason="not stated")  # noqa: E731
        cb = self.audit(llm=ReadingLLM(edit)).confidence_breakdown
        assert cb.parameter_verification_ratio == pytest.approx(11 / 12, abs=1e-3) and cb.ambiguity_penalty == pytest.approx(1 / 12, abs=1e-3)
        assert cb.signals["issues"] == 1 and cb.composite_score < self.audit().confidence_breakdown.composite_score

    def test_a_bid_with_several_unstated_values_falls_below_the_escalation_threshold(self):
        def edit(bid_id, r):
            for key in ("ground_bus_a", "bus_material", "enclosure_type", "breaker_type", "trip_units", "interrupting_rating_kaic", "system_voltage", "bus_ampacity_a"):
                set_item(r, key, value_text=None, quote=None, page=None, not_found_reason="not stated")
        assert self.audit(llm=ReadingLLM(edit)).specialist_confidence < 0.75

    def test_leveling_confidence_follows_the_unpriced_gaps(self):
        base = BidLevelingSpecialist(force_offline=True, project=ALPHA).run({"package_id": PKG_ID})
        assert base.confidence_breakdown.signals["issues"] == sum(1 for b in base.normalized_bids if b.unpriced_spec_gaps)
        assert base.confidence_breakdown.grounding_ratio == 1.0
        assert base.confidence_breakdown.signals["citations_total"] >= len(BIDS)

        def edit(bid_id, r):   # drop every priced option: the failed requirements of two bids become unpriced gaps
            r["options"] = []
        gappy = BidLevelingSpecialist(force_offline=False, project=ALPHA, llm_client=ReadingLLM(edit)).run({"package_id": PKG_ID})
        assert gappy.confidence_breakdown.signals["issues"] > base.confidence_breakdown.signals["issues"]
        assert gappy.specialist_confidence < base.specialist_confidence

    def test_the_forecaster_marks_a_vendor_whose_answer_depends_on_the_lead_time_case(self):
        out = ScheduleForecasterSpecialist(force_offline=True, project=ALPHA).run({"package_id": PKG_ID})
        sig = out.confidence_breakdown.signals
        assert sig["ambiguous_vendors"] == ["Northgate Power Systems", "Brightline Energy"]   # both flip to negative float in the pessimistic case
        assert sig["issues"] == 2 and out.confidence_breakdown.ambiguity_penalty == pytest.approx(2 / 3, abs=1e-3)

    def test_the_submittal_tracker_counts_rows_it_cannot_date(self, tmp_path):
        dest = tmp_path / "project-alpha"
        shutil.copytree(ROOT / "data" / "projects" / "project-alpha", dest)
        path = dest / "submittals" / "submittal_log.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        target = next(r for r in data["submittals"] if not r.get("actual_submission_date") and r.get("review_status") not in ("Approved", "Under_Review", "Approved_As_Noted"))
        target["scheduled_submission_date"] = "sometime in spring"
        path.write_text(json.dumps(data), encoding="utf-8")
        clean = SubmittalTrackerSpecialist(force_offline=True, project=ALPHA).run({"threshold_days": 7})
        out = SubmittalTrackerSpecialist(force_offline=True, project=ProjectContext(dest)).run({"threshold_days": 7})
        assert clean.confidence_breakdown.signals["issues"] == 0
        assert out.confidence_breakdown.signals["issues"] == 1 and out.confidence_breakdown.parameter_verification_ratio < 1.0
        assert out.specialist_confidence < clean.specialist_confidence


# ------------------------------------------------------------------------------------------------ the decision
class TestDecisionConfidence:
    def run_tools(self):
        reg, ctx = get_registry(), ToolContext(job_id="J", step_id="S", project=ALPHA, virtual_date="2027-02-01T08:00:00Z")
        audit = reg.invoke("spec_audit", ctx, {"package_id": PKG_ID})
        level = reg.invoke("level_bids", ctx, {"package_id": PKG_ID})
        sched = reg.invoke("forecast_schedule", ctx, {"package_id": PKG_ID})
        return audit.output, level.output, sched.output

    def decide(self, mutate=None):
        from amber.conductor.mcda import ConductorArbitrationOutput  # noqa: F401
        from amber.tools.builtin.specialist_tools import SelectVendorInput

        audit, level, sched = self.run_tools()
        if mutate:
            mutate(audit, level, sched)
        inp = SelectVendorInput.model_validate({"spec_audits": audit["audits"], "bid_leveling": level, "schedule_forecast": sched})
        return MCDAConflictResolver.resolve_tradeoffs(inp.spec_audits, inp.bid_leveling, inp.schedule_forecast)

    def test_the_winner_decision_has_measured_signals_and_records_the_conflict_a_rule_resolved(self):
        out = self.decide()
        sig = out.confidence_breakdown.signals
        assert out.award_status == "AWARDED" and sig["independent_checks"] == 3 and sig["check_results"] == [1.0, 1.0, 1.0]
        assert sig["resolved_by_rule"] == ["Halcyon Electric"], "the analyst's cheapest bid was ruled out by the spec inspector; that is shown, not hidden"
        assert out.decision_confidence >= 0.75

    def test_an_unresolved_disagreement_lowers_consensus(self):
        def mutate(audit, level, sched):   # the analyst names an eligible but more expensive vendor as best value
            level["best_value_vendor"] = BIDS["BID-BRL-2027-03"]["vendor_name"]
        out = self.decide(mutate)
        assert out.confidence_breakdown.specialist_consensus == pytest.approx((1 + 1 + 0.5) / 3, abs=1e-3)

    def test_the_decision_is_no_more_grounded_than_its_weakest_input(self):
        def mutate(audit, level, sched):
            level["confidence_breakdown"]["grounding_ratio"] = 0.5
        assert self.decide(mutate).confidence_breakdown.grounding_ratio == 0.5

    def test_no_award_is_below_the_threshold(self):
        def mutate(audit, level, sched):
            for ev in sched["vendor_evaluations"]:
                ev["total_float_remaining_days"] = -1
        out = self.decide(mutate)
        assert out.award_status == "NO_AWARD" and out.decision_confidence < 0.75


# ------------------------------------------------------------------------------------------------ tools and the conductor
class TestToolsAndConductor:
    def ctx(self):
        return ToolContext(job_id="J", step_id="S1", project=ALPHA, virtual_date="2027-02-01T08:00:00Z")

    @pytest.mark.parametrize("tool,inp", [("read_spec", {"package_id": PKG_ID}), ("read_bids", {"package_id": PKG_ID}), ("read_submittal_log", {}),
                                          ("read_schedule", {}), ("read_mailbox", {}), ("find_package", {"query": "switchgear"})])
    def test_read_tools_carry_a_breakdown_with_signals(self, tool, inp):
        res = get_registry().invoke(tool, self.ctx(), inp)
        assert res.confidence_breakdown and "signals" in res.confidence_breakdown
        assert res.confidence == res.confidence_breakdown["composite_score"]
        assert res.confidence_breakdown["signals"]["citations_verified"] == res.confidence_breakdown["signals"]["citations_total"]

    def test_a_package_that_is_not_found_is_not_certain(self):
        res = get_registry().invoke("find_package", self.ctx(), {"query": "geothermal heat pumps"})
        assert res.confidence < 0.75

    def test_the_conductor_recomputes_g_when_a_citation_fails_and_stops(self, tmp_path):
        db = str(tmp_path / "c.db")
        init_db(db)

        def tool(ctx, inp):
            cites = [good_cite(), bad_cite().model_copy(update={"verified": True})]   # the tool claims both are verified; the conductor checks again
            return ToolResult(output={"value": 1}, summary="read", **scored(citations=cites), citations=cites)

        cond = make_custom_job(db, custom_registry({"reader": tool}), [{"step_id": "S1", "tool": "reader"}])
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN"
        assert q(db, "SELECT escalation_type FROM escalations")[0][0] == "CITATION"
        (conf,) = q(db, "SELECT confidence_score FROM plan_steps WHERE step_id='S1'")[0]
        assert conf is not None and conf < 0.9, "the stored confidence reflects the failed quote"

    def test_a_full_run_stores_a_computed_confidence_for_every_step(self, tmp_path):
        from alpha_data import PROMPT_PROCUREMENT

        db = str(tmp_path / "full.db")
        cond = make_job(db, PROMPT_PROCUREMENT)
        cond.run_until_blocked("JOB-1")
        rows = q(db, "SELECT step_id, confidence_score FROM plan_steps WHERE status = 'COMPLETED'")
        assert rows and all(c is not None and 0 <= c <= 1 for _, c in rows)
        assert all(c >= 0.75 for step, c in rows), rows
