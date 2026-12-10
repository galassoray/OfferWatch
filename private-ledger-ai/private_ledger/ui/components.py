"""Pure rendering helpers: one way to show a message, a timestamp, an actor, an
amount, an empty state or a status pill everywhere in the app.

Everything user- or document-supplied is HTML-escaped here.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass


# ------------------------------------------------------------------ formats
def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def fmt_ts(iso: str | None, seconds: bool = False) -> str:
    """'2026-12-04T15:50:49.123+00:00' -> '2026-12-04 15:50 UTC' (or with :49)."""
    if not iso:
        return ""
    text = str(iso).replace("T", " ")
    return text[: 19 if seconds else 16] + " UTC"


SUPPORT_SENTENCE = ("If you need help, send the latest log file together with the"
                    " result of System → Run the Installation Check (or verify.bat).")


def log_status(log_dir) -> tuple[str, str, str]:
    """(kind, title, body) for the System tab: where error logs are and which is the latest."""
    from pathlib import Path
    logs = sorted(Path(log_dir).glob("error-*.txt")) if Path(log_dir).exists() else []
    latest = f"Latest: {logs[-1].name} ({len(logs)} in total)." if logs else "No errors have been logged."
    return ("info", "Error logs and getting help",
            f"When something unexpected goes wrong, the details are saved in {log_dir} (one file per error, named "
            f"error-<date and time>.txt). {latest} {support_sentence()}")


def support_sentence() -> str:
    """SUPPORT_SENTENCE for this installation (an installed copy has no verify.bat)."""
    from private_ledger import install
    return SUPPORT_SENTENCE.replace(" (or verify.bat)", "") if install.is_installed() else SUPPORT_SENTENCE


def tip(title: str, body_html: str) -> str:
    """Secondary help: a one-line, collapsed "How this works" disclosure (click to open).
    ``body_html`` is trusted, static copy written in this codebase."""
    return f'<details class="pla-tip"><summary>{esc(title)}</summary><div>{body_html}</div></details>'


def what_it_does() -> str:
    """The one-page summary (WHAT_IT_DOES.md next to the private_ledger package)."""
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "WHAT_IT_DOES.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ("It prepares entries, matches, reconciliations and workpapers on this computer; nothing reaches "
                "the books until a named reviewer approves it. See WHAT_IT_DOES.md in the program folder.")


def tag_for(cid, value):
    """A screen selection remembered together with the client it was made in."""
    return None if value is None else {"client": cid, "value": value}


def owned_by(cid, state):
    """The selection's value if it was made in client ``cid``; otherwise None (never act across clients)."""
    return state["value"] if isinstance(state, dict) and cid and state.get("client") == cid else None


def last_month(today: str | None = None) -> str:
    """'YYYY-MM' of the month before today (the month usually being closed)."""
    from datetime import date, timedelta
    t = date.fromisoformat(today) if today else date.today()
    return (t.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def today_iso() -> str:
    from datetime import date

    return date.today().isoformat()


def plural(n: int, word: str, many: str | None = None) -> str:
    """plural(1, "entry", "entries") -> '1 entry'; plural(2, "match", "matches") -> '2 matches'."""
    return f"{n} {word if n == 1 else (many or word + 's')}"


def money(cents: int | None) -> str:
    return "" if cents is None else f"{cents / 100:,.2f}"


from private_ledger.reports.exports import actor_label  # noqa: E402,F401  (one wording in the app and its exports)


# ------------------------------------------------------------------ banners
KINDS = {"success": "✓", "warning": "!", "danger": "✕", "info": "i"}


def banner(kind: str, title: str, body: str = "", items: list[str] | None = None, raw_body: bool = False) -> str:
    """A message box shown right next to the control that produced it.

    ``title``/``body``/``items`` are escaped; pass ``raw_body=True`` only for HTML built here.
    """
    from private_ledger.navigation import linkify   # references in messages ("proposal #12") become links
    kind = kind if kind in KINDS else "info"
    parts = [f'<div class="pla-banner {kind}" role="{"alert" if kind == "danger" else "status"}">',
             f'<span class="t">{esc(title)}</span>']
    if body:
        parts.append(f'<div class="body">{body if raw_body else linkify(body)}</div>')
    if items:
        parts.append("<ul>" + "".join(f"<li>{linkify(i)}</li>" for i in items) + "</ul>")
    parts.append("</div>")
    return "".join(parts)


def empty_state(title: str, body: str, next_step: str = "") -> str:
    out = f'<div class="pla-empty"><div class="t">{esc(title)}</div><div>{esc(body)}</div>'
    if next_step:
        out += f'<div class="next">→ {esc(next_step)}</div>'
    return out + "</div>"


def page_title(title: str, subtitle: str = "") -> str:
    out = f'<div class="pla-page-title">{esc(title)}</div>'
    if subtitle:
        out += f'<div class="pla-page-sub">{esc(subtitle)}</div>'
    return out


def section(title: str, count: int | None = None) -> str:
    c = f'<span class="count">({count})</span>' if count is not None else ""
    return f'<div class="pla-section">{esc(title)}{c}</div>'


# ------------------------------------------------------------------ header
@dataclass
class HeaderState:
    client_name: str | None = None
    lock_date: str | None = None
    ai_state: str = "unknown"          # ok | models_missing | down | unknown
    guard_on: bool = True
    blocked: int = 0
    sample: bool = False               # practice client (sample data only)


def header_html(h: HeaderState) -> str:
    if h.client_name:
        client = f'<div class="lbl">Client</div><div class="name">{esc(h.client_name)}</div>'
    else:
        client = '<div class="lbl">Client</div><div class="name none">No client selected</div>'
    pills = []
    if h.client_name and h.sample:
        pills.append(("sample", "Sample data"))
    if h.client_name:
        if h.lock_date:
            pills.append(("lock", f"Books locked through {h.lock_date}"))
        else:
            pills.append(("open", "No period lock"))
    pills.append({"ok": ("ok", "Local AI ready"), "models_missing": ("warn", "AI models missing"),
                  "down": ("bad", "Local AI not running")}.get(h.ai_state, ("warn", "AI status unknown")))
    if h.guard_on and not h.blocked:
        pills.append(("ok", "Offline"))
    elif h.guard_on:
        pills.append(("warn", f"Offline guard blocked {h.blocked}"))
    else:
        pills.append(("warn", "Offline guard off"))
    tips = {"sample": "This client holds sample data only; it is separate from your real clients.",
            "lock": "Nothing dated on or before this day can be changed.",
            "open": "No period is locked yet (Audit & Controls → Period Lock).",
            "ok": "", "warn": "See the System tab for what to do.", "bad": "See the System tab for what to do."}
    pill_html = "".join(
        f'<span class="pla-pill {k}" title="{esc(_pill_tip(k, t, tips))}"><span class="dot" aria-hidden="true"></span>'
        f'{esc(t)}</span>' for k, t in pills)
    return ('<a class="pla-skip" href="#pla-main">Skip to the current screen</a>'
            '<div class="pla-header" role="banner">'
            f'<div class="pla-brand-row">{ICON_SVG}<div class="pla-brand"><b>Private Ledger AI</b>'
            '<span>Local · private · human-approved</span></div></div>'
            f'<div class="pla-header-client">{client}</div>'
            f'<div class="pla-pills" aria-label="Status">{pill_html}</div></div>')


def _pill_tip(kind: str, text: str, tips: dict) -> str:
    if text == "Offline":
        return "The network guard is on: this app can only connect to this computer."
    if text == "Local AI ready":
        return "The local AI (Ollama) is running with both models installed."
    return tips.get(kind, "")


def _icon_svg() -> str:
    from pathlib import Path
    try:
        svg = (Path(__file__).resolve().parent / "assets" / "icon.svg").read_text(encoding="utf-8")
    except OSError:
        return ""
    return svg.replace("<svg ", '<svg class="pla-logo" aria-hidden="true" focusable="false" ', 1)


ICON_SVG = _icon_svg()


# ------------------------------------------------------------------ dashboard
def kpi(label: str, value: str, sub: str = "", tone: str = "", target: str = "", title: str = "") -> str:
    """A key figure. With ``target`` (a navigation target) the whole card is a link to where it is acted on."""
    body = (f'<div class="k">{esc(label)}</div><div class="v">{esc(value)}</div><div class="s">{esc(sub)}</div>')
    if target:
        from private_ledger.navigation import href
        t = f' title="{esc(title)}"' if title else ""
        return f'<a class="pla-kpi pla-kpi-link {tone}" href="{href(target)}"{t}>{body}</a>'
    return f'<div class="pla-kpi {tone}">{body}</div>'


def kpi_grid(cards: list[str]) -> str:
    return '<div class="pla-kpis">' + "".join(cards) + "</div>"


def activity_list(events: list[tuple[str, str, str]]) -> str:
    """events: (iso time, actor, plain-language description)."""
    if not events:
        return empty_state("No Activity Yet", "Uploads, proposals, approvals and exports in this client appear "
                           "here, newest first.", "Next: upload a document, or enter a journal entry.")
    from private_ledger.navigation import linkify
    rows = "".join(f'<li><span class="when">{esc(fmt_ts(t))}</span><span class="who">{esc(actor_label(a))}</span>'
                   f"<span>{linkify(d)}</span></li>" for t, a, d in events)
    return f'<ul class="pla-activity">{rows}</ul>'


def workload_html(pending: int, journal: int, matches: int, approved: int, rejected: int) -> str:
    tone = "attn" if pending else ""
    return ('<div class="pla-workload">'
            f'<span class="pla-count {tone}"><b>{pending}</b>pending review</span>'
            f'<span class="pla-count"><b>{journal}</b>{"journal entry" if journal == 1 else "journal entries"} pending</span>'
            f'<span class="pla-count"><b>{matches}</b>{"bank match" if matches == 1 else "bank matches"} pending</span>'
            f'<span class="pla-count"><b>{approved}</b>approved</span>'
            f'<span class="pla-count"><b>{rejected}</b>rejected</span></div>')


# ------------------------------------------------------------------ audit events in words
def describe_event(action: str, target: str, details_json: str) -> str:
    """Plain-language description of an audit event for the dashboard."""
    try:
        d = json.loads(details_json or "{}")
    except ValueError:
        d = {}
    num = (target or "").partition(":")[2]
    simple = {
        "workspace.created": "Created this client workspace",
        "accounts.seeded": "Set up the starter chart of accounts",
        "document.parsed": "Read a document",
        "index.rebuild_started": "Started rebuilding the search index",
        "schema.migrated": "Upgraded the client database (backup kept)",
    }
    if action in simple:
        return simple[action]
    if action == "document.uploaded":
        return f"Uploaded {d.get('name', 'a document')}"
    if action == "document.indexed":
        return f"Made document {num} searchable ({d.get('chunks', '?')} sections)"
    if action == "document.failed":
        return f"Could not read document {num}"
    if action == "document.index_deferred":
        return f"Document {num} is waiting for the local AI to index it"
    if action == "chat.answered":
        return "Answered a question from the documents"
    if action == "proposal.queued":
        what = {"bank_match": "bank match", "bank_match_group": "split bank match",
                "bank_unmatch": "request to undo a bank match", "review_note": "review note"}.get(d.get("kind"),
                                                                                         "journal entry")
        return f"Proposal #{num} ({what}) added to the review queue"
    if action == "proposal.approved":
        return f"Approved proposal #{num}"
    if action == "proposal.rejected":
        return f"Rejected proposal #{num}"
    if action == "proposal.approval_blocked":
        return f"Approval of proposal #{num} was blocked by the validator"
    if action == "ledger.posted":
        return f"Posted journal entry #{num} ({money(d.get('total_cents'))})"
    if action == "reconciliation.matched":
        return f"Recorded bank match #{num}"
    if action == "reconciliation.group_matched":
        return (f"Recorded split match #{num}: {plural(len(d.get('line_refs') or []), 'statement line')} = "
                f"{plural(len(d.get('journal_line_ids') or []), 'ledger line')} ({money(d.get('total_cents'))})")
    if action == "reconciliation.unmatched":
        kind = "split match" if target.startswith("bank_match_group:") else "bank match"
        return f"Undid {kind} #{num} (kept in the history): {d.get('reason', '')}"
    if action == "reconciliation.report_saved":
        fmt = str(d.get("format") or "csv").upper()
        return f"Saved the bank reconciliation workpaper ({fmt}, checksum {str(d.get('sha256', ''))[:12]})"
    if action == "bulk_upload.processed":
        return (f"Bulk upload {target.partition(':')[2]}: {len(d.get('queued_proposal_ids') or [])} queued, "
                f"{len(d.get('rejected') or [])} rejected")
    if action == "period_lock.changed":
        return f"Period lock set to {d['to']}" if d.get("to") else "Period lock cleared"
    if action == "proposal.batch_started":
        return f"Started a batch approval of {plural(len(d.get('proposal_ids') or []), 'proposal')}"
    if action == "proposal.batch_completed":
        return (f"Batch approval finished: {len(d.get('approved') or [])} approved, "
                f"{len(d.get('blocked') or {})} blocked, {len(d.get('skipped') or {})} skipped")
    if action == "ledger.exported":
        return (f"Exported the posted journal ({plural(d.get('entries', 0), 'entry', 'entries')}, checksum "
                f"{str(d.get('sha256', ''))[:12]})")
    if action == "trial_balance.exported":
        return (f"Exported the trial balance: {d.get('basis', '')} ({'balanced' if d.get('balanced') else 'NOT balanced'}"
                f", checksum {str(d.get('sha256', ''))[:12]})")
    if action == "accounts.imported":
        return (f"Imported the chart of accounts from {target.partition(':')[2]}: {len(d.get('added') or [])} added, "
                f"{len(d.get('updated') or [])} updated, {len(d.get('rejected') or [])} not applied")
    if action == "agent.run":
        agent = (target or "").partition(":")[2]
        outcome = d.get("outcome", "?")
        if d.get("proposal_id"):
            return f"AI agent {agent} drafted proposal #{d['proposal_id']} for review ({outcome})"
        if "proposal_ids" in d:
            n = len(d.get("proposal_ids") or [])
            if agent == "reconciliation-matcher":
                return (f"AI agent {agent} ran ({outcome}): {plural(n, 'match proposal')} queued, "
                        f"{plural(len(d.get('exceptions') or []), 'exception')}")
            return f"AI agent {agent} ran ({outcome}): {plural(n, 'proposal')} queued"
        return f"AI agent {agent} ran ({outcome}); nothing was queued"
    if action == "document.summarized":
        return f"Summarized document {num} as {str(d.get('doc_type', '?')).replace('_', ' ')} (verified citations)"
    fmt = str(d.get("format", "csv")).upper()
    if action == "preparation.exported":
        return (f"Exported the hands-off review package as {fmt} ({d.get('review_order', 0)} item(s) in review "
                f"order, checksum {str(d.get('sha256', ''))[:12]})")
    if action == "month_end.pack_exported":
        return (f"Exported the {d.get('month', '')} month-end pack as {fmt} ({d.get('review_order', 0)} item(s) in "
                f"review order, checksum {str(d.get('sha256', ''))[:12]})")
    if action == "period_close.exported":
        period = d.get("period") or ["", ""]
        return (f"Exported the period close package for {period[0]} to {period[-1]} as {fmt} "
                f"({d.get('review_order', 0)} item(s) in review order, {d.get('workpapers', 0)} workpaper(s), "
                f"checksum {str(d.get('sha256', ''))[:12]})")
    if action == "month_end.exported":
        return (f"Exported the {d.get('month', '')} month-end checklist ({d.get('attention', 0)} need attention, "
                f"checksum {str(d.get('sha256', ''))[:12]})")
    if action == "review_note.acknowledged":
        return f"Acknowledged review note #{num} ({d.get('severity', '?')}): {d.get('title', '')}"
    if action == "client.backup_exported":
        return (f"Exported a client backup ({d.get('files', 0)} files, checksum {str(d.get('sha256', ''))[:12]})")
    if action == "client.archived":
        return (f"Archived client {d.get('name', '')}: its folder was moved, whole, to archived/{d.get('folder', '')} "
                f"({d.get('files', 0)} file(s)); nothing was deleted")
    if action == "client.archive_cancelled":
        return f"Archiving was cancelled and the client left as it was ({d.get('reason', '')})"
    if action == "client.restored":
        return f"Restored client {d.get('name', '')} from {d.get('from_folder', 'the archive')}"
    if action == "workspace.restored":
        return f"Restored this client from backup {d.get('backup', '')}"
    if action == "audit.anchored":
        return (f"Recorded an audit checkpoint for client {num}: event #{d.get('seq', '?')}"
                + (f" ({d['reason']})" if d.get("reason") else ""))
    if action == "practice.loaded":
        return "Created a practice client with sample data (entries wait for review)"
    return action


def recon_summary_html(title: str, counts: str, rows: list[tuple[str, str, bool]], status_kind: str,
                       status_text: str) -> str:
    """Workpaper-style reconciliation summary: labelled amounts, emphasised subtotals, a status line."""
    body = "".join(f'<tr class="{"em" if em else ""}"><td>{esc(label)}</td><td class="amt">{esc(value) or "—"}</td></tr>'
                   for label, value, em in rows)
    return (f'<div class="pla-recon"><div class="head"><div class="t">{esc(title)}</div>'
            f'<div class="c">{esc(counts)}</div></div><table>{body}</table>'
            f'<div class="pla-banner {status_kind if status_kind in KINDS else "info"}" style="margin:10px 0 0">'
            f'<span class="t">{esc(status_text)}</span></div></div>')


def close_package_html(pkg, accounts=frozenset(), documents: dict | None = None) -> str:
    """On-screen close package: headline, open-item cards, suggested next actions, cash position.
    Every value is escaped; every reference is a link; where a blocker has a safe one-click fix (draft
    the missing line, process a stale statement again) it is offered. ``pkg`` is a
    reports.close_package.ClosePackage."""
    from private_ledger import navigation as nav
    lk = lambda t: nav.linkify(t, accounts=accounts, documents=documents or {})  # noqa: E731
    o = pkg.open_items
    waiting = sum(o.waiting.values())
    drafted = sum(1 for u in o.unmatched if u.get("drafted"))
    cards = [kpi("Waiting for Review", str(waiting), f"{len(o.blocked)} to fix or reject first",
                 "attn" if o.blocked else ""),
             kpi("High-Priority Findings", str(len(o.high_notes)), "decide on these first", "attn" if o.high_notes else ""),
             kpi("Statement Lines Not in the Books", str(len(o.unmatched)),
                 f"{drafted} with a drafted entry waiting" if drafted else "after matching"),
             kpi("Reversals Waiting", str(len(o.pending_reversals)), "corrections to approve or reject")]
    acts = "".join(f"<li>{lk(a.split('. ', 1)[1] if a.startswith('Step ') else a)}</li>" for a in pkg.next_actions)
    blockers = getattr(pkg, "blockers", [])
    others = getattr(pkg, "other_blockers", [])
    blist = "".join(f"<li><b>{nav.a(nav.proposal(b['proposal_id']), '#' + str(b['proposal_id']))}</b> "
                    f"{lk(b['what'])}" + (f" ({esc(b['amount'])})" if b["amount"] else "")
                    + f" · <i>{esc(b['why'])}</i><br><span class='pla-impact'>If approved: {esc(b['impact'])}</span></li>"
                    for b in blockers[:25]) + "".join(f"<li><b>Also to resolve:</b> {lk(x)}</li>" for x in others)
    fixes = []
    for u in o.unmatched:
        if u.get("drafted") or u.get("category") != "not_in_books" or not u.get("has_source") or not u.get("document_id"):
            continue
        fixes.append(f"<li>Statement line {esc(u['date'])} {esc(u['description'])} {esc(u['amount'])} "
                     f"({nav.a(nav.recon(u['document_id'], u['account']), 'account ' + u['account'])}) is not in the "
                     f"books: {nav.act(f'act:draft_line:{u["document_id"]}:{u["account"]}:{u["line_ref"]}', 'Draft Entry for This Line')}</li>")
    for c in pkg.cash:
        if c.stale and c.document_id:
            fixes.append(f"<li>Account {nav.a(nav.recon(c.document_id, c.account), c.account)}: entries were posted "
                         f"after its statement was processed: "
                         f"{nav.act(f'act:process:{c.document_id}:{c.account}', 'Process the Statement Again')}</li>")
    nice = getattr(pkg, "nice", [])
    aging_rows = "".join(
        f"<tr><td>{esc(a['category'].split(' (')[0])}</td>" + "".join(
            f"<td class='n'>{a[b]}</td>" for b in ('0-7 days', '8-30 days', '31-60 days', '61+ days'))
        + f"<td class='n'>{money(a['amount_cents'])}</td></tr>" for a in getattr(pkg, "aging", []))
    extra = ""
    if fixes:
        extra += ("<div class='pla-section'>Fix in one click (each queues proposals for review; nothing is posted)"
                  f"</div><ul>{''.join(fixes)}</ul>")
    if blockers or others:
        extra += (f"<details class='pla-tip' open><summary>Blockers: decide these before the period closes "
                  f"({len(blockers) + len(others)})</summary><ol>{blist}</ol></details>")
    if nice:
        extra += (f"<details class='pla-tip'><summary>Nice to have ({len(nice)}): the period can close without them"
                  "</summary><ol>" + "".join(f"<li><b>{nav.a(nav.proposal(n['proposal_id']), '#' + str(n['proposal_id']))}"
                                              f"</b> {lk(n['what'])} · <i>{esc(n['why'])}</i></li>"
                                              for n in nice[:25]) + "</ol></details>")
    if aging_rows:
        extra += ("<div class='pla-section'>Aging of open items (days outstanding)</div><table class='pla-cash'>"
                  "<thead><tr><th>Open item</th><th>0-7</th><th>8-30</th><th>31-60</th><th>61+</th><th>Amount</th>"
                  f"</tr></thead><tbody>{aging_rows}</tbody></table>")
    def cash_row(c) -> str:
        statement = (nav.a(nav.recon(c.document_id, c.account), money(c.statement_closing_cents))
                     if c.document_id and c.statement_closing_cents is not None else money(c.statement_closing_cents))
        unexplained = "re-run" if c.stale else "—" if c.unexplained_cents is None else money(c.unexplained_cents)
        return (f"<tr><td>{nav.a(nav.account(c.account), c.account + ' ' + c.name)}</td>"
                f"<td class='n'>{money(c.opening_cents)}</td><td class='n'>{money(c.in_cents)}</td>"
                f"<td class='n'>{money(c.out_cents)}</td><td class='n'><b>{money(c.closing_cents)}</b></td>"
                f"<td class='n'>{statement}</td><td class='n'>{unexplained}</td>"
                f"<td class='n'>{c.pending_count or ''}</td></tr>")

    rows = "".join(cash_row(c) for c in pkg.cash)
    table = ("<table class='pla-cash'><thead><tr><th>Cash account</th><th>Opening</th><th>Money in</th><th>Money out"
             "</th><th>Closing (books)</th><th>Statement</th><th>Unexplained</th><th>Waiting</th></tr></thead>"
             f"<tbody>{rows}</tbody></table>") if pkg.cash else "<div class='pla-help'>No cash account.</div>"
    return (f'<div class="pla-closepack"><div class="pla-section">Close Package · {esc(pkg.start)} to {esc(pkg.end)}'
            f"</div>{readiness_html(getattr(pkg, 'readiness', None))}{kpi_grid(cards)}"
            f"<div class='pla-section'>Suggested Next Actions, in Order</div><ol>{acts}</ol>{extra}"
            "<div class='pla-section'>Cash Position (Posted Entries Only)</div>" + table +
            "<div class='pla-help'>Balances come from posted entries only. <b>Unexplained</b> is what remains after "
            "outstanding items and statement lines not yet in the books (0.00 = reconciled; <b>re-run</b> = entries were "
            "posted after the statement was processed). <b>Waiting</b> counts "
            "proposals for the account that are not in any balance until approved.</div></div>")


def attention_card(high: int, lines: list[str], last_run: str = "", readiness=None, period=("", ""),
                   links: list | None = None, run_id: str = "") -> str:
    """Home: what needs attention now. Each line opens where it is resolved (``links``); the latest run
    opens its activity. All text is escaped."""
    from private_ledger import navigation as nav
    head = ""
    if readiness is not None and (lines or last_run):
        head = readiness_html(readiness).replace("Close Readiness:", f"Close Readiness ({period[0]} to {period[1]}):"
                                                 if period[0] else "Close Readiness:", 1)
    if not lines and not last_run:
        return ('<div class="pla-attn ok"><div class="t">What Needs Attention</div><div>Nothing urgent: no '
                "high-priority items, statements reconciled or not yet processed.</div></div>")
    links = links or [None] * len(lines)
    body = "".join(f"<li>{nav.a(t, x) if t else esc(x)}</li>" for x, t in zip(lines, links)) or "<li>Nothing urgent.</li>"
    run = (f'<div class="run">Latest automated run '
           + (nav.a(nav.run(run_id), run_id) if run_id else "") + f": {esc(last_run)}</div>" if last_run else "")
    title = (nav.a(nav.queue("high"), f"What Needs Attention · {plural(high, 'high-priority item')}") if high
             else esc("What Needs Attention"))
    return (f'<div class="pla-attn{" hot" if high else ""}"><div class="t">{title}</div>{head}<ul>{body}</ul>'
            f'{run}</div>')


def readiness_html(r) -> str:
    """The close readiness line (``reports.close_package.Readiness``); empty when not computed."""
    if r is None:
        return ""
    kind = {"ready": "success", "review": "info", "blocked": "warning", "needs_documents": "warning"}.get(r.level, "info")
    return banner(kind, f"Close Readiness: {r.label}", r.summary)


# ------------------------------------------------------------------ account discrepancy investigation
CONFIDENCE_TEXT = {"high": "High confidence", "medium": "Medium confidence", "low": "Low confidence"}


def investigation_html(inv, accounts=frozenset(), documents=None) -> str:
    """The investigation card: books, the outside source, the difference, ranked causes, one recommended
    step and the sources, every record a "#nav:" link. All text from records is escaped."""
    from private_ledger import navigation as nav
    from private_ledger.agents.investigator import money

    def link_text(text):
        return nav.linkify(text, accounts=accounts, documents=documents or {})

    def ref_links(refs):
        return " · ".join(nav.a(r.target, r.label, r.detail) + (f' <span class="pla-inv-dim">{esc(r.detail)}</span>'
                                                                if r.detail else "") for r in refs)

    def row(label, value, cls=""):
        return f'<tr class="{cls}"><td>{label}</td><td class="n">{esc(value)}</td></tr>'

    acct = nav.a(nav.account(inv.account), f"{inv.account} {inv.account_name}", "Open the posted journal for this account")
    parts = [f'<div class="pla-inv" id="pla-investigation">',
             f'<div class="pla-inv-head"><div class="k">Investigation · account {acct} · {esc(inv.start)} to '
             f'{esc(inv.end)}</div><div class="h">{link_text(inv.headline)}</div>']
    if inv.note_id:
        state = ("Recorded in the Review Queue as" if inv.note_status == "new" else
                 "Already in the Review Queue (not raised again) as" if inv.note_status == "pending" else
                 "Already acknowledged by a reviewer as")
        parts.append(f'<div class="pla-inv-note">{state} {nav.a(nav.proposal(inv.note_id), f"review note #{inv.note_id}")}'
                     ". Read-only investigation: nothing in the books was changed.</div>")
    else:
        parts.append('<div class="pla-inv-note">Read-only investigation: nothing in the books was changed'
                     + ("" if inv.needs_attention else ", and nothing needed a review note") + ".</div>")
    parts.append("</div>")

    # the recommended step, first: it is what the bookkeeper came for
    step = inv.recommended
    body = esc(step.text)
    if step.kind == "action" and not step.drafts_entry:
        body += " " + nav.act(step.target, "Do It Now (Adds a Proposal to the Review Queue)")
    elif step.kind == "action":
        body += " Use <b>Draft the Recommended Entry</b> below."
    elif step.kind in ("existing", "manual") and step.target:
        body += " " + nav.a(step.target, "Open it")
    tag = {"action": "One click", "existing": "Already prepared", "manual": "Needs a person", "none": "Nothing to do"}
    parts.append(f'<div class="pla-inv-step {esc(step.kind)}"><div class="k">Recommended next step · '
                 f'{tag.get(step.kind, "")}</div><div>{body}</div></div>')

    # books | outside | difference
    books = ['<table class="pla-cash">', row("Opening balance", money(inv.opening_cents)),
             row("Debits in the period", money(inv.debits_cents)), row("Credits in the period", money(inv.credits_cents)),
             row(f"<b>Balance at {esc(inv.end)}</b>", money(inv.closing_cents), "tot"), "</table>",
             f'<div class="pla-inv-dim">{inv.entry_count} posted entr{"y" if inv.entry_count == 1 else "ies"} in the period'
             + (f"; {len(inv.pending)} proposal(s) waiting, not in the balance" if inv.pending else "") + ".</div>"]
    if inv.source == "statement":
        doc = nav.a(nav.document(inv.document_id), inv.document_name or f"document #{inv.document_id}") \
            if inv.document_id else esc(inv.document_name)
        outside = [f"<div>Bank statement {doc}, {esc(inv.statement_start)} to {esc(inv.statement_end)}.</div>",
                   '<table class="pla-cash">', row("Statement closing balance", money(inv.statement_closing_cents)),
                   row("Statement lines not in the books", money(inv.unrecorded_cents) + f" ({len(inv.open_lines)})"),
                   row("Book items not on the statement", money(inv.timing_cents) + f" ({len(inv.outstanding)})"),
                   "</table>",
                   f'<div class="pla-inv-dim">{nav.a(nav.recon(inv.document_id, inv.account), "Reconciliation")} recorded '
                   f'{esc(fmt_ts(inv.reconciled_at))}; '
                   + ("verified complete." if inv.complete_verified else "<b>not verified complete</b>.") + "</div>"]
    else:
        outside = [f'<div class="pla-inv-none"><b>No external source.</b> {esc(inv.difference_label[:1].upper() + inv.difference_label[1:]) if inv.difference_label else ""}.</div>']
    if inv.difference_cents is None:
        diff = ['<div class="pla-inv-none">No difference to measure: '
                + ("no statement figure to compare with." if inv.source != "statement" else "the statement closing "
                   "balance could not be read.") + "</div>"]
    elif inv.source == "statement" and inv.books_at_statement_end_cents is not None:
        diff = ['<table class="pla-cash">', row(f"Books at {esc(inv.statement_end)}", money(inv.books_at_statement_end_cents)),
                row("minus statement closing balance", money(inv.statement_closing_cents)),
                row("<b>Difference</b>", money(inv.difference_cents), "tot"),
                row("explained by book items not yet on the statement", money(inv.timing_cents)),
                row("explained by statement lines not yet in the books", money(-inv.unrecorded_cents)),
                row("<b>Unexplained</b>", money(inv.unexplained_cents) if inv.unexplained_cents is not None
                    else "unknown (out of date)", "tot bad" if inv.unexplained_cents else "tot"), "</table>"]
    else:
        diff = [f'<div class="pla-inv-big">{esc(money(inv.difference_cents))}</div>',
                f'<div class="pla-inv-dim">{esc(inv.difference_label)}</div>']
    parts.append('<div class="pla-inv-grid">'
                 f'<div class="pla-inv-box"><div class="k">What the books show</div>{"".join(books)}</div>'
                 f'<div class="pla-inv-box"><div class="k">What the outside source shows</div>{"".join(outside)}</div>'
                 f'<div class="pla-inv-box"><div class="k">The difference</div>{"".join(diff)}</div></div>')

    # ranked causes
    if inv.causes:
        items = []
        for i, c in enumerate(inv.causes, 1):
            fix = ""
            if c.fix.kind == "action":
                fix = nav.act(c.fix.target, actions_label(c.fix.target)) + f" {esc(c.fix.text)}"
            elif c.fix.kind == "existing":
                fix = f"{link_text(c.fix.text)} " + nav.a(c.fix.target, "Open it")
            elif c.fix.text:
                fix = link_text(c.fix.text)
            fix_tag = {"action": "Can be queued in one click", "existing": "Fix already waiting",
                       "manual": "Needs a person", "none": "No fix needed"}[c.fix.kind]
            items.append(f'<li class="pla-inv-cause {esc(c.confidence)}"><div class="t"><span class="pla-inv-conf '
                         f'{esc(c.confidence)}">{CONFIDENCE_TEXT[c.confidence]}</span> {i}. {esc(c.title)}'
                         + (' <span class="pla-inv-focus">the item you asked about</span>' if c.focus else "")
                         + f'</div><div class="why">{link_text(c.why)}</div>'
                         + (f'<div class="refs">Involved: {ref_links(c.refs)}</div>' if c.refs else "")
                         + f'<div class="fix"><b>{fix_tag}:</b> {fix}</div></li>')
        parts.append(section("Likely Causes, Most Likely First", len(inv.causes)) + '<ol class="pla-inv-causes">'
                     + "".join(items) + "</ol>")

    if inv.gaps:
        parts.append(section("Could Not Read or Verify") + '<ul class="pla-inv-gaps">'
                     + "".join(f"<li>{link_text(g)}</li>" for g in inv.gaps) + "</ul>")

    # the posted entries behind the balance (cited ones first)
    cited = {r.target for c in inv.causes for r in c.refs}
    shown = sorted(inv.entries, key=lambda e: (nav.entry(e["id"]) not in cited, e["date"], e["id"]))[:15]
    if shown:
        rows = "".join(f'<tr><td>{esc(e["date"])}</td><td>{nav.a(nav.entry(e["id"]), f"#{e["id"]}")}</td>'
                       f'<td>{esc(e["memo"])}</td><td class="n">{esc(money(e["effect_cents"]))}</td></tr>'
                       for e in sorted(shown, key=lambda e: (e["date"], e["id"])))
        more = (f' <span class="pla-inv-dim">({len(inv.entries) - len(shown)} more: '
                f'{nav.a(nav.account(inv.account), "see them all in the posted journal")})</span>'
                if len(inv.entries) > len(shown) else "")
        parts.append(section("Posted Entries on This Account in the Period", len(inv.entries)) + more
                     + '<table class="pla-cash pla-inv-entries"><tr><th>Date</th><th>Entry</th><th>Memo</th>'
                     f"<th>Effect on {esc(inv.account)}</th></tr>{rows}</table>")
    if inv.pending:
        parts.append(section("Waiting for Review (Not in Any Balance)", len(inv.pending)) + "<ul>" + "".join(
            f'<li>{nav.a(nav.proposal(p["id"]), f"proposal #{p["id"]}")} {esc(p["date"])} {esc(p["memo"])}: '
            f'{esc(money(p["effect_cents"]))}</li>' for p in inv.pending[:10]) + "</ul>")

    parts.append(section("Sources Used") + '<div class="pla-inv-sources">'
                 + ref_links(inv.citations) + "</div>"
                 + '<div class="pla-inv-dim">Every figure above comes from posted entries, pending proposals or the '
                   "recorded reconciliation. Nothing was estimated or generated by an AI model.</div>")
    parts.append("</div>")
    return "".join(parts)


def actions_label(target: str) -> str:
    from private_ledger import actions
    from private_ledger import navigation as nav
    _, args = nav.parse(target)
    name = args[0] if args else ""
    if name == "reverse" and len(args) > 1:
        return f"Prepare Reversal of #{args[1]}"
    return actions.NAMES.get(name, "Do It")


# ------------------------------------------------------------------ about, what's new, progress
def about_html(version: str, description: str, local: str, rows: list[tuple[str, str]]) -> str:
    """The About card: name, version, one sentence, "everything runs on this computer", key facts.
    ``rows`` values are trusted HTML built by the caller (paths are escaped there)."""
    table = "".join(f"<tr><td>{esc(k)}</td><td>{v}</td></tr>" for k, v in rows)
    return (f'<div class="pla-about">{ICON_SVG.replace("pla-logo", "pla-logo-lg")}<div><div class="t">Private Ledger AI '
            f'<span class="v">version {esc(version)}</span></div><div class="d">{esc(description)}</div>'
            f'<span class="local">✓ {esc(local)}</span></div></div><table class="pla-kv">{table}</table>')


def whats_new_html(version: str, notes: list[str]) -> str:
    if not notes:
        return ""
    return (f'<div class="pla-new" role="status"><div class="t">What\'s New in Version {esc(version)}</div><ul>'
            + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul></div>")


def progress_html(text: str) -> str:
    """An inline "working" line for operations that report no percentage."""
    return f'<div class="pla-progress" role="status"><span class="pla-spinner"></span>{esc(text)}</div>'


def saved_html(title: str, path, token: str) -> str:
    """'Saved to your Downloads folder' with the full path, and Open / Show in folder."""
    from private_ledger import navigation as nav
    return (f'<div class="pla-banner success" role="status"><span class="t">{esc(title)} saved to your Downloads '
            f'folder</span><div class="body"><code class="pla-path">{esc(path)}</code><div class="pla-fileacts">'
            + nav.a(f"file:open:{token}", "Open") + " " + nav.a(f"file:show:{token}", "Show in Folder")
            + "</div></div></div>")


# ------------------------------------------------------------------ wayfinding: the monthly workflow
STATE_WORD = {"done": "done", "attn": "needs attention", "todo": "to do"}


def workflow_html(steps, current: str | None = None, next_hint=None, title: str = "") -> str:
    """The monthly workflow as one slim strip: Documents -> Journal Entries -> Review Queue -> Bank
    reconciliation -> Close. Each step is a link (navigation target) with what is there now; the
    current screen is marked "You are here"; ``next_hint`` (sentence, target, link text) says what
    typically comes next. ``steps``: ui.queries.FlowStep. All text is escaped."""
    from private_ledger.navigation import href
    items = []
    for s in steps:
        here = s.key == current
        cls = f"pla-flow-step {s.state}" + (" here" if here else "")
        aria = ' aria-current="step"' if here else ""
        tag = '<span class="here-tag">You are here</span>' if here else ""
        items.append(f'<li class="{cls}"><a href="{href(s.target)}"{aria} title="{esc(s.label)}: '
                     f'{esc(STATE_WORD.get(s.state, s.state))}"><span class="num">{s.number}</span>'
                     f'<span class="txt"><span class="lab">{esc(s.label)}{tag}</span>'
                     f'<span class="st">{esc(s.status)}</span></span></a></li>')
    head = f'<div class="pla-flow-title">{esc(title)}</div>' if title else ""
    nxt = ""
    if next_hint:
        text, target, link = next_hint
        go = f' <a class="pla-go" href="{href(target)}">{esc(link)} →</a>' if target and link else ""
        nxt = f'<div class="pla-flow-next"><span class="lbl">Next</span><span>{esc(text)}</span>{go}</div>'
    return (f'<nav class="pla-flow" aria-label="Monthly workflow">{head}<ol>{"".join(items)}</ol>{nxt}</nav>')


def shortcuts_html(links: list[tuple[str, str]], title: str = "Go Straight To") -> str:
    """A row of shortcut chips: (label, navigation target)."""
    from private_ledger.navigation import href
    chips = "".join(f'<a class="pla-chip" href="{href(t)}">{esc(label)}</a>' for label, t in links)
    return f'<div class="pla-shortcuts"><span class="lbl">{esc(title)}</span>{chips}</div>'


def next_action_html(title: str, why: str, step: str = "") -> str:
    """Home: the one next action, as a card next to its button."""
    eyebrow = f'<div class="eb">{esc(step)}</div>' if step else '<div class="eb">Next action</div>'
    return f'<div class="pla-nextcard">{eyebrow}<div class="t">{esc(title)}</div><div class="d">{esc(why)}</div></div>'
