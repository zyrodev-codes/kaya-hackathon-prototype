"""Smoke tests for the evaluation harness."""

from __future__ import annotations

from pathlib import Path

from scripts.eval import render_markdown, run_eval


def test_eval_harness_smoke_two_scenarios_across_alpha_and_beta(tmp_path):
    card = run_eval(
        mode="deterministic",
        cache="off",
        only_ids=["s01_alpha_buyout", "s11_beta_buyout"],
        out_dir=tmp_path,
        write_files=True,
    )
    summary = card["summary"]
    assert summary["scenarios_total"] == 2
    assert summary["scenarios_passed"] == 2, card["scenarios"]
    assert summary["accuracy_pct"] == 100.0
    assert summary["verified_citation_pct"] == 100.0
    assert summary["duplicate_actions"] == 0

    md_files = list(tmp_path.glob("*_deterministic.md"))
    json_files = list(tmp_path.glob("*_deterministic.json"))
    assert len(md_files) == 1 and len(json_files) == 1
    assert "Boreal Chiller Works" in render_markdown(card) or "s11_beta_buyout" in md_files[0].read_text(encoding="utf-8")
