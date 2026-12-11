"""The Review Queue table (and the posted journal, which follows the same rules) is fully readable at the
minimum supported window width of 1024 px and at 1360 px, light and dark:

* no column header is clipped ("Status", "Validation", "Amount" fully visible);
* a status, a validation result, a date or an amount never breaks onto a second line;
* amounts are right-aligned;
* the table fits without horizontal scrolling.

Information moved out of the table to make room ("Proposed" time, approval time) is still in the detail
view. The browser test renders the real app in Chromium (Playwright for Node, as installed with the
development tools) and measures the rendered text; it is skipped where no such browser is available."""

import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM
from private_ledger import practice
from private_ledger.controls import review_queue
from private_ledger.services import Services
from private_ledger.ui import queries as q
from private_ledger.ui.app import build_app
from private_ledger.ui.theme import CSS

ROOT = Path(__file__).resolve().parents[1]
MEASURE = ROOT / "tests" / "browser" / "table_layout.js"


def handler(demo, name):
    return next(f.fn for f in demo.fns.values() if getattr(getattr(f, "fn", None), "__name__", "") == name)


@pytest.fixture
def practice_books(settings):
    """The practice client after a real session: entries approved (one rejected), the statement
    reconciled, so the queue holds bank matches, split matches, approved and rejected items."""
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    ids = [p["id"] for p in review_queue.list_proposals(conn)]
    review_queue.reject(conn, ids[-1], "RG", "not needed")
    review_queue.approve_batch(conn, ids[:-1], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    svc.reconcile(ws.id, doc, "1000")
    return svc, ws, settings


# ------------------------------------------------------------------ the table's contract (no browser)
def test_columns_widths_and_one_line_rules():
    assert q.QUEUE_HEADERS == ["#", "From", "Type", "Status", "Validation", "Date", "Description", "Amount"]
    assert q.JOURNAL_HEADERS == ["Entry #", "Date", "Memo", "Accounts", "Debits", "Credits", "Approved by", "Status"]
    for headers, widths in ((q.QUEUE_HEADERS, q.QUEUE_WIDTHS), (q.JOURNAL_HEADERS, q.JOURNAL_WIDTHS)):
        assert len(widths) == len(headers) and sum(float(w.rstrip("%")) for w in widths) == 100
    assert [q.QUEUE_HEADERS[c] for c in q.QUEUE_NOWRAP] == ["#", "Status", "Validation", "Date", "Amount"]
    assert [q.QUEUE_HEADERS[c] for c in q.QUEUE_RIGHT] == ["Amount"]
    assert [q.JOURNAL_HEADERS[c] for c in q.JOURNAL_NOWRAP] == ["Entry #", "Date", "Debits", "Credits"]
    assert [q.JOURNAL_HEADERS[c] for c in q.JOURNAL_RIGHT] == ["Debits", "Credits"]
    for c in q.QUEUE_NOWRAP:
        assert f'.pla-grid-queue .body-cell[data-col="{c}"] .cell-wrap span' in CSS
    assert '.pla-grid-queue th[data-heading="7"] .header-content' in CSS            # the Amount header too
    assert ".gradio-container th .header-content { padding: 0 !important; }" in CSS  # no double header padding


def test_rows_use_one_date_and_amount_format(practice_books):
    svc, ws, _ = practice_books
    rows = q.queue_rows(ws, "All")
    assert {r[3] for r in rows} == {"pending", "approved", "rejected"}
    assert {r[2] for r in rows} >= {"Bank match", "Split match", "Journal entry"}
    for r in rows:
        assert len(r) == len(q.QUEUE_HEADERS)
        assert r[5] == "" or (len(r[5]) in (7, 10) and r[5][4] == "-")             # 2026-03 or 2026-03-01
        assert r[7] == "" or r[7].replace("-", "").replace(",", "").replace(".", "").isdigit()
    bank = [r for r in rows if r[2] == "Bank match"]
    assert any(r[7] == "-2,000.00" for r in bank) and any(r[7] == "10,000.00" for r in bank)  # was -2000.00
    assert all(r[1] == "Reconciliation matcher (AI)" for r in bank)
    assert q.table_date("2026-03-14 L7") == "2026-03-14" and q.table_date("2026-03-01 to 2026-03-31") == "2026-03-01"
    assert q.table_amount("(25.00)") == "-25.00" and q.table_amount("n/a") == "n/a" and q.table_amount(None) == ""
    journal = q.journal_rows(q.posted_journal(ws))
    assert all(len(r) == len(q.JOURNAL_HEADERS) and len(r[1]) == 10 for r in journal)


def test_what_left_the_tables_is_in_the_detail_views(practice_books):
    svc, ws, _ = practice_books
    demo = build_app(svc)
    pid = q.queue_rows(ws, "All")[0][0]
    summary = handler(demo, "load_proposal")(ws.id, pid)[0]
    assert "Proposed by" in summary and " UTC" in summary                           # when it was proposed
    entry = q.posted_journal(ws)[0]
    row = q.journal_rows([entry])[0]                                                 # a click on its row
    head = handler(demo, "open_entry")(ws.id, SimpleNamespace(row_value=row))[1]
    assert f"Approved and posted by {entry['approved_by']} on " in head and " UTC" in head


# ------------------------------------------------------------------ rendered in a real browser
def _node_with_playwright():
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        return None
    try:
        root = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=60).stdout.strip()
        env = {**os.environ, "NODE_PATH": root}
        ok = subprocess.run([node, "-e", "require('playwright').chromium.executablePath()"], env=env,
                            capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    return (node, env) if ok else None


SERVE = textwrap.dedent("""
    import sys
    from pathlib import Path
    sys.path[:0] = [sys.argv[2], sys.argv[3]]
    from conftest import FakeChat, FakeEmbedder
    from private_ledger.config import Settings
    from private_ledger.services import Services
    from private_ledger.ui.app import build_app, launch_kwargs

    svc = Services(Settings(data_dir=Path(sys.argv[1]), chunk_size=400, chunk_overlap=50),
                   embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda *a, **k: "")
    kw = {**launch_kwargs(svc), "server_name": "127.0.0.1", "server_port": int(sys.argv[4]), "inbrowser": False}
    build_app(svc).queue(default_concurrency_limit=1).launch(**kw)
""")


@pytest.mark.parametrize("width,mode", [(1024, "light"), (1360, "dark")])
def test_review_queue_and_journal_render_readably(practice_books, width, mode):
    browser = _node_with_playwright()
    if browser is None:
        pytest.skip("no Chromium with Playwright for Node on this machine")
    node, env = browser
    svc, ws, settings = practice_books
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-c", SERVE, str(settings.data_dir), str(ROOT / "tests"), str(ROOT),
                               str(port)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              env={**os.environ, "BROWSER": "true"})
    try:
        url = f"http://127.0.0.1:{port}/"
        for _ in range(120):
            try:
                urllib.request.urlopen(url, timeout=2)
                break
            except OSError:
                assert server.poll() is None, server.stderr.read().decode()[-2000:]
                time.sleep(0.5)
        run = subprocess.run([node, str(MEASURE), url, "Practice", str(width), mode], env=env,
                             capture_output=True, text=True, timeout=240)
        assert run.returncode == 0, run.stderr[-2000:]
        queue, journal = (json.loads(line) for line in run.stdout.strip().splitlines()[-2:])
    finally:
        server.terminate()
        server.wait(timeout=30)

    assert queue["headers"] == q.QUEUE_HEADERS and queue["rows"] >= 10
    assert journal["headers"] == q.JOURNAL_HEADERS and journal["rows"] >= 6
    for table in (queue, journal):
        assert table["clipped"] == [], table["clipped"]         # every header fully visible
        assert table["wrapped"] == [], table["wrapped"]         # statuses, dates, amounts on one line
        assert table["notRight"] == [], table["notRight"]       # amounts right-aligned
        assert table["hscroll"] is False and table["pageHscroll"] is False
    assert queue["detail"].startswith("Proposed by ") and queue["detail"].endswith(" UTC")
    assert journal["detail"].startswith("Approved and posted by RG on ")
