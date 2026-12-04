"""Data linter (Execution_Plan 3.3): the sample projects pass, and each kind of damage is caught."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from amber.data.lint import all_project_ids, lint_by_id, lint_project
from amber.data.project_store import ProjectContext

ROOT = Path(__file__).resolve().parents[1]
ALPHA = ProjectContext.load("project-alpha")


@pytest.mark.parametrize("project_id", all_project_ids(ROOT / "data" / "projects"))
def test_every_project_in_data_projects_lints_clean(project_id):
    errors = [i for i in lint_by_id(project_id) if i.level == "ERROR"]
    assert errors == [], "\n".join(str(e) for e in errors)


def test_the_command_line_tool_exits_zero_on_alpha_and_prints_a_summary():
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "lint_project_data.py"), "project-alpha"], capture_output=True, text=True, cwd=ROOT)
    assert run.returncode == 0 and "project-alpha: 0 error(s)" in run.stdout


# ------------------------------------------------------------------------------------------------ damage is caught
@pytest.fixture()
def copy(tmp_path, monkeypatch):
    shutil.copytree(ALPHA.root, tmp_path / "project-alpha")
    monkeypatch.setenv("AMBER_PROJECTS_DIR", str(tmp_path))

    def edit(rel, fn):
        p = tmp_path / "project-alpha" / rel
        data = json.loads(p.read_text(encoding="utf-8"))
        fn(data)
        p.write_text(json.dumps(data), encoding="utf-8")

    def errors():
        return [str(i) for i in lint_project(ProjectContext.load("project-alpha")) if i.level == "ERROR"]

    return edit, errors


BIDS = "bids/bids_26_24_19_switchgear.json"
SPEC = "specs/spec_26_24_19_switchgear.json"


def test_a_changed_price_that_no_longer_matches_its_quote_is_an_error(copy):
    edit, errors = copy
    edit(BIDS, lambda d: d["bids"][0]["base_equipment_price_usd"].update(value=999999.0))
    assert any("base_equipment_price_usd" in e and "does not appear in its own quote" in e for e in errors())


def test_a_quote_that_is_not_on_the_cited_page_is_an_error(copy):
    edit, errors = copy
    edit(BIDS, lambda d: d["bids"][1]["freight_terms"]["source"].update(page=9))
    assert any("freight_terms" in e and "page 9" in e for e in errors())


def test_an_altered_page_text_breaks_every_quote_that_pointed_at_it(copy):
    edit, errors = copy
    edit(BIDS, lambda d: d["bids"][0]["proposal_pages"][0].update(text="Nothing useful here."))
    assert len([e for e in errors() if "not a verbatim part" in e]) >= 3


def test_a_spec_quote_that_is_not_in_its_paragraph_is_an_error(copy):
    edit, errors = copy
    edit(SPEC, lambda d: d["requirements"][0].update(quote="Nominal system voltage shall be 600 V."))
    assert any("REQ-VOLT" in e and "not a verbatim part" in e for e in errors())


def test_a_spec_requirement_on_the_wrong_page_is_an_error(copy):
    edit, errors = copy
    edit(SPEC, lambda d: d["requirements"][0].update(page_number=40))
    assert any("REQ-VOLT" in e and "page 40" in e for e in errors())


def test_an_empty_hash_is_an_error(copy):
    edit, errors = copy
    edit(BIDS, lambda d: d["bids"][0].update(snippet_hash=""))
    assert any("empty hash" in e for e in errors())


def test_duplicate_ids_are_errors(copy):
    edit, errors = copy
    edit("submittals/submittal_log.json", lambda d: d["submittals"][1].update(submittal_id=d["submittals"][0]["submittal_id"]))
    assert any("duplicate submittal_id" in e for e in errors())


def test_a_mailbox_event_about_a_submittal_that_does_not_exist_is_an_error(copy):
    edit, errors = copy
    edit("mailbox/mailbox.json", lambda d: d["simulated_future_events"][1]["payload"].update(message_body="Package SUB-99-999 is ready."))
    assert any("SUB-99-999" in e for e in errors())


def test_a_schedule_link_to_a_missing_activity_is_an_error(copy):
    edit, errors = copy
    edit("schedule/master_cpm_schedule.json", lambda d: d["activities"][0]["successors"].append("ACT-999"))
    assert any("ACT-999" in e for e in errors())


def test_a_package_pointing_at_a_missing_document_is_an_error(copy):
    edit, errors = copy
    edit("project.json", lambda d: d["packages"][0].update(bid_doc_id="DOC-NOPE"))
    assert any("DOC-NOPE" in e for e in errors())
