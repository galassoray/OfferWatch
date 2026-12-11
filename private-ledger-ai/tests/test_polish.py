"""UX polish: deterministic quick-entry grammar, display helpers and read-only dashboard queries.
None of these may write to the ledger; the last tests check that statically and at runtime."""

import ast
import json
from pathlib import Path

import pytest

from private_ledger.controls import period, review_queue
from private_ledger.entries import form
from private_ledger.entries.quick_text import QuickEntryError, parse_quick_entry
from private_ledger.ui import components as ui
from private_ledger.ui import queries as q

FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


# ============================================================ quick entry grammar
@pytest.mark.parametrize("text, date, memo, lines", [
    ("Dr 6100 25.00, Cr 1000 25.00, memo: Bank fee, date: 4/28/2026",
     "2026-04-28", "Bank fee", [("6100", "25.00", "", ""), ("1000", "", "25.00", "")]),
    ("Debit 25.00 to 6100, credit $25 from 1000, on Apr 28, 2026",
     "2026-04-28", "", [("6100", "25.00", "", ""), ("1000", "", "25", "")]),
    ("6100 Dr 25.00, 1000 Cr 25.00, dated 28 April 2026, memo: fee",
     "2026-04-28", "fee", [("6100", "25.00", "", ""), ("1000", "", "25.00", "")]),
    ("6100 25.00 (bank fee), 1000 (25.00), date: 2026/04/28",
     "2026-04-28", "", [("6100", "25.00", "", "bank fee"), ("1000", "", "25.00", "")]),
    ("6200 1,250.00, 1000 -1,250.00, memo: Invoice 1001 rent, 4/28/26",
     "2026-04-28", "Invoice 1001 rent", [("6200", "1,250.00", "", ""), ("1000", "", "1,250.00", "")]),
    ("Cr 1000 (25.00), Dr 6100 25.00",
     "", "", [("1000", "", "25.00", ""), ("6100", "25.00", "", "")]),
    ("memo: Paid invoice 2026-04-01 late, date: 2026-04-28, Dr 6100 5, Cr 1000 5",
     "2026-04-28", "Paid invoice 2026-04-01 late", [("6100", "5", "", ""), ("1000", "", "5", "")]),
    ("Debit account 6100 for 10 (supplies) and credit acct. 1000 10, Sept 3rd, 2026",
     "2026-09-03", "", [("6100", "10", "", "supplies"), ("1000", "", "10", "")]),
])
def test_quick_entry_phrasings(text, date, memo, lines):
    e = parse_quick_entry(text)
    assert (e.date, e.memo, e.lines) == (date, memo, lines)
    assert parse_quick_entry(text) == e  # deterministic


def test_explicit_minus_with_a_side_is_kept_for_the_validator():
    assert parse_quick_entry("Dr 6100 -5, Cr 1000 5").lines[0] == ("6100", "-5", "", "")


@pytest.mark.parametrize("text, message", [
    ("Dr 6100 5, Cr 1000 5, 2/30/2026", "is not a real date"),
    ("Dr 6100 5, Cr 1000 5, on 4/1/2026, dated 4/2/2026", "More than one date"),
    ("Dr 6100 5, Cr 1000 5, please also pay rent", "Could not understand"),
    ("April 2026 rent", "Could not understand"),
])
def test_quick_entry_rejections(text, message):
    with pytest.raises(QuickEntryError, match=message):
        parse_quick_entry(text)


def test_tidy_amount():
    assert [form.tidy_amount(x) for x in ["1250", "$25.5", "1,000", "25.005", "-5", "abc", ""]] == \
        ["1,250.00", "25.50", "1,000.00", "25.005", "-5", "abc", ""]


# ============================================================ display helpers
def test_formats_are_consistent():
    assert ui.fmt_ts("2026-12-04T15:50:49.123+00:00") == "2026-12-04 15:50 UTC"
    assert ui.fmt_ts("2026-12-04T15:50:49.123+00:00", seconds=True) == "2026-12-04 15:50:49 UTC"
    assert ui.actor_label("agent:journal-drafter") == "AI agent (journal-drafter)"
    assert ui.actor_label("user:bulk-upload") == "Bulk upload" and ui.actor_label("user:JD") == "JD"
    assert ui.actor_label("RG") == "RG"
    assert ui.plural(1, "entry", "entries") == "1 entry" and ui.plural(3, "match", "matches") == "3 matches"
    assert ui.money(-125000) == "-1,250.00"


def test_rendering_escapes_document_and_user_text():
    html_ = ui.banner("danger", "<script>x</script>", "a & b", items=["<b>1</b>"])
    assert "<script>" not in html_ and "&lt;script&gt;" in html_ and "&lt;b&gt;1" in html_
    assert "<img" not in ui.empty_state("<img src=x>", "t") and "&lt;img" in ui.empty_state("<img src=x>", "t")
    assert "&lt;" in ui.header_html(ui.HeaderState(client_name="<Acme>"))


def test_header_shows_client_lock_and_ai_state():
    h = ui.header_html(ui.HeaderState("Acme", "2026-03-31", "down", True, 0))
    assert "Acme" in h and "Books locked through 2026-03-31" in h and "Local AI not running" in h
    assert "No period lock" in ui.header_html(ui.HeaderState("Acme", None, "ok"))
    assert "No client selected" in ui.header_html(ui.HeaderState())


@pytest.mark.parametrize("action, target, details, expected", [
    ("ledger.posted", "journal_entry:7", {"total_cents": 2500}, "Posted journal entry #7 (25.00)"),
    ("proposal.queued", "proposal:3", {"kind": "bank_match"}, "Proposal #3 (bank match) added to the review queue"),
    ("period_lock.changed", "books", {"to": "2026-03-31"}, "Period lock set to 2026-03-31"),
    ("period_lock.changed", "books", {"to": None}, "Period lock cleared"),
    ("agent.run", "agent:journal-drafter", {"outcome": "declined"},
     "AI agent journal-drafter ran (declined); nothing was queued"),
    ("some.future_event", "x", {}, "some.future_event"),
])
def test_audit_events_in_plain_words(action, target, details, expected):
    assert ui.describe_event(action, target, json.dumps(details)) == expected


# ============================================================ read-only queries
@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing")


def test_dashboard_reflects_queue_lock_and_audit(ws):
    conn = ws.connect()
    a = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE)
    review_queue.enqueue(conn, source="agent:journal-drafter", kind="journal_entry", payload={**FEE, "memo": "b"})
    review_queue.approve(conn, a, "RG")
    period.set_period_lock(conn, "2026-03-31", "RG")
    d = q.dashboard(ws)
    assert (d.pending, d.pending_journal, d.pending_matches, d.approved, d.posted_entries) == (1, 1, 0, 1, 1)
    assert d.lock_date == "2026-03-31" and d.audit_ok and d.audit_events > 0
    assert d.recent[0][2] == "Period lock set to 2026-03-31" and d.last_activity == d.recent[0]
    assert d.docs_total == 0


def test_queue_filters_and_rows(ws):
    conn = ws.connect()
    a = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE)
    review_queue.enqueue(conn, source="user:bulk-upload", kind="journal_entry", payload={**FEE, "memo": "Pending one"})
    review_queue.reject(conn, a, "RG", "dup")
    pending = q.queue_rows(ws, "Pending", "All types")
    assert [r[6] for r in pending] == ["Pending one"] and pending[0][1] == "Bulk upload" and pending[0][7] == "25.00"
    assert [r[3] for r in q.queue_rows(ws, "Rejected", "All types")] == ["rejected"]
    assert q.queue_rows(ws, "All", "Bank matches") == []
    assert len(q.queue_rows(ws, "All", "Journal entries")) == 2


def test_trial_balance_and_audit_rows_are_readable(ws):
    conn = ws.connect()
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE), "RG")
    tb = {r[0]: r for r in q.trial_balance_rows(ws)}
    assert set(tb) == {"1000", "6100", ""} and tb["6100"][3:] == ["25.00", ""] and tb["1000"][3:] == ["", "25.00"]
    assert tb[""] == ["", "Total", "", "25.00", "25.00"]
    rows = q.audit_rows(ws)
    assert rows[0][3].startswith("Posted journal entry #1") and rows[0][1].endswith("UTC")


def test_queries_never_write(ws):
    """Reading the dashboard and queue leaves the audit chain and every table unchanged."""
    conn = ws.connect()
    review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE)
    snapshot = lambda: [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
                        for t in ("audit_log", "proposals", "journal_entries", "bank_matches")]
    before = snapshot()
    q.dashboard(ws), q.queue_rows(ws, "All"), q.audit_rows(ws), q.trial_balance_rows(ws), q.doc_rows(ws)
    assert snapshot() == before


def test_ui_package_never_writes_ledger_tables_or_calls_private_writers():
    pkg = Path(__file__).resolve().parents[1] / "private_ledger" / "ui"
    for path in pkg.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("_post_approved_entry", "_record_approved_match", "INSERT INTO", "UPDATE journal",
                          "DELETE FROM", "UPDATE proposals", "set_period_lock(conn, None)"):
            assert forbidden not in text, f"{path.name}: {forbidden}"
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("approve", "reject"):
                # The only approve/reject calls in the UI are the review queue's own (named reviewer required).
                assert isinstance(node.value, ast.Name) and node.value.id == "review_queue", path.name


def test_every_ui_component_has_a_unique_name():
    """Two components bound to the same variable silently send one screen's messages to another
    (this happened once with the bulk-upload and batch-approval messages)."""
    path = Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    build = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_app")
    loop_vars = {"row", "acct", "dr", "cr", "lm", "first"}
    seen: dict[str, int] = {}

    def layout_nodes(node):
        """Walk build_app's own statements, not the handler functions defined inside it."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                continue
            yield child
            yield from layout_nodes(child)

    for node in layout_nodes(build):
        names = []
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            f = node.value.func
            is_component = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "gr") or \
                           (isinstance(f, ast.Name) and f.id == "H")
            if is_component:
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.With):
            names = [i.optional_vars.id for i in node.items if isinstance(i.optional_vars, ast.Name)]
        for name in names:
            if name not in loop_vars:
                seen[name] = seen.get(name, 0) + 1
    assert {n: c for n, c in seen.items() if c > 1} == {}
