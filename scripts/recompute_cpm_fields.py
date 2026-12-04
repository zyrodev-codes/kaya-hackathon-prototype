"""Rewrite the derived fields of a project's schedule (early/late dates, total float, is_critical) from the CPM engine.

    python scripts/recompute_cpm_fields.py project-alpha

The durations and links are the data; the dates and floats are calculated, so they are never typed by hand.
`python scripts/lint_project_data.py <project>` fails when the stored values and the engine disagree.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from amber.core.cpm_engine import CPMEngine  # noqa: E402
from amber.data.project_store import ProjectContext  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    project = ProjectContext.load(sys.argv[1])
    entry = project.schedule_doc_entry()
    path = project.root / entry["path"] if hasattr(project, "root") else None
    raw = path.read_text(encoding="utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    data = json.loads(raw)
    engine = CPMEngine()
    engine.load_schedule_data(data)
    solved = engine.solve()
    for a in data["activities"]:
        c = solved.activities[a["activity_id"]]
        a.update(early_start=c.early_start_date, early_finish=c.early_finish_date, late_start=c.late_start_date, late_finish=c.late_finish_date,
                 total_float=c.total_float_days, is_critical=c.is_critical)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text.replace("\n", newline) if newline != "\n" else text, encoding="utf-8", newline="")
    print(f"{path}: rewrote {len(data['activities'])} activities; critical path {' > '.join(solved.critical_path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
