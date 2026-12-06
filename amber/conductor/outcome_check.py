"""Did the job do what the person asked? (Limitations L11)

A model that plans badly can leave out the step that does the thing ("order the switchgear" planned as analysis only). The job then ran
every step it had, so it said COMPLETED, but nothing was ordered. This module reads the request, names the outside-world actions it asks
for, and checks them twice:

* before the job starts (`missing_from_plan`): a plan without the action is rejected, so the model is asked again, then the built-in
  template is tried, then a person is asked;
* when the job would finish (`unmet_outcomes`): an action that never completed means the job is NOT reported as COMPLETED.

A person saying no is a decision, not a gap: a step skipped by "approval rejected by ..." or "skipped by ..." counts as handled.
The check only covers actions that change the outside world (order, send, chase, RFI). Reading and analysis jobs have nothing to check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Action:
    key: str
    tool: str            # the Tier 3 tool that does it
    label: str           # shown to the person
    pattern: re.Pattern


def _p(text: str) -> re.Pattern:
    return re.compile(text, re.I)


# The request does not want the action: "do not send", "only draft", "before we order", "just compare".
_NOT_WANTED = _p(
    r"\b(?:do\s+not|don't|dont|never|without|no\s+need\s+to|hold\s+off|not\s+yet)\b[^.?!]{0,30}\b(?:order|buy|purchase|procure|award|place|send|e-?mail|chase|issue|submit)"
    r"|\b(?:only|just)\s+(?:draft|prepare|compare|review|check|list|recommend|summari[sz]e)"
    r"|\bdraft\s+only\b|\bbefore\s+(?:we\s+|you\s+)?(?:order|buy|purchas|send)"
)
# A question about timing or status is not an order ("when should we order the switchgear?").
_QUESTION = _p(r"^\s*(?:what|when|which|how|why|who|where|is|are|does|do|did|should|will|would)\b")

ACTIONS: Tuple[Action, ...] = (
    Action("order", "create_po", "place the purchase order", _p(
        r"\b(?:stage|submit)\s+(?:the\s+|a\s+|an\s+)?(?:purchase\s+order|po)\b"
        r"|\b(?:order|buy|purchase|procure|award)\s+(?:the|a|an|all|our|this|that|\d|each|every)\b"
        r"|\b(?:issue|create|raise|cut|place|release)\s+(?:the\s+|a\s+|an\s+)?(?:purchase\s+order|po|order)\b"
        r"|\b(?:get|have|see\s+to\s+it)\b[^.?!]{0,80}?\b(?:ordered|purchased|bought|awarded)\b")),
    Action("chase", "send_email", "send the e-mails", _p(
        r"\b(?:chase|nudge)\b"
        r"|\bremind\s+(?!me\b)\w+"
        r"|\bsend\b[^.?!]{0,60}\b(?:e-?mails?|messages?|reminders?|notices?)\b")),
    Action("rfi", "send_rfi", "send the RFI", _p(r"\b(?:send|issue|submit|file|raise)\b[^.?!]{0,40}\bRFIs?\b")),
)

_BY_KEY = {a.key: a for a in ACTIONS}


def requested_actions(prompt: str) -> List[Action]:
    """The outside-world actions the request asks for (empty for a read, check or draft request)."""
    text = prompt or ""
    if not text.strip() or _NOT_WANTED.search(text):
        return []
    is_question = bool(_QUESTION.match(text)) and not re.match(r"^\s*(?:can|could|would)\s+you\b", text, re.I)
    found = [a for a in ACTIONS if a.pattern.search(text)]
    if is_question:
        # "who should we chase?" asks for a list, not for e-mails
        found = [a for a in found if a.key == "rfi"]
    return found


def missing_from_plan(prompt: str, tools_planned: Iterable[str]) -> List[str]:
    """Messages for the planner: the actions the request asks for that no planned step performs."""
    planned = set(tools_planned)
    out: List[str] = []
    for action in requested_actions(prompt):
        if action.tool in planned:
            continue
        out.append(
            f"The request asks you to {action.label}, which is an action on the outside world, but no step uses {action.tool}. "
            f"Add a {action.tool} step (the system gates it behind a human approval), or return cannot_plan and say why it cannot be done.")
    return out


_NOTHING_NEEDED = _p(r"^\s*nothing to (?:do|approve|send)")


def _decided_by_person(steps: Sequence[Tuple[str, str, Optional[str]]]) -> bool:
    return any(err and re.search(r"rejected by|skipped by", err) for _, _, err in steps)


IN_FLIGHT = ("PENDING", "RUNNING", "WAITING_APPROVAL", "WAITING_HUMAN", "WAITING_EVENT")


def unmet_outcomes(prompt: str, steps: Sequence[Tuple[str, str, Optional[str]]], final: bool = True) -> List[str]:
    """`steps` are (tool, status, error) of the whole plan. Returns plain sentences for each requested action that did not happen
    and that no person decided against. Empty list: nothing was missed. With `final=False` (the job is not over) a step still to run
    is not a gap."""
    person_decided = _decided_by_person(steps)
    nothing_needed = any(err and _NOTHING_NEEDED.search(err) for _, _, err in steps)     # an earlier step found nothing to act on
    out: List[str] = []
    for action in requested_actions(prompt):
        mine = [(status, err) for tool, status, err in steps if tool == action.tool]
        if any(status == "COMPLETED" for status, _ in mine):
            continue
        if mine and nothing_needed and all(status == "SKIPPED" for status, _ in mine):
            continue          # there was nothing to send or order (for example, no submittal is late): that is a result, not a gap
        if not final and any(status in IN_FLIGHT for status, _ in mine):
            continue
        if not mine:
            out.append(f"The plan never included the step to {action.label}, so it was not done.")
        elif person_decided and all(status == "SKIPPED" for status, _ in mine):
            continue          # someone said no: the report records the decision
        else:
            states = ", ".join(sorted({s for s, _ in mine}))
            out.append(f"The step to {action.label} did not complete (status: {states}).")
    return out


_PURCHASE_WORDS = _p(r"\b(?:order(?:s|ed|ing)?|buy(?:ing)?|purchas(?:e|ed|ing)|procure(?:ment|d)?|award(?:ed)?|po)\b")
_CHASE_WORDS = _p(r"\b(?:chase|chasing|nudge|remind(?:er)?s?|e-?mail|send|follow[- ]?up|notify|contact|ask)\b")


def _is_question(text: str) -> bool:
    return bool(_QUESTION.match(text)) and not re.match(r"^\s*(?:can|could|would)\s+you\b", text, re.I)


def declines_action(prompt: str) -> bool:
    """The request clearly does not want an outside-world action: a question ("when should we order?") or "do not order", "only draft"."""
    text = prompt or ""
    return bool(_NOT_WANTED.search(text)) or _is_question(text)


def wants_purchase(prompt: str) -> bool:
    """For the built-in plans, which default to going all the way to the approval card: stop short only when the person clearly did not ask
    for a purchase (a question, a refusal, or no ordering word at all, as in "level the bids")."""
    return not declines_action(prompt) and bool(_PURCHASE_WORDS.search(prompt or ""))


def wants_chase(prompt: str) -> bool:
    return not declines_action(prompt) and bool(_CHASE_WORDS.search(prompt or ""))


def describe(gaps: List[str]) -> str:
    return "Not done: " + " ".join(gaps) if gaps else ""
