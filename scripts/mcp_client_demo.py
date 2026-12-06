"""A small external agent talking to Amber over MCP, using the official `mcp` Python client.

It lists the tools, plans a job, runs it to the approval gate, prints the approval card, asks the PERSON for the human approval code, records the
decision and prints the result. The code is shown only in the Amber workstation (Approvals card); this script never sees it unless the person types it.

    python scripts/mcp_client_demo.py                                              # stdio: starts its own Amber MCP server (shares data/ with the workstation if it runs)
    python scripts/mcp_client_demo.py --transport sse --url http://localhost:8000/mcp/sse
    python scripts/mcp_client_demo.py --transport streamable-http --url http://localhost:8000/mcp/http
    python scripts/mcp_client_demo.py --offline                # no model, deterministic planner
    python scripts/mcp_client_demo.py --project project-beta --prompt "Order the chiller package for Project Beta by 2027-06-01 within $1.2m"

For an unattended run (tests, recording), `--code-from-workstation http://localhost:8000` reads the code from the workstation's approval card, standing in
for the person who would read it there. The decision is recorded as made through MCP either way.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
GATE_STATES = ("WAITING_FOR_APPROVAL", "WAITING_HUMAN", "COMPLETED", "FAILED")


class Out:
    """Prints and keeps a transcript."""

    def __init__(self, path: Optional[str]):
        self.lines: List[str] = []
        self.path = path

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    def save(self) -> None:
        if self.path:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.path).write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def default_request(project_id: str) -> str:
    for f in sorted((ROOT / "scripts").glob("demo_prompts*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        if data.get("project_id") == project_id and data.get("prompts"):
            return data["prompts"][0]["prompt"]
    raise SystemExit(f"No example request found for {project_id}; pass --prompt")


def payload(result: Any) -> Dict[str, Any]:
    """The JSON a tool returned, whichever way the client delivers it."""
    structured = getattr(result, "structuredContent", None) or getattr(result, "structured_content", None)
    if isinstance(structured, dict) and structured:
        return structured.get("result", structured) if set(structured) == {"result"} else structured
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    return {}


@asynccontextmanager
async def open_session(args: argparse.Namespace):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.sse import sse_client
    from mcp.client.stdio import stdio_client

    if args.transport == "streamable-http":
        from mcp.client.streamable_http import streamable_http_client

        async with streamable_http_client(args.url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    elif args.transport == "sse":
        async with sse_client(args.url) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    else:
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        if args.offline:
            env["AMBER_OFFLINE_MODE"] = "1"
        params = StdioServerParameters(command=sys.executable, args=["main.py", "--mcp-stdio"], cwd=str(ROOT), env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


def card_from_workstation(base: str, job_id: str) -> str:
    with urllib.request.urlopen(f"{base.rstrip('/')}/api/v1/jobs/{job_id}/approvals/pending", timeout=15) as r:
        return json.load(r)["data"]["human_code"]


async def main_async(args: argparse.Namespace) -> int:
    out = Out(args.transcript)
    call_log: List[str] = []

    async def call(session, name: str, **kwargs) -> Dict[str, Any]:
        call_log.append(name)
        return payload(await session.call_tool(name, kwargs))

    async with open_session(args) as session:
        tools = await session.list_tools()
        names = sorted(t.name for t in tools.tools)
        out.say(f"Connected over {args.transport}. Amber offers {len(names)} tools:")
        out.say("  " + ", ".join(names))
        listing = await call(session, "amber_list_tools")
        tiers = (listing.get("data") or listing).get("tools", [])
        needs_person = [t["name"] for t in tiers if t.get("tier") == 3]
        out.say(f"Tier 3 tools that only a person can release: {', '.join(needs_person) or 'none listed'}")

        prompt = args.prompt or default_request(args.project)
        out.say(f"\nRequest ({args.project}): {prompt}")
        planned = await call(session, "amber_plan_job", prompt=prompt, project_id=args.project)
        job = planned["job"]
        job_id = job["job_id"]
        out.say(f"Planned job {job_id} with {job['step_count']} steps: " + " > ".join(s["tool_name"] for s in job["steps"]))

        status = job["status"]
        for _ in range(30):
            if status in GATE_STATES:
                break
            step = (await call(session, "amber_execute_step", job_id=job_id))["result"]
            status = (await call(session, "amber_get_job_status", job_id=job_id))["job"]["status"]
            out.say(f"  ran {step.get('step_id')}: {step.get('status')} (confidence {step.get('confidence_score')}) -> job is {status}")

        if status == "WAITING_HUMAN":
            esc = (await call(session, "amber_list_escalations", job_id=job_id)).get("data", [])
            out.say("\nAmber stopped and asked a person instead of guessing:")
            for e in esc:
                out.say(f"  - {e.get('blocker')}")
            out.save()
            return 0
        if status != "WAITING_FOR_APPROVAL":
            out.say(f"\nJob ended as {status}.")
            out.save()
            return 0 if status == "COMPLETED" else 1

        card = (await call(session, "amber_get_approval_card", job_id=job_id))["data"]
        out.say("\nApproval needed (this is what the person sees):")
        out.say(f"  Action:     {card['what_will_happen']['summary']}")
        out.say(f"  Vendor:     {card['to_whom']['name']} ({card['to_whom'].get('contact_person', '')})")
        amount = card["amount"]
        gap = amount["budget_variance_usd"]
        side = "under" if gap <= 0 else "OVER"
        out.say(f"  Amount:     ${amount['total_amount_usd']:,.2f} against a budget of ${amount['budget_allocated_usd']:,.2f} (${abs(gap):,.2f} {side} budget)")
        sched = card["schedule_effect"]
        out.say(f"  Schedule:   float {sched['float_days']} days, range {sched['float_range_days']['minimum']} to {sched['float_range_days']['maximum']} days")
        out.say(f"  Confidence: {card['confidence']['overall']}")
        out.say(f"  Sources:    {len(card['sources'])} cited places; {len(card['alternatives_rejected'])} alternative(s) rejected")
        out.say(f"  Approver:   {card['routing'].get('name')} ({card['routing'].get('role')})")
        out.say(f"  Payload hash: {card['payload_hash']}")

        decided_by = args.decided_by or f"{card['routing'].get('name') or 'the approver'} via MCP demo"
        if args.code_from_workstation:
            code = card_from_workstation(args.code_from_workstation, job_id)
            out.say("\n(unattended run: the approval code was read from the workstation card, standing in for the person)")
        elif args.code:
            code = args.code
        else:
            out.say("\nOnly a person can release this. Open the Amber workstation, find the approval card for this job and read the 6-character code.")
            code = input("Approval code from the person (empty to stop here): ").strip()
        if not code:
            out.say("No code given: nothing was approved.")
            out.save()
            return 0

        refused = await call(session, "amber_approve_action", job_id=job_id, approval_id=card["approval_id"], decision="APPROVE", decided_by=decided_by)
        out.say(f"\nTried without the code, as an agent would: refused ({refused.get('error', 'no error text')[:90]})")
        done = await call(session, "amber_approve_action", job_id=job_id, approval_id=card["approval_id"], decision="APPROVE",
                          human_code=code, decided_by=decided_by, notes="Recorded through the MCP demo client")
        if not done.get("success"):
            out.say(f"Decision refused: {done.get('error')}")
            out.save()
            return 1
        out.say(f"Decision recorded for {decided_by}: {done['data'].get('status')}")

        final = await call(session, "amber_get_job_status", job_id=job_id)
        out.say(f"\nJob {job_id} is now {final['job']['status']}.")
        report = next((s for s in reversed(final["job"]["steps"]) if s["tool_name"] == "report"), None)
        if report:
            out.say(f"Final report step: {report['status']}")
        out.say(f"Tools called: {len(call_log)} calls ({', '.join(sorted(set(call_log)))})")
        out.save()
        return 0 if final["job"]["status"] == "COMPLETED" else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Drive Amber over MCP as an external agent")
    ap.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    ap.add_argument("--url", default=None, help="MCP endpoint of a running workstation (default: /mcp/sse or /mcp/http)")
    ap.add_argument("--project", default="project-alpha")
    ap.add_argument("--prompt", default=None, help="Request in plain English (default: the project's first example request)")
    ap.add_argument("--offline", action="store_true", help="stdio only: run the server without a model")
    ap.add_argument("--decided-by", default=None, help="Name of the person whose decision is recorded (default: the approver the card names)")
    ap.add_argument("--code", default=None, help="The approval code, if you already have it")
    ap.add_argument("--code-from-workstation", default=None, metavar="BASE_URL", help="Unattended: read the code from the workstation's approval card")
    ap.add_argument("--transcript", default=None, help="Write what was printed to this file")
    args = ap.parse_args()
    if not args.url:
        args.url = "http://localhost:8000/mcp/http" if args.transport == "streamable-http" else "http://localhost:8000/mcp/sse"
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
