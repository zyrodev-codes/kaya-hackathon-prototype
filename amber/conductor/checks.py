"""Post-step checks (Execution_Plan section 5.6): what the conductor verifies after every tool call.

Order: (1) output schema (done by the registry), (2) citations verified, (3) confidence above the threshold,
(4) specialist disagreement. A check returns an `EscalationRequest` when a human must look, or ``None``.
Checks (2) and (4) are pluggable: task 3.2 registers the citation verifier and 3.6 the disagreement detector.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from amber.data.citations import mark
from amber.data.project_store import ProjectContext
from amber.specialists.base import CitationSpan
from amber.specialists.confidence import rescored_for_citations
from amber.tools.registry import EscalationRequest, ToolResult, ToolSpec

CONFIDENCE_THRESHOLD = 0.75

Check = Callable[[ToolSpec, ToolResult, ProjectContext], Optional[EscalationRequest]]
_citation_checks: List[Check] = []
_disagreement_checks: List[Check] = []


def register_citation_check(fn: Check) -> None:
    if fn not in _citation_checks:
        _citation_checks.append(fn)


def register_disagreement_check(fn: Check) -> None:
    if fn not in _disagreement_checks:
        _disagreement_checks.append(fn)


def _is_citation(d: Any) -> bool:
    return isinstance(d, dict) and {"document_id", "verbatim_snippet", "page_number"} <= d.keys()


def _walk_citations(node: Any):
    """Every citation-shaped dict inside a tool output (specialists nest them in their findings)."""
    if _is_citation(node):
        yield node
        return
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk_citations(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_citations(v)


def verify_result_citations(project: ProjectContext, result: ToolResult) -> Dict[str, Any]:
    """Re-check every citation of a tool result against the project documents (3.2).

    Nothing is taken on trust from the tool: each quote is looked up again. The `verified` flag on every citation is set from this check,
    and a citation that fails gets `verification_note` starting with UNVERIFIED_IN_CONTEXT. Returns a summary for the step record.
    """
    failed: List[Dict[str, str]] = []
    total = 0
    checked: List[CitationSpan] = []
    for c in result.citations:
        total += 1
        marked = mark(project, c)
        if not marked.verified:
            marked = marked.model_copy(update={"verification_note": f"UNVERIFIED_IN_CONTEXT: {marked.verification_note}"})
            failed.append({"document_id": c.document_id, "locator": c.locator or c.section_code or "", "reason": marked.verification_note})
        checked.append(marked)
    result.citations = checked
    for d in _walk_citations(result.output):
        total += 1
        try:
            span = CitationSpan.model_validate({k: v for k, v in d.items() if k in CitationSpan.model_fields})
        except Exception as exc:  # malformed citation: counts as unverified
            d["verified"], d["verification_note"] = False, f"UNVERIFIED_IN_CONTEXT: malformed citation ({exc})"
            failed.append({"document_id": str(d.get("document_id")), "locator": "", "reason": d["verification_note"]})
            continue
        marked = mark(project, span)
        d["verified"] = marked.verified
        if marked.verified:
            d["verification_note"] = None
        else:
            d["verification_note"] = f"UNVERIFIED_IN_CONTEXT: {marked.verification_note}"
            failed.append({"document_id": span.document_id, "locator": span.locator or span.section_code or "", "reason": d["verification_note"]})
    summary = {"total": total, "verified": total - len(failed), "failed": failed}
    result.citation_check = summary
    if failed and result.confidence_breakdown:
        # grounding is measured again from this check, so an unverified quote lowers the confidence the person sees
        result.confidence_breakdown = rescored_for_citations(result.confidence_breakdown, summary["verified"], total)
        result.confidence = min(result.confidence if result.confidence is not None else result.confidence_breakdown["composite_score"],
                                result.confidence_breakdown["composite_score"])
    return summary


def citation_check(spec: ToolSpec, result: ToolResult, project: ProjectContext) -> Optional[EscalationRequest]:
    if spec.group == "control":  # the report only restates earlier results, whose citations were checked when they were produced
        return None
    summary = verify_result_citations(project, result)
    if not summary["failed"]:
        return None
    first = summary["failed"][0]
    return EscalationRequest(
        escalation_type="CITATION",
        blocker=(f"{len(summary['failed'])} of {summary['total']} source quotes from {spec.name} could not be found in the project documents "
                 f"(first: {first['document_id']} {first['locator']}: {first['reason']})."),
        question=f"{spec.name} gave a source quote that is not in the document. Retry the step, accept it as unverified, or skip it?",
        options=["Retry the step", "Accept as unverified", "Skip this step", "Provide more information"],
        evidence=[{"summary": result.summary, "unverified_citations": summary["failed"]}],
    )


register_citation_check(citation_check)


def disagreement_check(spec: ToolSpec, result: ToolResult, project: ProjectContext) -> Optional[EscalationRequest]:
    """Two readings of the same value differ beyond the tolerance (the data files vs the model, or two specialists): show both sides and ask a person (3.6)."""
    found = result.disagreements
    if not found:
        return None
    first = found[0]
    who_b = first["b"].get("detail") or "second reading"
    shown = f"{first['label']} of {first.get('vendor') or first.get('bid_id')}: {first['a'].get('detail') or 'data files'} {first['a']['display']}, {who_b} {first['b']['display']}"
    if first["kind"] == "SPECIALISTS":
        question, options = ("Two specialists point at different vendors and no recorded rule settles it. Which one should stand?",
                             ["Use the bid analyst's view (A)", "Use the arbitration result (B)", "Investigate"])
    else:
        question, options = ("The project's data files and the model's reading of the proposal differ. Which one is right?",
                             ["Use the data files (A)", "Use the model's reading (B)", "Investigate"])
    return EscalationRequest(
        escalation_type="DISAGREEMENT",
        blocker=f"{len(found)} value(s) read two ways do not match ({shown}).",
        question=question, options=options, evidence=[{"summary": result.summary, "disagreements": found}])


register_disagreement_check(disagreement_check)


def confidence_check(spec: ToolSpec, result: ToolResult, threshold: float = CONFIDENCE_THRESHOLD) -> Optional[EscalationRequest]:
    if spec.group == "control":  # the report restates earlier results (any low confidence there was already handled)
        return None
    c = result.confidence
    if c is None or c >= threshold:
        return None
    return EscalationRequest(
        escalation_type="LOW_CONFIDENCE",
        blocker=f"{spec.name} finished with confidence {c:.2f}, below the {threshold:.2f} needed to continue without a person.",
        question=f"The result of {spec.name} is not certain enough ({c:.2f}). Accept it, retry, or give guidance?",
        options=["Accept the result", "Retry the step", "Skip this step", "Provide more information"],
        evidence=[{"summary": result.summary, "confidence_breakdown": result.confidence_breakdown}],
    )


def run_post_checks(spec: ToolSpec, result: ToolResult, project: ProjectContext, threshold: float = CONFIDENCE_THRESHOLD) -> Optional[EscalationRequest]:
    for check in _citation_checks:
        esc = check(spec, result, project)
        if esc:
            return esc
    esc = confidence_check(spec, result, threshold)
    if esc:
        return esc
    for check in _disagreement_checks:
        esc = check(spec, result, project)
        if esc:
            return esc
    return None
