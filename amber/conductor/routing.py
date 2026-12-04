"""Who is asked to approve (Execution_Plan 4.2).

An approval that commits money goes to the person with the LOWEST approval limit that still covers the amount (`people[].approval_limit_usd`
in the project manifest), and that person must not be out of office on the job's virtual date. If the only people with enough authority are
away, the approval WAITS for them and says so; it is never sent to someone without the authority. Nothing here decides anything: the
assignment is shown on the approval and every change of it is an `APPROVAL_REROUTED` / `APPROVAL_WAITING` row in the audit log.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from amber.data.project_store import ProjectContext


def route_approval(project: ProjectContext, amount_usd: Optional[float], on_date: str) -> Optional[Dict[str, Any]]:
    """The assignment for an approval of `amount_usd` on `on_date`, or None when the approval has no amount (no limit applies)."""
    if amount_usd is None:
        return None
    people = project.people()
    candidates = sorted((p for p in people if float(p.get("approval_limit_usd") or 0) >= float(amount_usd) > 0), key=lambda p: float(p["approval_limit_usd"]))
    if not candidates:
        return {"status": "NO_AUTHORITY", "person_id": None, "name": None, "role": None, "amount_usd": amount_usd,
                "reason": f"Nobody in the project has an approval limit of ${float(amount_usd):,.0f} or more; it needs a decision above the project team."}
    for person in candidates:
        if project.is_out_of_office(person, on_date) is None:
            return {"status": "ASSIGNED", "person_id": person["person_id"], "name": person["name"], "role": person.get("role"),
                    "approval_limit_usd": person["approval_limit_usd"], "amount_usd": amount_usd,
                    "reason": f"{person['name']} ({person.get('role')}) is the lowest approval limit that covers ${float(amount_usd):,.0f}."}
    first = candidates[0]
    away = project.is_out_of_office(first, on_date) or {}
    return {"status": "WAITING_FOR_APPROVER", "person_id": first["person_id"], "name": first["name"], "role": first.get("role"),
            "approval_limit_usd": first["approval_limit_usd"], "amount_usd": amount_usd, "out_of_office_until": away.get("to"),
            "reason": (f"{first['name']} ({first.get('role')}) is out of office until {away.get('to')} and nobody else has an approval limit of "
                       f"${float(amount_usd):,.0f}; the approval waits for them.")}

