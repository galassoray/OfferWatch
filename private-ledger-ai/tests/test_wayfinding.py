"""Wayfinding: Home names one next action, the workflow strip says where the client stands and what
comes next on each workflow screen, every link opens a real screen, and the main tabs keep their names
while being grouped. Read-only throughout: nothing here posts, matches or locks."""

import re
from pathlib import Path

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM
from private_ledger import navigation, practice
from private_ledger.controls import review_queue
from private_ledger.services import Services
from private_ledger.ui import components as ui
from private_ledger.ui import queries as q

APP = (Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "app.py").read_text(encoding="utf-8")
THEME = (Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "theme.py").read_text(encoding="utf-8")


@pytest.fixture
def practice_client(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    return svc, ws


def state(f):
    return {s.key: (s.state, s.status) for s in f.steps}


def counts(ws):
    conn = ws.connect()
    try:
        return [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("journal_entries", "proposals", "bank_matches", "audit_log")]
    finally:
        conn.close()


def test_the_workflow_follows_the_practice_client_through_a_close(practice_client):
    svc, ws = practice_client
    before = counts(ws)
    f = q.workflow(ws)
    assert counts(ws) == before                                   # reading the workflow changes nothing
    assert [s.key for s in f.steps] == ["docs", "journal", "review", "recon", "close"]
    assert [s.number for s in f.steps] == [1, 2, 3, 4, 5]
    st = state(f)
    assert st["docs"][0] == "done" and st["journal"] == ("attn", "7 entries drafted, to review")
    assert st["review"][0] == "attn" and st["review"][1].startswith("7 waiting")
    assert st["recon"] == ("todo", "No statement reconciled yet")
    d = q.dashboard(ws)
    title, _, button, target = q.primary_action(d, f)
    assert target in ("review", "review_high") and "Review" in button
    nxt = q.flow_next(f, "recon")
    assert nxt[1] == navigation.queue("entries") and "matching only sees posted entries" in nxt[0]

    # approve the entries: the queue is clear, the next step is the reconciliation
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    conn.close()
    f = q.workflow(ws)
    assert state(f)["review"] == ("done", "Nothing waiting") and state(f)["journal"] == ("done", "7 posted")
    text, target, link = q.flow_next(f, "review")
    assert "reconciliation" in text and target == navigation.screen("recon") and link == "Open Bank Reconciliation"
    assert q.primary_action(q.dashboard(ws), f)[3] == navigation.screen("recon")

    # reconcile: matches wait for approval, the strip and Home both send the reviewer to them
    doc = ws.connect().execute("SELECT id FROM documents").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")
    f = q.workflow(ws)
    assert f.pending_matches == 5
    text, target, _ = q.flow_next(f, "recon")
    assert target == navigation.queue("matches") and "5 proposed matches" in text
    assert state(f)["review"][0] == "attn"
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn, status="pending")], "RG")
    conn.close()
    svc.reconcile(ws.id, doc, "1000")
    f = q.workflow(ws)
    assert f.recon_target == navigation.recon(doc, "1000")
    if f.unmatched:                       # the interest line: Home points at the reconciliation itself
        assert state(f)["recon"][0] == "attn" and "statement line" in state(f)["recon"][1]
        assert q.primary_action(q.dashboard(ws), f)[3] in (f.recon_target, "review", "review_high")


def test_every_target_the_wayfinding_uses_resolves_to_a_screen(practice_client):
    svc, ws = practice_client
    f = q.workflow(ws)
    targets = [s.target for s in f.steps]
    for key in ("docs", "journal", "review", "recon", "close"):
        hint = q.flow_next(f, key)
        if hint and hint[1]:
            targets.append(hint[1])
    targets.append(q.primary_action(q.dashboard(ws), f)[3])
    for t in targets:
        if t in ("review", "review_high"):
            continue
        assert navigation.resolve(ws, t).ok, t
    for name, (tab, sub, _) in navigation.SCREENS.items():   # every screen exists in the interface
        assert f'id="{tab}"' in APP, name
        if sub:
            assert f'id="{sub}"' in APP, name
    assert navigation.resolve(ws, navigation.screen("draft")).subtab == "je_ai"
    assert navigation.resolve(ws, navigation.screen("bulk")).subtab == "je_bulk"


def test_the_strip_marks_where_you_are_and_escapes_text():
    steps = [q.FlowStep("docs", 1, "Documents", "screen:docs", "2 documents", "done"),
             q.FlowStep("review", 3, "Review Queue", "queue:pending", "<b>3</b> waiting", "attn")]
    html = ui.workflow_html(steps, "review", ("Approve <them>", "queue:matches", "Review matches"))
    assert html.count('aria-current="step"') == 1 and "You are here" in html
    assert 'href="#nav:queue:pending"' in html and 'href="#nav:screen:docs"' in html
    assert "&lt;b&gt;3&lt;/b&gt;" in html and "Approve &lt;them&gt;" in html and "<b>3</b>" not in html
    assert 'href="#nav:queue:matches"' in html and "Next" in html
    plain = ui.workflow_html(steps)                                 # Home: no current step, no hint
    assert "aria-current" not in plain and "pla-flow-next" not in plain
    card = ui.kpi("Waiting for review", "3", "1 high priority", "attn", "queue:high", "Open the Review Queue")
    assert card.startswith('<a class="pla-kpi pla-kpi-link attn" href="#nav:queue:high"')
    assert ui.kpi("Audit", "Verified").startswith('<div class="pla-kpi')     # without a target: unchanged
    chips = ui.shortcuts_html([("Trial balance", "screen:trial-balance")])
    assert 'href="#nav:screen:trial-balance"' in chips


def test_main_tabs_keep_their_names_and_order_and_are_grouped():
    tabs = re.findall(r'gr\.Tab\("([^"]+)", id="(\w+)"\)', APP)
    main = [t for t in tabs if t[1] in ("home", "docs", "ask", "journal", "review", "recon", "close", "audit",
                                        "system")]
    assert main == [("Home", "home"), ("Documents", "docs"), ("Ask", "ask"), ("Journal Entries", "journal"),
                    ("Review Queue", "review"), ("Bank Reconciliation", "recon"), ("Close & Review", "close"),
                    ("Audit & Controls", "audit"), ("System", "system")]
    for group, tab in (("Daily work", "home"), ("Review & reconcile", "review"), ("Close", "close"),
                       ("Controls", "audit")):
        # a visual label with empty alternative text: the tab's accessible name stays its own
        assert f'button[data-tab-id="{tab}"]::before {{ content: "{group}"; content: "{group}" / ""; }}' in THEME
    for n in (5, 7, 8):          # Gradio measures a hidden copy of the tabs: it gets the same divider width
        assert f".tab-container.visually-hidden > button:nth-of-type({n})" in THEME


def test_every_workflow_screen_carries_the_strip_and_refreshes_it():
    for box, tab in (("flow_docs", "docs"), ("flow_journal", "journal"), ("flow_review", "review"),
                     ("flow_recon", "recon"), ("flow_close", "close")):
        assert f'{box} = H(elem_classes="pla-flowbox")' in APP
        assert f'"{tab}": {box}' in APP
    assert "switch.then(flow_all" in APP
    assert 'tab_.select(lambda c, k=key: flow_strip(c, k)' in APP
    assert APP.count('lambda c: flow_strip(c, "review"), [client], [flow_review]') == 2   # after decisions
    assert APP.count('lambda c: flow_strip(c, "recon"), [client], [flow_recon]') == 2     # after matching runs


def test_a_new_client_is_sent_to_documents_first(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspaces.create("Harbor Dental LLC", "RG")
    f = q.workflow(ws)
    assert state(f)["docs"] == ("todo", "Nothing uploaded yet")
    assert q.primary_action(q.dashboard(ws), f)[3] == navigation.screen("docs")
    for key in ("journal", "review", "recon"):
        assert q.flow_next(f, key)[1] == navigation.screen("docs"), key
    assert "below" in q.flow_next(f, "docs")[0]
