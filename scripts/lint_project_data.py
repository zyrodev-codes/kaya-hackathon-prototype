"""Check that a project's data is consistent and quotable.

    python scripts/lint_project_data.py project-alpha        # one project
    python scripts/lint_project_data.py --all                # every project in data/projects/

Exit code 0 = no errors (warnings are printed but do not fail), 1 = errors found.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from amber.data.lint import all_project_ids, lint_by_id  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project_id", nargs="?", help="project folder name under data/projects/")
    parser.add_argument("--all", action="store_true", help="lint every project")
    parser.add_argument("--projects-dir", help="override the projects folder (default data/projects or AMBER_PROJECTS_DIR)")
    args = parser.parse_args()
    ids = all_project_ids(Path(args.projects_dir) if args.projects_dir else None) if args.all else [args.project_id]
    if not ids or ids == [None]:
        parser.error("give a project id or --all")
    failed = False
    for pid in ids:
        issues = lint_by_id(pid, args.projects_dir)
        errors = [i for i in issues if i.level == "ERROR"]
        print(f"{pid}: {len(errors)} error(s), {len(issues) - len(errors)} warning(s)")
        for issue in issues:
            print("  " + str(issue))
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
