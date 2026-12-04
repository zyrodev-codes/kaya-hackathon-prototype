"""Test helper: Project Alpha facts read from the data files at test time.

Tests must assert values that come from ``data/projects/project-alpha/``, never numbers copied into the test,
so that changing the data changes both the answer and the expectation (Execution_Plan 1.1 / 1.2).
"""

from __future__ import annotations

from typing import Any, Dict

from amber.data.project_store import ProjectContext

ALPHA = ProjectContext.load("project-alpha")
PKG: Dict[str, Any] = ALPHA.get_package("switchgear")
BIDS: Dict[str, Dict[str, Any]] = {b["bid_id"]: b for b in ALPHA.bids(PKG)}

# The three bids in the sample data (ids are data, the roles are what the sample story is built around):
BID_FULLY_COMPLIANT = "BID-NPS-2027-01"      # meets every requirement, price within budget
BID_LOW_PRICE_UNSAFE = "BID-HAL-2027-02"     # lowest price, but 65 kAIC (spec needs 100) and an 800 A ground bus (needs 1000)
BID_SEISMIC_EXCLUDED = "BID-BRL-2027-03"     # compliant once the priced seismic kit and freight are added

PROMPT_PROCUREMENT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425,000."
PROMPT_SUBMITTALS = (
    "Chase every submittal more than a week late, update the log as vendors reply, "
    "and tell me which ones put the schedule at risk."
)


def bid(bid_id: str) -> Dict[str, Any]:
    return BIDS[bid_id]


def base_price(bid_id: str) -> float:
    return float(BIDS[bid_id]["base_equipment_price_usd"]["value"])


def option_price(bid_id: str, parameter_key: str) -> float:
    return float(next(o["add_price_usd"] for o in BIDS[bid_id]["exclusions_and_options"] if o["parameter_key"] == parameter_key))


def leveled_total(bid_id: str) -> float:
    """Base price plus the options a bid needs: the priced fixes for failed requirements and freight if not delivered."""
    b = BIDS[bid_id]
    total = base_price(bid_id)
    reqs = {r["parameter_key"]: r for r in ALPHA.requirements(PKG)}
    from amber.specialists.requirements import evaluate_requirement

    for opt in b["exclusions_and_options"]:
        key = opt["parameter_key"]
        failed = key in reqs and not evaluate_requirement(reqs[key], b).is_compliant
        freight = key == "freight_to_jobsite" and "jobsite" not in b["freight_terms"]["value"].lower()
        if failed or freight:
            total += float(opt["add_price_usd"])
    return total
