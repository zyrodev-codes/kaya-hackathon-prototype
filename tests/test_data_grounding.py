"""Guards for the data provenance and grounding work.

Numbers in this file come from the public sources listed in data/projects/project-beta/DATA_SOURCES.md
(opened 2026-12-06); change them only together with that note.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from tests.project_oracle import PROJECTS_ROOT, load_oracle

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = sorted(p.name for p in PROJECTS_ROOT.iterdir() if (p / "project.json").exists())


@pytest.mark.parametrize("project_id", PROJECTS)
def test_every_project_has_a_provenance_note_that_names_each_data_file(project_id):
    note = (PROJECTS_ROOT / project_id / "DATA_SOURCES.md").read_text(encoding="utf-8")
    manifest = json.loads((PROJECTS_ROOT / project_id / "project.json").read_text(encoding="utf-8"))
    assert "synthetic" in note.lower() and "example.com" in note
    for doc in manifest["documents"]:
        assert doc["path"] in note, f"{project_id}: DATA_SOURCES.md does not describe {doc['path']}"


@pytest.mark.parametrize("project_id", PROJECTS)
def test_every_contact_address_is_reserved_example_domain(project_id):
    text = "".join(p.read_text(encoding="utf-8") for p in (PROJECTS_ROOT / project_id).rglob("*.json"))
    addresses = set(re.findall(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[a-z]{2,})", text))
    assert addresses and all(a.endswith(".example.com") for a in addresses), sorted(a for a in addresses if not a.endswith(".example.com"))


def test_beta_owner_limits_are_stricter_than_the_cited_energy_code_baseline():
    # ASHRAE 90.1 Table 6.8.1-3 (replica in WAC 51-11C-403323), water-cooled positive displacement, 300 to under 600 tons.
    # Path A: 0.610 full load / 0.520 IPLV.IP; Path B: 0.625 / 0.410. The owner limits must beat the best of each.
    o = load_oracle("project-beta")
    limit = {r["parameter_key"]: r["required_value"] for r in o.requirements if r["comparator"] == "max_number"}
    assert limit["full_load_efficiency_kw_ton"] < 0.610 and limit["iplv_kw_ton"] < 0.410


def test_beta_lead_times_and_prices_sit_inside_the_published_planning_ranges():
    # Terrapin planning ranges (weeks, PO to shipment): air-cooled screw 350-600 t 24-40; equipment $550-$1,700 per ton.
    o = load_oracle("project-beta")
    tons_required = 2 * next(r["required_value"] for r in o.requirements if r["parameter_key"] == "cooling_capacity_tons")
    for bid_id, bid in o.bids.items():
        weeks = bid["lead_time_weeks"]
        assert 24 <= weeks["optimistic"] <= weeks["most_likely"] <= weeks["pessimistic"] <= 41, bid_id   # 41 is the one deliberate overshoot
        assert weeks["most_likely"] <= 40, bid_id
        per_ton = o.bid_base_price(bid_id) / tons_required
        assert 550 <= per_ton <= 1700, f"{bid_id}: ${per_ton:.0f}/ton is outside the cited range"


def test_beta_spec_has_no_hospital_authority_seismic_reference():
    text = "".join(p.read_text(encoding="utf-8") for p in (PROJECTS_ROOT / "project-beta").rglob("*.json"))
    assert "OSHPD" not in text


@pytest.mark.parametrize("scenario_id, project_id", [("s01_alpha_buyout", "project-alpha"), ("s11_beta_buyout", "project-beta")])
def test_independent_oracle_agrees_with_the_hand_written_eval_ground_truth(scenario_id, project_id):
    """Two independent routes to the same answer: the oracle derives it from the raw data, the eval file states it by hand."""
    scenarios = yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8"))["scenarios"]
    expect = next(s for s in scenarios if s["id"] == scenario_id)["expect"]
    o = load_oracle(project_id)
    winner = o.bids[o.expected_winner_bid_id()]
    assert winner["vendor_name"] == expect["awarded_vendor"]
    for bid_id, bid in o.bids.items():
        assert o.leveled_total(bid_id) == pytest.approx(expect["adjusted_totals"][bid["vendor_name"]])
    disqualified = {o.bids[b]["vendor_name"] for b in o.expected_noncompliant_bid_ids()}
    assert set(expect["disqualified_vendors"]) == disqualified
