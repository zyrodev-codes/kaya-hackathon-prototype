"""The UI and server messages show no raw routes, database jargon or unfilled placeholders (scanner in scripts/qa)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCANNER = Path(__file__).resolve().parents[1] / "scripts" / "qa" / "audit_user_facing_copy.py"


def test_no_user_facing_route_or_jargon_leaks():
    spec = importlib.util.spec_from_file_location("audit_user_facing_copy", SCANNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.run_full_copy_audit()
    shown = [f"{v['file']}:{v['line']} {v['type']} {v['matches']}" for v in result["violations"]]
    assert result["total_violations"] == 0, "\n".join(shown)
