"""Independent, project-agnostic test oracle reading directly from data/projects/<id>/*.

Computes expected spec compliance, leveled bid totals, CPM float, MCDA winner,
and overdue submittals without importing `amber.specialists` or `amber.conductor.mcda`,
so tests parameterized across `project-alpha` and `project-beta` verify real
behavior rather than copying production logic or hardcoding vendor/price literals.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECTS_ROOT = Path(__file__).resolve().parents[1] / "data" / "projects"


def _eval_requirement(req: Dict[str, Any], bid: Dict[str, Any]) -> bool:
    key = req["parameter_key"]
    if key in bid.get("parameters", {}):
        val = bid["parameters"][key]["value"]
    elif key in bid:
        raw = bid[key]
        val = raw["value"] if isinstance(raw, dict) and "value" in raw else raw
    else:
        return False

    comp = req["comparator"]
    if comp == "min_number":
        return float(val) >= float(req["required_value"])
    if comp == "max_number":
        return float(val) <= float(req["required_value"])
    if comp == "boolean_true":
        if bool(val):
            return True
        # A COMMERCIAL_VARIANCE boolean exclusion can be bridged by a priced option in exclusions_and_options.
        if req.get("severity_if_failed") == "COMMERCIAL_VARIANCE":
            return any(
                opt.get("parameter_key") == key and float(opt.get("add_price_usd", 0)) > 0
                for opt in bid.get("exclusions_and_options", [])
            )
        return False
    if comp == "text_rules":
        s = str(val)
        for bad in req.get("prohibited", []):
            if bad in s:
                return False
        for req_all in req.get("required_all", []):
            if req_all not in s:
                return False
        req_any = req.get("required_any", [])
        if req_any and not any(tok in s for tok in req_any):
            return False
        return True
    raise ValueError(f"Unsupported comparator in oracle: {comp}")


@dataclass(frozen=True)
class ProjectOracle:
    project_id: str
    root: Path
    project: Dict[str, Any]
    package: Dict[str, Any]
    spec: Dict[str, Any]
    bids_doc: Dict[str, Any]
    schedule: Dict[str, Any]
    submittal_log: Dict[str, Any]
    mailbox: Dict[str, Any]

    @property
    def virtual_clock_date(self) -> str:
        return self.project["baseline_virtual_date"][:10]

    @property
    def budget_usd(self) -> float:
        return float(self.package["budget_usd"])

    @property
    def target_order_date(self) -> str:
        return self.package["target_order_date"]

    @property
    def buyout_prompt(self) -> str:
        return (
            f"Get the {self.package['name']} for {self.project['project_name']} "
            f"ordered by {self.target_order_date} within budget ${int(self.budget_usd):,}."
        )

    @property
    def submittal_prompt(self) -> str:
        return (
            f"Chase every submittal more than a week late on {self.project['project_name']}, "
            "update the log as vendors reply, and tell me which ones put the schedule at risk."
        )

    @property
    def requirements(self) -> List[Dict[str, Any]]:
        return list(self.spec["requirements"])

    @property
    def bids(self) -> Dict[str, Dict[str, Any]]:
        return {b["bid_id"]: b for b in self.bids_doc["bids"]}

    def bid_base_price(self, bid_id: str) -> float:
        return float(self.bids[bid_id]["base_equipment_price_usd"]["value"])

    def option_price(self, bid_id: str, parameter_key: str) -> float:
        for opt in self.bids[bid_id].get("exclusions_and_options", []):
            if opt.get("parameter_key") == parameter_key:
                return float(opt["add_price_usd"])
        raise KeyError(f"{parameter_key} not in {bid_id}")

    def leveled_total(self, bid_id: str) -> float:
        bid = self.bids[bid_id]
        req_by_key = {r["parameter_key"]: r for r in self.requirements}
        total = self.bid_base_price(bid_id)
        for opt in bid.get("exclusions_and_options", []):
            key = opt.get("parameter_key")
            # Evaluate requirement directly (handles boolean_true and numeric/warranty shortfalls) or freight_to_jobsite
            if key == "freight_to_jobsite" or (key in req_by_key and not _eval_requirement({**req_by_key[key], "severity_if_failed": "REQUIRED"}, bid)):
                total += float(opt["add_price_usd"])
        return round(total, 2)

    def spec_priority_passed(self, bid_id: str) -> bool:
        """True iff all non-COMMERCIAL_VARIANCE requirements pass."""
        bid = self.bids[bid_id]
        for req in self.requirements:
            if req.get("severity_if_failed") == "COMMERCIAL_VARIANCE":
                continue
            if not _eval_requirement(req, bid):
                return False
        return True

    def spec_all_passed(self, bid_id: str) -> bool:
        """True iff all requirements pass outright (including COMMERCIAL_VARIANCE booleans or bridged options)."""
        bid = self.bids[bid_id]
        return all(_eval_requirement(req, bid) for req in self.requirements)

    def expected_remaining_float_days(self, bid_id: str, planned_order_date: Optional[str] = None) -> int:
        acts = {a["activity_id"]: a for a in self.schedule["activities"]}
        fab = acts[self.package["cpm_fabrication_activity_id"]]
        chain = acts[self.package["cpm_delivery_activity_id"]]
        weeks = int(self.bids[bid_id]["lead_time_weeks"]["most_likely"])
        order_str = planned_order_date or self.target_order_date
        slip = max(0, (date.fromisoformat(order_str) - date.fromisoformat(self.target_order_date)).days)
        return int(chain["total_float"]) - (weeks * 7 - int(fab["duration_days"])) - slip

    def expected_winner_bid_id(self) -> Optional[str]:
        candidates = [
            bid_id
            for bid_id in self.bids
            if self.spec_priority_passed(bid_id)
            and self.expected_remaining_float_days(bid_id) >= 0
            and self.leveled_total(bid_id) <= self.budget_usd
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda bid_id: (self.leveled_total(bid_id), -self.expected_remaining_float_days(bid_id)))

    def expected_noncompliant_bid_ids(self) -> List[str]:
        return [bid_id for bid_id in self.bids if not self.spec_priority_passed(bid_id)]

    def expected_overdue_submittal_ids(self, threshold_days: int = 7) -> List[str]:
        baseline = date.fromisoformat(self.virtual_clock_date)
        overdue: List[str] = []
        for row in self.submittal_log["submittals"]:
            if row.get("actual_submission_date"):
                continue
            sched = date.fromisoformat(row["scheduled_submission_date"])
            if (baseline - sched).days > threshold_days:
                overdue.append(row["submittal_id"])
        return overdue


def load_oracle(project_id: str) -> ProjectOracle:
    root = PROJECTS_ROOT / project_id
    project = json.loads((root / "project.json").read_text(encoding="utf-8"))
    by_id = {d["doc_id"]: root / d["path"] for d in project["documents"]}
    by_type = {d["type"]: root / d["path"] for d in project["documents"]}
    pkg = project["packages"][0]
    return ProjectOracle(
        project_id=project_id,
        root=root,
        project=project,
        package=pkg,
        spec=json.loads(by_id[pkg["spec_doc_id"]].read_text(encoding="utf-8")),
        bids_doc=json.loads(by_id[pkg["bid_doc_id"]].read_text(encoding="utf-8")),
        schedule=json.loads(by_type["schedule"].read_text(encoding="utf-8")),
        submittal_log=json.loads(by_type["submittal_log"].read_text(encoding="utf-8")),
        mailbox=json.loads(by_type["mailbox"].read_text(encoding="utf-8")),
    )
