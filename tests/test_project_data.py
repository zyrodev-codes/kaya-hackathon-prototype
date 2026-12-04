"""Integrity tests for the Project Alpha sample data and the ProjectContext loader (Execution_Plan 1.1).

These replace the old benchmark-data tests: the data now lives in data/projects/project-alpha/ and is the only source of
facts for the specialists, so its internal consistency (quotes really appear in the page they cite, ids resolve, no real
manufacturer names) is tested here.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from amber.core.cpm_engine import CPMEngine
from amber.data.project_store import ProjectContext, ProjectDataError, activity_line, submittal_row_line
from tests.alpha_data import ALPHA, BIDS, PKG

PROJECT_DIR = ALPHA.root

# Real manufacturers/products must not appear in the sample data (Execution_Plan 0.6)
REAL_BRANDS = re.compile(
    r"schneider|eaton|siemens|masterpact|magnum|digitrip|micrologic|square d|\basco\b|cummins|\babb\b|vertiv|atkore|acuity|prolec|procore",
    re.IGNORECASE,
)


def test_manifest_documents_exist_and_parse():
    for doc in ALPHA.documents():
        path = PROJECT_DIR / doc["path"]
        assert path.is_file(), doc
        assert isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
        assert doc["doc_id"] and doc["title"] and doc["type"]
    assert {d["type"] for d in ALPHA.documents()} >= {"spec", "bid_set", "submittal_log", "schedule", "mailbox"}


def test_every_data_file_is_labelled_synthetic_and_has_no_real_brands():
    for f in PROJECT_DIR.rglob("*.json"):
        text = f.read_text(encoding="utf-8")
        assert "SYNTHETIC SAMPLE DATA" in text, f"{f.name} must say it is synthetic"
        assert not REAL_BRANDS.search(text), f"{f.name} mentions a real manufacturer: {REAL_BRANDS.search(text).group(0)}"
        for email in re.findall(r"[\w.+-]+@[\w.-]+", text):
            assert email.endswith(".example.com"), f"{f.name}: non-reserved email domain {email}"


def test_spec_requirements_quote_their_paragraph_verbatim():
    spec = ALPHA.spec(PKG)
    reqs = ALPHA.requirements(PKG)
    assert len({r["requirement_id"] for r in reqs}) == len(reqs)
    for r in reqs:
        para = ALPHA.spec_paragraph_text(spec, r["article_code"], r["paragraph_index"])
        assert r["quote"] in para, r["requirement_id"]
        article_page = next(a["page_number"] for part in spec["sections"] for a in part["articles"] if a["article_code"] == r["article_code"])
        assert r["page_number"] == article_page
        assert r["comparator"] in ("min_number", "text_rules", "boolean_true")


def test_bid_facts_quote_the_page_that_backs_them():
    for bid in BIDS.values():
        pages = {p["page"]: p["text"] for p in bid["proposal_pages"]}
        assert sorted(pages) == list(range(1, len(pages) + 1))
        facts = [bid["base_equipment_price_usd"], bid["freight_terms"], bid["warranty_months"], bid["lead_time_weeks"], *bid["parameters"].values()]
        for fact in facts:
            src = fact["source"]
            assert src["quote"] in pages[src["page"]], (bid["bid_id"], src["quote"])
        for opt in bid["exclusions_and_options"]:
            assert opt["quote"] in pages[opt["page"]], (bid["bid_id"], opt["title"])
        # raw data holds facts only: no pre-computed answers
        assert "adjusted_total" not in json.dumps(bid) and "is_compliant" not in json.dumps(bid)


def test_every_requirement_parameter_exists_in_every_bid_or_is_reported_missing():
    keys = {r["parameter_key"] for r in ALPHA.requirements(PKG)}
    for bid in BIDS.values():
        for key in keys:
            assert key in bid["parameters"] or key in bid, (bid["bid_id"], key)


def test_package_references_resolve_in_the_schedule():
    for key in ("cpm_order_activity_id", "cpm_fabrication_activity_id", "cpm_delivery_activity_id"):
        assert ALPHA.activity(PKG[key])["activity_id"] == PKG[key]
    assert PKG["budget_usd"] > 0 and PKG["required_on_site_date"] and PKG["target_order_date"]


def test_schedule_solves_with_the_cpm_engine():
    sched = ALPHA.schedule_doc()
    engine = CPMEngine()
    engine.load_schedule_data(sched)
    result = engine.solve()
    assert set(result.activities) == {a["activity_id"] for a in sched["activities"]}
    assert result.critical_path


def test_submittal_log_rows_are_unique_and_do_not_store_derived_days_overdue():
    rows = ALPHA.submittal_doc()["submittals"]
    assert len({r["submittal_id"] for r in rows}) == len(rows) == 15
    assert all("days_overdue" not in r for r in rows)
    assert submittal_row_line(rows[0]).startswith(f"Submittal {rows[0]['submittal_id']}")
    assert activity_line(ALPHA.schedule_doc()["activities"][0]).startswith("Activity ACT-100")


def test_mailbox_events_have_valid_shape():
    mb = ALPHA.mailbox()
    assert mb["initial_inbox"] and mb["simulated_future_events"]
    assert all(m["message_id"] and m["sender_email"] for m in mb["initial_inbox"])


# ----------------------------------------------------------------------------- ProjectContext behaviour
def test_find_package_by_alias_and_unknown_returns_none():
    assert ALPHA.get_package("switchgear")["package_id"] == "PKG-26-24-19"
    assert ALPHA.get_package("26 24 19")["package_id"] == "PKG-26-24-19"
    assert ALPHA.find_package_in_text("order the 480V switchgear by March")["package_id"] == "PKG-26-24-19"
    assert ALPHA.find_package_in_text("procure the chiller plant") is None
    with pytest.raises(ProjectDataError):
        ALPHA.get_package("chiller")


def test_get_bid_is_exact_never_a_substring_guess():
    first = next(iter(BIDS.values()))
    assert ALPHA.get_bid(PKG, first["bid_id"])["bid_id"] == first["bid_id"]
    assert ALPHA.get_bid(PKG, first["vendor_name"].upper())["bid_id"] == first["bid_id"]
    for bad in (first["vendor_name"].split()[0], "BID", "", "everything"):
        with pytest.raises(ProjectDataError):
            ALPHA.get_bid(PKG, bad)


def test_project_loader_rejects_bad_ids_and_missing_projects():
    with pytest.raises(ProjectDataError):
        ProjectContext.load("../etc")
    with pytest.raises(ProjectDataError):
        ProjectContext.load("no-such-project")


def test_projects_dir_env_override(tmp_path, monkeypatch):
    import shutil

    shutil.copytree(PROJECT_DIR, tmp_path / "project-alpha")
    monkeypatch.setenv("AMBER_PROJECTS_DIR", str(tmp_path))
    assert ProjectContext.load("project-alpha").root == tmp_path / "project-alpha"


def test_downstream_activities_follow_the_schedule_links():
    downstream = [a["activity_id"] for a in ALPHA.downstream_activities(PKG["cpm_delivery_activity_id"])]
    assert downstream and PKG["cpm_delivery_activity_id"] not in downstream
