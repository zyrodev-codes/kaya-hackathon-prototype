"""Disagreements between two ways of reading the same bid.

When the model is on, the specialists read each proposal with the LLM (A) and the project's structured data also holds the values (B). The two
are compared on every key value. A difference beyond the tolerance is a `Disagreement` that shows BOTH sides with their quotes and verified
citations; the conductor stops and asks a person (use the data files, use the model's reading, or investigate).

Tolerances:  money 0.5 %,  weeks 0,  numbers 0,  yes/no exact,  text equal after case and whitespace are ignored.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from amber.data.citations import bid_locator
from amber.data.project_store import ProjectContext
from amber.specialists.base import CitationSpan

MONEY_TOLERANCE = 0.005

Kind = Literal["VALUE", "MISSING_IN_MODEL", "NOT_IN_DATA", "SPECIALISTS"]


class Side(BaseModel):
    source: Literal["data_files", "llm", "specialist"] = Field(description="Where this value comes from")
    value: Any = None
    display: str = ""
    quote: Optional[str] = None
    page: Optional[int] = None
    citation: Optional[CitationSpan] = None
    detail: Optional[str] = Field(default=None, description="Model name, or which specialist said it")


class Disagreement(BaseModel):
    id: str = Field(description="Stable id: '<bid id>:<key>' (or '<bid id>:option:<key>'); a person's answer applies to it for the whole job")
    kind: Kind
    bid_id: Optional[str] = None
    vendor: Optional[str] = None
    key: str
    label: str
    tolerance: str
    a: Side = Field(description="A: the project's data files")
    b: Side = Field(description="B: the model's reading of the proposal (or the second specialist)")
    explanation: str = ""


def _same(kind: str, a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if kind == "money":
        return abs(float(a) - float(b)) <= MONEY_TOLERANCE * max(abs(float(a)), abs(float(b)), 1e-9)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return re.sub(r"\s+", " ", str(a)).strip().lower() == re.sub(r"\s+", " ", str(b)).strip().lower()


def _display(value: Any, unit: Optional[str]) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value} {unit}".strip() if unit and isinstance(value, (int, float)) else str(value)


def _side(project: ProjectContext, bid: Dict[str, Any], source: str, entry: Optional[Dict[str, Any]], unit: Optional[str], detail: Optional[str] = None) -> Side:
    if not entry or entry.get("value") is None:
        return Side(source=source, value=None, display="not stated", detail=detail)  # type: ignore[arg-type]
    src = entry.get("source") or {}
    cite = None
    if src.get("quote") and src.get("page") is not None:
        cite = project.cite(bid["doc_id"], src["quote"], locator=bid_locator(bid["bid_id"], src["page"]), page=src["page"], title=bid.get("doc_title"))
    return Side(source=source, value=entry["value"], display=_display(entry["value"], unit or entry.get("unit")), quote=src.get("quote"),  # type: ignore[arg-type]
                page=src.get("page"), citation=cite, detail=detail)


def _compare(project: ProjectContext, bid: Dict[str, Any], key: str, label: str, kind: str, unit: Optional[str], a_entry: Optional[Dict[str, Any]],
             b_entry: Optional[Dict[str, Any]], model: Optional[str], ident: Optional[str] = None) -> Optional[Disagreement]:
    a_has = bool(a_entry) and a_entry.get("value") is not None
    b_has = bool(b_entry) and b_entry.get("value") is not None and b_entry.get("value") != "UNVERIFIED_IN_CONTEXT"
    tolerance = {"money": "0.5 %", "weeks": "0 weeks"}.get(kind, "exact")
    if not a_has and not b_has:
        return None
    if a_has and b_has and _same(kind, a_entry["value"], b_entry["value"]):
        return None
    dk: Kind = "VALUE" if a_has and b_has else ("MISSING_IN_MODEL" if a_has else "NOT_IN_DATA")
    a, b = _side(project, bid, "data_files", a_entry, unit), _side(project, bid, "llm", b_entry, unit, model)
    text = {"VALUE": f"The data files say {a.display}; the model read {b.display} in the proposal.",
            "MISSING_IN_MODEL": f"The data files say {a.display}, but the model could not find a verified quote for it in the proposal.",
            "NOT_IN_DATA": f"The model found {b.display} in the proposal, but the data files have no value for it."}[dk]
    return Disagreement(id=ident or f"{bid['bid_id']}:{key}", kind=dk, bid_id=bid["bid_id"], vendor=bid.get("vendor_name"), key=key, label=label,
                        tolerance=tolerance, a=a, b=b, explanation=text)


def compare_bid(project: ProjectContext, structured: Dict[str, Any], view: Dict[str, Any], requirements: List[Dict[str, Any]],
                model: Optional[str] = None) -> List[Disagreement]:
    """Compare the model's reading of one bid (`view`) with the data files (`structured`) on every key value."""
    out: List[Disagreement] = []

    def add(d: Optional[Disagreement]) -> None:
        if d:
            out.append(d)

    for req in requirements:
        key = req["parameter_key"]
        if key == "warranty_months":
            continue   # compared once, below, with the other commercial values
        kind = {"min_number": "number", "max_number": "number"}.get(req["comparator"], "text")
        add(_compare(project, structured, key, req["label"], kind, req.get("unit"), (structured.get("parameters") or {}).get(key),
                     (view.get("parameters") or {}).get(key), model))
    add(_compare(project, structured, "base_equipment_price_usd", "Base equipment price", "money", "USD", structured.get("base_equipment_price_usd"),
                 view.get("base_equipment_price_usd"), model))
    add(_compare(project, structured, "freight_terms", "Freight terms", "text", None, structured.get("freight_terms"), view.get("freight_terms"), model))
    add(_compare(project, structured, "warranty_months", "Warranty", "number", "months", structured.get("warranty_months"), view.get("warranty_months"), model))
    sl, vl = structured.get("lead_time_weeks") or {}, view.get("lead_time_weeks") or {}
    for name in ("optimistic", "most_likely", "pessimistic"):
        a_entry = {"value": sl.get(name), "source": sl.get("source")} if sl.get(name) is not None else None
        b_entry = {"value": vl.get(name), "source": vl.get("source")} if vl.get(name) is not None else None
        add(_compare(project, structured, f"lead_time_{name}_weeks", f"Lead time ({name.replace('_', ' ')})", "weeks", "weeks", a_entry, b_entry, model))
    a_opts = {o["parameter_key"]: o for o in structured.get("exclusions_and_options", [])}
    b_opts = {o["parameter_key"]: o for o in view.get("exclusions_and_options", [])}
    for key in dict.fromkeys([*a_opts, *b_opts]):
        def entry(o: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            return {"value": o["add_price_usd"], "source": {"page": o["page"], "quote": o["quote"]}} if o else None
        title = (a_opts.get(key) or b_opts.get(key))["title"]
        add(_compare(project, structured, key, f"Priced option: {title}", "money", "USD", entry(a_opts.get(key)), entry(b_opts.get(key)), model,
                     ident=f"{structured['bid_id']}:option:{key}"))
    return out


def apply_resolutions(structured: Dict[str, Any], view: Dict[str, Any], disagreements: List[Disagreement],
                      resolutions: Dict[str, str]) -> List[Disagreement]:
    """A person already decided some of these for this job. 'data_files' puts the data-file value into the view; 'llm' and 'investigate' keep the model's (and the question is not asked again).
    Returns the disagreements that are still open."""
    still_open: List[Disagreement] = []
    for d in disagreements:
        choice = resolutions.get(d.id)
        if choice not in ("data_files", "llm", "investigate"):
            still_open.append(d)
            continue
        if choice in ("llm", "investigate"):
            continue   # investigate: a person is looking into it, so it is not asked again; the model's reading stays in place and the step that needed it was skipped
        if d.key.startswith("lead_time_") and structured.get("lead_time_weeks"):
            view["lead_time_weeks"] = dict(structured["lead_time_weeks"])
        elif ":option:" in d.id:
            key = d.id.split(":option:", 1)[1]
            view["exclusions_and_options"] = [o for o in view.get("exclusions_and_options", []) if o["parameter_key"] != key] + [
                o for o in structured.get("exclusions_and_options", []) if o["parameter_key"] == key]
        elif d.key in ("base_equipment_price_usd", "freight_terms", "warranty_months"):
            if structured.get(d.key) is not None:
                view[d.key] = structured[d.key]
            if d.key == "warranty_months" and structured.get(d.key) is not None:
                view.setdefault("parameters", {})["warranty_months"] = structured[d.key]
        else:
            if (structured.get("parameters") or {}).get(d.key) is not None:
                view.setdefault("parameters", {})[d.key] = structured["parameters"][d.key]
            else:
                view.get("parameters", {}).pop(d.key, None)
    return still_open


__all__ = ["Disagreement", "Side", "compare_bid", "apply_resolutions"]
