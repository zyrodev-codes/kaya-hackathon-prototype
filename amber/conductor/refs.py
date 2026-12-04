"""`$from` references between plan steps (Execution_Plan 2.3 / 2.4, section 5.5).

A step input may be a literal, or ``{"$from": "S1", "path": "package_id"}`` meaning "take this value from the stored
output of step S1". The path is a small JSON path: ``a.b[0].c``, and ``[*]`` maps over a list
(``drafts[*].message_id`` gives the list of every draft's message_id). No path means the whole output.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

_TOKEN = re.compile(r"\.?([A-Za-z_][A-Za-z0-9_\-]*)|\[(\d+|\*)\]")


class RefError(ValueError):
    """A `$from` reference cannot be resolved."""


def is_ref(value: Any) -> bool:
    return isinstance(value, dict) and "$from" in value


def parse_path(path: Optional[str]) -> List[Tuple[str, Any]]:
    """'a.b[0].c' -> [('key','a'), ('key','b'), ('index',0), ('key','c')]; '[*]' -> ('all', None)."""
    if not path:
        return []
    tokens: List[Tuple[str, Any]] = []
    pos = 0
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if not m:
            raise RefError(f"bad path '{path}' at position {pos}")
        if m.group(1) is not None:
            tokens.append(("key", m.group(1)))
        elif m.group(2) == "*":
            tokens.append(("all", None))
        else:
            tokens.append(("index", int(m.group(2))))
        pos = m.end()
    return tokens


def first_key(path: Optional[str]) -> Optional[str]:
    toks = parse_path(path)
    return toks[0][1] if toks and toks[0][0] == "key" else None


def resolve_path(data: Any, path: Optional[str]) -> Any:
    return _walk(data, parse_path(path), path or "")


def _walk(data: Any, tokens: List[Tuple[str, Any]], path: str) -> Any:
    if not tokens:
        return data
    kind, key = tokens[0]
    rest = tokens[1:]
    if kind == "key":
        if not isinstance(data, dict) or key not in data:
            raise RefError(f"'{key}' not found while resolving '{path}'")
        return _walk(data[key], rest, path)
    if kind == "index":
        if not isinstance(data, list) or key >= len(data):
            raise RefError(f"index {key} out of range while resolving '{path}'")
        return _walk(data[key], rest, path)
    if not isinstance(data, list):
        raise RefError(f"'[*]' needs a list while resolving '{path}'")
    return [_walk(item, rest, path) for item in data]


def collect_refs(value: Any) -> List[Dict[str, Any]]:
    """Every `$from` reference found anywhere inside an inputs structure."""
    found: List[Dict[str, Any]] = []
    if is_ref(value):
        found.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            found.extend(collect_refs(v))
    elif isinstance(value, list):
        for v in value:
            found.extend(collect_refs(v))
    return found


def ref_step_ids(value: Any) -> Set[str]:
    return {str(r["$from"]) for r in collect_refs(value)}


def resolve_inputs(value: Any, outputs: Dict[str, Any]) -> Any:
    """Replace every reference by the stored output of the step it names. `outputs` maps step_id -> output dict."""
    if is_ref(value):
        step = str(value["$from"])
        if step not in outputs:
            raise RefError(f"step {step} has no stored output yet")
        return resolve_path(outputs[step], value.get("path"))
    if isinstance(value, dict):
        return {k: resolve_inputs(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_inputs(v, outputs) for v in value]
    return value
