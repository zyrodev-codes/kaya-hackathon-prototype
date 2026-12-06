"""Requirement comparators: decide, from DATA, whether a bid parameter meets a spec requirement.

A requirement record (from the spec's ``requirements`` table) names the
bid parameter it constrains and how to compare it:

- ``min_number``    bid value (a number, or text carrying a unit) must be >= ``required_value``
- ``max_number``    bid value (a number, or text carrying a unit) must be <= ``required_value``
- ``text_rules``    text must contain every phrase in ``required_all`` / one of ``required_any`` and none of ``prohibited``
- ``boolean_true``  bid value must be true

Numbers are compared as numbers (never as substrings), so "650 kAIC" is not mistaken for "65".
If the bid does not state the parameter, the result is ``UNVERIFIED`` and never counts as compliant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

from amber.core.parsing import parse_quantity

_NEGATIONS = re.compile(r"\b(?:zero|no|without|free of|non-?)\s+(?:aluminum|aluminium)\b|\baluminum[- ]free\b", re.IGNORECASE)


@dataclass
class RequirementResult:
    requirement_id: str
    parameter_key: str
    status: str                      # "COMPLIANT" | "NON_COMPLIANT" | "UNVERIFIED"
    offered_display: str             # what the bid says, for display
    reason: Optional[str] = None     # why it failed (None when compliant)

    @property
    def is_compliant(self) -> bool:
        return self.status == "COMPLIANT"


def _display(entry: Dict[str, Any]) -> str:
    value = entry.get("value")
    unit = entry.get("unit")
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if unit and isinstance(value, (int, float)):
        return f"{value:g} {unit}"
    return str(value)


def _numeric(entry: Dict[str, Any], unit: Optional[str]) -> Optional[float]:
    value = entry.get("value")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        if unit:
            try:
                q = parse_quantity(value, unit)
            except ValueError:
                q = None
            if q is not None:
                return q
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", value)
        return float(m.group(1)) if m else None
    return None


def evaluate_requirement(req: Dict[str, Any], bid: Dict[str, Any]) -> RequirementResult:
    key = req["parameter_key"]
    rid = req["requirement_id"]
    # warranty lives at the top level of the bid; everything else under "parameters"
    entry = bid.get("parameters", {}).get(key) or bid.get(key)
    if not isinstance(entry, dict) or entry.get("value") is None:
        return RequirementResult(rid, key, "UNVERIFIED", "UNVERIFIED_IN_CONTEXT",
                                 f"The bid does not state '{req['label']}'.")

    shown = _display(entry)
    comparator = req["comparator"]
    unit = req.get("unit")

    if comparator == "min_number":
        number = _numeric(entry, unit)
        if number is None:
            return RequirementResult(rid, key, "UNVERIFIED", shown, f"Could not read a number from '{shown}'.")
        need = float(req["required_value"])
        if number >= need:
            return RequirementResult(rid, key, "COMPLIANT", shown)
        return RequirementResult(
            rid, key, "NON_COMPLIANT", shown,
            f"{req['label']}: bid offers {number:g} {unit or ''}".strip() + f" but the specification requires at least {need:g} {unit or ''}".rstrip() + ".",
        )

    if comparator == "max_number":
        number = _numeric(entry, unit)
        if number is None:
            return RequirementResult(rid, key, "UNVERIFIED", shown, f"Could not read a number from '{shown}'.")
        need = float(req["required_value"])
        if number <= need:
            return RequirementResult(rid, key, "COMPLIANT", shown)
        return RequirementResult(
            rid, key, "NON_COMPLIANT", shown,
            f"{req['label']}: bid offers {number:g} {unit or ''}".strip() + f" which exceeds the maximum allowed {need:g} {unit or ''}".rstrip() + ".",
        )

    if comparator == "boolean_true":
        value = entry.get("value")
        if value is True:
            return RequirementResult(rid, key, "COMPLIANT", shown)
        return RequirementResult(rid, key, "NON_COMPLIANT", shown, f"{req['label']}: the bid does not include this item.")

    if comparator == "text_rules":
        text = str(entry.get("value"))
        low = text.lower()
        cleaned = _NEGATIONS.sub(" ", low)
        missing_all = [p for p in req.get("required_all", []) if p.lower() not in low]
        any_list = req.get("required_any", [])
        missing_any = bool(any_list) and not any(p.lower() in low for p in any_list)
        hits = [p for p in req.get("prohibited", []) if p.lower() in cleaned]
        problems = []
        if missing_all:
            problems.append(f"missing required term(s) {missing_all}")
        if missing_any:
            problems.append(f"none of {any_list} stated")
        if hits:
            problems.append(f"contains prohibited term(s) {hits}")
        if problems:
            return RequirementResult(rid, key, "NON_COMPLIANT", shown, f"{req['label']}: bid offers '{text}'; " + "; ".join(problems) + ".")
        return RequirementResult(rid, key, "COMPLIANT", shown)

    raise ValueError(f"Unknown comparator '{comparator}' in requirement {rid}")
