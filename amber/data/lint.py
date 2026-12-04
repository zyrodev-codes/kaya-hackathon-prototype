"""Data linter: proves that a project's data is internally consistent and that every claim can be quoted (Execution_Plan 3.3).

    python scripts/lint_project_data.py project-alpha

A citation can only be verified if the text it quotes exists. This linter checks the data BEFORE any agent runs, so a broken sample
file is found here and not by a judge.

Checks
- every bid value that has a `source` quote: the quote is in that proposal page, and the value appears in the quote
- every priced option / exclusion quote is in its proposal page
- every spec requirement: the quote is in its paragraph (right article, right page) and the required values appear in the quote
- no empty hashes; ids are unique; manifest paths and document ids resolve
- submittal vendors for a package's spec section are among that package's bidders
- mailbox events and schedule links point at ids that exist
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from amber.data.project_store import ProjectContext, ProjectDataError, activity_line, submittal_row_line


@dataclass
class Issue:
    level: str          # ERROR | WARNING
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.level:7} {self.where}: {self.message}"


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def _number_forms(value: float) -> List[str]:
    forms = {f"{value:,.2f}", f"{value:,.0f}", f"{value:.2f}", f"{value:.0f}", f"{value:g}"}
    if float(value).is_integer():
        forms.add(str(int(value)))
        forms.add(f"{int(value):,}")
    return sorted(forms)


def _value_in_quote(value: Any, quote: str) -> bool:
    if isinstance(value, bool):
        return True                      # a yes/no value is backed by the wording of the quote, checked by a person
    if isinstance(value, (int, float)):
        return any(form in quote for form in _number_forms(float(value)))
    return _norm(value).lower() in _norm(quote).lower()


def _walk_sources(node: Any, path: str = "") -> Iterable[tuple]:
    """Yield (path, value, source) for every dict that carries a `source` with a quote."""
    if isinstance(node, dict):
        src = node.get("source")
        if isinstance(src, dict) and "quote" in src:
            yield path, node.get("value"), src
        for key, child in node.items():
            if key != "source":
                yield from _walk_sources(child, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for i, child in enumerate(node):
            yield from _walk_sources(child, f"{path}[{i}]")


def _empty_hashes(node: Any, path: str = "") -> Iterable[str]:
    if isinstance(node, dict):
        for key, child in node.items():
            here = f"{path}.{key}" if path else key
            if "hash" in key.lower() and (child is None or str(child).strip() == ""):
                yield here
            yield from _empty_hashes(child, here)
    elif isinstance(node, list):
        for i, child in enumerate(node):
            yield from _empty_hashes(child, f"{path}[{i}]")


def _duplicates(values: List[str]) -> List[str]:
    seen, dups = set(), []
    for v in values:
        if v in seen and v not in dups:
            dups.append(v)
        seen.add(v)
    return dups


def lint_project(project: ProjectContext) -> List[Issue]:
    issues: List[Issue] = []

    def err(where: str, msg: str) -> None:
        issues.append(Issue("ERROR", where, msg))

    def warn(where: str, msg: str) -> None:
        issues.append(Issue("WARNING", where, msg))

    pid = project.project_id
    docs = project.documents()
    for dup in _duplicates([d["doc_id"] for d in docs]):
        err(f"{pid}/project.json", f"duplicate doc_id {dup}")
    loaded: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        path = project.root / d["path"]
        if not path.is_file():
            err(f"{pid}/project.json", f"document {d['doc_id']} points at a missing file {d['path']}")
            continue
        try:
            loaded[d["doc_id"]] = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            err(d["path"], f"not valid JSON: {exc}")
    for doc_id, data in loaded.items():
        for bad in _empty_hashes(data):
            err(doc_id, f"empty hash at {bad} (remove it or compute it; an empty hash proves nothing)")

    packages = project.packages()
    for dup in _duplicates([p["package_id"] for p in packages]):
        err(f"{pid}/project.json", f"duplicate package_id {dup}")
    for pkg in packages:
        for key in ("spec_doc_id", "bid_doc_id"):
            if pkg.get(key) and pkg[key] not in loaded:
                err(f"package {pkg['package_id']}", f"{key} {pkg[key]} is not a document of this project")
    for dup in _duplicates([p["person_id"] for p in project.people() if p.get("person_id")]):
        err(f"{pid}/project.json", f"duplicate person_id {dup}")

    bidders_by_csi: Dict[str, set] = {}
    for pkg in packages:
        _lint_spec(project, pkg, loaded, err, warn)
        names = _lint_bids(project, pkg, loaded, err, warn)
        if pkg.get("csi_code"):
            bidders_by_csi[str(pkg["csi_code"])] = names

    _lint_submittals(project, loaded, bidders_by_csi, err, warn)
    submittal_ids = {r["submittal_id"] for r in _rows(loaded, "submittals")}
    activity_ids = _lint_schedule(project, loaded, err, warn)
    _lint_mailbox(project, loaded, submittal_ids, activity_ids, err, warn)
    return issues


# ------------------------------------------------------------------------------------------------ parts
def _rows(loaded: Dict[str, Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
    """Every row of the list called `key` ("submittals", "activities") in any loaded document."""
    out: List[Dict[str, Any]] = []
    for data in loaded.values():
        if isinstance(data.get(key), list):
            out += data[key]
    return out


def _lint_spec(project: ProjectContext, pkg: Dict[str, Any], loaded, err, warn) -> None:
    spec = loaded.get(pkg.get("spec_doc_id", ""))
    if spec is None:
        return
    where = f"spec {pkg['spec_doc_id']}"
    articles: Dict[str, Dict[str, Any]] = {}
    for part in spec.get("sections", []):
        for art in part.get("articles", []):
            articles[art["article_code"]] = art
    reqs = spec.get("requirements", [])
    for dup in _duplicates([r["requirement_id"] for r in reqs]):
        err(where, f"duplicate requirement_id {dup}")
    for r in reqs:
        rid = r["requirement_id"]
        art = articles.get(r["article_code"])
        if art is None:
            err(f"{where}/{rid}", f"article {r['article_code']} does not exist")
            continue
        if art.get("page_number") != r["page_number"]:
            err(f"{where}/{rid}", f"requirement says page {r['page_number']} but article {r['article_code']} is on page {art.get('page_number')}")
        para = next((p for p in art.get("paragraphs", []) if p.get("paragraph_index") == r["paragraph_index"]), None)
        if para is None:
            err(f"{where}/{rid}", f"article {r['article_code']} has no paragraph {r['paragraph_index']}")
            continue
        if _norm(r["quote"]) not in _norm(para["text"]):
            err(f"{where}/{rid}", "the quote is not a verbatim part of its paragraph")
        for needle in list(r.get("required_all", [])) + list(r.get("required_any", [])):
            if _norm(needle).lower() not in _norm(r["quote"]).lower():
                err(f"{where}/{rid}", f"required text '{needle}' does not appear in the quote")
        # a documented unit conversion (e.g. "two (2) years" stored as 24 months) carries a value_note and is not checked here
        if r.get("required_value") is not None and not r.get("value_note") and not _value_in_quote(r["required_value"], r["quote"]):
            err(f"{where}/{rid}", f"required value {r['required_value']} does not appear in the quote")
    pages = {a.get("page_number") for a in articles.values()}
    if spec.get("pages_count") and pages and max(pages) > spec["pages_count"]:
        warn(where, f"an article is on page {max(pages)} but pages_count is {spec['pages_count']}")


def _lint_bids(project: ProjectContext, pkg: Dict[str, Any], loaded, err, warn) -> set:
    bidset = loaded.get(pkg.get("bid_doc_id", ""))
    if bidset is None:
        return set()
    where = f"bids {pkg['bid_doc_id']}"
    bids = bidset.get("bids", [])
    for field in ("bid_id", "doc_id", "vendor_name", "contact_email"):
        for dup in _duplicates([b[field] for b in bids if b.get(field)]):
            err(where, f"duplicate {field} {dup}")
    for b in bids:
        bw = f"{where}/{b['bid_id']}"
        pages = {p["page"]: p["text"] for p in b.get("proposal_pages", [])}
        if not pages:
            err(bw, "no proposal_pages: nothing to quote from")
            continue
        for dup in _duplicates([str(p["page"]) for p in b["proposal_pages"]]):
            err(bw, f"duplicate page number {dup}")
        for path, value, src in _walk_sources(b):
            text = pages.get(src.get("page"))
            if text is None:
                err(f"{bw}/{path}", f"cites page {src.get('page')} which does not exist")
                continue
            if _norm(src["quote"]) not in _norm(text):
                err(f"{bw}/{path}", "the quote is not a verbatim part of the cited page")
            if value is not None and not _value_in_quote(value, src["quote"]):
                err(f"{bw}/{path}", f"value {value!r} does not appear in its own quote")
        for i, opt in enumerate(b.get("exclusions_and_options", [])):
            text = pages.get(opt.get("page"))
            if text is None:
                err(f"{bw}/exclusions_and_options[{i}]", f"cites page {opt.get('page')} which does not exist")
            elif _norm(opt.get("quote", "")) not in _norm(text):
                err(f"{bw}/exclusions_and_options[{i}]", "the quote is not a verbatim part of the cited page")
            elif opt.get("add_price_usd") is not None and not _value_in_quote(float(opt["add_price_usd"]), opt["quote"]):
                err(f"{bw}/exclusions_and_options[{i}]", f"price {opt['add_price_usd']} does not appear in its quote")
        for key, val in (b.get("lead_time_weeks") or {}).items():
            if key in ("optimistic", "most_likely", "pessimistic") and not _value_in_quote(val, (b["lead_time_weeks"].get("source") or {}).get("quote", "")):
                err(f"{bw}/lead_time_weeks.{key}", f"{val} weeks does not appear in the lead time quote")
    return {b["vendor_name"] for b in bids if b.get("vendor_name")}


def _lint_submittals(project: ProjectContext, loaded, bidders_by_csi, err, warn) -> None:
    rows = _rows(loaded, "submittals")
    for dup in _duplicates([r["submittal_id"] for r in rows]):
        err("submittal log", f"duplicate submittal_id {dup}")
    for r in rows:
        w = f"submittal {r['submittal_id']}"
        for key in ("scheduled_submission_date", "actual_submission_date", "required_on_site_date"):
            if r.get(key):
                try:
                    date.fromisoformat(str(r[key]))
                except ValueError:
                    err(w, f"{key} is not an ISO date: {r[key]!r}")
        bidders = bidders_by_csi.get(str(r.get("spec_section")))
        if bidders and r.get("responsible_vendor") not in bidders:
            warn(w, f"spec section {r['spec_section']} is a bid package but vendor '{r.get('responsible_vendor')}' did not bid on it")
        if not _norm(submittal_row_line(r)):
            err(w, "cannot be rendered as a citable line")


def _lint_schedule(project: ProjectContext, loaded, err, warn) -> set:
    acts = _rows(loaded, "activities")
    ids = [a["activity_id"] for a in acts]
    for dup in _duplicates(ids):
        err("schedule", f"duplicate activity_id {dup}")
    known = set(ids)
    for a in acts:
        for link in list(a.get("predecessors", [])) + list(a.get("successors", [])):
            lid = link["activity_id"] if isinstance(link, dict) else link
            if lid not in known:
                err(f"activity {a['activity_id']}", f"links to {lid}, which does not exist")
    for pkg in project.packages():
        for key in ("cpm_order_activity_id", "cpm_fabrication_activity_id", "cpm_delivery_activity_id"):
            if pkg.get(key) and pkg[key] not in known:
                err(f"package {pkg['package_id']}", f"{key} {pkg[key]} is not a schedule activity")
    _lint_schedule_dates(loaded, err, warn)
    return known


def _lint_schedule_dates(loaded, err, warn) -> None:
    """The early/late dates and floats stored in the schedule must be what the CPM engine computes from the durations and links."""
    from amber.core.cpm_engine import CPMEngine

    for name, data in loaded.items():
        if "activities" not in data or "project_start_date" not in data:
            continue
        try:
            engine = CPMEngine()
            engine.load_schedule_data(data)
            solved = engine.solve().activities
        except Exception as exc:  # a cycle or a bad link: report it, do not crash the linter
            err(f"schedule {name}", f"the CPM network cannot be solved: {exc}")
            continue
        for a in data["activities"]:
            calc = solved.get(a["activity_id"])
            if calc is None:
                continue
            for stored_key, calc_value in (("early_start", calc.early_start_date), ("early_finish", calc.early_finish_date),
                                           ("late_start", calc.late_start_date), ("late_finish", calc.late_finish_date),
                                           ("total_float", calc.total_float_days)):
                if stored_key in a and a[stored_key] != calc_value:
                    err(f"activity {a['activity_id']}", f"stored {stored_key} is {a[stored_key]} but the CPM engine computes {calc_value} "
                                                       f"(target finish {engine.target_finish_date})")
        if data.get("must_finish_by_date") and data.get("target_finish_date") and str(data["target_finish_date"]) > str(data["must_finish_by_date"]):
            warn("schedule", "target_finish_date is after must_finish_by_date")


def _lint_mailbox(project: ProjectContext, loaded, submittal_ids: set, activity_ids: set, err, warn) -> None:
    for data in loaded.values():
        if "initial_inbox" not in data:
            continue
        msg_ids = [m["message_id"] for m in data.get("initial_inbox", [])] + [e["event_id"] for e in data.get("simulated_future_events", [])]
        for dup in _duplicates(msg_ids):
            err("mailbox", f"duplicate message or event id {dup}")
        texts = [(m["message_id"], f"{m.get('subject', '')} {m.get('body', '')}") for m in data.get("initial_inbox", [])]
        texts += [(e["event_id"], json.dumps(e, ensure_ascii=False)) for e in data.get("simulated_future_events", [])]
        for ident, text in texts:
            for sid in re.findall(r"\bSUB-\d+-\d+\b", text):
                if sid not in submittal_ids:
                    err(f"mailbox {ident}", f"mentions submittal {sid}, which is not in the submittal log")
            for aid in re.findall(r"\bACT-\d+\b", text):
                if aid not in activity_ids:
                    err(f"mailbox {ident}", f"mentions activity {aid}, which is not in the schedule")


def lint_by_id(project_id: str, projects_dir: Optional[str] = None) -> List[Issue]:
    import os

    previous = os.environ.get("AMBER_PROJECTS_DIR")
    if projects_dir:
        os.environ["AMBER_PROJECTS_DIR"] = projects_dir
    try:
        return lint_project(ProjectContext.load(project_id))
    except ProjectDataError as exc:
        return [Issue("ERROR", project_id, str(exc))]
    finally:
        if projects_dir:
            if previous is None:
                os.environ.pop("AMBER_PROJECTS_DIR", None)
            else:
                os.environ["AMBER_PROJECTS_DIR"] = previous


def all_project_ids(projects_dir: Optional[Path] = None) -> List[str]:
    import os

    root = Path(projects_dir or os.getenv("AMBER_PROJECTS_DIR") or "data/projects")
    return sorted(p.name for p in root.iterdir() if (p / "project.json").is_file()) if root.is_dir() else []
