"""Telemetry must be measured or absent, never invented (Execution_Plan 1.3)."""

from __future__ import annotations

import pytest

from amber.core.service import get_amber_service
from tests.alpha_data import PKG


@pytest.fixture()
def job():
    service = get_amber_service()
    created = service.create_job(
        prompt=f"Get the 480 V switchgear package ordered by {PKG['target_order_date']} within budget ${PKG['budget_usd']:,.0f}.",
        project_id="project-alpha",
    )
    service.execute_job(created["job_id"], auto_approve_tier3=False)
    return service, created["job_id"]


def test_step_durations_are_measured_and_non_negative(job):
    service, job_id = job
    steps = service.get_job(job_id)["steps"]
    done = [s for s in steps if s["status"] == "COMPLETED"]
    assert len(done) >= 4
    for step in done:
        assert step["duration_ms"] is not None and step["duration_ms"] >= 0
    # a step parked at the human gate has not run, so it carries no duration
    waiting = [s for s in steps if s["status"] == "WAITING_APPROVAL"]
    assert waiting and all(s["duration_ms"] is None for s in waiting)
    # distinct measured values, not one constant copied onto every step
    assert len({round(s["duration_ms"], 3) for s in done}) > 1


def test_deterministic_specialists_report_zero_tokens_and_zero_cost_not_made_up_numbers(job):
    service, job_id = job
    status = service.get_job(job_id)
    assert status["total_tokens_consumed"] == 0
    assert status["total_cost_usd"] == 0.0


def test_unrun_steps_have_no_fabricated_confidence_or_duration():
    service = get_amber_service()
    created = service.create_job(prompt="Get the 480 V switchgear package ordered by 2027-02-15.", project_id="project-alpha")
    for step in service.get_job(created["job_id"])["steps"]:
        assert step["status"] == "PENDING"
        assert step["duration_ms"] is None
        assert step["confidence_score"] is None
