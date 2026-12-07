"""First-run clarity: the practice client's guided path, sample labelling, collapsed help."""

from conftest import FakeChat, FakeEmbedder
from private_ledger import practice
from private_ledger.controls import review_queue
from private_ledger.reports import reconciliation as recon_report
from private_ledger.services import Services
from private_ledger.ui import components as ui
from private_ledger.ui import queries as q


def test_practice_path_names_the_exact_next_click_at_every_step(settings, tmp_path):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    assert q.is_practice(ws) and not q.is_practice(svc.workspaces.create("Real Co"))

    step, what, click = q.practice_step(ws)
    assert (step, what) == (1, "Approve the 7 sample journal entries") and "Select all shown" in click
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")

    step, what, click = q.practice_step(ws)
    assert step == 2 and "practice_bank_statement.csv" in click and "Process end to end" in click
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    r = svc.process_statement(ws.id, doc, "1000")

    step, what, click = q.practice_step(ws)
    assert step == 3 and what.startswith("Approve the 5 proposals") and "Approve selected" in click
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")

    step, _, click = q.practice_step(ws)
    assert step == 4 and "Download workpaper (PDF)" in click
    r = svc.process_statement(ws.id, doc, "1000")
    recon_report.export_pdf(ws, r.recon, "RG", tmp_path)

    step, what, click = q.practice_step(ws)
    assert (step, what) == (5, "Practice path complete") and "+ New client" in click


def test_sample_data_pill_and_collapsed_tips():
    html = ui.header_html(ui.HeaderState("Practice Co (sample data)", sample=True))
    assert "Sample data" in html
    assert "Sample data" not in ui.header_html(ui.HeaderState("Acme"))
    tip = ui.tip("How to reverse an entry", "Click the entry.")
    assert tip.startswith('<details class="pla-tip"><summary>How to reverse an entry</summary>') and " open" not in tip
