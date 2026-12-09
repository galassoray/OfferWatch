"""Navigation: one way to point at anything in the workspace, and to get there in one click.

A **target** is a short string: ``kind:arg[:arg...]``.

=====================  ==================================================================
``proposal:N``         Review Queue, proposal N open (any status)
``entry:N``            Journal Entries → Posted journal, filtered to entry N, its lines open
``account:CODE``       Posted journal filtered to the account, the account highlighted
``document:N``         Documents, document N selected with its summary, actions and uses
``docname:NAME``       the same, for a document known only by its file name
``run:ID``             Audit & Controls → Agent activity filtered to the automated run
``recon:DOC:ACCOUNT``  Bank Reconciliation with that statement and account selected and
                       the latest reconciliation's exceptions and outstanding items shown
``queue:FILTER``       Review Queue with a filter: high, pending, notes, entries, matches
``screen:NAME``        A screen (see ``SCREENS``)
``act:...``            A one-click action (``private_ledger.actions``); enqueues only
=====================  ==================================================================

Links are ordinary anchors whose ``href`` is ``#nav:<target>``: in HTML (``a``) and in markdown
(``md``: tables and proposal details). One script in the page hands every click on such an anchor
to the app, which resolves the target here (``resolve``) against the CURRENT client: a target that
does not exist in that client (for example a link left on screen from another client) opens
nothing and says so. Nothing in this module writes anything.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

from private_ledger.workspaces import Workspace

PREFIX = "#nav:"
QUEUE_FILTERS = {"high": ("High priority", "All types"), "pending": ("Pending", "All types"),
                 "notes": ("Pending", "Review notes"), "entries": ("Pending", "Journal entries"),
                 "matches": ("Pending", "Bank matches"), "all": ("All", "All types")}
# screen name -> (main tab, sub-tab id, label)
SCREENS = {
    "home": ("home", "", "Home"),
    "docs": ("docs", "", "Documents"),
    "journal": ("journal", "je_posted", "Posted journal"),
    "voucher": ("journal", "je_form", "Enter an entry"),
    "draft": ("journal", "je_ai", "Draft with AI"),
    "bulk": ("journal", "je_bulk", "Bulk upload"),
    "review": ("review", "", "Review Queue"),
    "recon": ("recon", "", "Bank Reconciliation"),
    "period-close": ("close", "cl_period", "Prepare period close"),
    "checklist": ("close", "cl_checklist", "Month-end checklist"),
    "anomaly": ("close", "cl_anomaly", "Anomaly review"),
    "investigate": ("close", "cl_investigate", "Close & Review → Investigate a difference"),
    "audit": ("audit", "au_trail", "Audit trail"),
    "activity": ("audit", "au_activity", "Agent activity"),
    "backup": ("audit", "au_backup", "Backup"),
    "lock": ("audit", "au_lock", "Period lock"),
    "chart": ("audit", "au_chart", "Chart of accounts"),
    "trial-balance": ("audit", "au_tb", "Trial balance"),
    "system": ("system", "", "System"),
    "archived": ("system", "", "System → Archived clients"),
}


# ------------------------------------------------------------------ building links
def href(target: str) -> str:
    return PREFIX + quote(target, safe=":/-_.")


def a(target: str, text: str, title: str = "") -> str:
    """An HTML link (``text`` is escaped)."""
    t = f' title="{html.escape(title, quote=True)}"' if title else ""
    return f'<a class="pla-link" href="{href(target)}"{t}>{html.escape(str(text))}</a>'


def act(target: str, text: str, title: str = "") -> str:
    """An HTML action button (an anchor styled as a small button); ``target`` starts with ``act:``."""
    t = f' title="{html.escape(title, quote=True)}"' if title else ""
    return f'<a class="pla-act" href="{href(target)}"{t}>{html.escape(str(text))}</a>'


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>])")


def md_text(text) -> str:
    """Text safe inside a markdown table cell or link label."""
    return _MD_SPECIAL.sub(r"\\\1", " ".join(str(text or "").split()))


def md(target: str, text) -> str:
    """A markdown link (for tables and proposal details)."""
    return f"[{md_text(text)}]({href(target)})"


def proposal(n) -> str:
    return f"proposal:{int(n)}"


def entry(n) -> str:
    return f"entry:{int(n)}"


def account(code) -> str:
    return f"account:{code}"


def document(n) -> str:
    return f"document:{int(n)}"


def docname(name: str) -> str:
    """A document known only by its file name (resolved in the current client)."""
    return f"docname:{name}"


def run(batch_id) -> str:
    return f"run:{batch_id}"


def recon(document_id, account_code) -> str:
    return f"recon:{int(document_id)}:{account_code}"


def investigate(account, start: str = "", end: str = "", document_id=None, line_ref=None) -> str:
    """Open Close & Review → Investigate and explain a difference on ``account`` (optionally one
    statement line). Read-only; the investigation itself may raise one review note."""
    t = f"investigate:{account}:{start or ''}:{end or ''}"
    if document_id and line_ref:
        t += f":{int(document_id)}:{line_ref}"
    return t


def queue(name: str) -> str:
    return f"queue:{name}"


def screen(name: str) -> str:
    return f"screen:{name}"


def parse(raw: str) -> tuple[str, list[str]]:
    """'proposal:12|1712345678' -> ('proposal', ['12']) (the part after '|' only makes a repeat
    click a new event)."""
    t = unquote(str(raw or "").split("|", 1)[0].strip())
    if t.startswith(PREFIX):
        t = t[len(PREFIX):]
    kind, _, rest = t.partition(":")
    if kind == "docname":                       # a file name may itself contain ':'
        return kind, [rest] if rest else []
    if kind == "investigate":                   # account:start:end[:document:line] (a line may contain ':')
        parts = rest.split(":")
        return kind, parts[:4] + ([":".join(parts[4:])] if len(parts) > 4 else [])
    return kind, (rest.split(":") if rest else [])


# ------------------------------------------------------------------ linking free text
# The nearest keyword before "#N" decides what N is; no keyword (or an invoice / check / order
# number) means no link. "Recorded in the audit trail as event #79" links to the audit trail.
_KEYWORDS = [
    ("entry", ("journal entry", "journal entries", "entry", "entries", "posted as")),
    ("proposal", ("proposal", "proposals", "note", "notes", "alternative", "alternatives", "item", "items",
                  "reversal", "review order", "queued")),
    ("event", ("event", "events")),
    (None, ("invoice", "inv", "check", "order", "po", "ref", "match", "matches", "statement", "bill", "receipt",
            "line", "page", "split match")),
]
_HASH = re.compile(r"#(\d{1,9})\b")
_PROPOSAL_WORD = re.compile(r"\b(Proposals?) (\d{1,9})\b")
_ACCOUNT = re.compile(r"\b([Aa]ccount) ([0-9][0-9A-Za-z.-]{1,19})\b")


_KEYWORD_RE = [(k, re.compile(r"\b" + re.escape(w) + r"\b")) for k, words in _KEYWORDS for w in words]


def _kind_before(text: str, pos: int) -> str | None:
    """The kind of the nearest whole-word keyword before ``pos`` ("po" never matches inside "proposal")."""
    window = text[max(0, pos - 60):pos].lower()
    best, kind = -1, None
    for k, rx in _KEYWORD_RE:
        for m in rx.finditer(window):
            if m.end() > best or (m.end() == best and len(m[0]) > 2):
                best, kind = m.end(), k
    return kind


def linkify(text: str, *, markdown: bool = False, accounts: set[str] | frozenset = frozenset(),
            documents: dict[str, int] | None = None) -> str:
    """Escape ``text`` (HTML, or markdown-safe) and turn the references in it into links:
    '#N' after 'proposal/note/item…' -> proposal, after 'entry' -> posted entry, after 'event' ->
    audit trail; 'Proposal N'; 'account CODE' (when CODE is in ``accounts``); document names
    (when given)."""
    raw = str(text or "")
    spans: list[tuple[int, int, str, str]] = []           # start, end, target, label
    for m in _HASH.finditer(raw):
        kind = _kind_before(raw, m.start())
        if kind == "proposal":
            spans.append((m.start(), m.end(), proposal(m[1]), m[0]))
        elif kind == "entry":
            spans.append((m.start(), m.end(), entry(m[1]), m[0]))
        elif kind == "event":
            spans.append((m.start(), m.end(), screen("audit"), m[0]))
    for m in _PROPOSAL_WORD.finditer(raw):
        spans.append((m.start(2), m.end(2), proposal(m[2]), m[2]))
    for m in _ACCOUNT.finditer(raw):
        if m[2] in accounts:
            spans.append((m.start(2), m.end(2), account(m[2]), m[2]))
    for name, doc_id in sorted((documents or {}).items(), key=lambda kv: -len(kv[0])):
        if not name:
            continue
        for m in re.finditer(re.escape(name), raw):
            spans.append((m.start(), m.end(), document(doc_id), name))
    spans.sort()
    out, pos = [], 0
    esc = (lambda s: _MD_SPECIAL.sub(r"\\\1", s.replace("\n", " "))) if markdown else (lambda s: html.escape(s))
    for start, end, target, label in spans:
        if start < pos:
            continue                                       # overlapping reference: keep the first
        out.append(esc(raw[pos:start]))
        out.append(md(target, label) if markdown else a(target, label))
        pos = end
    out.append(esc(raw[pos:]))
    return "".join(out)


def context(ws: Workspace) -> tuple[frozenset, dict[str, int]]:
    """(account codes, document name -> id) of a client, for ``linkify`` (read-only)."""
    conn = ws.connect()
    try:
        accts = frozenset(r["code"] for r in conn.execute("SELECT code FROM accounts"))
        docs = {r["original_name"]: r["id"] for r in conn.execute("SELECT id, original_name FROM documents")}
    finally:
        conn.close()
    return accts, docs


# ------------------------------------------------------------------ resolving a target
@dataclass
class Destination:
    ok: bool
    message: str
    tab: str = ""
    subtab: str = ""
    queue_status: str | None = None
    queue_kind: str | None = None
    proposal: int | None = None
    entry: int | None = None
    account: str | None = None
    document: int | None = None
    document_name: str = ""
    recon_document: int | None = None
    recon_account: str | None = None
    activity_filter: str | None = None
    extra: dict = field(default_factory=dict)


def resolve(ws: Workspace, raw: str) -> Destination:
    """Where a target leads in THIS client (read-only). Unknown or foreign targets open nothing."""
    kind, args = parse(raw)
    conn = ws.connect()
    try:
        if kind == "proposal" and args and args[0].isdigit():
            row = conn.execute("SELECT id, kind, status FROM proposals WHERE id = ?", (int(args[0]),)).fetchone()
            if row is None:
                return Destination(False, f"Proposal #{args[0]} does not exist in this client.")
            status = "Pending" if row["status"] == "pending" else "All"
            return Destination(True, f"Opened proposal #{row['id']} ({row['status']}).", "review",
                               queue_status=status, queue_kind="All types", proposal=row["id"])
        if kind == "entry" and args and args[0].isdigit():
            row = conn.execute("SELECT id, entry_date FROM journal_entries WHERE id = ? AND status = 'posted'",
                               (int(args[0]),)).fetchone()
            if row is None:
                return Destination(False, f"Journal entry #{args[0]} is not a posted entry in this client.")
            return Destination(True, f"Opened journal entry #{row['id']} ({row['entry_date']}).", "journal",
                               "je_posted", entry=row["id"])
        if kind == "account" and args:
            row = conn.execute("SELECT code, name FROM accounts WHERE code = ?", (args[0],)).fetchone()
            if row is None:
                return Destination(False, f"Account {args[0]} is not in this client's chart of accounts.")
            return Destination(True, f"Posted journal filtered to account {row['code']} {row['name']}.", "journal",
                               "je_posted", account=row["code"])
        if kind == "document" and args and args[0].isdigit():
            row = conn.execute("SELECT id, original_name FROM documents WHERE id = ?", (int(args[0]),)).fetchone()
            if row is None:
                return Destination(False, f"Document #{args[0]} is not in this client.")
            return Destination(True, f"Opened document {row['original_name']}.", "docs", document=row["id"],
                               document_name=row["original_name"])
        if kind == "docname" and args:
            row = conn.execute("SELECT id, original_name FROM documents WHERE original_name = ? ORDER BY id DESC",
                               (args[0],)).fetchone()
            if row is None:
                return Destination(False, f"Document {args[0]} is not in this client.")
            return Destination(True, f"Opened document {row['original_name']}.", "docs", document=row["id"],
                               document_name=row["original_name"])
        if kind == "run" and args:
            hit = conn.execute("SELECT 1 FROM audit_log WHERE action = 'agent.run' AND details LIKE ? LIMIT 1",
                               (f'%"batch_id":"{args[0]}"%',)).fetchone()
            if hit is None:
                return Destination(False, f"Automated run {args[0]} is not recorded in this client.")
            return Destination(True, f"Agent activity filtered to run {args[0]}: the run itself (▶) and every agent "
                               "run inside it (↳), with the proposals each queued.", "audit", "au_activity",
                               activity_filter=args[0])
        if kind == "recon" and len(args) >= 2 and args[0].isdigit():
            row = conn.execute("SELECT id, original_name FROM documents WHERE id = ?", (int(args[0]),)).fetchone()
            acct = conn.execute("SELECT code FROM accounts WHERE code = ?", (args[1],)).fetchone()
            if row is None or acct is None:
                return Destination(False, "That statement or cash account is not in this client.")
            return Destination(True, f"Bank Reconciliation: {row['original_name']} against account {args[1]}.",
                               "recon", recon_document=row["id"], recon_account=args[1])
        if kind == "investigate" and args:
            row = conn.execute("SELECT code, name FROM accounts WHERE code = ?", (args[0],)).fetchone()
            if row is None:
                return Destination(False, f"Account {args[0]} is not in this client's chart of accounts.")
            return Destination(True, f"Investigating account {row['code']} {row['name']}: the explanation is below.",
                               "close", "cl_investigate", extra={"investigate": args})
        if kind == "queue" and args and args[0] in QUEUE_FILTERS:
            status, kind_label = QUEUE_FILTERS[args[0]]
            return Destination(True, f"Review Queue: {status.lower()}"
                               + (f", {kind_label.lower()}" if kind_label != "All types" else "") + ".", "review",
                               queue_status=status, queue_kind=kind_label)
        if kind == "screen" and args and args[0] in SCREENS:
            tab, sub, label = SCREENS[args[0]]
            return Destination(True, f"Opened {label}.", tab, sub)
        return Destination(False, "That link does not lead anywhere in this client.")
    finally:
        conn.close()


# ------------------------------------------------------------------ checklist items
def checklist_links(ws: Workspace, item, month: str) -> tuple[str, str]:
    """(markdown navigation link, markdown action link or '') for a month-end checklist item: the exact
    screen and filter that resolve it, and a one-click action where one is safe (enqueue only)."""
    from private_ledger.agents import month_end
    key = item.key
    if key == "queue":
        return md(queue("pending"), "Review Queue → pending"), ""
    if key == "failing":
        return md(queue("high"), "Review Queue → high priority (these come first)"), ""
    if key == "notes":
        return md(queue("notes"), "Review Queue → review notes"), ""
    if key == "reversals":
        return md(queue("high"), "Review Queue → high priority (corrections)"), ""
    if key.startswith("recon:"):
        acct = key.partition(":")[2]
        start, end = month_end.month_bounds(month)
        conn = ws.connect()
        try:
            run_ = month_end.latest_reconciliations(conn, start, end).get(acct)
            open_lines = month_end.open_lines(conn, run_) if run_ else []
        finally:
            conn.close()
        if not run_ or not run_.get("document_id"):
            return md(screen("recon"), f"Bank Reconciliation (upload and process a statement for {acct})"), ""
        nav = md(recon(run_["document_id"], acct), f"Bank Reconciliation → account {acct}")
        missing = [e for e in open_lines if e.get("category") == "not_in_books" and e.get("chunk_id")]
        action = (md(f"act:draft_missing:{run_['document_id']}:{acct}",
                     f"Draft entries for {len(missing)} missing line(s)") if missing else "")
        if item.status != "done":
            explain = md(investigate(acct, start, end), "Explain this difference")
            action = f"{explain} · {action}" if action else explain
        return nav, action
    if key in ("suspense", "cash"):
        codes = [seg.strip().split()[0].rstrip(":") for seg in item.detail.split(";") if seg.strip()]
        codes = [c for c in codes if c and item.status != "done"]
        links = [md(account(c), f"posted journal → account {c}") for c in codes[:4]]
        start, end = month_end.month_bounds(month)
        explain = " · ".join(md(investigate(c, start, end), f"Explain {c}") for c in codes[:4])
        return (" · ".join(links) if links else md(screen("journal"), "Posted journal")), explain
    if key == "documents":
        return md(screen("docs"), "Documents (Maintenance: retry indexing)"), ""
    if key == "anomaly":
        action = "" if item.status == "done" else md(f"act:anomaly:{month}", "Run the anomaly review now")
        return md(screen("anomaly"), "Close & Review → Anomaly review"), action
    if key == "audit":
        return md(screen("audit"), "Audit & Controls → Audit trail"), ""
    if key == "lock":
        return md(screen("lock"), "Audit & Controls → Period lock (you lock it; the app never does)"), ""
    return "", ""


def proposal_links(ids, label_prefix: str = "#") -> str:
    """Markdown links for a list of proposal ids: '#8, #9'."""
    return ", ".join(md(proposal(i), f"{label_prefix}{i}") for i in ids)


def json_ids(text) -> list:
    try:
        v = json.loads(text)
    except (TypeError, ValueError):
        return []
    return v if isinstance(v, list) else []
