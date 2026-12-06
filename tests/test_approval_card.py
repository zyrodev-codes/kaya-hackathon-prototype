"""The approval card shows real, complete information. Offline; the data-change test uses a temporary copy of the project."""

from __future__ import annotations

import json
import shutil

import pytest

from amber.core.db import init_db
from amber.core.service import AmberService
from amber.data.project_store import projects_root

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"


def at_the_gate(tmp_path, prompt=BUYOUT):
    db = str(tmp_path / "card.db")
    init_db(db)
    svc = AmberService(db_path=db, force_offline=True)
    job_id = svc.create_job(prompt=prompt, project_id="project-alpha")["job_id"]
    svc.execute_job(job_id)
    card = svc.get_pending_approval(job_id)
    assert card is not None
    return svc, job_id, card


def test_the_card_has_every_part_a_person_needs(tmp_path):
    svc, job_id, card = at_the_gate(tmp_path)
    assert card["approval_id"] and card["job_id"] == job_id and card["status"] == "PENDING"
    # what will happen
    assert card["what_will_happen"]["action_type"] == "create_po" and card["what_will_happen"]["summary"].startswith("Issue purchase order PO-")
    # to whom: the vendor's named contact from the bid
    to = card["to_whom"]
    assert to["name"] == card["exact_payload"]["vendor"] and to["email"].endswith(".example.com") and to["contact_person"]
    # amount and budget variance (from the leveling and the budget in the request)
    amount = card["amount"]
    assert amount["total_amount_usd"] == card["exact_payload"]["total_amount_usd"] and amount["budget_allocated_usd"] == 425000.0
    assert amount["budget_variance_usd"] == pytest.approx(amount["total_amount_usd"] - 425000.0) and amount["within_budget"] is (amount["budget_variance_usd"] <= 0)
    # schedule effect with the float range from the forecast
    sched = card["schedule_effect"]
    assert sched["float_range_days"] and sched["latest_order_date"] and sched["statement"] and sched["source"].startswith("forecast_schedule step")
    # sources, confidence, alternatives rejected with reasons, exact payload and its hash, expiry, code
    assert card["sources"] and {"source_document", "page_number", "verbatim_quote"} <= set(card["sources"][0])
    conf = card["confidence"]
    assert conf["overall"] is not None and conf["breakdown"] and {s["tool"] for s in conf["steps"]} >= {"level_bids", "select_vendor"}
    assert card["alternatives_rejected"] and all(a["vendor"] and a["rejection_reason"] for a in card["alternatives_rejected"])
    assert card["exact_payload"]["po_draft"]["line_items"] and len(card["payload_hash"]) == 64
    assert card["expires_at"] and len(card["human_code"]) == 6 and card["routing"]["name"]
    assert "approval_token" not in json.dumps(card)


def test_the_code_is_only_on_the_card_not_in_the_list_of_pending_approvals(tmp_path):
    svc, job_id, card = at_the_gate(tmp_path)
    assert all("human_code" not in a for a in svc.get_pending_approvals())
    assert svc.get_approval(job_id, card["approval_id"])["status"] == "PENDING" and "human_code" not in svc.get_approval(job_id, card["approval_id"])
    assert svc.get_approval(job_id, card["approval_id"], include_code=True)["human_code"] == card["human_code"]


def test_an_email_card_names_the_recipients(tmp_path):
    svc, job_id, card = at_the_gate(tmp_path, "Chase every submittal more than a week late and tell me which ones put the schedule at risk")
    assert card["action_type"] == "send_email"
    recipients = card["to_whom"]
    assert recipients and all(r["email"] and r["name"] and r["subject"] for r in recipients)
    assert card["exact_payload"]["recipients"][0]["body_preview"], "the e-mail text is part of what is approved"
    assert card["amount"] is None and card["sources"], "no amount for an e-mail; the overdue rows are the sources"


def test_changing_a_price_in_the_data_changes_the_card(tmp_path, monkeypatch):
    """The card is built from the data, not typed: raise the lowest compliant vendor's price and the card shows the new price, variance and ranking."""
    (tmp_path / "a").mkdir()
    before_svc, _, before = at_the_gate(tmp_path / "a")
    root = tmp_path / "projects"
    shutil.copytree(projects_root() / "project-alpha", root / "project-alpha")
    bids_path = root / "project-alpha" / "bids" / "bids_26_24_19_switchgear.json"
    data = json.loads(bids_path.read_text(encoding="utf-8"))
    winner = next(b for b in data["bids"] if b["vendor_name"] == before["exact_payload"]["vendor"])
    old_price = winner["base_equipment_price_usd"]["value"] if isinstance(winner["base_equipment_price_usd"], dict) else winner["base_equipment_price_usd"]
    new_price = old_price + 12345.0
    if isinstance(winner["base_equipment_price_usd"], dict):
        winner["base_equipment_price_usd"]["value"] = new_price
    else:
        winner["base_equipment_price_usd"] = new_price
    bids_path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    monkeypatch.setenv("AMBER_PROJECTS_DIR", str(root))
    (tmp_path / "b").mkdir()
    after_svc, _, after = at_the_gate(tmp_path / "b")
    assert after["amount"]["total_amount_usd"] == pytest.approx(before["amount"]["total_amount_usd"] + 12345.0), "the card shows the new price"
    assert after["amount"]["budget_variance_usd"] == pytest.approx(before["amount"]["budget_variance_usd"] + 12345.0), "and the new variance"
    assert after["payload_hash"] != before["payload_hash"], "and a different payload hash"
