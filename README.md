# Amber Computer

**Amber Computer** is a general-purpose construction project agent (Kaya Grand Challenge, Track 01). Given a plain-English request, it reads project specifications, vendor bids, CPM schedules, submittal logs, and simulated e-mail, executes work step by step, cites exact source lines, and **pauses for human approval before any irreversible action** (issuing a purchase order or sending an e-mail).

- **Live Demo:** [kaya-hackathon-prototype-production.up.railway.app](https://kaya-hackathon-prototype-production.up.railway.app/)
- **AI Models, Cost & Speed:**
  - **Live AI mode:** `gemini-3.8-flash` (planner + worker), averaging roughly **USD 0.01–0.04 per job** and **3–62 seconds** depending on task complexity (`14/14` evaluation scenarios passed with `1930/1930` verified citations — see [evaluation scorecard](eval/results/2026-12-05_llm_recorded.md)).
  - **Offline mode (no API key):** Built-in deterministic engine at **USD 0.00** cost and roughly **2 seconds per job** (`14/14` scenarios passed).
- **Sample Data:** Uses synthetic construction projects (`project-alpha` 480 V switchgear and `project-beta` water chillers). E-mails and purchase orders are recorded in Amber's internal outbox and PO register rather than sent to real external vendors.

---

## Run Locally

Requires Python 3.11+. No API key is needed to run in deterministic mode; copy `.env.example` to `.env` and add `GEMINI_API_KEY` for live LLM planning.

**One-command start**
```powershell
# Windows (PowerShell)
.\scripts\run.ps1
```
```bash
# Mac / Linux
bash scripts/run.sh
```

**Or manual 3-step start**
```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Open **http://localhost:8000** in your browser.

---

## Connect to MCP

Amber exposes **19 MCP tools** and **8 resources** over Streamable HTTP, SSE, and local `stdio` (or click **Connect MCP** in the workstation header to copy endpoints and test live tool discovery).

| Transport | Endpoint / Command |
|---|---|
| **Streamable HTTP** *(recommended)* | `https://kaya-hackathon-prototype-production.up.railway.app/mcp/http` *(local: `http://localhost:8000/mcp/http`)* |
| **HTTP + SSE** | `https://kaya-hackathon-prototype-production.up.railway.app/mcp/sse` *(local: `http://localhost:8000/mcp/sse`)* |
| **Local `stdio`** | `python main.py --mcp-stdio` |

**Cursor / VS Code / Remote MCP (`mcp.json`)**
```json
{
  "mcpServers": {
    "amber-computer": {
      "url": "https://kaya-hackathon-prototype-production.up.railway.app/mcp/http"
    }
  }
}
```

**Claude Desktop** *(remote SSE bridge — or replace with `"command": "python", "args": ["main.py", "--mcp-stdio"]` for local private state)*
```json
{
  "mcpServers": {
    "amber-computer": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://kaya-hackathon-prototype-production.up.railway.app/mcp/sse"]
    }
  }
}
```

**Python MCP Client Demo**
```bash
python scripts/mcp_client_demo.py --transport streamable-http --url http://localhost:8000/mcp/http
python scripts/mcp_client_demo.py --offline   # local stdio, no model key needed
```

> **Human Approval Gate over MCP:** External agents can plan jobs, run steps, and inspect approval cards over MCP, but issuing a PO or sending e-mail requires entering the 6-character code shown on the Workstation's Approval card.
