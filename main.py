"""Amber Computer — Devin for Construction Entrypoint Script.

Usage:
  python main.py                    # Starts FastAPI web server at http://localhost:8000
  python main.py --port 8080        # Starts server on custom port
  python main.py --mcp-stdio        # Starts FastMCP stdio server (for Claude Desktop / CLI)
  python main.py --benchmark        # Runs automated end-to-end benchmark scenarios
"""

import sys
from amber.cli import main

if __name__ == "__main__":
    main()
