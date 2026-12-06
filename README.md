# Amber Computer

An AI agent for a general contractor's project engineer. You give it a job in plain English, such as *"Get the 480 V switchgear package ordered by 2027-03-15 within budget $425k"*. It reads the project's specifications, bids, schedule, submittal log and mailbox, does the work step by step, and **stops to ask a person before anything that cannot be undone** (issuing a purchase order, sending an e-mail to a vendor).

Built for the Kaya Grand Challenge, Track 01. **Challenge declared: 1.2 "The Conductor".**

- **Every answer carries its sources.** Each number and requirement points to a document, a page and the exact words, and the page is opened with those words highlighted. Every quote is re-checked against the document before it is shown.
- **Every answer carries a confidence score**, worked out from what the step did (see [How it works](#how-it-works)). Below 0.75 the agent asks a person instead of deciding.
- **It never invents.** A vendor, product or package that is not in the project data is reported as missing and the job stops with a question.
- **Every action is logged and the job can be resumed.** The job record lives in a database; killing the process mid-job and restarting it finishes the job with exactly one purchase order.
- **Works with or without a model.** With a Gemini key it plans and reads proposals with a model; with no key it runs a deterministic planner and reads structured data. Both are scored below.
- **An MCP server**, so any AI client can use the same tools and the same safeguards.

---

## Quickstart

You need Python 3.11 or newer. No model key is needed to try it.

**Windows (PowerShell)**
```powershell
.\scripts\run.ps1
```

**Mac / Linux**
```bash
bash scripts/run.sh
```

The script creates `.venv`, installs the pinned requirements, copies `.env.example` to `.env` (it contains no key) and starts the workstation. Open **http://localhost:8000**.

Doing it by hand is the same three steps:
```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py                                       # optional first: copy .env.example to .env and add GEMINI_API_KEY
```

**Docker** (optional; the files are included but we have not built the image ourselves yet, so use the scripts above if it gives you trouble. The database, approval secret and LLM cache are kept in `/app/data/state`, so jobs survive restarts; `PORT` is read automatically for cloud hosts such as Railway):
```bash
docker compose up --build
```

To use a live model, put `GEMINI_API_KEY=...` in `.env`, then list the models your key can use with `python -m amber.llm.list_models` and set `AMBER_PLANNER_MODEL` and `AMBER_WORKER_MODEL` in `.env`. Model names are never hard-coded. See [.env.example](.env.example) for every setting.

## Demo prompts

In the workstation, pick a project at the top and press one of its example requests (they are the buttons under the request box). Or type your own.

| Project | Request | What happens |
|---|---|---|
| Alpha, 480 V switchgear | *Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k* | Reads the spec and three bids, drops the bid that fails the specification, levels the rest to the same scope and freight, forecasts delivery against the schedule, picks a vendor, and **stops at an approval card** for the purchase order. |
| Alpha | *Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk* | Finds the late submittals, drafts one e-mail per vendor, stops for approval, then reads replies as simulated days pass. |
| Alpha | *Draft and send an RFI to the Engineer of Record about the seismic gap in the Brightline Energy bid* | Needs a model (see Limits). Drafts the RFI quoting the spec, stops for approval. |
| Alpha | *Which bids mention prepaid freight?* | A question no template was written for. Searches every document (specification, bids, submittal log, schedule, mailbox) and quotes the lines it found, with page and place. Works without a model. Words that appear in no document are listed as not found. |
| Alpha | *Order the generator package by next Friday* | The project has no generator package, so the agent says so and asks a person. Nothing is invented. |
| Beta, data hall chillers | *Order the chiller package for Project Beta by 2027-06-01 within $1.2m* | Same agent on a second, different project, with no project-specific code. |

Then: open the card, click any source chip to see the quoted words highlighted in the document, type your name, and press **Approve**. Open the other tabs (bids, spec compliance, schedule, submittals, audit) to see the work behind the answer. Use the day buttons to move the project clock forward and watch vendor e-mails arrive and change the plan.

## How it works

```mermaid
flowchart LR
    U["Plain-English job<br/>(workstation, REST or MCP)"] --> C["Conductor loop<br/>plan, check, run a step, check, next"]
    C --> P["Planner<br/>model, or built-in templates"]
    C --> T["Tools (26)<br/>read, draft, act"]
    T --> S["Specialists<br/>spec, bids, schedule, submittals"]
    T --> A["Actions<br/>outbox, PO register, log edits"]
    C --> DB[("SQLite job record<br/>steps, outputs, approvals,<br/>audit log, model calls")]
    A -->|"irreversible"| H{{"Person approves<br/>or answers a question"}}
    H --> A
```

- **The loop.** The conductor plans the job, checks the plan, then runs one step at a time and checks each result. A step can retry, re-plan after an event (a vendor slips a delivery, a price changes, the approver is out of office), wait for a person, or stop with a question.
- **Safety tiers.** Tier 1 reads. Tier 2 changes things inside Amber and can be undone (drafts, log edits). Tier 3 cannot be undone (send e-mail, send RFI, issue purchase order) and **only runs after a person approves it**. A model's output can never approve anything.
- **Approval.** The card shows what will happen, to whom, the amount against budget, the effect on the schedule, the alternatives rejected and the sources. The approval is bound to that exact content: if anything changes first (a new price), the old approval is invalidated and a new card is issued. Cards expire after 24 hours. Over MCP, an assistant can read the card but must be given a short code that only the workstation shows to the person, and the approval locks after five wrong codes.
- **Disagreement.** The model reads each proposal and a second, deterministic read of the data files checks it. If they disagree (for example a priced option), the agent raises an escalation instead of choosing.
- **Done means done.** Before a job is reported as completed, Amber checks that the outside-world action the request asked for (order, e-mail, RFI) actually happened. A plan that leaves it out is sent back to the planner, then to a built-in template, then to a person. If a job still ends without it, it is marked failed with a plain "Not done" line, never "completed". A person's "no" at an approval card counts as a decision, not a gap. A request that does not ask for an order or e-mail ("when should we order?", "which submittals are late?") never reaches an approval card.
- **Jobs it was not built for.** The planner can combine any of the 26 tools, and `search_documents` lets it answer questions from every document type with quotes. What it cannot do is use a tool it does not have: a job that needs one (for example editing a real scheduling system) ends with a question to a person, not a guess.
- **Persistence.** Every step, model call and action is written to the database as it happens. Actions use idempotency keys, so a restart cannot send the same e-mail or issue the same order twice.
- **Prompt injection.** Text from e-mails and documents is treated as data. Instructions hidden in a vendor e-mail are quarantined, logged and ignored.
- **Confidence** = 0.40 grounding (verified citations ÷ citations) + 0.30 consensus (independent checks that agree) + 0.20 verification (required values found ÷ required values) − 0.10 penalty (scope gaps, unstated values). The counts behind each part are stored with the step.

## MCP

Amber has an MCP server over stdio, over SSE (`http://localhost:8000/mcp/sse`), and over Streamable HTTP (`http://localhost:8000/mcp/http`) while `python main.py` runs. Click **Connect MCP** in the workstation header to copy live endpoints or verify tools directly in the browser.

**Claude Desktop (stdio).** Add this to `claude_desktop_config.json`, with `cwd` set to your clone and `command` set to the Python that has the requirements installed (`.venv\Scripts\python.exe` on Windows, `.venv/bin/python` on Mac/Linux):
```json
{
  "mcpServers": {
    "amber-computer": {
      "command": "python",
      "args": ["main.py", "--mcp-stdio"],
      "cwd": "<path-to-your-clone>"
    }
  }
}
```

**Tools.** The assistant-facing tools (the same service the workstation uses):

| Tool | What it does |
|---|---|
| `amber_list_tools` | Lists all 26 agent tools with their safety tier |
| `amber_plan_job` | Plans a job from plain English |
| `amber_execute_step` | Runs the next step |
| `amber_get_job_status` | The plan, each step's result, artifacts and the log |
| `amber_get_approval_card` | Reads the card of the action waiting for a person (never contains the approval code) |
| `amber_approve_action` | Records a person's decision; needs the code the person reads in the workstation |
| `amber_list_escalations`, `amber_answer_escalation` | The questions Amber asked, and the answer |
| `amber_audit_spec`, `amber_level_bids`, `amber_forecast_schedule`, `amber_track_submittals` | Direct calls to the four specialists |
| `amber_advance_simulation` | Moves the project clock forward |

Six older read-only analysis tools are also exposed (`parse_spec_section`, `evaluate_spec_compliance`, `level_vendor_bids`, `calculate_schedule_slack`, `query_submittal_log`, `advance_simulation_clock`). Resources: `amber://jobs/{job_id}`, `amber://audit_log/{job_id}`, `amber://submittals`, `amber://bids`, `amber://spec/262419`, `amber://project-alpha/specs/26-24-19`, `amber://project-alpha/submittals/register`, `amber://system/state`.

**The 26 agent tools by tier** (what `amber_list_tools` returns): *Tier 1, read and analyse:* `search_documents`, `find_package`, `read_spec`, `read_bids`, `read_submittal_log`, `read_schedule`, `read_mailbox`, `spec_audit`, `level_bids`, `forecast_schedule`, `track_submittals`, `select_vendor`, `match_vendor_replies`, `assess_submittal_risk`, `ask_human`, `report`. *Tier 2, reversible:* `update_submittal_log`, `record_vendor_update`, `draft_email`, `draft_chase_emails`, `draft_po`, `draft_rfi`, `create_followup_task`. *Tier 3, needs a person:* `send_email`, `send_rfi`, `create_po`.

**Try it with a real MCP client.** [scripts/mcp_client_demo.py](scripts/mcp_client_demo.py) uses the official `mcp` Python client to plan a job, run it to the approval card, show that approving without the code is refused, and approve with it:
```bash
python scripts/mcp_client_demo.py --offline                                                       # starts its own server over stdio
python scripts/mcp_client_demo.py --transport sse --url http://localhost:8000/mcp/sse --project project-beta
python scripts/mcp_client_demo.py --transport streamable-http --url http://localhost:8000/mcp/http --project project-beta
```
Saved runs: [stdio, Alpha](eval/results/mcp_demo_transcript_stdio.txt) and [SSE, Beta](eval/results/mcp_demo_transcript_sse_beta.txt).

## Models, cost and speed

Model names are set in `.env`, not in code. Runs used the Gemini API's free tier, so **billed cost is $0**; the "list price" column is what the same tokens cost at Google's public paid-tier prices (read 2026-12-03, kept with their source in `amber/llm/pricing.py`: `gemini-3.8-flash` $0.75 in / $3.75 out per million tokens until 2026-12-31, `gemini-3.5-flash-lite` $0.30 / $2.50).

| Mode | Models | Per job (measured) |
|---|---|---|
| No model | none | about 2 s, $0, no tokens |
| Live, small model only | planner and workers: `gemini-3.5-flash-lite` | Chase job: 3 model calls, about 38,000 tokens in and 2,200 out, about 14 s, $0.017 at list price. Chiller buyout (Beta): 11 calls, about 57,000 in and 11,700 out, about 62 s, $0.046. A request for a package that does not exist: 1 call, about 16,000 in, about 2.4 s, $0.005. |
| Live, recommended | planner: `gemini-3.8-flash`, workers: `gemini-3.5-flash-lite` | 14 scenarios in 174 s on a run that re-used earlier answers for most calls; the fresh calls in it cost $0.149 at list price. A clean figure for this setup without the answer cache is pending (see Limits). |

Every job's model, tokens, latency and cost per call are stored with the job and shown in the workstation footer and in the job report. Numbers come from the files in [eval/results/](eval/results/README.md), measured on 2026-12-05 and 2026-12-06.

## Data

**All project data is synthetic sample data that we wrote ourselves:** two fictional projects with fictional vendors, people, prices and e-mails. Only the structure and the ranges are grounded in public sources.

- **Project Alpha**, 480 V low-voltage switchgear for a data center: three bids, specification, 15-row submittal log, 15-activity schedule, mailbox with timed events.
- **Project Beta**, two 500-ton water-cooled chillers: written from scratch to break the agent differently (one bid fails efficiency, one excludes witness testing, one is compliant but late). Its efficiency limits and its lead-time and price ranges are set against published sources.

Which parts are public, which are invented, the sources with the date each was read, and their limits are in [Alpha DATA_SOURCES.md](data/projects/project-alpha/DATA_SOURCES.md) and [Beta DATA_SOURCES.md](data/projects/project-beta/DATA_SOURCES.md). The agent has not been tested on real customer documents.

## Evaluation

`python scripts/eval.py` runs 14 scenarios over both projects through the same service the workstation and MCP use, on a fresh database each time, and compares the result with answers written by hand in [eval/scenarios.yaml](eval/scenarios.yaml): the winner, who is disqualified and why, the adjusted totals, which submittals are late or at risk, escalations, approvals re-issued after an event, a real process kill and restart (exactly one purchase order), tool failures, and a prompt-injection e-mail. It also checks that every citation is verified and that no action ran twice.

| Run | Scenarios passed | Citations verified | Duplicate actions |
|---|---|---|---|
| No model (`--mode deterministic`) | 14 / 14 | 1798 / 1798 | 0 |
| Live, planner `gemini-3.8-flash` + workers `gemini-3.5-flash-lite` (answer cache on) | 14 / 14 | 1930 / 1930 | 0 |
| Live, `gemini-3.5-flash-lite` only, cache off (two runs) | 7 / 14 and 8 / 14 | 1567 / 1567 and 1759 / 1759 | 0 and 0 |
| Live, cache off, primary model out of free quota (fell back to the small model) | 9 / 14 | 1722 / 1722 | 0 |

The failing rows are kept on purpose. In every one, the small model misreads one priced option in Alpha's proposals, the cross-check disagrees with the data, and **the agent escalates to a person instead of ordering** (no purchase order is issued where one was expected; no wrong order was issued in any run). Details and files: [eval/results/README.md](eval/results/README.md).

## Limits and honest notes

- **Actions are simulated.** E-mails go to an outbox and purchase orders to a PO register inside Amber. Nothing is sent to a real vendor or system. The project clock is virtual and moves only when you press a day button or an event fires.
- **No login.** The approver's name is typed in. The approval protections (bound to the content, expiry, code over MCP) are real; who is sitting at the screen is not checked.
- **Prompt-injection detection is a set of patterns** and can be evaded. The protection that matters is structural: no model output can approve an action.
- **The free Gemini tier is the weak point for live runs.** The primary model has a daily request cap; when it runs out the agent falls back to a small model, which on Alpha misses a priced option and so stops to ask a person (see Evaluation). Live runs for the demo use the answer cache or a paid key.
- **A weak planning model can leave out a step.** One earlier live run ended "completed" with no order placed, because its plan omitted the purchase step. This is now caught (see *Done means done*): the plan is rejected before it runs, and a job that still misses the action is marked failed. We have not yet re-run a weak model live to see how often this fires.
- **Text and data only.** Amber reads documents, e-mails, the submittal log and the schedule. Speech, site photos and video are not supported yet; they are the next step. The document search matches words (with a short list of synonyms), not meaning.
- **RFI jobs need a model.** Without one the agent says it cannot plan them.
- **Synthetic data.** Results on real documents are untested. Beta's public sources are context for orders of magnitude only (see its `DATA_SOURCES.md`).
- **One job per project at a time** on one database.
- **The test suite is slow** (about 8 minutes) because most tests run whole jobs.

## Tests

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium     # for the browser tests (they skip without it)
python -m pytest -m "not slow" -q          # 832 tests, about 10 minutes (whole jobs, both projects)
python -m pytest -m slow -q                # 17 tests, about 1 minute 15 s: real kill-and-restart of the server process
python scripts/eval.py --mode deterministic   # the 14-scenario scorecard, no model needed
python scripts/qa/ui_smoke.py              # browser check of both projects (needs playwright, see scripts/qa/README.md)
```

Everything runs without a model or network; model behaviour is tested with recorded and faked responses.

## Team

Built by the team entered on our Devpost submission for the Kaya Grand Challenge, Track 01.
