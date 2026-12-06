"""What a person sees when the agent needs them: the blocker, the evidence, the confidence breakdown and the options,
each option mapped to one concrete thing the conductor will do, with one recommended and the reason.

The escalation row stores free-text options (they come from the tool or the check that asked). `structured_options` turns them into
`{option_id, label, decision, effect, recommended, reason}`. `decision` is what `Conductor.answer_escalation` understands:

    retry        run the step again (the person's `inputs` can change its inputs first)
    accept       keep the result as it is and go on
    skip         skip the step (steps that need its result are skipped too)
    abort        cancel the job
    use_a/use_b  settle a DISAGREEMENT with the data files / with the model's reading
    investigate  leave the disagreement open and skip the step

Nothing is decided here; this only describes the choices.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

# order matters: the first pattern that matches the option text decides
_PATTERNS = [
    (r"^\s*(retry|skip|abort|accept|use_a|use_b|investigate)\s*:", None),            # "retry: run the step again ..." (the option names its decision)
    (r"\(a\)|use the data files|data files \(a\)|analyst'?s view", "use_a"),
    (r"\(b\)|model'?s reading|arbitration result", "use_b"),
    (r"investigate", "investigate"),
    (r"\babort\b|stop the job|cancel", "abort"),
    (r"\bskip\b", "skip"),
    (r"accept", "accept"),
    (r"retry|run the step again|try again|provide more information|upload|add |state |name one|configure|draft an rfq|rephrase", "retry"),
]

_EFFECT = {
    "retry": "The step runs again{inputs}.",
    "accept": "The result is kept as it is and the job goes on.",
    "skip": "The step is skipped; steps that need its result are skipped too and the report says so.",
    "abort": "The job is cancelled; nothing further runs.",
    "use_a": "The value from the project's data files is used for the rest of the job, and the step runs again with it.",
    "use_b": "The model's reading is kept for the rest of the job and the step is accepted.",
    "investigate": "The disagreement stays open, the step is skipped and the report lists it.",
}


def _decision_of(label: str) -> str:
    low = label.lower()
    for pattern, decision in _PATTERNS:
        m = re.search(pattern, low)
        if m:
            return decision or m.group(1)
    return "retry"


def _loads(text: Optional[str], default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def _recommend(esc_type: str, decisions: List[str], confidence: Optional[Dict[str, Any]], evidence: List[Dict[str, Any]]) -> Optional[tuple]:
    """(decision, reason) the agent recommends, from the type and the evidence. It is a suggestion: the person chooses."""
    if esc_type == "DISAGREEMENT" and "use_a" in decisions:
        return "use_a", "The project's data files are the record of the job; the model's reading is a second opinion. Use B only if you know the files are out of date."
    if esc_type == "DISAGREEMENT" and "investigate" in decisions:
        return "investigate", "No recorded rule settles which specialist is right, so a person should look before either stands."
    if esc_type == "CITATION" and "retry" in decisions:
        return "retry", "A repeated read usually copies the quote correctly; accepting would pass on a source nobody can find in the document."
    if esc_type == "LOW_CONFIDENCE" and "retry" in decisions:
        weakest = None
        parts = {k: v for k, v in (confidence or {}).items() if isinstance(v, (int, float)) and k != "composite_score"}
        if parts:
            name, value = min(parts.items(), key=lambda kv: kv[1])
            weakest = f" The weakest part of the score is '{name}' ({value:.2f})."
        return "retry", "A second run reads the sources again; if the score stays below the threshold, give guidance instead." + (weakest or "")
    if esc_type == "TOOL_FAILURE" and "retry" in decisions:
        return "retry", "Failures like this are often temporary; the earlier attempts are in the error trail."
    if esc_type == "NO_AWARD" and "retry" in decisions:
        return "retry", "Relax a constraint (budget, date or scope) and run the selection again, or cancel."
    if esc_type == "MISSING_CONTEXT" and "retry" in decisions:
        return "retry", "Once the missing item is added to the project the step can run again; nothing else was able to proceed."
    return None


def structured_options(esc_type: str, options: List[str], confidence: Optional[Dict[str, Any]] = None, evidence: Optional[List[Dict[str, Any]]] = None,
                       step_id: Optional[str] = None) -> List[Dict[str, Any]]:
    labels = [str(o) for o in options if str(o).strip()]
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for label in labels:
        decision = _decision_of(label)
        text = re.sub(r"^\s*(retry|skip|abort|accept|use_a|use_b|investigate)\s*:\s*", "", label, flags=re.I) if ":" in label[:14] else label
        out.append({"option_id": f"opt-{len(out) + 1}", "label": text.strip(), "decision": decision})
        seen.add(decision)
    if "abort" not in seen:
        out.append({"option_id": f"opt-{len(out) + 1}", "label": "Cancel the job", "decision": "abort"})
        seen.add("abort")
    for o in out:
        o["effect"] = _EFFECT[o["decision"]].format(inputs=" (with the values you give)" if o["decision"] == "retry" else "")
        o["needs_input"] = o["decision"] == "retry" and any(w in o["label"].lower() for w in ("provide", "upload", "add ", "state ", "name one", "guidance"))
        o["recommended"], o["reason"] = False, None
    if step_id is None:                     # a job-level question (the request could not be planned): the answer re-plans with the person's text
        for o in out:
            if o["decision"] == "retry":
                o["effect"] = "The request is planned again, with the text you give added to it."
    rec = _recommend(esc_type, [o["decision"] for o in out], confidence, evidence or [])
    if rec:
        first = next(o for o in out if o["decision"] == rec[0])
        first["recommended"], first["reason"] = True, rec[1]
    return out


def build_view(row: Any) -> Dict[str, Any]:
    evidence = _loads(row["evidence_json"], [])
    confidence = _loads(row["confidence_json"], None)
    options = structured_options(row["escalation_type"], _loads(row["options_json"], []), confidence, evidence, row["step_id"])
    recommended = next((o for o in options if o["recommended"]), None)
    return {
        "escalation_id": row["escalation_id"], "job_id": row["job_id"], "step_id": row["step_id"], "type": row["escalation_type"], "status": row["status"],
        "blocker": row["blocker"], "question": row["question"] or row["blocker"],
        "evidence": evidence, "confidence_breakdown": confidence,
        "options": options, "recommended_option_id": recommended["option_id"] if recommended else None,
        "created_at": row["created_at"], "answered_by": row["answered_by"], "answered_at": row["answered_at"], "answer": _loads(row["answer_json"], None),
    }
