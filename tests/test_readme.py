"""The README must stay true: links resolve in a fresh clone, commands exist, and cited metrics match result files."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def repo_files() -> set[str]:
    """Files a fresh clone would have: tracked, or untracked but not ignored."""
    try:
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    return {line.strip() for line in out.splitlines() if (ROOT / line.strip()).exists()}


def test_every_relative_link_points_at_a_file_a_fresh_clone_has():
    present = repo_files()
    broken = []
    for target in re.findall(r"\]\(([^)\s]+)\)", README):
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path = target.split("#")[0]
        if path not in present:
            broken.append(path)
    assert not broken, f"README links to files that are missing or git-ignored: {broken}"


def test_files_named_in_code_blocks_exist_too():
    present = repo_files()
    named = {m.replace("\\", "/") for m in re.findall(r"\b((?:scripts|eval)[\\/][\w./\\-]*\.(?:py|sh|ps1|yaml|md))", README)}
    missing = sorted(n for n in named if n not in present)
    assert named and not missing, f"README mentions scripts that do not exist: {missing}"


def test_no_machine_specific_paths_or_old_claims():
    assert not re.search(r"[a-zA-Z]:\\+(Users|kaya)", README), "absolute paths"
    for phrase in ("Production-Ready", "Security Certified", "FastMCP 2.0", "113/113", "Zyrodev", "Devin for Construction"):
        assert phrase.lower() not in README.lower(), phrase


def test_readme_keeps_core_sections_mcp_endpoints_and_grounded_metrics():
    assert "## Run Locally" in README
    assert "## Connect to MCP" in README
    assert "/mcp/http" in README and "/mcp/sse" in README and "--mcp-stdio" in README
    recorded = (ROOT / "eval/results/2026-12-05_llm_recorded.md").read_text(encoding="utf-8")
    verified = re.search(r"Verified Citations:\*\* (\d+)/(\d+)", recorded)
    assert f"{verified.group(1)}/{verified.group(2)}" in README
    det = json.loads((ROOT / "eval/results/2026-12-05_deterministic.json").read_text(encoding="utf-8"))["summary"]
    assert f"{det['scenarios_passed']}/{det['scenarios_total']}" in README
    assert "gemini-3.8-flash" in README and "gemini-3.5-flash-lite" in README
