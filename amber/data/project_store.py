"""ProjectContext: the single place where project documents are read from disk.

Execution_Plan task 1.1. Specialists must never carry project facts (vendors, prices, clauses, dates)
inside Python source. They receive a ``ProjectContext`` and read the files under
``data/projects/<project_id>/``. If a file or a record is missing, a ``ProjectDataError`` is raised so the
caller can escalate to a human. Nothing here invents a default value.

Layout (see ``project.json`` in each project folder)::

    data/projects/<project_id>/
        project.json          manifest: documents, packages, people
        specs/*.json          specification sections (+ machine-readable ``requirements``)
        bids/*.json           vendor bid sets (facts + the page text that backs each fact)
        submittals/*.json     submittal log
        schedule/*.json       CPM schedule
        mailbox/*.json        project mailbox
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

PROJECTS_ROOT = Path(__file__).resolve().parent.parent.parent / "data" / "projects"
DEFAULT_PROJECT_ID = "project-alpha"


class ProjectDataError(RuntimeError):
    """A project file, document or record needed for an answer does not exist or is malformed."""


class MissingItem(BaseModel):
    """Something a task needs that the project does not contain (Execution_Plan 2.5)."""

    key: str
    what: str
    why: str
    suggested_actions: List[str] = Field(default_factory=list)


def default_project_id() -> str:
    return os.getenv("AMBER_PROJECT_ID", DEFAULT_PROJECT_ID)


def projects_root() -> Path:
    override = os.getenv("AMBER_PROJECTS_DIR")
    return Path(override) if override else PROJECTS_ROOT


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


class ProjectContext:
    """Read-only view over one project folder. Files are read on every access (they are small), so edits
    to the data are always reflected in the next answer."""

    def __init__(self, root: Path, record_updates: Optional[List[Dict[str, Any]]] = None):
        self.root = Path(root)
        if not (self.root / "project.json").is_file():
            raise ProjectDataError(f"No project.json in {self.root}")
        # Agent edits (stored in SQLite, oldest first). Source documents stay read-only; edits are merged on read.
        self.record_updates: List[Dict[str, Any]] = list(record_updates or [])

    def with_updates(self, record_updates: List[Dict[str, Any]]) -> "ProjectContext":
        """A view of the same project with the agent's recorded edits merged into the rows it returns."""
        return ProjectContext(self.root, record_updates=record_updates)

    # ------------------------------------------------------------------ construction
    @classmethod
    def load(cls, project_id: Optional[str] = None) -> "ProjectContext":
        pid = project_id or default_project_id()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", pid):
            raise ProjectDataError(f"Invalid project id '{pid}'")
        return cls(projects_root() / pid)

    # ------------------------------------------------------------------ low level
    def _read_json(self, rel_path: str) -> Dict[str, Any]:
        path = (self.root / rel_path).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ProjectDataError(f"Path escapes the project folder: {rel_path}")
        if not path.is_file():
            raise ProjectDataError(f"Project file missing: {rel_path}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ProjectDataError(f"Project file {rel_path} is not valid JSON: {exc}") from exc

    # ------------------------------------------------------------------ manifest
    @property
    def manifest(self) -> Dict[str, Any]:
        return self._read_json("project.json")

    @property
    def project_id(self) -> str:
        return self.manifest["project_id"]

    @property
    def project_name(self) -> str:
        return self.manifest.get("project_name", self.project_id)

    @property
    def baseline_date(self) -> str:
        """ISO date (YYYY-MM-DD) of the project's data date / virtual-clock start."""
        return str(self.manifest["baseline_virtual_date"])[:10]

    def people(self) -> List[Dict[str, Any]]:
        """The people in the manifest, with absences the agent recorded from a message (4.2) added to `out_of_office`."""
        people = [{**p, "out_of_office": list(p.get("out_of_office", []))} for p in self.manifest.get("people", [])]
        by_id = {p["person_id"]: p for p in people}
        for upd in self.record_updates:
            if upd.get("record_type") == "person" and upd.get("record_id") in by_id and upd.get("field_name") == "out_of_office":
                value = upd.get("new_value")
                try:
                    value = json.loads(value) if isinstance(value, str) else value
                except ValueError:
                    continue
                if isinstance(value, dict):
                    by_id[upd["record_id"]]["out_of_office"].append(value)
        return people

    @staticmethod
    def is_out_of_office(person: Dict[str, Any], on_date: str) -> Optional[Dict[str, Any]]:
        """The absence of `person` that covers `on_date` (YYYY-MM-DD, or a longer ISO timestamp), or None."""
        day = str(on_date)[:10]
        return next((a for a in person.get("out_of_office", []) if str(a.get("from", ""))[:10] <= day <= str(a.get("to", ""))[:10]), None)

    # ------------------------------------------------------------------ citations
    def cite(self, document_id: str, quote: str, *, locator: str, page: int = 1, section_code: Optional[str] = None,
             table_row_col: Optional[str] = None, title: Optional[str] = None):
        """A citation for `quote` at `locator` in `document_id`, verified against this project's data (see amber.data.citations)."""
        from amber.data import citations

        return citations.cite(self, document_id, quote, locator=locator, page=page, section_code=section_code, table_row_col=table_row_col, title=title)

    def verify_citation(self, span):
        from amber.data import citations

        return citations.verify_citation(self, span)

    # ------------------------------------------------------------------ contacts (who an email may go to)
    def contacts(self) -> List[Dict[str, Any]]:
        """Every person or company with an e-mail address in the project data, one row per address:
        {name, org, role, email, source}. Nothing outside the project documents is ever a valid recipient."""
        found: Dict[str, Dict[str, Any]] = {}

        def add(email: Optional[str], name: str = "", org: str = "", role: str = "", source: str = "") -> None:
            email = (email or "").strip().lower()
            if not email or "@" not in email:
                return
            row = found.setdefault(email, {"name": "", "org": "", "role": "", "email": email, "source": source})
            for key, value in (("name", name), ("org", org), ("role", role)):
                if value and not row[key]:
                    row[key] = value.strip()

        for person in self.people():
            add(person.get("email"), person.get("name", ""), "", person.get("role", ""), "project people")
        for doc in self.documents_of_type("bid_set"):
            try:
                for bid in self.document(doc["doc_id"]).get("bids", []):
                    add(bid.get("contact_email"), str(bid.get("contact_person", "")).split(",")[0], bid.get("vendor_name", ""), "", f"bid {bid.get('bid_id', '')}")
            except ProjectDataError:
                continue
        try:
            for row in self.submittal_doc().get("submittals", []):
                add(row.get("vendor_contact") or row.get("vendor_contact_email"), "", row.get("responsible_vendor", ""), "", "submittal log")
        except ProjectDataError:
            pass
        try:
            box = self.mailbox()
            for m in box.get("initial_inbox", []):
                add(m.get("sender_email"), m.get("sender_name", ""), "", "", "mailbox")
        except ProjectDataError:
            pass
        return list(found.values())

    def resolve_contact(self, ref: str) -> "tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]":
        """Match an e-mail address, a person's name, or a company name to a project contact.
        -> (contact, candidates): contact is set only when exactly one address matches; otherwise candidates lists the possibilities."""
        wanted = _norm(ref)
        if not wanted:
            return None, []
        everyone = self.contacts()
        exact = [c for c in everyone if wanted in {_norm(c["email"]), _norm(c["name"]), _norm(c["org"]), _norm(c["role"])} - {""}]
        if len({c["email"] for c in exact}) == 1:
            return exact[0], []
        if exact:
            return None, exact
        loose = [c for c in everyone if len(wanted) >= 4 and (wanted in _norm(c["org"]) or wanted in _norm(c["name"]))]
        if len({c["email"] for c in loose}) == 1:
            return loose[0], []
        return None, loose

    def person_by_role(self, role: str) -> Optional[Dict[str, Any]]:
        """First person whose role matches exactly (case-insensitive), else None. No guessing."""
        wanted = _norm(role)
        return next((p for p in self.people() if _norm(p.get("role", "")) == wanted), None)

    def documents(self) -> List[Dict[str, Any]]:
        return list(self.manifest.get("documents", []))

    def document_entry(self, doc_id: str) -> Dict[str, Any]:
        for doc in self.documents():
            if doc["doc_id"] == doc_id:
                return doc
        raise ProjectDataError(f"Document '{doc_id}' is not listed in project.json")

    def document(self, doc_id: str) -> Dict[str, Any]:
        return self._read_json(self.document_entry(doc_id)["path"])

    def documents_of_type(self, doc_type: str) -> List[Dict[str, Any]]:
        return [d for d in self.documents() if d.get("type") == doc_type]

    # ------------------------------------------------------------------ packages
    def packages(self) -> List[Dict[str, Any]]:
        """The packages in the manifest, with documents the agent filed after they arrived (4.2) linked in (`spec_doc_id`, `bid_doc_id`)."""
        packages = [dict(p) for p in self.manifest.get("packages", [])]
        by_id = {p["package_id"]: p for p in packages}
        for upd in self.record_updates:
            if upd.get("record_type") == "package" and upd.get("record_id") in by_id and upd.get("field_name") in ("spec_doc_id", "bid_doc_id"):
                by_id[upd["record_id"]][upd["field_name"]] = upd.get("new_value")
        return packages

    def get_package(self, ref: Optional[str] = None) -> Dict[str, Any]:
        """Return a package by id, CSI code, name or alias (exact match after normalising punctuation/case).

        With ``ref=None`` the project must contain exactly one package, otherwise the caller has to say which.
        """
        packages = self.packages()
        if ref is None or str(ref).strip() == "":
            if len(packages) == 1:
                return packages[0]
            raise ProjectDataError(
                f"Project has {len(packages)} packages; say which one: {[p['package_id'] for p in packages]}"
            )
        wanted = _norm(ref)
        for pkg in packages:
            names = [pkg["package_id"], pkg.get("csi_code", ""), pkg.get("name", ""), *pkg.get("aliases", [])]
            if wanted in {_norm(n) for n in names if n}:
                return pkg
        raise ProjectDataError(f"No package matches '{ref}'. Known packages: {[p['package_id'] for p in packages]}")

    def find_package_in_text(self, text: str) -> Optional[Dict[str, Any]]:
        """Find the package an English request is about: alias/name/CSI code must appear as a whole phrase."""
        haystack = f" {_norm(text)} "
        best: Optional[tuple[int, Dict[str, Any]]] = None
        for pkg in self.packages():
            names = [pkg.get("csi_code", ""), pkg.get("name", ""), *pkg.get("aliases", [])]
            for n in names:
                nn = _norm(n)
                if nn and f" {nn} " in haystack and (best is None or len(nn) > best[0]):
                    best = (len(nn), pkg)
        return best[1] if best else None

    # ------------------------------------------------------------------ spec
    def spec(self, package: Dict[str, Any]) -> Dict[str, Any]:
        if not package.get("spec_doc_id"):
            raise ProjectDataError(f"No specification is linked to package {package.get('package_id')} in {self.project_id}")
        return self.document(package["spec_doc_id"])

    def requirements(self, package: Dict[str, Any]) -> List[Dict[str, Any]]:
        reqs = self.spec(package).get("requirements")
        if not reqs:
            raise ProjectDataError(f"Spec {package['spec_doc_id']} has no machine-readable requirements")
        return list(reqs)

    @staticmethod
    def spec_paragraph_text(spec: Dict[str, Any], article_code: str, paragraph_index: int) -> str:
        for part in spec.get("sections", []):
            for art in part.get("articles", []):
                if art["article_code"] == article_code:
                    for para in art.get("paragraphs", []):
                        if para["paragraph_index"] == paragraph_index:
                            return para["text"]
        raise ProjectDataError(f"Spec paragraph {article_code}.{paragraph_index} not found")

    # ------------------------------------------------------------------ bids
    def bids(self, package: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not package.get("bid_doc_id"):
            raise ProjectDataError(f"No bid set is linked to package {package.get('package_id')} in {self.project_id}")
        bids = [dict(b) for b in self.document(package["bid_doc_id"]).get("bids", [])]
        if not bids:
            raise ProjectDataError(f"No bids found in {package['bid_doc_id']}")
        # Facts the agent recorded from a vendor's message (4.1) are merged on read, like the submittal edits; the bid files stay untouched.
        by_id = {b["bid_id"]: b for b in bids}
        for upd in self.record_updates:
            if upd.get("record_type") == "bid" and upd.get("record_id") in by_id:
                value = upd.get("new_value")
                try:
                    value = json.loads(value) if isinstance(value, str) else value
                except ValueError:
                    pass
                bid = by_id[upd["record_id"]]
                bid[upd["field_name"]] = value
                bid["_record_updates"] = sorted({*bid.get("_record_updates", []), upd["field_name"]})
        return bids

    def get_bid(self, package: Dict[str, Any], ref: str) -> Dict[str, Any]:
        """Return a bid by exact bid id, doc id, or vendor name (case-insensitive, whole name). Never a substring guess."""
        wanted = _norm(ref)
        for bid in self.bids(package):
            if wanted in {_norm(bid["bid_id"]), _norm(bid["vendor_name"]), _norm(bid.get("doc_id", ""))}:
                return bid
        raise ProjectDataError(
            f"No bid matches '{ref}' in package {package['package_id']}. "
            f"Known bids: {[(b['bid_id'], b['vendor_name']) for b in self.bids(package)]}"
        )

    @staticmethod
    def bid_page_text(bid: Dict[str, Any], page: int) -> str:
        for p in bid.get("proposal_pages", []):
            if p["page"] == page:
                return p["text"]
        raise ProjectDataError(f"Bid {bid['bid_id']} has no page {page}")

    # ------------------------------------------------------------------ submittals / schedule / mailbox
    def submittal_doc(self) -> Dict[str, Any]:
        docs = self.documents_of_type("submittal_log")
        if not docs:
            raise ProjectDataError("Project has no submittal log")
        return self.document(docs[0]["doc_id"])

    def submittal_doc_entry(self) -> Dict[str, Any]:
        docs = self.documents_of_type("submittal_log")
        if not docs:
            raise ProjectDataError("Project has no submittal log")
        return docs[0]

    def submittal_rows(self) -> List[Dict[str, Any]]:
        """Submittal log rows with the agent's recorded edits applied (the file itself is never changed)."""
        rows = [dict(r) for r in self.submittal_doc().get("submittals", [])]
        by_id = {r["submittal_id"]: r for r in rows}
        for upd in self.record_updates:
            if upd.get("record_type") == "submittal" and upd.get("record_id") in by_id:
                value = upd.get("new_value")
                if upd["field_name"] in ("critical_path_impact",):
                    value = str(value).lower() in ("1", "true", "yes")
                by_id[upd["record_id"]][upd["field_name"]] = value
        return rows

    def schedule_doc(self) -> Dict[str, Any]:
        docs = self.documents_of_type("schedule")
        if not docs:
            raise ProjectDataError("Project has no CPM schedule")
        return self.document(docs[0]["doc_id"])

    def schedule_doc_entry(self) -> Dict[str, Any]:
        docs = self.documents_of_type("schedule")
        if not docs:
            raise ProjectDataError("Project has no CPM schedule")
        return docs[0]

    def activity(self, activity_id: str) -> Dict[str, Any]:
        for act in self.schedule_doc().get("activities", []):
            if act["activity_id"] == activity_id:
                return act
        raise ProjectDataError(f"Schedule has no activity '{activity_id}'")

    def downstream_activities(self, activity_id: str) -> List[Dict[str, Any]]:
        """All activities that depend (directly or transitively) on ``activity_id``, in schedule order."""
        by_id = {a["activity_id"]: a for a in self.schedule_doc().get("activities", [])}
        if activity_id not in by_id:
            raise ProjectDataError(f"Schedule has no activity '{activity_id}'")
        seen: List[str] = []
        stack = list(by_id[activity_id].get("successors", []))
        while stack:
            nxt = stack.pop(0)
            if nxt in seen or nxt not in by_id:
                continue
            seen.append(nxt)
            stack.extend(by_id[nxt].get("successors", []))
        order = {a["activity_id"]: i for i, a in enumerate(self.schedule_doc().get("activities", []))}
        return [by_id[a] for a in sorted(seen, key=lambda x: order[x])]

    def mailbox(self) -> Dict[str, Any]:
        docs = self.documents_of_type("mailbox")
        if not docs:
            raise ProjectDataError("Project has no mailbox")
        return self.document(docs[0]["doc_id"])

    def mailbox_messages(self, as_of_iso: str) -> List[Dict[str, Any]]:
        """Messages that have arrived by ``as_of_iso`` (an ISO timestamp), oldest first, in one shape:
        message_id, timestamp, sender_email, subject, body, source ('inbox' | 'event')."""
        box = self.mailbox()
        out: List[Dict[str, Any]] = []
        for m in box.get("initial_inbox", []):
            if str(m.get("timestamp", "")) <= as_of_iso:
                out.append({"message_id": m["message_id"], "timestamp": m["timestamp"], "sender_email": m.get("sender_email", ""),
                            "sender_name": m.get("sender_name", ""), "subject": m.get("subject", ""), "body": m.get("body", ""), "source": "inbox"})
        for ev in box.get("simulated_future_events", []):
            body = (ev.get("payload") or {}).get("message_body")
            if body and str(ev.get("scheduled_virtual_time", "")) <= as_of_iso:
                out.append({"message_id": ev["event_id"], "timestamp": ev["scheduled_virtual_time"], "sender_email": ev.get("sender", ""),
                            "sender_name": (ev.get("payload") or {}).get("vendor", ""), "subject": ev.get("subject", ""), "body": body,
                            "source": "event", "event_type": ev.get("event_type"), "payload": ev.get("payload")})
        return sorted(out, key=lambda m: m["timestamp"])

    # ------------------------------------------------------------------ what is missing (Execution_Plan 2.5)
    def missing(self, requirements: List[str]) -> List[MissingItem]:
        """Check requirement strings such as ``package:PKG-1``, ``spec:PKG-1``, ``bids:PKG-1``, ``budget:PKG-1``,
        ``deadline:PKG-1``, ``submittal_log``, ``schedule``, ``mailbox``. Returns what is absent (empty list = all there)."""
        out: List[MissingItem] = []
        for req in requirements:
            kind, _, ref = req.partition(":")
            ref = ref.strip()
            try:
                if kind == "package":
                    self.get_package(ref or None)
                elif kind in ("spec", "bids", "budget", "deadline"):
                    pkg = self.get_package(ref or None)
                    if kind == "spec":
                        self.requirements(pkg)
                    elif kind == "bids":
                        self.bids(pkg)
                    elif kind == "budget" and pkg.get("budget_usd") is None:
                        raise ProjectDataError("no budget")
                    elif kind == "deadline" and not pkg.get("required_on_site_date"):
                        raise ProjectDataError("no required on-site date")
                elif kind == "submittal_log":
                    self.submittal_doc()
                elif kind == "schedule":
                    self.schedule_doc()
                elif kind == "mailbox":
                    self.mailbox()
            except ProjectDataError as exc:
                out.append(self._missing_item(kind, ref, str(exc)))
        return out

    def _missing_item(self, kind: str, ref: str, detail: str) -> MissingItem:
        known = [f"{p['package_id']} ({p.get('name', '')})" for p in self.packages()]
        project = self.project_id
        if kind == "package":
            return MissingItem(
                key=f"package:{ref}", what=f"No package '{ref or '(none given)'}' in {project}",
                why="The project has no such package, so there is no specification, bid set or budget to work from. "
                    f"Known packages: {', '.join(known) or 'none'}.",
                suggested_actions=["Add the package documents to the project", "Name one of the known packages",
                                   "Draft an RFQ asking vendors to quote this package"],
            )
        label = {"spec": "specification", "bids": "bids", "budget": "budget", "deadline": "required on-site date"}.get(kind, kind.replace("_", " "))
        return MissingItem(
            key=f"{kind}:{ref}" if ref else kind, what=f"No {label} for '{ref}' in {project}" if ref else f"No {label} in {project}",
            why=f"The task needs the {label}, and the project data does not contain it ({detail}).",
            suggested_actions=[f"Upload the {label}", f"State the {label} in the request"],
        )


# ---------------------------------------------------------------------- canonical text renderings
# A citation quotes text that must exist verbatim in the cited document. For row-based documents
# (submittal log, schedule) the "document text" is this canonical one-line rendering of the record,
# used both when a citation is created and when the document is registered for verification.

def submittal_row_line(row: Dict[str, Any]) -> str:
    return (
        f"Submittal {row['submittal_id']} | Spec {row.get('spec_section')} | {row.get('description')} | "
        f"Vendor: {row.get('responsible_vendor')} | Scheduled: {row.get('scheduled_submission_date')} | "
        f"Submitted: {row.get('actual_submission_date') or 'not submitted'} | Status: {row.get('review_status')} | "
        f"Critical path: {'Yes' if row.get('critical_path_impact') else 'No'} | Float: {row.get('total_float_days')} days"
    )


def activity_line(act: Dict[str, Any]) -> str:
    return (
        f"Activity {act['activity_id']} | {act['activity_name']} | Duration: {act['duration_days']} days | "
        f"Early Start: {act['early_start']} | Early Finish: {act['early_finish']} | "
        f"Late Finish: {act['late_finish']} | Total Float: {act['total_float']} days"
    )
