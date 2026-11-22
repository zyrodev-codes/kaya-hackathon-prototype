"""Unit tests for Amber Computer benchmark construction datasets."""

import json
from pathlib import Path
import pytest

BENCHMARK_DIR = Path("data/benchmark_data")


def test_spec_26_24_19_switchgear():
    spec_path = BENCHMARK_DIR / "spec_26_24_19_switchgear.json"
    assert spec_path.exists(), f"Missing {spec_path}"
    with open(spec_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["csi_code"] == "26 24 19"
    assert data["title"] == "Low-Voltage Switchgear"
    assert len(data["sections"]) == 3  # Part 1, Part 2, Part 3

    # Check key technical clauses
    part2 = next(s for s in data["sections"] if s["part_number"] == "PART 2")
    articles = {a["article_code"]: a for a in part2["articles"]}

    assert "2.1" in articles  # Manufacturers
    assert "2.2" in articles  # Ratings (4000A, 100 kAIC, copper)
    assert "2.3" in articles  # Enclosure (NEMA 3R, IBC seismic)
    assert "2.4" in articles  # Breakers & Trip Units


def test_submittal_log_project_alpha():
    log_path = BENCHMARK_DIR / "submittal_log_project_alpha.json"
    assert log_path.exists(), f"Missing {log_path}"
    with open(log_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["project_id"] == "project-alpha"
    submittals = data["submittals"]
    assert len(submittals) == 15

    # Check first item is switchgear SUB-26-001
    sub001 = submittals[0]
    assert sub001["submittal_id"] == "SUB-26-001"
    assert sub001["spec_section"] == "26 24 19"
    assert sub001["lead_time_weeks"] == 20
    assert sub001["days_overdue"] > 0


def test_vendor_bids_switchgear():
    bids_path = BENCHMARK_DIR / "vendor_bids_switchgear.json"
    assert bids_path.exists(), f"Missing {bids_path}"
    with open(bids_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    bids = data["bids"]
    assert len(bids) == 3

    vendors = {b["vendor_name"]: b for b in bids}
    assert "Schneider Electric" in vendors
    assert "Eaton Electrical" in vendors
    assert "Siemens Energy" in vendors

    # Schneider: $385k, 20 wks, 100 kAIC, 100% compliant
    se = vendors["Schneider Electric"]
    assert se["base_equipment_price_usd"] == 385000.0
    assert se["stated_lead_time_weeks"] == 20
    assert se["electrical_parameters"]["interrupting_rating_kAIC"] == 100
    assert se["is_technically_compliant"] is True

    # Eaton: $342k, 26 wks, 65 kAIC (non-compliant variance!)
    eaton = vendors["Eaton Electrical"]
    assert eaton["base_equipment_price_usd"] == 342000.0
    assert eaton["stated_lead_time_weeks"] == 26
    assert eaton["electrical_parameters"]["interrupting_rating_kAIC"] == 65
    assert eaton["is_technically_compliant"] is False

    # Siemens: $395k, 18 wks, 100 kAIC, excludes seismic kit ($18k gap!)
    siemens = vendors["Siemens Energy"]
    assert siemens["base_equipment_price_usd"] == 395000.0
    assert siemens["stated_lead_time_weeks"] == 18
    assert siemens["electrical_parameters"]["interrupting_rating_kAIC"] == 100
    assert siemens["electrical_parameters"]["seismic_anchorage_kit_included"] is False
    seismic_adj = next(a for a in siemens["scope_adjustments"] if a["adjustment_type"] == "MISSED_SPEC_SCOPE")
    assert seismic_adj["amount_usd"] == 18000.0


def test_master_cpm_schedule():
    sched_path = BENCHMARK_DIR / "master_cpm_schedule.json"
    assert sched_path.exists(), f"Missing {sched_path}"
    with open(sched_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    acts = data["activities"]
    assert len(acts) >= 12
    act_ids = [a["activity_id"] for a in acts]
    assert "ACT-100" in act_ids
    assert "ACT-120" in act_ids
    assert "ACT-200" in act_ids  # Switchgear lead time
    assert "ACT-700" in act_ids


def test_project_mailbox():
    mb_path = BENCHMARK_DIR / "project_mailbox.json"
    assert mb_path.exists(), f"Missing {mb_path}"
    with open(mb_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert len(data["initial_inbox"]) >= 4
    assert len(data["simulated_future_events"]) >= 4

    future_types = [e["event_type"] for e in data["simulated_future_events"]]
    assert "VENDOR_EMAIL_RECEIVED" in future_types
    assert "MISSING_DOCUMENT_NOTICE" in future_types
