"""Deterministic plan templates used when no LLM is available.

Three job types are known: a procurement buyout, a submittal chase and a question about the project's documents. A template is used only when
1. the request clearly belongs to exactly one of them, and
2. the project data the template needs exists (the package must be found, not assumed).
Every value in the plan (package, budget, dates, threshold) comes from the request or the project data. When the
request is not clear or the data is absent, `build_template_plan` returns `None` plus what is needed, and the planner
reports CANNOT_PLAN. It never falls back to "the switchgear plan".
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from amber.conductor.plan_models import LLMPlanStep, MissingContextItem, PlannerResponse
from amber.core.parsing import parse_date, parse_late_threshold_days, parse_money
from amber.data.project_store import ProjectContext

_ORDER = re.compile(r"\b(order(?:ed|ing)?|buy(?:out)?|purchase|procure(?:ment)?|award|level(?:ing)?\s+(?:the\s+)?bids?)\b", re.I)
_SUBMITTAL = re.compile(r"\b(submittals?|chase|chasing|overdue|delinquent|late)\b", re.I)
_LOOKUP = re.compile(r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:what|which|where|who|when|how\s+(?:many|much|long|often)|does|do|is|are|find|search|look\s+up|show|list|tell\s+me|explain|summari[sz]e)\b", re.I)
_RFI = re.compile(r"\b(rfis?|request for information)\b", re.I)
_PACKAGE_PHRASE = re.compile(r"\b(?:order|buy|purchase|procure|award|get)\s+(?:the\s+|a\s+|an\s+)?(?P<what>[A-Za-z0-9][A-Za-z0-9 \-/]{1,40}?)\s+(?:package|equipment|bids?)\b", re.I)


def classify(prompt: str) -> Tuple[Optional[str], str]:
    """('buyout' | 'submittal_chase' | None, why). None means: no template is confident enough."""
    if _RFI.search(prompt):
        return None, "the request is about an RFI, which has no built-in template"
    order, submittal = bool(_ORDER.search(prompt)), bool(_SUBMITTAL.search(prompt))
    if order and not submittal:
        return "buyout", "the request is about ordering / procuring a package"
    if submittal and not order:
        return "submittal_chase", "the request is about late submittals"
    if order and submittal:
        return None, "the request mixes procurement and submittal work, so the intent is ambiguous"
    from amber.conductor.outcome_check import requested_actions

    if _LOOKUP.search(prompt) and not requested_actions(prompt):
        return "lookup", "the request is a question about the project's documents"
    return None, "the request does not match a procurement buyout, a submittal chase or a question about the documents"


def _package_phrase(prompt: str) -> Optional[str]:
    m = _PACKAGE_PHRASE.search(prompt)
    return m.group("what").strip() if m else None


def no_template_item(reason: str) -> MissingContextItem:
    return MissingContextItem(
        key="llm_planner",
        what="No LLM planner is available and the request does not match a built-in template",
        why=f"Without an LLM only two job types are planned deterministically (procurement buyout, submittal chase); {reason}.",
        question="Enable an LLM provider (set GEMINI_API_KEY and the model ids in .env), or rephrase the request as a package buyout or a submittal chase.",
        suggested_actions=["Configure an LLM provider", "Rephrase as a procurement buyout or submittal chase"],
    )


def missing_package_items(project: ProjectContext, phrase: Optional[str]) -> List[MissingContextItem]:
    """The package is not in the project, so its specification and bids cannot exist either."""
    label = phrase or "the requested"
    known = ", ".join(f"{p['package_id']} ({p.get('name', '')})" for p in project.packages()) or "none"
    where = project.project_id
    return [
        MissingContextItem(
            key="package", what=f"No '{label}' package in {where}",
            why=f"The project data has no such package, so there is nothing to order. Known packages: {known}.",
            question=f"{where} has no '{label}' package. Should I wait for the package documents, draft an RFQ, or work on a known package instead?",
            suggested_actions=["Add the package documents to the project", "Name one of the known packages", "Draft an RFQ asking vendors to quote it"],
        ),
        MissingContextItem(key="bids", what=f"No bids for the '{label}' package in {where}", why="Without bids there is nothing to compare or award.",
                           suggested_actions=["Upload the vendor bids", "Draft an RFQ asking vendors to quote"]),
        MissingContextItem(key="spec", what=f"No specification for the '{label}' package in {where}", why="Without the specification the bids cannot be checked for compliance.",
                           suggested_actions=["Upload the specification section"]),
    ]


def build_template_plan(prompt: str, project: ProjectContext) -> Tuple[Optional[PlannerResponse], Optional[str], List[MissingContextItem], str]:
    """-> (plan response or None, template name, missing items, reason)."""
    kind, why = classify(prompt)
    if kind is None:
        return None, None, [no_template_item(why)], why
    from amber.conductor.outcome_check import wants_chase, wants_purchase

    # a question or a "compare the bids" request must not end in an order or in e-mails; everything else keeps the full plan
    if kind == "buyout":
        return _buyout(prompt, project, act=wants_purchase(prompt))
    if kind == "lookup":
        return _lookup(prompt, project)
    return _submittal_chase(prompt, project, act=wants_chase(prompt))


def _lookup(prompt: str, project: ProjectContext):
    """A question about the documents: search them all, quote what was found, say what was not."""
    from amber.data.search import search

    found = search(project, prompt, "9999-12-31T00:00:00Z", limit=1)        # any e-mail that will ever arrive counts; this only asks "is it about this project at all?"
    if not found.hits:
        what = ", ".join(found.unmatched or found.terms) or prompt.strip()[:80]
        item = MissingContextItem(
            key="documents", what=f"No project document mentions '{what}'",
            why="Searched the specification, bids, submittal log, schedule and mailbox of " + project.project_id + ".",
            question=f"None of the project's documents mentions '{what}'. How should I proceed?",
            suggested_actions=["Upload the document that covers it", "Rephrase the question with words the documents use", "Draft an RFI asking for it"])
        return None, "lookup", [item], f"the project documents say nothing about '{what}'"
    steps = [LLMPlanStep(step_id="S1", title="Search every project document", tool="search_documents", inputs={"query": prompt.strip()[:300]}, depends_on=[],
                         why="Find the passages that answer the question, with the exact words and where they are.")]
    resp = PlannerResponse(goal_summary=f"Answer from the project documents: {prompt.strip()[:200]}", parsed_constraints={},
                           assumptions=["Only the project's own documents are used; words that appear in none of them are listed as unmatched."], steps=steps)
    return resp, "lookup", [], "matched the document question template"


def _buyout(prompt: str, project: ProjectContext, act: bool = True):
    package = project.find_package_in_text(prompt)
    if package is None:
        phrase = _package_phrase(prompt)
        items = missing_package_items(project, phrase)
        return None, "buyout", items, f"the request is a procurement buyout but the project has no '{phrase or 'requested'}' package"

    # The package exists, but a buyout also needs its specification and its bids: block up front instead of failing halfway.
    blockers = project.missing([f"spec:{package['package_id']}", f"bids:{package['package_id']}"])
    if blockers:
        items = [MissingContextItem(key=m.key, what=m.what, why=m.why, question=f"{m.what}. Can you provide it, or should I draft a request for it?",
                                    suggested_actions=list(m.suggested_actions)) for m in blockers]
        return None, "buyout", items, "the package is in the project but its " + " and ".join(
            ("specification" if m.key.startswith("spec") else "bids") for m in blockers) + " are missing"

    budget = parse_money(prompt)
    order_by = parse_date(prompt)
    assumptions: List[str] = []
    constraints: Dict[str, Any] = {"package_query": package.get("name"), "package_id": package["package_id"]}
    if budget is not None:
        constraints["budget_usd"] = budget
        assumptions.append("Budget taken from the request, not from the project record.")
    elif package.get("budget_usd") is not None:
        assumptions.append(f"No budget in the request; using the package budget in the project record (${float(package['budget_usd']):,.0f}).")
    if order_by is not None:
        constraints["order_by_date"] = order_by.isoformat()
        assumptions.append("Order date taken from the request.")
    elif package.get("target_order_date"):
        assumptions.append(f"No order date in the request; using the package target order date {package['target_order_date']} from the project record.")

    budget_in: Dict[str, Any] = {"budget_usd": budget} if budget is not None else {}
    forecast_in: Dict[str, Any] = {"package_id": {"$from": "S1", "path": "package_id"}}
    if order_by is not None:
        forecast_in["order_deadline_date"] = order_by.isoformat()   # "ordered by" is a deadline, not the date the order is placed
    goal = f"Buy out {package.get('name')} ({package['package_id']})"
    if order_by:
        goal += f" by {order_by.isoformat()}"
    if budget is not None:
        goal += f" within ${budget:,.0f}"

    pkg = {"$from": "S1", "path": "package_id"}
    steps = [
        LLMPlanStep(step_id="S1", title="Find the package", tool="find_package", inputs={"query": package["name"]}, depends_on=[],
                    why="Resolve the request to a package in the project data instead of assuming one."),
        LLMPlanStep(step_id="S2", title="Audit every bid against the specification", tool="spec_audit", inputs={"package_id": pkg}, depends_on=["S1"],
                    why="Compliance with the specification (life safety first) decides which bids can be awarded."),
        LLMPlanStep(step_id="S3", title="Level the bids to the same scope and price", tool="level_bids", inputs={"package_id": pkg, **budget_in}, depends_on=["S1"],
                    why="Bids differ in freight, excluded scope and options; compare them on one basis against the budget."),
        LLMPlanStep(step_id="S4", title="Forecast lead time against the schedule", tool="forecast_schedule", inputs=forecast_in, depends_on=["S1"],
                    why="A cheap bid that arrives after the required on-site date is not a good bid; check float on the critical path."),
        LLMPlanStep(step_id="S5", title="Select the vendor (lexicographic decision)", tool="select_vendor",
                    inputs={"spec_audits": {"$from": "S2", "path": "audits"}, "bid_leveling": {"$from": "S3"}, "schedule_forecast": {"$from": "S4"}, **budget_in},
                    depends_on=["S2", "S3", "S4"], why="Specification compliance, then schedule float, then cost; every rejected vendor gets a reason."),
        LLMPlanStep(step_id="S6", title="Draft the purchase order", tool="draft_po",
                    inputs={"package_id": pkg, "award": {"$from": "S5"}, "bid_leveling": {"$from": "S3"}}, depends_on=["S1", "S3", "S5"],
                    why="Build the PO from the awarded bid's own price and priced options; refuses if nothing was awarded."),
        LLMPlanStep(step_id="S7", title="Issue the purchase order", tool="create_po", inputs={"po": {"$from": "S6"}}, depends_on=["S6"],
                    why="Irreversible commitment: runs only after a named human approves the card."),
    ]
    if not act:         # "compare the bids", "when should we order": the analysis, up to the recommended vendor, and no purchase
        steps = steps[:5]
        goal = goal.replace("Buy out", "Compare the bids for", 1) + " (analysis only, no purchase order)"
        assumptions.append("The request does not ask for an order, so the plan stops at the recommendation.")
    resp = PlannerResponse(goal_summary=goal, parsed_constraints=constraints, assumptions=assumptions, steps=steps)
    return resp, "buyout" if act else "bid_comparison", [], "matched the procurement buyout template" if act else "matched the bid comparison template"


def _submittal_chase(prompt: str, project: ProjectContext, act: bool = True):
    threshold = parse_late_threshold_days(prompt)
    assumptions: List[str] = []
    constraints: Dict[str, Any] = {}
    if threshold is not None:
        constraints["threshold_days"] = threshold
        assumptions.append(f"Overdue threshold of {threshold} days taken from the request.")
    else:
        policy = (project.manifest.get("policies") or {}).get("submittal_overdue_threshold_days")
        if policy is None:
            item = MissingContextItem(
                key="threshold_days", what="No overdue threshold",
                why="The request does not say how late a submittal must be, and the project has no policy for it.",
                question="How many days late should count as overdue?", suggested_actions=["State the threshold in the request"],
            )
            return None, "submittal_chase", [item], "the submittal chase needs an overdue threshold"
        constraints["threshold_days"] = int(policy)
        assumptions.append(f"No threshold in the request; using the project policy of {int(policy)} days.")
    track_in: Dict[str, Any] = {"threshold_days": threshold} if threshold is not None else {}
    overdue = {"$from": "S1", "path": "overdue_items"}
    steps = [
        LLMPlanStep(step_id="S1", title="Find overdue submittals", tool="track_submittals", inputs=track_in, depends_on=[],
                    why="Compare each submittal's due date with the virtual date and list the ones past the threshold, with row citations."),
        LLMPlanStep(step_id="S2", title="Match vendor replies in the mailbox", tool="match_vendor_replies", inputs={"overdue_items": overdue}, depends_on=["S1"],
                    why="Some vendors have already answered; do not chase them blindly."),
        LLMPlanStep(step_id="S3", title="Assess schedule risk on the critical path", tool="assess_submittal_risk", inputs={"overdue_items": overdue}, depends_on=["S1"],
                    why="Tell the human which late submittals actually put the schedule at risk."),
        LLMPlanStep(step_id="S4", title="Draft chase emails", tool="draft_chase_emails", inputs={"transmittals": {"$from": "S1", "path": "staged_transmittals"}},
                    depends_on=["S1", "S2", "S3"], why="Drafts only (reversible); nothing leaves the building yet."),
        LLMPlanStep(step_id="S5", title="Send the chase emails", tool="send_email",
                    inputs={"message_ids": {"$from": "S4", "path": "drafts[*].message_id"}}, depends_on=["S4"],
                    why="External communication is irreversible: runs only after a named human approves the drafts."),
    ]
    goal = f"Chase submittals more than {constraints['threshold_days']} days late and report schedule risk"
    if not act:         # "which submittals are late?": find them and the schedule risk; nobody is e-mailed
        steps = [s for s in steps if s.step_id in ("S1", "S2", "S3")]
        goal = f"Report submittals more than {constraints['threshold_days']} days late and the schedule risk (no e-mails)"
        assumptions.append("The request does not ask to chase anyone, so nothing is drafted or sent.")
    resp = PlannerResponse(goal_summary=goal, parsed_constraints=constraints, assumptions=assumptions, steps=steps)
    return resp, "submittal_chase" if act else "submittal_status", [], "matched the submittal chase template" if act else "matched the submittal status template"
