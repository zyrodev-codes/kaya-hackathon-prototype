"""Validation of a planner response.

Checks (every problem is reported, so one re-prompt can fix them all):
1. every tool exists in the registry (and is not the system's own approval gate);
2. every input name exists on the tool and every literal input has the right type; required inputs are present;
3. `$from` references point at a declared dependency (direct or transitive) and name a real output field;
4. the plan is a DAG (no unknown dependencies, no cycles);
5. at most 20 steps;
6. tiers come from the registry (whatever tier the LLM wrote is ignored);
7. an approval gate is inserted before every Tier 3 step, and a final report step is added when missing.
"""

from __future__ import annotations

from collections import deque
import re
import types
from typing import Any, Dict, List, Optional, Set, Tuple, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError

from amber.conductor.plan_models import (
    GATE_TOOL, MAX_STEPS, PlanSpec, PlanStepSpec, PlannerResponse,
)
from amber.conductor.outcome_check import missing_from_plan
from amber.conductor.refs import RefError, collect_refs, parse_path
from amber.tools.registry import ToolRegistry


def _unwrap_optional(ann: Any) -> Any:
    origin = get_origin(ann)
    if origin in (Union, types.UnionType):
        args = [a for a in get_args(ann) if a is not type(None)]
        return args[0] if len(args) == 1 else ann
    return ann


def _validate_ref_path(output_model: type[BaseModel], path: str) -> Optional[str]:
    """Walk the full `$from` path against `output_model` annotations; returns an error message or None."""
    current: Any = output_model
    for idx, (kind, key) in enumerate(parse_path(path)):
        current = _unwrap_optional(current)
        if current is Any or current is object:
            return None
        if kind == "key":
            if isinstance(current, type) and issubclass(current, BaseModel):
                if key not in current.model_fields:
                    avail = ", ".join(current.model_fields)
                    if idx == 0:
                        return f"has no output field '{key}'. Its outputs are: {avail}"
                    return f"path '{path}': {current.__name__} has no field '{key}'. Available fields: {avail}"
                current = current.model_fields[key].annotation
            elif get_origin(current) is dict:
                return None
            else:
                return f"cannot access key '{key}' on {getattr(current, '__name__', str(current))}"
        else:
            origin = get_origin(current)
            if origin in (list, tuple, set):
                args = get_args(current)
                current = args[0] if args else Any
            elif current in (list, tuple, set):
                return None
            else:
                return f"cannot index/iterate '{path}' on non-list {getattr(current, '__name__', str(current))}"
    return None


def _has_ref(value) -> bool:
    return bool(collect_refs(value))


def validate_plan(
    resp: PlannerResponse,
    registry: ToolRegistry,
    *,
    source: str = "llm",
    template: Optional[str] = None,
    known_steps: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[PlanSpec], List[str]]:
    """`known_steps` (step id -> tool) are steps that already ran (re-plan mode): new steps may depend on them and read their outputs."""
    known_steps = known_steps or {}
    errors: List[str] = []
    steps = resp.steps
    if not steps:
        return None, ["the plan has no steps"]
    if len(steps) > MAX_STEPS:
        errors.append(f"the plan has {len(steps)} steps; the maximum is {MAX_STEPS}")

    ids = [s.step_id for s in steps]
    seen: Set[str] = set()
    for sid in ids:
        if sid in seen:
            errors.append(f"duplicate step id {sid}")
        seen.add(sid)
        if sid in known_steps:
            errors.append(f"step id {sid} is already used by a step that has run; choose a new id")
        if sid.upper().startswith("GATE-"):
            errors.append(f"step id {sid} is reserved for system approval gates")
    by_id = {s.step_id: s for s in steps}

    # 1 + 2: tools and their inputs
    for s in steps:
        if s.tool == GATE_TOOL or not registry.has(s.tool):
            errors.append(f"{s.step_id}: unknown tool '{s.tool}'. Available tools: {', '.join(registry.names())}")
            continue
        spec = registry.get(s.tool)
        fields = spec.input_model.model_fields
        for key, value in s.inputs.items():
            if key not in fields:
                errors.append(f"{s.step_id}: tool {s.tool} has no input '{key}'. Its inputs are: {', '.join(fields) or '(none)'}")
                continue
            if _has_ref(value):
                continue
            try:
                TypeAdapter(fields[key].annotation).validate_python(value)
            except ValidationError as exc:
                first = exc.errors()[0]
                errors.append(f"{s.step_id}: input '{key}' of {s.tool} is invalid: {first['msg']}")
        for key, field in fields.items():
            if field.is_required() and key not in s.inputs:
                errors.append(f"{s.step_id}: tool {s.tool} needs the input '{key}'")

    # 4: dependencies and cycles
    for s in steps:
        for dep in s.depends_on:
            if dep not in by_id and dep not in known_steps:
                errors.append(f"{s.step_id}: depends on unknown step {dep}")
            elif dep == s.step_id:
                errors.append(f"{s.step_id}: depends on itself")
    cycle = _find_cycle(steps)
    if cycle:
        errors.append("the plan has a dependency cycle: " + " -> ".join(cycle))
    ancestors = _ancestors(steps) if not cycle else {}

    # 3: `$from` references
    for s in steps:
        if not registry.has(s.tool) or s.tool == GATE_TOOL:
            continue
        for ref in collect_refs(s.inputs):
            src = str(ref["$from"])
            if src not in by_id and src not in known_steps:
                errors.append(f"{s.step_id}: `$from` names unknown step {src}")
                continue
            if src in by_id and ancestors and src not in ancestors.get(s.step_id, set()):
                errors.append(f"{s.step_id}: uses output of {src} but does not depend on it (add {src} to depends_on)")
                continue
            src_tool = by_id[src].tool if src in by_id else known_steps[src]
            path = ref.get("path")
            if path and registry.has(src_tool):
                try:
                    parse_path(path)
                except RefError as exc:
                    errors.append(f"{s.step_id}: {exc}")
                    continue
                path_err = _validate_ref_path(registry.get(src_tool).output_model, path)
                if path_err:
                    errors.append(f"{s.step_id}: step {src} ({src_tool}) {path_err}")

    if errors:
        return None, errors

    plan_steps = _build_steps(steps, registry, resp.goal_summary, set(known_steps))
    plan = PlanSpec(
        goal_summary=resp.goal_summary, parsed_constraints=resp.parsed_constraints, assumptions=resp.assumptions,
        missing_context=resp.missing_context, steps=plan_steps, source="template" if source == "template" else "llm", template=template,
    )
    return plan, []


def _find_cycle(steps) -> List[str]:
    graph: Dict[str, List[str]] = {s.step_id: [d for d in s.depends_on if d != s.step_id] for s in steps}
    state: Dict[str, int] = {}
    stack: List[str] = []

    def visit(node: str) -> List[str]:
        state[node] = 1
        stack.append(node)
        for dep in graph.get(node, []):
            if dep not in graph:
                continue
            if state.get(dep) == 1:
                return stack[stack.index(dep):] + [dep]
            if state.get(dep) is None:
                found = visit(dep)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return []

    for node in graph:
        if state.get(node) is None:
            found = visit(node)
            if found:
                return found
    return []


def _ancestors(steps) -> Dict[str, Set[str]]:
    deps = {s.step_id: set(s.depends_on) for s in steps}
    cache: Dict[str, Set[str]] = {}

    def anc(node: str) -> Set[str]:
        if node in cache:
            return cache[node]
        out: Set[str] = set()
        for d in deps.get(node, ()):
            out.add(d)
            out |= anc(d)
        cache[node] = out
        return out

    return {sid: anc(sid) for sid in deps}


def _topological(steps, already: Optional[Set[str]] = None) -> List:
    """Stable topological order (original order wins when several steps are ready)."""
    pending = list(steps)
    placed: Set[str] = set(already or ())
    out = []
    queue = deque(pending)
    guard = 0
    while queue:
        s = queue.popleft()
        if all(d in placed for d in s.depends_on):
            out.append(s)
            placed.add(s.step_id)
            guard = 0
        else:
            queue.append(s)
            guard += 1
            if guard > len(queue) + 1:
                raise RuntimeError("unreachable: cycle should have been rejected earlier")
    return out


def _build_steps(steps, registry: ToolRegistry, goal: str, known: Optional[Set[str]] = None) -> List[PlanStepSpec]:
    built: List[PlanStepSpec] = []
    for s in _topological(steps, known):
        spec = registry.get(s.tool)
        deps = list(dict.fromkeys(s.depends_on))
        title = s.title or s.tool.replace("_", " ").capitalize()
        if spec.tier == 3:
            gate_id = f"GATE-{s.step_id}"
            built.append(PlanStepSpec(
                step_id=gate_id, title=f"Human approval: {title}", tool=GATE_TOOL, inputs={}, depends_on=list(deps),
                why=f"{spec.name} is an irreversible Tier 3 action: it cannot run without a named human's approval.",
                tier=3, kind="approval_gate", gate_for=s.step_id, added_by_system=True,
            ))
            deps = deps + [gate_id]
        built.append(PlanStepSpec(
            step_id=s.step_id, title=title, tool=s.tool, inputs=s.inputs, depends_on=deps, why=s.why, tier=spec.tier,
        ))

    if not any(b.tool == "report" for b in built):
        depended = {d for b in built for d in b.depends_on}
        leaves = [b.step_id for b in built if b.step_id not in depended]
        report_id = "REPORT"
        while any(b.step_id == report_id for b in built):
            report_id += "_"
        built.append(PlanStepSpec(
            step_id=report_id, title="Final report with sources and confidence", tool="report",
            inputs={"goal": goal or None}, depends_on=leaves, tier=1, added_by_system=True,
            why="Every job ends with a structured report: results, sources, confidence, AI models used and what needs a human.",
        ))
    return built


# ------------------------------------------------------------------------------------------------ request values must not be dropped
def _literals(value: Any):
    if isinstance(value, dict):
        if "$from" in value:
            return
        for v in value.values():
            yield from _literals(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _literals(v)
    else:
        yield value


def check_request_values(prompt: str, resp: Any) -> List[str]:
    """Every amount and date the person wrote must be used by some step (the report's goal text does not count).

    A model that silently drops "within $100,000" would run the job against some other budget; that is worse than a refusal, so the plan is
    rejected and the model is asked once more with this message.
    """
    from amber.core.parsing import parse_dates_all, parse_money_all

    used_numbers: List[float] = []
    used_text: List[str] = []
    for step in resp.steps:
        if step.tool == "report":
            continue
        for lit in _literals(step.inputs):
            if isinstance(lit, bool):
                continue
            if isinstance(lit, (int, float)):
                used_numbers.append(float(lit))
            elif isinstance(lit, str):
                used_text.append(lit)
    errors: List[str] = []
    for amount in parse_money_all(prompt):
        shown = {f"{amount:,.0f}", f"{amount:.0f}", f"{amount:,.2f}"}
        if not any(abs(n - amount) < 0.5 for n in used_numbers) and not any(any(s in t.replace(" ", "") for s in shown) for t in used_text):
            errors.append(f"The request states an amount of ${amount:,.0f} but no step uses it. Pass it to the step that needs it "
                          f"(for example as budget_usd), or return cannot_plan and say why it cannot be used.")
    for day in parse_dates_all(prompt):
        if not any(day.isoformat() in t for t in used_text):
            errors.append(f"The request states the date {day.isoformat()} but no step uses it. Pass it to the step that needs it "
                          f"(for example as planned_order_date), or return cannot_plan and say why it cannot be used.")
    tools_planned = {s.tool for s in resp.steps}
    wants_chase_or_send = bool(re.search(r"\b(chase|send)\b", prompt or "", re.I)) and not bool(
        re.search(r"\b(?:only\s+draft|draft\s+only|do\s+not\s+send|don't\s+send)\b", prompt or "", re.I)
    )
    if wants_chase_or_send and "draft_chase_emails" in tools_planned and "send_email" not in tools_planned:
        errors.append("The request asks to chase vendors (an external action), so the plan must end with a send_email step "
                      "taking message_ids from draft_chase_emails (`drafts[*].message_id`). The system gates it behind human approval.")
    already_said = bool(errors) and "send_email" in errors[-1]
    # order / send / RFI: the plan must contain the action that was asked for (L11). A plan that stops to ask the person for missing
    # information is allowed to leave the action out: nothing starts until they answer.
    for message in ([] if getattr(resp, "missing_context", None) else missing_from_plan(prompt, tools_planned)):
        if already_said and "send_email" in message:
            continue
        errors.append(message)
    return errors
