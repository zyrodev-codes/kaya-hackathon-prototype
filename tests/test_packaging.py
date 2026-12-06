"""Packaging checks: pinned versions, a sane Docker setup, no leftover internal branding, a tidy tests folder."""

from __future__ import annotations

import re
import subprocess
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def entries(lines) -> list[tuple[str, str, str | None]]:
    """(name, exact version, environment marker or None) for each requirement line."""
    out = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("#", "-r")):
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)(?:\[[^\]]+\])?==([0-9][^\s;]*)\s*(?:;\s*(.+))?", line)
        assert m, f"not an exact pin: {line!r}"
        out.append((m.group(1).lower().replace("_", "-"), m.group(2), m.group(3).replace('"', "'") if m.group(3) else None))
    return out


def pins(path: Path) -> dict[str, str]:
    """Pins that apply to the Python running the tests (a line with a marker counts only when the marker is true here)."""
    from packaging.markers import Marker

    return {name: version for name, version, marker in entries(path.read_text(encoding="utf-8").splitlines())
            if marker is None or Marker(marker).evaluate()}


def test_runtime_requirements_are_exact_pins():
    found = pins(ROOT / "requirements.txt")
    assert {"fastapi", "uvicorn", "mcp", "pydantic", "networkx", "httpx", "pyyaml", "python-dotenv"} <= set(found)


def test_dev_requirements_pull_in_runtime_and_pin_the_test_tools():
    text = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert re.search(r"^-r requirements\.txt$", text, re.M)
    assert {"pytest", "pytest-asyncio", "pytest-timeout"} <= set(pins(ROOT / "requirements-dev.txt"))


def test_pyproject_agrees_with_the_requirement_files():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime_lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    dev_lines = [l for l in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines() if not l.strip().startswith("-r")]
    assert sorted(entries(project["project"]["dependencies"])) == sorted(entries(runtime_lines))
    assert sorted(entries(project["project"]["optional-dependencies"]["test"])) == sorted(entries(dev_lines))
    assert project["project"]["requires-python"] == ">=3.11"


def test_networkx_pin_follows_the_python_it_supports():
    by_marker = {marker: (name, version) for name, version, marker in entries((ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()) if name == "networkx"}
    assert len(by_marker) == 2, "networkx 3.7 needs Python 3.12 or newer, so Python 3.11 gets the last release that supports it"


def test_the_environment_running_these_tests_has_the_pinned_versions():
    wrong = {}
    for name, version in {**pins(ROOT / "requirements.txt"), **pins(ROOT / "requirements-dev.txt")}.items():
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            have = None
        if have != version:
            wrong[name] = (version, have)
    assert not wrong, f"installed versions differ from the pins (pinned, installed): {wrong}"


# ---- Docker ------------------------------------------------------------------------------------------------------

DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def test_dockerfile_pins_its_images_and_runs_unprivileged():
    for image in re.findall(r"^FROM\s+(\S+)", DOCKERFILE, re.M) + re.findall(r"--from=(\S+)", DOCKERFILE):
        if image in ("builder", "runner"):
            continue
        assert not image.endswith(":latest") and ":" in image, f"image not pinned: {image}"
    assert re.search(r"^USER amber", DOCKERFILE, re.M)


def test_dockerfile_ships_the_project_data_and_keeps_the_database_in_a_volume():
    assert re.search(r"^COPY .*data/projects/ /app/data/projects/", DOCKERFILE, re.M)
    assert not re.search(r"^VOLUME\b", DOCKERFILE, re.M), "Dockerfile must not declare VOLUME (disallowed by Railway; compose/PaaS mount volumes externally)"
    m = re.search(r"-\s*\S+:(/\S+)\s*$", COMPOSE, re.M)
    assert m, "compose mounts a persistent volume for runtime state"
    volume = m.group(1)
    db_path = re.search(r"AMBER_DB_PATH=(\S+)", DOCKERFILE).group(1)
    assert db_path.startswith(volume + "/"), "the database sits inside the mounted state dir, so the approval secret next to it persists too"
    assert re.search(rf"AMBER_DB_PATH:\s*{re.escape(db_path)}", COMPOSE)


def test_compose_uses_no_obsolete_version_and_an_optional_dot_env():
    assert not re.search(r"^version\s*:", COMPOSE, re.M)
    assert ".env.example" not in COMPOSE
    assert re.search(r"path:\s*\.env\s*\n\s*required:\s*false", COMPOSE)


def test_dockerignore_keeps_secrets_and_databases_out_of_the_image():
    text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for needle in (".env", "*.db", "data/.amber_secret", "data/llm_cache"):
        assert needle in text.splitlines()


# ---- Tidy repository ---------------------------------------------------------------------------------------------

def visible_files() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    return [f for f in out.splitlines() if (ROOT / f).is_file()]


def test_no_internal_branding_in_files_that_would_be_committed():
    # .gitignore is the owner's own file and is left as written
    bad = []
    for rel in visible_files():
        if rel in (".gitignore", "tests/test_packaging.py", "tests/test_readme.py") or Path(rel).suffix.lower() in (".png", ".jpg", ".db", ".ico"):
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if re.search(r"zyrodev|cto directive|\bcto\b|devin for construction", text, re.I):
            bad.append(rel)
    assert not bad, f"internal branding left in: {bad}"


def test_tests_folder_holds_only_test_modules_and_named_helpers():
    helpers = {"__init__.py", "conftest.py", "alpha_data.py", "flow_helpers.py", "llm_fakes.py", "project_oracle.py"}
    stray = [p.name for p in (ROOT / "tests").iterdir() if p.is_file() and not p.name.startswith("test_") and p.name not in helpers]
    assert not stray, f"scripts do not belong in tests/ (move them to scripts/qa): {stray}"


def test_qa_scripts_are_not_collected_as_tests():
    collected = subprocess.run(["python", "-m", "pytest", "--collect-only", "-q", "--co", "-p", "no:cacheprovider", "tests/test_packaging.py"],
                               cwd=ROOT, capture_output=True, text=True).stdout
    assert "scripts/qa" not in collected
    assert not list((ROOT / "scripts" / "qa").glob("test_*.py"))
