"""H5 regression (installed app): after the application is fully closed and opened again, Bank
Reconciliation shows the latest completed run of the selected statement and account, with its summary
card and status, whichever way the screen is reached (tab first, then client; or client first).

The run is made in this process; the reopened app is a NEW Python process on the same data folder, so
nothing in memory carries over. The load only reads the audit trail: nothing is matched or drafted."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM
from private_ledger import practice
from private_ledger.controls import review_queue
from private_ledger.reports import reconciliation as recon_report
from private_ledger.services import Services
from private_ledger.ui.app import build_app

ROOT = Path(__file__).resolve().parents[1]

REOPEN = textwrap.dedent("""
    import json, sys
    from pathlib import Path
    sys.path[:0] = [sys.argv[2], sys.argv[3]]
    from conftest import FakeChat, FakeEmbedder
    from private_ledger.config import Settings
    from private_ledger.services import Services
    from private_ledger.ui.app import build_app

    svc = Services(Settings(data_dir=Path(sys.argv[1]), chunk_size=400, chunk_overlap=50),
                   embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda *a, **k: "")
    demo = build_app(svc)
    fn = {getattr(f.fn, "__name__", ""): f.fn for f in demo.fns.values()}
    cid = sys.argv[4]
    db = svc.workspace(cid).connect()
    counts = lambda: [db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("proposals", "journal_entries", "bank_matches", "audit_log")]
    before = counts()
    # the client chosen in the reopened window: the instant first step of the switch, as wired
    switch = next(f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "switch_view")
    view = {o._id: v for o, v in switch.fn(cid).items()}
    tab = next(f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "recon_open")
    _, doc_box, acct_box, key_state = (b._id for b in tab.inputs)
    shown = view[tab.outputs[0]._id]
    value = lambda u: u.get("value") if isinstance(u, dict) else u.value
    print(json.dumps({"doc": value(view[doc_box]), "acct": value(view[acct_box]), "shown": shown,
                      "key": view[key_state], "unchanged": counts() == before}))
""")


@pytest.fixture
def reconciled(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    run = svc.reconcile(ws.id, doc, "1000")
    return svc, ws, doc, run, settings


def test_a_reopened_app_shows_the_latest_run_and_its_status(reconciled):
    svc, ws, doc, run, settings = reconciled
    expected = recon_report.current_state(ws, run)
    assert expected.label == "Awaiting review: 5 matches still pending"
    reopened = subprocess.run([sys.executable, "-c", REOPEN, str(settings.data_dir), str(ROOT / "tests"), str(ROOT),
                               ws.id], capture_output=True, text=True, timeout=180, cwd=ROOT)
    assert reopened.returncode == 0, reopened.stderr[-2000:]
    r = json.loads(reopened.stdout.strip().splitlines()[-1])
    assert (r["doc"], r["acct"]) == (doc, "1000")
    shown = r["shown"]                         # what the first screen update after choosing the client shows
    assert "No reconciliation run yet" not in shown and "Loading" not in shown
    assert "Latest reconciliation:" in shown and "practice_bank_statement.csv · 2026-03-01 to 2026-03-31" in shown
    assert expected.sentence in shown and "Statement closing balance" in shown and "Unexplained difference" in shown
    assert r["key"].startswith(f"{doc}:1000:") and r["unchanged"]    # read-only: nothing matched or drafted


def walk_up(demo, fn_id):
    """The chain of event functions from ``fn_id`` back to the event that started it."""
    chain = []
    while fn_id is not None:
        f = demo.fns[fn_id]
        chain.append(f)
        fn_id = f.trigger_after
    return chain[::-1]


def test_choosing_a_client_loads_the_latest_run_whatever_tab_is_open(reconciled):
    """Bank Reconciliation already on screen when the client is chosen (no "tab opened" event follows):
    the client switch's own first, instant step puts the run on screen; opening the tab loads it too."""
    svc, ws, doc, run, _ = reconciled
    demo = build_app(svc)
    client_box = next(b for b in demo.blocks.values() if getattr(b, "label", None) == "Client workspace")
    first = [f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "switch_view"]
    assert len(first) == 1 and first[0].trigger_after is None and first[0].queue is False
    assert (client_box._id, "change") in [(t[0], t[1]) for t in first[0].targets]
    tab = next(f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "recon_open")
    assert {o._id for o in tab.outputs} <= {o._id for o in first[0].outputs}
    # no later step of the switch blanks the reconciliation area again
    for f in demo.fns.values():
        chain, g = [], f
        while g.trigger_after is not None:
            g = demo.fns[g.trigger_after]
            chain.append(g)
        if first[0] in chain:
            assert tab.outputs[0]._id not in {o._id for o in f.outputs}, getattr(f.fn, "__name__", "")
    opened = [[getattr(f.fn, "__name__", "") for f in walk_up(demo, i)] for i, f in demo.fns.items()
              if getattr(f.fn, "__name__", "") == "recon_open"]
    assert any("recon_choices" in c for c in opened), "opening the tab still loads it too"


def test_a_failed_load_never_blocks_the_switch(reconciled, monkeypatch):
    svc, ws, doc, run, _ = reconciled
    demo = build_app(svc)
    switch = next(f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "switch_view")
    monkeypatch.setattr(recon_report, "result_from_run", lambda *a: 1 / 0)
    view = {o._id: v for o, v in switch.fn(ws.id).items()}
    tab = next(f for f in demo.fns.values() if getattr(f.fn, "__name__", "") == "recon_open")
    assert "Loading the latest reconciliation" in view[tab.outputs[0]._id]    # then opening the tab retries


def test_a_newer_run_replaces_the_one_on_screen(reconciled):
    svc, ws, doc, run, _ = reconciled
    demo = build_app(svc)
    fn = {getattr(f.fn, "__name__", ""): f.fn for f in demo.fns.values()}
    first = fn["recon_open"](ws.id, doc, "1000", "")
    assert all(x == {"__type__": "update"} for x in fn["recon_open"](ws.id, doc, "1000", first[-1]))
    svc.reconcile(ws.id, doc, "1000")                                 # e.g. Prepare Period Close ran it again
    again = fn["recon_open"](ws.id, doc, "1000", first[-1])
    assert again[-1] != first[-1] and "Latest reconciliation:" in again[0]
