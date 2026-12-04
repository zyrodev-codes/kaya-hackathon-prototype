"""The schedule forecaster solves the project's CPM network (Execution_Plan 3.4). No network.

Hand calculation for Project Alpha (all from data/projects/project-alpha/schedule/master_cpm_schedule.json):

  order ACT-120 starts 2027-02-15 (day 14)
  PO 7 d -> shop drawings 14 d -> EOR review 14 d -> fabrication starts 2027-03-22
  baseline fabrication 140 d (20 weeks) -> 2027-08-09, transit 5 d -> delivery ends 2027-08-14
  the schedule's target finish is 2027-10-29 and the chain ends at 2027-10-21, so the whole chain has 8 days of total float
  contractual outside date (must_finish_by_date) 2027-11-30, required on site 2027-08-15

  float(vendor) = 8 - (fabrication days - 140)      delivery date = 2027-08-14 + (fabrication days - 140)
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from amber.core.cpm_engine import CPMEngine
from amber.data.project_store import ProjectContext
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist
from alpha_data import ALPHA, BIDS, PKG
from test_specialists_llm import ReadingLLM  # noqa: F401  (fake model that reads the proposals)

ROOT = Path(__file__).resolve().parents[1]

# (optimistic, most likely, PERT expected, pessimistic) fabrication days, delivery dates and floats, worked out by hand above
EXPECTED = {
    "Northgate Power Systems": {"days": (126, 140, 141, 161), "float": (22, 8, 7, -13), "delivery": ("2027-07-31", "2027-08-14", None, "2027-09-04")},
    "Halcyon Electric": {"days": (168, 182, 187, 224), "float": (-20, -34, -39, -76), "delivery": ("2027-09-11", "2027-09-25", None, "2027-11-06")},
    "Brightline Energy": {"days": (112, 126, 128, 154), "float": (36, 22, 20, -6), "delivery": ("2027-07-17", "2027-07-31", None, "2027-08-28")},
}


@pytest.fixture(autouse=True)
def llm_allowed(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")


def forecast(project=None, **extra):
    project = project or ALPHA
    return ScheduleForecasterSpecialist(force_offline=True, project=project).run({"package_id": PKG["package_id"], **extra})


def by_vendor(out):
    return {e.vendor_name: e for e in out.vendor_evaluations}


# ------------------------------------------------------------------------------------------------ the numbers
class TestHandCalculation:
    def test_the_baseline_network(self):
        out = forecast()
        assert out.baseline_float_days == 8
        assert out.target_finish_date == "2027-10-29" and out.must_finish_by_date == "2027-11-30"
        assert out.baseline_critical_path[:6] == ["ACT-100", "ACT-110", "ACT-120", "ACT-130", "ACT-140", "ACT-200"] and out.baseline_critical_path[-1] == "ACT-700"
        assert out.order_delay_days == 0

    def test_the_data_really_has_the_durations_the_hand_calculation_uses(self):
        acts = {a["activity_id"]: a for a in ALPHA.schedule_doc()["activities"]}
        assert [acts[i]["duration_days"] for i in ("ACT-120", "ACT-130", "ACT-140", "ACT-200", "ACT-210")] == [7, 14, 14, 140, 5]
        assert acts["ACT-120"]["early_start"] == "2027-02-15"

    @pytest.mark.parametrize("vendor", list(EXPECTED))
    def test_every_scenario_matches_the_hand_calculation(self, vendor):
        ev = by_vendor(forecast())[vendor]
        want = EXPECTED[vendor]
        assert [s.scenario for s in ev.scenarios] == ["OPTIMISTIC", "MOST_LIKELY", "PERT_EXPECTED", "PESSIMISTIC"]
        assert tuple(s.fabrication_days for s in ev.scenarios) == want["days"]
        assert tuple(s.chain_float_days for s in ev.scenarios) == want["float"]
        for s, expected_date in zip(ev.scenarios, want["delivery"]):
            if expected_date:
                assert s.delivery_date == expected_date

    @pytest.mark.parametrize("vendor", list(EXPECTED))
    def test_headline_numbers_are_the_most_likely_and_pessimistic_cases(self, vendor):
        ev = by_vendor(forecast())[vendor]
        want = EXPECTED[vendor]
        assert ev.total_float_remaining_days == want["float"][1] and ev.pessimistic_float_remaining_days == want["float"][3]
        assert ev.projected_delivery_date_mode == want["delivery"][1] and ev.projected_delivery_date_pessimistic == want["delivery"][3]
        assert (ev.float_range_days.minimum, ev.float_range_days.expected, ev.float_range_days.maximum) == (want["float"][3], want["float"][2], want["float"][0])

    def test_feasibility_follows_the_float(self):
        ev = by_vendor(forecast())
        assert ev["Northgate Power Systems"].schedule_feasibility == "NEAR_CRITICAL_RISK"   # 8 days, but -13 if the pessimistic lead time happens
        assert ev["Halcyon Electric"].schedule_feasibility == "CRITICAL_PATH_DELAY"
        assert ev["Brightline Energy"].schedule_feasibility == "FEASIBLE"                   # 22 days
        assert "-13" in ev["Northgate Power Systems"].critical_path_impact_statement

    def test_the_project_finish_and_the_contractual_date(self):
        ev = by_vendor(forecast())
        assert ev["Halcyon Electric"].projected_finish_date_mode == "2027-12-02" and ev["Halcyon Electric"].breaches_must_finish_by_date
        assert not ev["Northgate Power Systems"].breaches_must_finish_by_date
        assert not ev["Brightline Energy"].breaches_must_finish_by_date

    def test_on_site_margin_is_the_required_date_minus_the_delivery_date(self):
        ev = by_vendor(forecast())
        need = date.fromisoformat(PKG["required_on_site_date"])
        for e in ev.values():
            assert e.on_site_margin_days == (need - date.fromisoformat(e.projected_delivery_date_mode)).days
        assert ev["Northgate Power Systems"].on_site_margin_days == 1

    def test_the_recommended_vendor_has_the_most_float_among_those_that_can_deliver(self):
        assert forecast().recommended_schedule_vendor == "Brightline Energy"


# ------------------------------------------------------------------------------------------------ the data drives the answer
class TestTheDataDrivesTheAnswer:
    def project_with(self, tmp_path, edit) -> ProjectContext:
        dest = tmp_path / "project-alpha"
        shutil.copytree(ROOT / "data" / "projects" / "project-alpha", dest)
        path = dest / "schedule" / "master_cpm_schedule.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        edit(data)
        path.write_text(json.dumps(data), encoding="utf-8")
        return ProjectContext(dest)

    def test_a_longer_review_activity_in_the_json_changes_every_float(self, tmp_path):
        def edit(d):
            next(a for a in d["activities"] if a["activity_id"] == "ACT-140")["duration_days"] += 10
        base, changed = by_vendor(forecast()), by_vendor(forecast(self.project_with(tmp_path, edit)))
        for name in EXPECTED:
            assert changed[name].total_float_remaining_days == base[name].total_float_remaining_days - 10
            assert (date.fromisoformat(changed[name].projected_delivery_date_mode) - date.fromisoformat(base[name].projected_delivery_date_mode)).days == 10

    def test_a_different_target_finish_in_the_json_moves_the_float_but_not_the_dates(self, tmp_path):
        def edit(d):
            d["target_finish_date"] = "2027-11-08"   # 10 days later than 2027-10-29
        changed = by_vendor(forecast(self.project_with(tmp_path, edit)))
        base = by_vendor(forecast())
        for name in EXPECTED:
            assert changed[name].total_float_remaining_days == base[name].total_float_remaining_days + 10
            assert changed[name].projected_delivery_date_mode == base[name].projected_delivery_date_mode

    def test_a_vendor_lead_time_in_the_bid_changes_the_float_one_for_one(self):
        # the three-point lead time of each bid is data: float = 8 - (7 * weeks - 140)
        for name, ev in by_vendor(forecast()).items():
            weeks = next(b for b in BIDS.values() if b["vendor_name"] == name)["lead_time_weeks"]["most_likely"]
            assert ev.total_float_remaining_days == 8 - (7 * weeks - 140)


# ------------------------------------------------------------------------------------------------ order dates
class TestOrderDates:
    def test_a_planned_order_date_later_than_the_schedules_lengthens_the_order_by_the_delay(self):
        out = forecast(planned_order_date="2027-03-15")   # 28 days after 2027-02-15
        assert out.order_delay_days == 28
        for name, ev in by_vendor(out).items():
            assert ev.total_float_remaining_days == EXPECTED[name]["float"][1] - 28

    def test_an_earlier_order_date_cannot_beat_the_predecessors(self):
        out = forecast(planned_order_date="2027-01-10")
        assert out.order_delay_days == 0 and by_vendor(out)["Northgate Power Systems"].total_float_remaining_days == 8

    def test_an_order_deadline_keeps_the_schedule_date_and_reports_the_latest_order_date(self):
        out = forecast(order_deadline_date="2027-03-15")
        ev = by_vendor(out)
        assert out.order_deadline_date == "2027-03-15" and out.order_delay_days == 0
        assert ev["Northgate Power Systems"].total_float_remaining_days == 8, "a deadline does not move the order"
        assert ev["Northgate Power Systems"].latest_order_date == "2027-02-23"        # 2027-02-15 + 8 days
        assert ev["Northgate Power Systems"].float_if_ordered_at_deadline == 8 - 28
        assert ev["Brightline Energy"].latest_order_date == "2027-03-09"              # 2027-02-15 + 22 days
        assert ev["Brightline Energy"].float_if_ordered_at_deadline == 22 - 28
        assert ev["Halcyon Electric"].latest_order_date is None                         # already late
        assert "must be placed by 2027-02-23" in ev["Northgate Power Systems"].critical_path_impact_statement

    def test_a_deadline_after_which_nothing_is_lost_says_nothing_extra(self):
        ev = by_vendor(forecast(order_deadline_date="2027-02-20"))["Northgate Power Systems"]
        assert ev.float_if_ordered_at_deadline == 8 - 5 and "must be placed by" not in ev.critical_path_impact_statement


# ------------------------------------------------------------------------------------------------ Monte Carlo
class TestMonteCarlo:
    def test_the_same_input_gives_the_same_p50_and_p80(self):
        a, b = by_vendor(forecast()), by_vendor(forecast())
        for name in EXPECTED:
            assert (a[name].p50_delivery_date, a[name].p80_delivery_date, a[name].p50_float_days, a[name].p80_float_days) == \
                   (b[name].p50_delivery_date, b[name].p80_delivery_date, b[name].p50_float_days, b[name].p80_float_days)
        assert forecast().monte_carlo == {"samples": 2000, "seed": 20270201}

    @pytest.mark.parametrize("vendor", list(EXPECTED))
    def test_p50_and_p80_sit_inside_the_three_point_range_and_in_order(self, vendor):
        ev = by_vendor(forecast())[vendor]
        opt, pess = ev.scenarios[0], ev.scenarios[3]
        assert opt.delivery_date <= ev.p50_delivery_date <= ev.p80_delivery_date <= pess.delivery_date
        assert pess.chain_float_days <= ev.p80_float_days <= ev.p50_float_days <= opt.chain_float_days

    def test_p50_is_near_the_pert_expected_case(self):
        ev = by_vendor(forecast())["Northgate Power Systems"]
        assert abs(ev.p50_float_days - ev.float_range_days.expected) <= 7


# ------------------------------------------------------------------------------------------------ evidence
class TestCitations:
    def test_the_activities_used_and_every_bids_lead_time_are_cited_and_verified(self):
        out = forecast()
        locators = [c.locator for c in out.cpm_citations]
        assert {"ACT-120", "ACT-200", "ACT-210"} <= set(locators)
        assert all(c.verified for c in out.cpm_citations)
        assert sum(1 for c in out.cpm_citations if c.locator and c.locator.endswith("/p1")) == len(BIDS)
        for ev in out.vendor_evaluations:
            assert ev.lead_time_citation and ev.lead_time_citation.verified and "lead time" in ev.lead_time_citation.verbatim_snippet.lower()

    def test_grounding_is_the_share_of_verified_citations(self):
        assert forecast().confidence_breakdown.grounding_ratio == 1.0


# ------------------------------------------------------------------------------------------------ the engine and the tool
class TestEngineAndTool:
    def test_set_duration_changes_the_solution(self):
        engine = CPMEngine()
        engine.load_schedule_data(ALPHA.schedule_doc())
        base = engine.solve().activities["ACT-210"].total_float_days
        engine.set_duration("ACT-200", 150)
        assert engine.solve().activities["ACT-210"].total_float_days == base - 10
        with pytest.raises(KeyError):
            engine.set_duration("ACT-NOPE", 1)

    def test_the_float_is_measured_against_the_target_finish_when_the_file_has_one(self):
        engine = CPMEngine()
        engine.load_schedule_data(ALPHA.schedule_doc())
        assert engine.target_finish_date == "2027-10-29"

    def test_the_stored_dates_and_floats_agree_with_the_engine(self):
        from amber.data.lint import lint_by_id

        assert [i for i in lint_by_id("project-alpha") if i.level == "ERROR" and "CPM" in i.message] == []

    def test_the_lint_catches_a_stored_float_that_is_wrong(self, tmp_path):
        from amber.data.lint import lint_project

        dest = tmp_path / "project-alpha"
        shutil.copytree(ROOT / "data" / "projects" / "project-alpha", dest)
        path = dest / "schedule" / "master_cpm_schedule.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["activities"][5]["total_float"] += 3
        path.write_text(json.dumps(data), encoding="utf-8")
        assert any("CPM engine computes" in i.message for i in lint_project(ProjectContext(dest)) if i.level == "ERROR")

    def test_the_tool_returns_the_float_range_and_cites_the_activities(self):
        from amber.tools import get_registry
        from amber.tools.registry import ToolContext

        ctx = ToolContext(job_id="J", step_id="S1", project=ALPHA, virtual_date="2027-02-01T08:00:00Z")
        res = get_registry().invoke("forecast_schedule", ctx, {"package_id": PKG["package_id"], "order_deadline_date": "2027-03-15"})
        assert "Float range" in res.summary and "baseline float 8" in res.summary
        assert {c.locator for c in res.citations if c.locator and c.locator.startswith("ACT-")} >= {"ACT-120", "ACT-200", "ACT-210"}
        assert res.output["order_deadline_date"] == "2027-03-15"


# ------------------------------------------------------------------------------------------------ the model reads the lead times
class TestLlmReadsLeadTimes:
    def test_lead_times_read_by_the_model_give_the_same_forecast(self):
        llm = ReadingLLM()
        spec = ScheduleForecasterSpecialist(force_offline=False, project=ALPHA, llm_client=llm)
        out = spec.run({"package_id": PKG["package_id"]})
        assert spec.last_execution_record.run_mode == "llm_with_fallback" and len(llm.calls) == len(BIDS)
        assert {n: e.total_float_remaining_days for n, e in by_vendor(out).items()} == {n: by_vendor(forecast())[n].total_float_remaining_days for n in EXPECTED}
        assert all(e.lead_time_citation.verified for e in out.vendor_evaluations)

    def test_a_lead_time_that_is_not_in_its_quote_is_not_used(self):
        def edit(bid_id, reading):
            next(i for i in reading["items"] if i["key"] == "lead_time_most_likely_weeks")["value_text"] = "5"   # the quote says 18 / 20 / 26
        spec = ScheduleForecasterSpecialist(force_offline=False, project=ALPHA, llm_client=ReadingLLM(edit))
        out = spec.run({"package_id": PKG["package_id"]})
        assert spec.last_execution_record.run_mode == "deterministic_expert", "the reading was rejected, so the run fell back to the data"
        assert by_vendor(out)["Northgate Power Systems"].total_float_remaining_days == 8
