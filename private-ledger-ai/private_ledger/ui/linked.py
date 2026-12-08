"""Linked views of the screens' tables: the same read-only rows as ``ui.queries``, with every
reference (proposal, journal entry, account, document, run, statement) as a link.

Reference cells are markdown (the table column's datatype is "markdown"); other cells in such a
column are escaped with ``navigation.md_text``. One gesture everywhere: click a link to open it.
Nothing here writes to a database.
"""

from __future__ import annotations

import json
import re

from private_ledger import navigation as nav
from private_ledger.controls import audit
from private_ledger.ui import queries as q
from private_ledger.workspaces import Workspace

T = nav.md_text
_IDS = re.compile(r"#(\d+)")

# Markdown columns of each table (column index -> markdown); the rest stay plain text.
JOURNAL_TYPES = ["number", "str", "str", "markdown", "str", "str", "str", "str", "str"]
JOURNAL_LINE_TYPES = ["number", "markdown", "str", "str", "str", "str"]
TB_TYPES = ["markdown", "str", "str", "str", "str"]
COA_TYPES = ["markdown", "str", "str", "str", "markdown"]
AGENT_TYPES = ["str", "markdown", "str", "str", "str", "markdown", "markdown"]
AUDIT_TYPES = ["number", "str", "str", "markdown", "markdown", "str"]
MATCH_TYPES = ["markdown", "str", "str", "str", "markdown"]
EXC_TYPES = ["str", "str", "str", "str", "markdown", "markdown"]
OUT_TYPES = ["markdown", "str", "str", "str"]
PREV_TYPES = ["str", "str", "str", "str", "markdown"]
ORDER_TYPES = ["number", "markdown", "str", "str", "markdown", "str", "str"]      # #, Proposal, Group, Type, What…
ITEMS_TYPES = ["markdown", "str", "markdown", "markdown"]                         # Item, Result, Proposals, Notes
CHECKLIST_TYPES = ["str", "str", "str", "markdown", "markdown"]
ANOMALY_TYPES = ["str", "str", "markdown", "markdown", "str"]
RECORDED_MATCH_TYPES = ["str", "str", "str", "str", "str", "markdown", "str", "str", "str"]


def ids_md(text, kind: str = "proposal") -> str:
    """'#8, #9, note #10' -> links; any other text kept (escaped)."""
    text = str(text or "")
    esc = lambda x: nav._MD_SPECIAL.sub(r"\\\1", x)  # noqa: E731  (keeps spaces, unlike md_text)
    out, pos = [], 0
    for m in _IDS.finditer(text):
        out.append(esc(text[pos:m.start()]))
        out.append(nav.md(nav.proposal(m[1]) if kind == "proposal" else nav.entry(m[1]), m[0]))
        pos = m.end()
    out.append(esc(text[pos:]))
    return "".join(out)


def doc_md(name: str, documents: dict[str, int]) -> str:
    return nav.md(nav.document(documents[name]), name) if name in documents else T(name)


# ------------------------------------------------------------------ posted journal, chart, trial balance
def journal_rows(entries: list[dict], account: str | None = None) -> list[list]:
    """Accounts column: each account a link; the filtered account in bold."""
    rows = []
    for e, plain in zip(entries, q.journal_rows(entries)):
        accts = " · ".join(
            (f"**{nav.md(nav.account(ln['account']), ln['account'] + ' ' + ln['name'])}**" if ln["account"] == account
             else nav.md(nav.account(ln["account"]), f"{ln['account']} {ln['name']}"))
            + f" ({'Dr' if ln['debit_cents'] else 'Cr'})" for ln in e["lines"])
        rows.append([*plain[:3], accts, *plain[4:]])
    return rows


def journal_line_rows(entry: dict) -> list[list]:
    return [[r[0], nav.md(nav.account(r[1]), r[1]), *r[2:]] for r in q.journal_line_rows(entry)]


def tb_rows(rows: list[list]) -> list[list]:
    return [[nav.md(nav.account(r[0]), r[0]) if r[0] and not str(r[0]).lower().startswith("total") else T(r[0]),
             *r[1:]] for r in rows]


def coa_rows(rows: list[list]) -> list[list]:
    """Chart of accounts: an account with postings links to the posted journal filtered to it."""
    out = []
    for code, name, typ, active, used in rows:
        out.append([nav.md(nav.account(code), code) if used else T(code), name, typ, active,
                    nav.md(nav.account(code), "yes: view postings") if used else ""])
    return out


# ------------------------------------------------------------------ agent activity and audit trail
def agent_rows(ws: Workspace, flt: str = "", limit: int = 300) -> list[list]:
    _, documents = nav.context(ws)
    needle = (flt or "").strip().lower()
    out = []
    for r in q.agent_activity_rows(ws, limit):
        if needle and needle not in " ".join(map(str, r)).lower():
            continue
        name = str(r[1])
        m = re.search(r"\(run ([0-9a-f]+)\)|\(part of run ([0-9a-f]+)\)", name)
        if m:
            run_id = m[1] or m[2]
            head, _, _ = name.partition(" (")
            agent = (f"{T(head)} ({'part of ' if m[2] else ''}run {nav.md(nav.run(run_id), run_id)})")
        else:
            agent = T(name)
        sources = nav.linkify(str(r[6]), markdown=True, documents=documents)
        out.append([r[0], agent, r[2], r[3], r[4], ids_md(r[5]), sources])
    return out


def _target_link(target: str, label: str) -> str:
    kind, _, ref = str(target).partition(":")
    if kind == "proposal" and ref.isdigit():
        return nav.md(nav.proposal(ref), label)
    if kind == "document" and ref.isdigit():
        return nav.md(nav.document(ref), label)
    if kind == "journal_entry" and ref.isdigit():
        return nav.md(nav.entry(ref), label)
    if kind == "agent":
        return nav.md(nav.screen("activity"), label)
    if kind in ("bank_match", "bank_match_group"):
        return nav.md(nav.screen("recon"), label)
    if kind == "chart_of_accounts":
        return nav.md(nav.screen("chart"), label)
    return T(label)


def audit_rows(ws: Workspace, limit: int = 300) -> list[list]:
    """The audit trail: 'What happened' with its references linked; 'Event' opens what the event is about."""
    accounts, documents = nav.context(ws)
    conn = ws.connect()
    try:
        rows = audit.recent(conn, limit)
    finally:
        conn.close()
    plain = {r[0]: r for r in q.audit_rows(ws, limit)}
    out = []
    for r in rows:
        p = plain.get(r["seq"])
        if p is None:
            continue
        what = nav.linkify(p[3], markdown=True, accounts=accounts, documents=documents)
        out.append([p[0], p[1], p[2], what, _target_link(r["target"], r["action"]), p[5]])
    return out


# ------------------------------------------------------------------ reconciliation
def match_rows(props: list[dict]) -> list[list]:
    return [[nav.md(nav.proposal(p["proposal_id"]), f"#{p['proposal_id']}"), p["date"], p["description"], p["amount"],
             (", ".join(nav.md(nav.entry(e), f"#{e}") for e in p["journal_entry_ids"]) + f" (split: {T(p['split'])})")
             if p.get("split") else nav.md(nav.entry(p["journal_entry_id"]), f"#{p['journal_entry_id']}")]
            for p in props]


def exception_rows(exceptions: list[dict], categories: dict, documents: dict[str, int]) -> list[list]:
    return [[e["date"], e["description"], e["amount"], categories.get(e.get("category"), e.get("reason", "")),
             nav.linkify(e.get("explanation") or e.get("reason", ""), markdown=True),
             (doc_md(e.get("document", ""), documents) + (f" {T(e.get('locator', ''))}" if e.get("locator") else ""))]
            for e in exceptions]


def outstanding_rows(outstanding: list[dict]) -> list[list]:
    return [[nav.md(nav.entry(o["journal_entry_id"]), f"#{o['journal_entry_id']}"), o["date"], o["memo"], o["amount"]]
            for o in outstanding]


def previous_rows(already: list[dict]) -> list[list]:
    return [[a["date"], a["description"], a["amount"], a["status"],
             nav.md(nav.proposal(a["proposal_id"]), f"#{a['proposal_id']}") if a.get("proposal_id") else ""]
            for a in already]


def recorded_match_rows(ws: Workspace) -> list[list]:
    return [[*r[:5], ids_md(r[5], "entry"), *r[6:]] for r in q.match_rows(ws)]


# ------------------------------------------------------------------ automated-run tables
def order_rows(priority: list, with_origin: bool = False) -> list[list]:
    """Suggested review order: the proposal and what it is about link to the proposal."""
    rows = []
    for p in priority:
        row = [p.rank, nav.md(nav.proposal(p.proposal_id), f"#{p.proposal_id}"),
               p.group_name + (" · high" if p.high else ""), p.kind.replace("_", " "),
               nav.linkify(p.what, markdown=True), p.amount, p.reason]
        if with_origin:
            m = re.search(r"([0-9a-f]{10})$", p.origin or "")
            row.append(nav.md(nav.run(m[1]), p.origin) if m else p.origin)
        rows.append(row)
    return rows


def item_rows(rows: list[list], documents: dict[str, int]) -> list[list]:
    """[Item, Result, Proposals, Notes] rows of a run: documents and proposals become links."""
    out = []
    for item, result, props, notes in rows:
        names = [n.strip() for n in str(item).split(" + ")]
        linked = " + ".join(doc_md(n, documents) for n in names)
        out.append([linked, result, ids_md(props), nav.linkify(str(notes), markdown=True, documents=documents)])
    return out


def checklist_rows(ws: Workspace, checklist, status_text: dict) -> list[list]:
    """[Status, Item, Detail, Where to fix it (link), One click (action)]."""
    rows = []
    for i in checklist.items:
        where, action = nav.checklist_links(ws, i, checklist.month)
        rows.append([status_text.get(i.status, i.status), i.title, i.detail, where or T(i.where), action])
    return rows


def anomaly_rows(findings: list) -> list[list]:
    return [[f.severity, f.title, ", ".join(nav.md(nav.entry(e), f"#{e}") for e in f.entry_ids),
             nav.md(nav.proposal(f.proposal_id), f"note #{f.proposal_id}") if f.proposal_id else T(f.status),
             f.suggested_action] for f in findings]


def unmatched_rows(unmatched: list[dict], documents: dict[str, int]) -> list[list]:
    return [[nav.md(nav.account(u["account"]), u["account"]), u["date"], u["description"], u["amount"],
             u["category"].replace("_", " "), nav.linkify(u["explanation"], markdown=True)] for u in unmatched]


def json_ids(text) -> list:
    try:
        v = json.loads(text)
    except (TypeError, ValueError):
        return []
    return v if isinstance(v, list) else []
