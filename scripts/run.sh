#!/usr/bin/env bash
# One command start for Mac and Linux:  ./scripts/run.sh   (extra arguments go to main.py, e.g. ./scripts/run.sh --port 8080)
# Creates .venv, installs the pinned requirements, creates .env from .env.example if missing, then starts Amber at http://localhost:8000
# Set AMBER_SETUP_ONLY=1 to install and stop without starting the server.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

find_python() {
  for candidate in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$candidate"; return 0
    fi
  done
  return 1
}

if [ ! -x .venv/bin/python ]; then
  PY="$(find_python)" || { echo "Amber needs Python 3.11 or newer. Install it from python.org and run this again." >&2; exit 1; }
  echo "Creating .venv with $("$PY" --version)"
  "$PY" -m venv .venv
fi

STAMP=".venv/.requirements.sha"
NOW="$( (sha256sum requirements.txt 2>/dev/null || shasum -a 256 requirements.txt) | cut -d' ' -f1)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$NOW" ]; then
  echo "Installing the pinned requirements"
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
  echo "$NOW" > "$STAMP"
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example. It has no key in it, so Amber runs without a model. Add GEMINI_API_KEY there to use one."
fi

if [ "${AMBER_SETUP_ONLY:-0}" = "1" ]; then
  echo "Setup finished (AMBER_SETUP_ONLY=1, not starting the server)."
  exit 0
fi

echo "Starting Amber (open http://localhost:8000 unless you passed --port; Ctrl+C to stop)"
exec .venv/bin/python main.py "$@"
