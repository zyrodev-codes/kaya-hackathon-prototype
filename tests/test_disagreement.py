"""Disagreement check (Execution_Plan 3.6): the data files and the model read the same proposal; a difference beyond the tolerance stops the job
and a person picks a side. No network: the model is a fake reader whose answer is the page, and the data files are altered to differ from it."""

from __future__ import annotations

import copy
import json
from typing import Any, Dict

import pytest

from amber.conductor.loop import Conductor
from amber.core.db import init_db
from amber.core.state_machine import StateMachineError
from amber.data.project_store import ProjectContext
from amber.specialists.bid_analyst import BidLevelingSpecialist
from amber.specialists.disagreement import MONEY_TOLERANCE, apply_resolutions, compare_bid
from amber.tools import get_registry
from amber.tools.registry import ToolContext
from alpha_data import ALPHA, BIDS, BID_FULLY_COMPLIANT, PKG
from flow_helpers import NO_SLEEP, make_job, q, statuses
from test_specialists_llm import ReadingLLM, set_item

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
REQS = ALPHA.requirements(PKG)
ID_PRICE = f"{BID_FULLY_COMPLIANT}:base_equipment_price_usd"
PAGE_PRICE = float(BIDS[BID_FULLY_COMPLIANT]["base_equipment_price_usd"]["value"])


@pytest.fixture(autouse=True)
def llm_allowed(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")


def drifted(monkeypatch, factor: float = 1.03, bid_id: str = BID_FULLY_COMPLIANT) -> float:
    """Make the structured data of one bid disagree with its proposal page (the price is `factor` times the page). Returns the data-file price."""
    original = ProjectContext.bids

    def bids(self, package):
        out = copy.deepcopy(original(self, package))
        for b in out:
            if b["bid_id"] == bid_id:
                b["base_equipment_price_usd"]["value"] = round(b["base_equipment_price_usd"]["value"] * factor, 2)
        return out

    monkeypatch.setattr(ProjectContext, "bids", bids)
    return round(PAGE_PRICE * factor, 2)


def pair() -> tuple:
    structured = copy.deepcopy(BIDS[BID_FULLY_COMPLIANT])
    return structured, copy.deepcopy(structured)


def found(structured, view):
    return {d.id: d for d in compare_bid(ALPHA, structured, view, REQS)}


# ------------------------------------------------------------------------------------------------ tolerances
class TestTolerances:
    def test_identical_readings_have_no_disagreement(self):
        s, v = pair()
        assert found(s, v) == {}

    def test_money_inside_half_a_percent_is_the_same_value(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = s["base_equipment_price_usd"]["value"] * (1 + MONEY_TOLERANCE * 0.8)
        assert found(s, v) == {}

    def test_money_beyond_half_a_percent_is_a_disagreement(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = s["base_equipment_price_usd"]["value"] * (1 + MONEY_TOLERANCE * 1.2)
        d = found(s, v)[ID_PRICE]
        assert d.kind == "VALUE" and d.tolerance == "0.5 %"

    def test_weeks_have_no_tolerance(self):
        s, v = pair()
        v["lead_time_weeks"]["most_likely"] = s["lead_time_weeks"]["most_likely"] + 1
        d = found(s, v)[f"{BID_FULLY_COMPLIANT}:lead_time_most_likely_weeks"]
        assert d.tolerance == "0 weeks" and d.a.value == 20 and d.b.value == 21

    def test_a_number_requirement_is_exact(self):
        s, v = pair()
        v["parameters"]["interrupting_rating_kaic"]["value"] = s["parameters"]["interrupting_rating_kaic"]["value"] - 1
        assert f"{BID_FULLY_COMPLIANT}:interrupting_rating_kaic" in found(s, v)

    def test_a_yes_no_value_is_exact(self):
        s, v = pair()
        key = next(k for k, e in s["parameters"].items() if isinstance(e["value"], bool))
        v["parameters"][key]["value"] = not s["parameters"][key]["value"]
        assert found(s, v)[f"{BID_FULLY_COMPLIANT}:{key}"].tolerance == "exact"

    def test_text_ignores_case_and_spacing(self):
        s, v = pair()
        v["freight_terms"]["value"] = "  " + s["freight_terms"]["value"].upper().replace(" ", "   ") + " "
        assert found(s, v) == {}

    def test_a_value_the_model_could_not_find_is_reported_as_missing_in_the_model(self):
        s, v = pair()
        v["parameters"].pop("ground_bus_a")
        d = found(s, v)[f"{BID_FULLY_COMPLIANT}:ground_bus_a"]
        assert d.kind == "MISSING_IN_MODEL" and d.b.display == "not stated" and d.a.citation is not None

    def test_a_value_only_the_model_found_is_reported_as_not_in_the_data(self):
        s, v = pair()
        s["parameters"].pop("ground_bus_a")
        assert found(s, v)[f"{BID_FULLY_COMPLIANT}:ground_bus_a"].kind == "NOT_IN_DATA"

    def test_a_priced_option_the_model_priced_differently_is_a_disagreement_with_its_own_id(self):
        s, v = pair()
        s["exclusions_and_options"] = [{"parameter_key": "opt", "title": "Kit", "add_price_usd": 10000.0, "page": 1,
                                        "quote": BIDS[BID_FULLY_COMPLIANT]["base_equipment_price_usd"]["source"]["quote"]}]
        v["exclusions_and_options"] = [dict(s["exclusions_and_options"][0], add_price_usd=12000.0)]
        d = found(s, v)[f"{BID_FULLY_COMPLIANT}:option:opt"]
        assert d.kind == "VALUE" and d.label == "Priced option: Kit"

    def test_both_sides_carry_their_quote_and_a_verified_citation(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = 1.0
        d = found(s, v)[ID_PRICE]
        assert d.a.source == "data_files" and d.b.source == "llm"
        assert d.a.quote and d.a.page == 1 and d.a.citation.locator.startswith(BID_FULLY_COMPLIANT)


class TestApplyResolutions:
    def test_no_answer_leaves_it_open_and_the_models_value_in_place(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = 1.0
        left = apply_resolutions(s, v, list(found(s, v).values()), {})
        assert [d.id for d in left] == [ID_PRICE] and v["base_equipment_price_usd"]["value"] == 1.0

    def test_data_files_puts_the_structured_value_into_the_view(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = 1.0
        left = apply_resolutions(s, v, list(found(s, v).values()), {ID_PRICE: "data_files"})
        assert left == [] and v["base_equipment_price_usd"]["value"] == PAGE_PRICE

    def test_llm_keeps_the_models_value(self):
        s, v = pair()
        v["base_equipment_price_usd"]["value"] = 1.0
        left = apply_resolutions(s, v, list(found(s, v).values()), {ID_PRICE: "llm"})
        assert left == [] and v["base_equipment_price_usd"]["value"] == 1.0

    def test_a_lead_time_resolved_to_the_data_restores_the_whole_range(self):
        s, v = pair()
        v["lead_time_weeks"]["most_likely"] = 30
        ids = {f"{BID_FULLY_COMPLIANT}:lead_time_most_likely_weeks": "data_files"}
        apply_resolutions(s, v, list(found(s, v).values()), ids)
        assert v["lead_time_weeks"]["most_likely"] == 20


# ------------------------------------------------------------------------------------------------ inside a specialist and its tool
class TestSpecialist:
    def level(self, resolutions=None, llm=None):
        spec = BidLevelingSpecialist(force_offline=False, project=ALPHA, llm_client=llm or ReadingLLM())
        spec.resolutions = resolutions or {}
        return spec, spec.run({"package_id": PKG["package_id"], "bid_ids": [BID_FULLY_COMPLIANT]})

    def test_data_that_matches_the_pages_raises_nothing(self):
        spec, _ = self.level()
        assert spec.disagreements == []

    def test_a_drifted_price_is_reported_with_both_sides_and_the_model_value_is_used_meanwhile(self, monkeypatch):
        data_price = drifted(monkeypatch)
        spec, out = self.level()
        assert [d.id for d in spec.disagreements] == [ID_PRICE]
        d = spec.disagreements[0]
        assert d.a.value == data_price and d.b.value == PAGE_PRICE and d.kind == "VALUE"
        assert out.normalized_bids[0].base_equipment_price_usd == PAGE_PRICE
        assert any("DISAGREEMENT" in n for n in spec.llm_notes)

    def test_use_the_data_files_makes_the_run_use_the_data_value_and_stops_asking(self, monkeypatch):
        data_price = drifted(monkeypatch)
        spec, out = self.level({ID_PRICE: "data_files"})
        assert spec.disagreements == [] and out.normalized_bids[0].base_equipment_price_usd == data_price

    def test_use_the_model_stops_asking_and_keeps_the_page_value(self, monkeypatch):
        drifted(monkeypatch)
        spec, out = self.level({ID_PRICE: "llm"})
        assert spec.disagreements == [] and out.normalized_bids[0].base_equipment_price_usd == PAGE_PRICE

    def test_a_small_drift_inside_the_tolerance_is_not_a_disagreement(self, monkeypatch):
        drifted(monkeypatch, factor=1.004)
        spec, _ = self.level()
        assert spec.disagreements == []

    def test_deterministic_mode_has_nothing_to_compare(self, monkeypatch):
        drifted(monkeypatch)
        spec = BidLevelingSpecialist(force_offline=True, project=ALPHA)
        spec.run({"package_id": PKG["package_id"], "bid_ids": [BID_FULLY_COMPLIANT]})
        assert spec.disagreements == []

    def test_disagreements_reset_on_every_run(self, monkeypatch):
        drifted(monkeypatch)
        spec, _ = self.level()
        assert spec.disagreements
        spec.resolutions = {ID_PRICE: "llm"}
        spec.run({"package_id": PKG["package_id"], "bid_ids": [BID_FULLY_COMPLIANT]})
        assert spec.disagreements == []


class TestTools:
    def ctx(self, resolutions=None):
        return ToolContext(job_id="JOB-T", step_id="S1", project=ALPHA, virtual_date="2027-02-01T08:00:00Z", llm=ReadingLLM(), resolutions=resolutions or {})

    @pytest.mark.parametrize("tool,inputs", [("spec_audit", {"package_id": PKG["package_id"]}), ("level_bids", {"package_id": PKG["package_id"]})])
    def test_matching_data_gives_no_disagreement_in_any_tool(self, tool, inputs):
        assert get_registry().invoke(tool, self.ctx(), inputs).disagreements == []

    def test_level_bids_hands_the_disagreement_to_the_conductor_in_the_result(self, monkeypatch):
        drifted(monkeypatch)
        res = get_registry().invoke("level_bids", self.ctx(), {"package_id": PKG["package_id"]})
        assert [d["id"] for d in res.disagreements] == [ID_PRICE]
        assert res.disagreements[0]["a"]["display"] != res.disagreements[0]["b"]["display"]

    def test_spec_audit_collects_disagreements_over_all_bids(self, monkeypatch):
        drifted(monkeypatch, bid_id="BID-HAL-2027-02")
        drifted_again = ProjectContext.bids

        def both(self, package):
            out = copy.deepcopy(drifted_again(self, package))
            for b in out:
                if b["bid_id"] == BID_FULLY_COMPLIANT:
                    b["freight_terms"]["value"] = "Ex works"
            return out

        monkeypatch.setattr(ProjectContext, "bids", both)
        ids = {d["id"] for d in get_registry().invoke("spec_audit", self.ctx(), {"package_id": PKG["package_id"]}).disagreements}
        assert f"{BID_FULLY_COMPLIANT}:freight_terms" in ids

    def test_a_resolution_in_the_context_reaches_the_specialist(self, monkeypatch):
        drifted(monkeypatch)
        res = get_registry().invoke("level_bids", self.ctx({ID_PRICE: "llm"}), {"package_id": PKG["package_id"]})
        assert res.disagreements == []


# ------------------------------------------------------------------------------------------------ the conductor asks, and remembers the answer
@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "disagree.db")
    init_db(path)
    return path


def conductor(db: str) -> Conductor:
    return Conductor(db_path=db, llm=ReadingLLM(), sleep=NO_SLEEP)


def start(db: str) -> Conductor:
    return make_job(db, BUYOUT, conductor=conductor(db))


def escalations(db: str):
    return [(r[0], r[1], json.loads(r[2])) for r in q(db, "SELECT escalation_id, status, evidence_json FROM escalations WHERE escalation_type = 'DISAGREEMENT' ORDER BY rowid")]


class TestConductor:
    def test_matching_data_never_escalates(self, db):
        cond = start(db)
        assert cond.run_until_blocked("JOB-1").job_status == "WAITING_FOR_APPROVAL"
        assert escalations(db) == []

    def test_a_disagreement_stops_the_job_with_both_sides_in_the_open_escalation(self, db, monkeypatch):
        data_price = drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and run.escalation_id
        row = q(db, "SELECT escalation_type, question, options_json, blocker FROM escalations")[0]
        assert row[0] == "DISAGREEMENT" and "Which one is right" in row[1]
        assert json.loads(row[2]) == ["Use the data files (A)", "Use the model's reading (B)", "Investigate"]
        assert f"${data_price:,.2f}".replace(",", "") in row[3].replace(",", "") or str(int(data_price)) in row[3]
        evidence = escalations(db)[0][2][0]["disagreements"][0]
        assert evidence["a"]["value"] == data_price and evidence["b"]["value"] == PAGE_PRICE
        assert evidence["a"]["citation"]["verified"] is None or evidence["a"]["citation"]["verbatim_snippet"]
        assert evidence["b"]["detail"] == "fake-worker"

    def test_the_open_escalation_appears_in_the_job_state_with_the_evidence(self, db, monkeypatch):
        drifted(monkeypatch)
        cond = start(db)
        cond.run_until_blocked("JOB-1")
        from amber.core.service import AmberService

        state = AmberService(db_path=db, force_offline=True).get_job("JOB-1")
        esc = state["open_escalations"][0]
        assert esc["type"] == "DISAGREEMENT"
        assert json.dumps(esc).count(ID_PRICE) >= 1

    def test_use_data_files_reruns_the_step_on_the_data_value_and_does_not_ask_again(self, db, monkeypatch):
        data_price = drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "use_a"}, "Priya Raman")
        done = cond.run_until_blocked("JOB-1")
        assert done.job_status == "WAITING_FOR_APPROVAL", "the whole buyout carries on to the approval gate"
        assert [e[1] for e in escalations(db)] == ["ANSWERED"], "the same disagreement is not asked again in a later step"
        leveled = next(s.output for s in cond.steps("JOB-1") if s.tool == "level_bids")
        nps = next(b for b in leveled["normalized_bids"] if b["bid_id"] == BID_FULLY_COMPLIANT)
        assert nps["base_equipment_price_usd"] == data_price

    def test_use_the_model_accepts_the_result_with_the_page_value(self, db, monkeypatch):
        drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "use_b"}, "Priya Raman")
        done = cond.run_until_blocked("JOB-1")
        assert done.job_status == "WAITING_FOR_APPROVAL" and [e[1] for e in escalations(db)] == ["ANSWERED"]
        leveled = next(s.output for s in cond.steps("JOB-1") if s.tool == "level_bids")
        assert next(b for b in leveled["normalized_bids"] if b["bid_id"] == BID_FULLY_COMPLIANT)["base_equipment_price_usd"] == PAGE_PRICE

    def test_investigate_skips_the_step_and_its_dependents_but_the_report_runs(self, db, monkeypatch):
        drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "investigate"}, "Priya Raman")
        done = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert "SKIPPED" in st.values() and st["REPORT"] == "COMPLETED" and done.job_status == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
        assert len(escalations(db)) == 1, "the same disagreement is not asked again by the next specialist that reads the same bid"

    def test_the_answer_is_logged_with_who_gave_it(self, db, monkeypatch):
        drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "use_a"}, "Priya Raman")
        assert q(db, "SELECT status, answered_by FROM escalations")[0] == ("ANSWERED", "Priya Raman")

    def test_the_disagreement_answers_cannot_be_given_to_another_kind_of_escalation(self, db):
        from test_conductor_loop import TestLowConfidenceEscalation as T, make_custom_job

        t = T()
        cond = make_custom_job(db, t.reg(), t.steps())
        run = cond.run_until_blocked("JOB-1")
        with pytest.raises(StateMachineError):
            cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "use_a"})
        assert q(db, "SELECT status FROM escalations")[0][0] == "OPEN"

    def test_an_unknown_decision_is_still_refused(self, db, monkeypatch):
        drifted(monkeypatch)
        cond = start(db)
        run = cond.run_until_blocked("JOB-1")
        with pytest.raises(StateMachineError):
            cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "use_c"})


# ------------------------------------------------------------------------------------------------ between specialists
class TestSpecialistsAgainstEachOther:
    def inputs(self):
        ctx = ToolContext(job_id="JOB-T", step_id="S1", project=ALPHA, virtual_date="2027-02-01T08:00:00Z")
        reg, pid = get_registry(), {"package_id": PKG["package_id"]}
        audits, leveling, forecast = (reg.invoke("spec_audit", ctx, pid), reg.invoke("level_bids", ctx, pid), reg.invoke("forecast_schedule", ctx, pid))
        return ctx, {"spec_audits": audits.output["audits"], "bid_leveling": leveling.output, "schedule_forecast": forecast.output}

    def test_the_unsafe_cheapest_bid_is_caught_and_the_note_says_who_caught_it(self):
        ctx, inputs = self.inputs()
        res = get_registry().invoke("select_vendor", ctx, inputs)
        notes = res.output["cross_specialist_notes"]
        assert res.disagreements == [] and res.output["winning_bid_id"] == BID_FULLY_COMPLIANT
        assert any("caught and not passed on" in n and inputs["bid_leveling"]["lowest_cost_vendor"] in n and "spec_inspector" in n for n in notes)
        assert "CROSS-SPECIALIST CHECKS" in res.output["arbitration_rationale"]

    def test_two_specialists_pointing_at_different_eligible_vendors_is_an_open_disagreement(self):
        ctx, inputs = self.inputs()
        others = [b["vendor_name"] for b in inputs["bid_leveling"]["normalized_bids"] if b["bid_id"] != BID_FULLY_COMPLIANT]
        eligible_other = next(v for v in others if v not in {d for d in [inputs["bid_leveling"]["lowest_cost_vendor"]]})
        inputs["bid_leveling"]["best_value_vendor"] = eligible_other
        res = get_registry().invoke("select_vendor", ctx, inputs)
        d = res.disagreements[0] if res.disagreements else None
        assert d and d["kind"] == "SPECIALISTS" and d["id"].endswith(":specialists:winner")
        assert d["a"]["display"] == eligible_other and d["a"]["detail"].startswith("bid analyst")
        assert d["b"]["display"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"] and d["b"]["detail"].startswith("arbitration")

    def test_a_person_s_answer_settles_it_for_the_rest_of_the_job(self):
        ctx, inputs = self.inputs()
        others = [b["vendor_name"] for b in inputs["bid_leveling"]["normalized_bids"] if b["bid_id"] != BID_FULLY_COMPLIANT]
        inputs["bid_leveling"]["best_value_vendor"] = others[-1]
        first = get_registry().invoke("select_vendor", ctx, inputs)
        ctx.resolutions = {d["id"]: "llm" for d in first.disagreements}
        assert first.disagreements and get_registry().invoke("select_vendor", ctx, inputs).disagreements == []

    def test_the_conductor_check_words_the_question_for_two_specialists(self):
        from amber.conductor.checks import disagreement_check

        ctx, inputs = self.inputs()
        inputs["bid_leveling"]["best_value_vendor"] = [b["vendor_name"] for b in inputs["bid_leveling"]["normalized_bids"] if b["bid_id"] != BID_FULLY_COMPLIANT][-1]
        res = get_registry().invoke("select_vendor", ctx, inputs)
        esc = disagreement_check(get_registry().get("select_vendor"), res, ALPHA)
        assert esc.escalation_type == "DISAGREEMENT" and "specialists" in esc.question and "bid analyst" in esc.options[0]
