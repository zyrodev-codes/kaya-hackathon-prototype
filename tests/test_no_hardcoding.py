"""Guards against project facts creeping back into the Python source (Execution_Plan 1.1 / 1.2 / 1.3).

If a banned literal is needed legitimately (for example in a docstring example), reword it; do not weaken this test.
"""

from __future__ import annotations

import re
from pathlib import Path

AMBER = Path(__file__).resolve().parent.parent / "amber"

BANNED = re.compile(
    r"schneider|eaton|siemens|masterpact|magnum|digitrip|micrologic"       # real vendors / product lines
    r"|542000|542,000|385000|\b44w\b|ACT-ELEC"                              # numbers/ids from the old built-in data
    r"|600000\.0|18240|\b1420\b|\b1180\b|BID-UNKNOWN",                      # fake defaults and fake telemetry
    re.IGNORECASE,
)


def test_no_banned_literals_in_python_source():
    offenders = []
    for path in AMBER.rglob("*.py"):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if BANNED.search(line):
                offenders.append(f"{path.relative_to(AMBER.parent)}:{lineno}: {line.strip()[:100]}")
    assert not offenders, "Hardcoded project facts found:\n" + "\n".join(offenders)


def test_specialists_do_not_define_builtin_data_tables():
    for name in ("spec_inspector", "bid_analyst", "schedule_forecaster", "submittal_tracker"):
        text = (AMBER / "specialists" / f"{name}.py").read_text(encoding="utf-8")
        for table in ("CSI_SPEC_26_24_19_CLAUSES", "VENDOR_CUT_SHEETS", "BENCHMARK_PROPOSALS",
                      "BENCHMARK_VENDOR_LEAD_TIMES", "DEFAULT_PROJECT_ALPHA_SUBMITTALS"):
            assert table not in text, f"{name}.py still defines {table}"
