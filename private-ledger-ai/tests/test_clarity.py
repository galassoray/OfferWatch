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
    assert (step, what) == (1, "Approve the 7 sample journal entries") and "Select All Shown" in click
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")

    step, what, click = q.practice_step(ws)
    assert step == 2 and "practice_bank_statement.csv" in click and "Process End to End" in click
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    r = svc.process_statement(ws.id, doc, "1000")

    step, what, click = q.practice_step(ws)
    # 5 matches + a "needs your judgment" note for the interest line no entry could be drafted for.
    assert step == 3 and what.startswith("Approve the 6 proposals") and "Approve Selected" in click
    assert [review_queue.get_proposal(conn, p)["kind"] for p in r.note_proposal_ids] == ["review_note"]
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")

    step, _, click = q.practice_step(ws)
    assert step == 4 and "Download Workpaper (PDF)" in click
    r = svc.process_statement(ws.id, doc, "1000")
    recon_report.export_pdf(ws, r.recon, "RG", tmp_path)

    step, what, click = q.practice_step(ws)
    assert (step, what) == (5, "Practice path complete") and "+ New Client" in click


def test_the_extra_pass_for_a_drafted_entry_is_explained(settings, tmp_path):
    import json
    interest = {"decision": "propose", "entries": [{
        "date": "2026-03-31", "memo": "March interest earned",
        "lines": [{"account": "1000", "debit": "1.25"}, {"account": "4000", "credit": "1.25"}],
        "rationale": "The statement shows interest earned of 1.25.", "citations": ["S1"]}]}
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: json.dumps(interest))
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    approve_all = lambda: review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")  # noqa
    approve_all()
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    svc.process_statement(ws.id, doc, "1000")
    assert q.practice_step(ws)[1] == "Approve the 6 proposals the reconciliation made"
    approve_all()
    assert q.practice_step(ws)[0] == 4 and "approve it and process once more" in q.practice_step(ws)[2]
    svc.process_statement(ws.id, doc, "1000")
    step, what, _ = q.practice_step(ws)
    assert step == 3 and what.startswith("Approve the 1 new match for the entries you just approved")
    approve_all()
    r = svc.process_statement(ws.id, doc, "1000")
    recon_report.export_pdf(ws, r.recon, "RG", tmp_path)
    assert q.practice_step(ws)[0] == 5


def test_sample_data_pill_and_collapsed_tips():
    html = ui.header_html(ui.HeaderState("Practice Co (sample data)", sample=True))
    assert "Sample data" in html
    assert "Sample data" not in ui.header_html(ui.HeaderState("Acme"))
    tip = ui.tip("How to reverse an entry", "Click the entry.")
    assert tip.startswith('<details class="pla-tip"><summary>How to reverse an entry</summary>') and " open" not in tip


def test_log_location_and_support_sentence(tmp_path):
    kind, title, body = ui.log_status(tmp_path / "logs")
    assert title == "Error logs and getting help" and "No errors have been logged." in body
    assert ui.SUPPORT_SENTENCE in body and str(tmp_path / "logs") in body
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "error-20261207T010000Z.txt").write_text("x")
    assert "Latest: error-20261207T010000Z.txt (1 in total)." in ui.log_status(tmp_path / "logs")[2]


def test_every_export_carries_the_same_provenance(settings, tmp_path):
    import io
    import re

    from pypdf import PdfReader

    from private_ledger.agents import month_end
    from private_ledger.controls import audit
    from private_ledger.reports import journal as journal_report
    from private_ledger.reports import month_end as month_end_report
    from private_ledger.reports import trial_balance as tb_report

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    recon = svc.reconcile(ws.id, doc, "1000")
    stamp = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC")
    files = [
        journal_report.export_journal(ws, q.posted_journal(ws), "RG", tmp_path)[0],
        tb_report.export_csv(ws, q.trial_balance(ws), "RG", tmp_path, audit.utc_now()).download,
        month_end_report.export_csv(ws, month_end.build_checklist(ws, "2026-03"), "RG", tmp_path,
                                    audit.utc_now()).download,
        recon_report.export_report(ws, recon, "RG", tmp_path),
    ]
    for f in files:
        text = f.read_text(encoding="utf-8-sig")
        assert "Generated locally by Private Ledger AI" in text and ws.name in text, f.name
        assert "Generated at (UTC)" in text and stamp.search(text) and "SHA-256" in text and "event #" in text, f.name
    pdf = recon_report.export_pdf(ws, recon, "RG", tmp_path)
    page = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.saved.read_bytes())).pages)
    for needle in ("Generated locally by Private Ledger AI", ws.name, "Integrity:", "Audit checkpoint: event #",
                   "Prepared by", "Reviewed by", "Signature"):
        assert needle in page, needle
    assert stamp.search(page)


def test_readme_quotes_what_the_app_actually_says():
    from pathlib import Path

    from private_ledger.ui import agent_view, errors

    readme = " ".join((Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").split())
    said = [agent_view.explain_decline("No proposal made: x", [{"code": "weak_evidence"}])[0].split(" Upload")[0],
            agent_view.explain_decline("No proposal made: x", [{"code": "duplicate"}])[0].split(" (posted")[0],
            errors.explain(PermissionError("x")).split(".")[0], ui.SUPPORT_SENTENCE]
    for text in said:
        assert text in readme, text


def test_client_switch_blanks_first_then_refreshes():
    """One instant reset on client.change; every other switch handler is chained after it (switch.then),
    so a refresh can never be overwritten by the reset (the KPI cards once vanished that way)."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "app.py").read_text(encoding="utf-8")
    assert src.count("client.change(") == 1 and "switch = client.change(" in src and "queue=False" in src
    assert src.count("switch.then(") >= 15
