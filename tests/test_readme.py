"""The README must stay true: links resolve in a fresh clone, tool lists and numbers match the code and the result files."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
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
    named = {m.replace("\\", "/") for m in re.findall(r"\b((?:scripts|eval)[\\/][\w./\\-]*\.(?:py|sh|ps1|yaml))", README)}
    missing = sorted(n for n in named if n not in present)
    assert named and not missing, f"README mentions scripts that do not exist: {missing}"


def test_no_machine_specific_paths_or_old_claims():
    assert not re.search(r"[a-zA-Z]:\\+(Users|kaya)", README), "absolute paths"
    for phrase in ("Production-Ready", "Security Certified", "FastMCP 2.0", "113/113", "Zyrodev", "Devin for Construction"):
        assert phrase.lower() not in README.lower(), phrase


def test_mcp_tool_table_matches_the_server():
    from amber.mcp.server import mcp_server

    served = {t.name for t in asyncio.run(mcp_server.list_tools())}
    mentioned = set(re.findall(r"`([a-z_]+)`", README))
    assert served <= mentioned, f"MCP tools missing from the README: {sorted(served - mentioned)}"
    invented = {m for m in mentioned if m.startswith("amber_") and m not in served}
    assert not invented, f"README names MCP tools that do not exist: {sorted(invented)}"


def test_agent_tool_list_matches_the_registry_and_its_tiers():
    from amber.mcp.server import amber_list_tools

    tools = (amber_list_tools().get("data") or {})["tools"] if "data" in amber_list_tools() else amber_list_tools()["tools"]
    assert f"all {len(tools)} agent tools" in README
    section = README.split("**The 26 agent tools by tier**")[1].split("**Try it")[0]
    for tier, marker in ((1, "*Tier 1"), (2, "*Tier 2"), (3, "*Tier 3")):
        chunk = section.split(marker)[1].split("*Tier")[0] if tier < 3 else section.split(marker)[1]
        listed = set(re.findall(r"`([a-z_]+)`", chunk))
        expected = {t["name"] for t in tools if t["tier"] == tier}
        assert listed == expected, f"tier {tier}: README {sorted(listed ^ expected)} differ from the registry"


def test_scorecard_numbers_match_the_result_files():
    det = json.loads((ROOT / "eval/results/2026-12-05_deterministic.json").read_text(encoding="utf-8"))["summary"]
    assert f"{det['scenarios_passed']} / {det['scenarios_total']}" in README and f"{det['citations_verified']} / {det['citations_total']}" in README
    quota = json.loads((ROOT / "eval/results/2026-12-05_llm_uncached_quota_limited.json").read_text(encoding="utf-8"))["summary"]
    assert f"{quota['scenarios_passed']} / {quota['scenarios_total']}" in README and f"{quota['citations_verified']} / {quota['citations_total']}" in README
    recorded = (ROOT / "eval/results/2026-12-05_llm_recorded.md").read_text(encoding="utf-8")
    verified = re.search(r"Verified Citations:\*\* (\d+)/(\d+)", recorded)
    assert f"{verified.group(1)} / {verified.group(2)}" in README
    list_cost = float(re.search(r"Cost \(billed / list\):\*\* \$0\.000000 / \$(0\.\d+)", recorded).group(1))
    assert f"${list_cost:.3f}" in README


def collected(marker: str) -> int:
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-m", marker], cwd=ROOT, capture_output=True, text=True).stdout
    m = re.search(r"(\d+)(?:/\d+)? tests? collected", out) or re.search(r"^(\d+) tests", out, re.M)
    assert m, out[-300:]
    return int(m.group(1))


@pytest.mark.timeout(180)
def test_test_counts_in_the_readme_are_the_real_counts():
    fast, slow = collected("not slow"), collected("slow")
    assert f"-m \"not slow\" -q          # {fast} tests" in README, f"README should say {fast} tests for the fast group"
    assert f"-m slow -q                # {slow} tests" in README, f"README should say {slow} tests for the slow group"
