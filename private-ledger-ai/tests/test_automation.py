"""Automated runs only prepare work: every proposal they produce is pending in the Review Queue,
no approval, posting or matching writer is reachable, and every proposal is traceable to its run."""

import json
import re

import pytest

from conftest import FakeChat, FakeEmbedder, workbook_text
from private_ledger import practice
from private_ledger.agents import document_batch, runctx
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.services import Services

INVOICE = ("INVOICE 2041\nAcme Plumbing LLC bills Smith Co\nInvoice date: April 3, 2026\n"
           "Pipe repair services 1,000.00\nSales tax 8% 80.00\nTotal due 1,080.00\n")
RECEIPT = "RECEIPT Office Depot April 9, 2026\nPrinter paper 120.00\nBank card fee 30.00\nPaid by debit card\n"
WRITERS = ((review_queue, "approve"), (review_queue, "reject"), (review_queue, "approve_batch"),
           (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
           (reconciliation, "_record_approved_group"), (reconciliation, "_record_approved_unmatch"))
TABLES = ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_voids")


def entry_for(text: str) -> dict | None:
    if "INVOICE 2041" in text:
        return {"date": "2026-04-03", "memo": "Invoice 2041 to Smith Co",
                "lines": [{"account": "1100", "debit": "1080.00"}, {"account": "4000", "credit": "1000.00"},
                          {"account": "2200", "credit": "80.00"}],
                "rationale": "Invoice 2041: services 1,000.00 plus sales tax 80.00.", "citations": ["S1"]}
    if "RECEIPT Office Depot" in text:
        return {"date": "2026-04-09", "memo": "Office Depot supplies and card fee",
                "lines": [{"account": "6000", "debit": "120.00"}, {"account": "6100", "debit": "30.00"},
                          {"account": "1000", "credit": "150.00"}],
                "rationale": "Receipt: paper 120.00 and card fee 30.00, paid by debit card.", "citations": ["S1"]}
    if "INVOICE 3001" in text:              # the model invents an amount the document does not show
        return {"date": "2026-04-05", "memo": "Invoice 3001 to Jones Co",
                "lines": [{"account": "1100", "debit": "999.00"}, {"account": "4000", "credit": "999.00"}],
                "rationale": "Invoice 3001.", "citations": ["S1"]}
    m = re.search(r"date (\d{4}-\d{2}-\d{2}), description '([^']*)', amount (-?[\d,]+\.\d\d)", text)
    if m:
        day, desc, amt = m.groups()
        cents = float(amt.replace(",", ""))
        a = f"{abs(cents):.2f}"
        lines = ([{"account": "1000", "debit": a}, {"account": "4000", "credit": a}] if cents > 0 else
                 [{"account": "6100", "debit": a}, {"account": "1000", "credit": a}])
        return {"date": day, "memo": desc, "lines": lines, "rationale": f"Statement line {desc} {amt}.",
                "citations": ["S1"]}
    return None


class RouterLLM:
    """Answers like the local model would for each agent's prompt."""

    def __init__(self):
        self.calls = []

    def __call__(self, messages, schema):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.calls.append(system[:40])
        if "You summarize ONE client document" in system:
            kind = "invoice" if "INVOICE" in user else "receipt" if "RECEIPT" in user else "bank_statement"
            amount = re.search(r"\d[\d,]*\.\d\d", user.split("[S1]", 1)[-1])
            return json.dumps({"doc_type": kind, "summary": f"A {kind} [S1].",
                               "facts": [{"label": "Amount", "value": amount.group(0), "source": "S1"}] if amount else []})
        if "junior accountant" in system and "describe ONE transaction" in messages[1]["content"]:
            listing = messages[1]["content"].split("describe ONE transaction")[1].split("Amounts shown")[0]
            return json.dumps({"decision": "propose", "entries": [{
                "date": "2026-04-20", "memo": "Invoice 2041 paid by Smith Co",
                "lines": [{"account": "1000", "debit": "1080.00"}, {"account": "4000", "credit": "1000.00"},
                          {"account": "2200", "credit": "80.00"}],
                "rationale": "The invoice shows 1,000.00 plus 80.00 tax; the receipt shows 1,080.00 received.",
                "citations": re.findall(r"\bS\d+\b", listing)}]})
        if "junior accountant" in system:
            entry = entry_for(messages[1]["content"])
            return json.dumps({"decision": "propose", "entries": [entry]} if entry else
                              {"decision": "no_entry", "reason": "nothing to record"})
        return json.dumps({"lines": []})


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def forbid_writers(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("an automated run reached a decision, posting or matching writer")
    for target, name in WRITERS:
        monkeypatch.setattr(target, name, forbidden)


@pytest.fixture
def client(settings, tmp_path):
    llm = RouterLLM()
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    for name, text in (("invoice_2041.txt", INVOICE), ("receipt_office_depot.txt", RECEIPT)):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert svc.ingest(ws.id, [(path, name)])[0].status == "indexed"
    return svc, ws, ws.connect(), llm


def runs(conn, agent=None):
    rows = conn.execute("SELECT target, details FROM audit_log WHERE action = 'agent.run' ORDER BY seq").fetchall()
    return [(r["target"], json.loads(r["details"])) for r in rows if agent is None or r["target"] == f"agent:{agent}"]


# --------------------------------------------------------------------------- 1. batch documents
def test_batch_processing_only_queues_proposals_and_reports_each_document(client, monkeypatch):
    svc, ws, conn, llm = client
    forbid_writers(monkeypatch)
    before = counts(conn)
    new = document_batch.new_document_ids(ws)
    assert len(new) == 3                                      # statement, invoice, receipt (none cited yet)
    r = svc.process_documents(ws.id)
    assert counts(conn) == before
    status = {o.name: o.status for o in r.outcomes}
    assert status == {"practice_bank_statement.csv": "statement", "invoice_2041.txt": "entries_proposed",
                      "receipt_office_depot.txt": "entries_proposed"}
    inv = next(o for o in r.outcomes if o.name == "invoice_2041.txt")
    assert inv.doc_type == "invoice" and inv.type_check == "confirmed" and inv.evidence == "strong"
    for pid in r.proposal_ids:
        row = review_queue.get_proposal(conn, pid)
        assert row["status"] == "pending" and row["kind"] == "journal_entry" and row["source"] == "agent:journal-drafter"
    # Traceability: one summary event, and every child run carries the same batch id.
    (summary,) = [d for t, d in runs(conn, "document-batch")]
    assert summary["batch"] and summary["proposal_ids"] == r.proposal_ids == sorted(r.proposal_ids)
    children = [d for t, d in runs(conn) if d.get("batch_id") == r.batch_id and not d.get("batch")]
    assert {"journal-drafter", "document-summarizer"} <= {c.get("batch_kind") and t for t, c in
                                                          [(x[0].split(":")[1], x[1]) for x in runs(conn)
                                                           if x[1].get("batch_id") == r.batch_id]}
    assert len(children) == 5 and all(c["batch_kind"] == "document-batch" for c in children)
    # Processed documents are no longer "new"; a second run has nothing to do.
    assert document_batch.new_document_ids(ws) == []


def test_batch_stops_between_documents_when_asked(client):
    svc, ws, conn, llm = client
    ids = document_batch.new_document_ids(ws)
    seen = []

    def stop_after_first():
        return len(seen) >= 1

    r = document_batch.process_documents(ws, ids, summarize=lambda d: seen.append(d) or svc.summarize_document(ws.id, d),
                                         draft=lambda d: svc.draft_entry(ws.id, "", document_id=d), actor="RG",
                                         chat_model="m", should_stop=stop_after_first)
    assert r.stopped and [o.status for o in r.outcomes][1:] == ["stopped", "stopped"]
    assert "stopped early at your request" in r.message
    svc.stop_automation(ws.id)
    assert runctx.stop_requested(ws.id)
    svc.process_documents(ws.id, [])                          # a new run clears an old stop request
    assert not runctx.stop_requested(ws.id)


def test_batch_never_reads_another_clients_documents(client, settings):
    svc, ws, conn, llm = client
    other = svc.workspaces.create("Other Co")
    calls = len(llm.calls)
    r = svc.process_documents(other.id, document_batch.new_document_ids(ws))
    assert all(o.status == "skipped" for o in r.outcomes) and len(llm.calls) == calls
    assert review_queue.list_proposals(other.connect()) == []


# ---------------------------------------------------------------------- 2. end-to-end statement
def test_end_to_end_raises_review_notes_for_lines_that_point_at_existing_entries(settings, tmp_path, monkeypatch):
    from test_recon_depth import BOOKED, STATEMENT, post

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspaces.create("Depth Co")
    conn = ws.connect()
    for b in BOOKED:
        post(conn, *b)
    path = tmp_path / "march.csv"
    path.write_text(STATEMENT, encoding="utf-8")
    doc = svc.ingest(ws.id, [(path, path.name)])[0].document_id
    forbid_writers(monkeypatch)
    before = counts(conn)
    steps = []
    r = svc.process_statement(ws.id, doc, "1000", progress=lambda f, d: steps.append((f, d)))
    assert counts(conn) == before and r.status == "completed"
    notes = [review_queue.get_proposal(conn, p) for p in r.note_proposal_ids]
    rules = sorted(json.loads(n["payload"])["rule"] for n in notes)
    assert rules == ["reconciliation:booked_backwards", "reconciliation:other_account",
                     "reconciliation:possible_duplicate", "reconciliation:timing", "reconciliation:transposed_digits"]
    assert all(n["kind"] == "review_note" and n["status"] == "pending" for n in notes)
    dup = next(json.loads(n["payload"]) for n in notes if "duplicate" in json.loads(n["payload"])["rule"])
    assert dup["severity"] == "high" and dup["entry_ids"] == [5] and dup["document_ids"] == [doc]
    assert len(r.entry_proposal_ids) == 1                          # interest earned, the only missing line
    assert [d for _, d in steps][0].startswith("Step 1 of 5") and steps[-1] == (1.0, "Done")
    assert [s.name for s in r.steps][4] == "Raise review notes"
    # Every child run of this end-to-end run carries its batch id.
    tagged = {t for t, d in runs(conn) if d.get("batch_id") == r.batch_id}
    assert {"agent:reconciliation-matcher", "agent:exception-drafter", "agent:journal-drafter",
            "agent:statement-processor"} <= tagged
    # A second run does not raise the same notes again.
    again = svc.process_statement(ws.id, doc, "1000")
    assert again.note_proposal_ids == [] and "already raised earlier" in next(
        s.detail for s in again.steps if s.name == "Raise review notes")


# -------------------------------------------------------------------------- 3. month-end pack
def test_month_end_pack_prepares_everything_and_only_queues_review_notes(client, tmp_path, monkeypatch):
    svc, ws, conn, llm = client
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents WHERE original_name = 'practice_bank_statement.csv'").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")                  # matches proposed, interest line left open
    forbid_writers(monkeypatch)
    before = counts(conn)
    pending_before = {p["id"] for p in review_queue.list_proposals(conn)}
    pack = svc.prepare_month_end_pack(ws.id, "2026-03")
    assert counts(conn) == before
    new = [review_queue.get_proposal(conn, p) for p in pack.proposal_ids]
    assert new and all(p["kind"] == "review_note" and p["status"] == "pending" for p in new)
    assert {p["id"] for p in review_queue.list_proposals(conn)} == pending_before | set(pack.proposal_ids)
    assert [u["description"] for u in pack.unmatched] == ["Interest earned"]
    assert pack.priority and [p.rank for p in pack.priority] == list(range(1, len(pack.priority) + 1))
    assert {p.proposal_id for p in pack.priority} == {p["id"] for p in review_queue.list_proposals(conn)}
    assert pack.export.saved.suffix == ".xlsx"
    text = workbook_text(pack.export.saved)
    for section in ("Month-end checklist", "Statement lines still unmatched", "Suggested review order",
                    "Findings raised by this run", "Generated locally by Private Ledger AI", pack.batch_id):
        assert section in text, section
    assert audit.recent(conn, 1)[0]["action"] == "agent.run"
    assert any(e["action"] == "month_end.pack_exported" for e in audit.recent(conn, 5))
    tagged = {t for t, d in runs(conn) if d.get("batch_id") == pack.batch_id}
    assert {"agent:anomaly-reviewer", "agent:month-end-checklist", "agent:close-pack"} <= tagged


def test_review_order_puts_decisions_first_and_quick_approvals_later(services):
    from private_ledger.controls import period
    from private_ledger.controls.priority import review_priority
    from private_ledger.entries.common import read_chart

    ws = services.workspaces.create("Order Co")
    conn = ws.connect()
    fee = {"date": "2026-03-10", "memo": "Fee", "lines": [{"account": "6100", "debit": "5.00"},
                                                         {"account": "1000", "credit": "5.00"}]}
    posted = review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                                                             payload={**fee, "date": "2026-04-02"}), "RG")
    low = review_queue.enqueue(conn, source="user:JD", kind="review_note",
                               payload={"title": "Low note", "severity": "low", "finding": "Something minor here"})
    manual = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload={**fee, "date": "2026-04-05"})
    locked = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=fee)
    high = review_queue.enqueue(conn, source="user:JD", kind="review_note",
                                payload={"title": "High note", "severity": "high", "finding": "Something serious here"})
    from private_ledger.controls import corrections
    reversal = corrections.propose_reversal(conn, posted.journal_entry_id, "2026-04-20", "JD", "Wrong account used")
    period.set_period_lock(conn, "2026-03-31", "RG", "March closed")
    order = [p.proposal_id for p in review_priority(conn, read_chart(ws), period.get_period_lock(conn))]
    assert order == [locked, high, reversal, manual, low]
    groups = {p.proposal_id: p.group_name for p in review_priority(conn, read_chart(ws), "2026-03-31")}
    assert groups[locked] == "Fix or reject first" and groups[manual] == "Entry: quick approval"


# ------------------------------------------------------------------- 5. hands-off preparation
@pytest.fixture
def dropped(tmp_path):
    files = []
    for name, text in (("hands_invoice.txt", INVOICE), ("hands_receipt.txt", RECEIPT)):
        path = tmp_path / "drop" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        files.append((path, name))
    return files


@pytest.fixture
def books(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    return svc, ws, conn


def test_hands_off_prepares_a_complete_package_and_only_enqueues(books, dropped, monkeypatch):
    svc, ws, conn = books
    forbid_writers(monkeypatch)
    before = counts(conn)
    r = svc.prepare_everything(ws.id, dropped)
    assert counts(conn) == before
    assert [u.status for u in r.uploads] == ["indexed", "indexed"]
    assert {o.name: o.status for o in r.documents.outcomes} == {"hands_invoice.txt": "entries_proposed",
                                                               "hands_receipt.txt": "entries_proposed"}
    (stmt,) = r.statements
    assert stmt.name == "practice_bank_statement.csv" and stmt.status == "processed" and len(stmt.proposal_ids) == 6
    pending = {p["id"] for p in review_queue.list_proposals(conn)}
    assert set(r.proposal_ids) <= pending and {p.proposal_id for p in r.priority} == pending
    assert all(review_queue.get_proposal(conn, p)["status"] == "pending" for p in r.proposal_ids)
    # Every proposal of the run is traceable to it, and the package was exported and audited.
    from private_ledger.controls.priority import proposal_origins
    origins = proposal_origins(conn)
    assert all(origins[p]["batch_id"] == r.batch_id for p in r.proposal_ids)
    assert all(p.origin == f"Hands-off preparation {r.batch_id}" for p in r.priority)
    text = workbook_text(r.export.saved)
    assert "\nDocuments\n" in text and "Bank statements" in text and "Suggested review order" in text
    assert "\nOpen items\n" in text and "Cash position (2026-03-01 to 2026-03-31" in text
    assert r.package.cash[0].unexplained_cents == 0 and r.export_pdf.saved.read_bytes().startswith(b"%PDF")
    assert [t for t, d in runs(conn) if d.get("batch")][-1] == "agent:hands-off"
    # Nothing is new any more: a second run uploads nothing and finds nothing to do.
    again = svc.prepare_everything(ws.id)
    assert again.documents is None and again.statements == [] and again.anomaly_ids == []


def test_hands_off_will_not_guess_the_cash_account(books, dropped):
    from private_ledger.controls import chart
    svc, ws, conn = books
    chart.import_chart(conn, [chart.ChartRow("row 2", "1010", "Savings bank account", "asset", "")], "RG", "f", "s")
    r = svc.prepare_everything(ws.id, dropped)
    (stmt,) = r.statements
    assert stmt.status == "skipped" and "Choose the cash account" in stmt.message and stmt.proposal_ids == []
    r2 = svc.prepare_everything(ws.id, account="1000")
    assert r2.statements[0].status == "processed"


def test_hands_off_stops_between_documents_and_statements(books, dropped):
    from private_ledger.agents import hands_off
    svc, ws, conn = books
    calls = {"docs": 0}

    def docs(ids):
        calls["docs"] += 1
        return svc.process_documents(ws.id, ids)

    r = hands_off.prepare_everything(
        ws, files=dropped, account="1000", ingest=lambda fs: svc.ingest(ws.id, fs), process_documents=docs,
        process_statement=lambda d, a: pytest.fail("statement must not run after a stop"),
        review_anomalies=lambda: pytest.fail("anomaly review must not run after a stop"), export=None, actor="RG",
        should_stop=lambda: calls["docs"] >= 1)
    assert r.stopped and [s.status for s in r.statements] == ["stopped"] and "Stopped early" in r.message


# ------------------------------------------------------------------- 4. transparency
def test_runs_are_selectable_traceable_and_distinct_in_the_activity_log(books, dropped):
    from private_ledger.ui import queries as q
    svc, ws, conn = books
    r = svc.prepare_everything(ws.id, dropped)
    runs_waiting = q.pending_runs(ws)
    assert [(label, key) for label, key, _ in runs_waiting] == [(f"Hands-off preparation {r.batch_id}", r.batch_id)]
    assert set(runs_waiting[0][2]) == set(r.proposal_ids)
    origin = q.proposal_origin(ws, r.proposal_ids[0])
    assert origin["batch_id"] == r.batch_id and origin["label"].startswith("Hands-off preparation")
    # A proposal typed by a person has no automated origin.
    from private_ledger.controls import review_queue as rq
    manual = rq.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-03-31", "memo": "manual", "lines": [{"account": "1000", "debit": "1.00"},
                                                          {"account": "4000", "credit": "1.00"}]})
    assert q.proposal_origin(ws, manual) is None
    rows = q.agent_activity_rows(ws)
    names = [row[1] for row in rows]
    mine = [n for n in names if r.batch_id in n]
    assert mine[0] == f"▶ Hands-off preparation (run {r.batch_id})"      # newest first: the run's own summary
    assert len(mine) > 1 and all(n.startswith("↳") and f"(part of run {r.batch_id})" in n for n in mine[1:])
    assert "↳ Document batch (part of run " + r.batch_id + ")" in mine


# ------------------------------------------------------------------- 6. every automated path, one proof
# Audit actions an automated run may write: its own run record, queued proposals, document intake and
# audited report files. Anything else (posting, approving, rejecting, matching, unmatching, locking,
# acknowledging, chart changes, restores) would mean automation changed the books or decided something.
ALLOWED_ACTIONS = {"agent.run", "proposal.queued", "document.uploaded", "document.parsed", "document.indexed",
                   "document.index_deferred", "document.failed", "document.summarized",
                   "month_end.pack_exported", "preparation.exported", "period_close.exported",
                   "reconciliation.report_saved"}
UNCHANGED = ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_group_items",
             "bank_match_voids", "accounts", "meta")         # meta holds the period lock and schema version


def snapshot(conn):
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert set(UNCHANGED) <= tables
    snap = {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in UNCHANGED}
    snap["proposals"] = {r["id"]: tuple(r) for r in conn.execute("SELECT * FROM proposals")}
    snap["seq"] = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_log").fetchone()[0]
    return snap


AUTOMATED_PATHS = {
    "document batch": lambda svc, ws, files: svc.process_documents(ws.id),
    "end-to-end statement": lambda svc, ws, files: svc.process_statement(
        ws.id, ws.connect().execute("SELECT id FROM documents WHERE original_name LIKE '%statement%'").fetchone()[0],
        "1000"),
    "month-end pack": lambda svc, ws, files: svc.prepare_month_end_pack(ws.id, "2026-03"),
    "hands-off preparation": lambda svc, ws, files: svc.prepare_everything(ws.id, files),
    "period close": lambda svc, ws, files: svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31", files),
    # Two unrelated documents: the assembler declines and queues only a "needs your judgment" note.
    "transaction assembly": lambda svc, ws, files: svc.assemble_entry(
        ws.id, [u.document_id for u in svc.ingest(ws.id, files)]),
}


@pytest.mark.parametrize("path", AUTOMATED_PATHS)
def test_every_automated_path_only_enqueues(path, books, dropped, monkeypatch):
    svc, ws, conn = books
    if path == "document batch":                         # give the batch new documents to work on
        svc.ingest(ws.id, dropped)
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    result = AUTOMATED_PATHS[path](svc, ws, dropped)
    after = snapshot(conn)
    for table in UNCHANGED:                              # posted data, matches, chart and lock untouched
        assert after.get(table) == before.get(table), f"{path} changed {table}"
    for pid, row in before["proposals"].items():         # no existing proposal decided or altered
        assert after["proposals"][pid] == row, f"{path} changed proposal #{pid}"
    new = set(after["proposals"]) - set(before["proposals"])
    assert new, f"{path} prepared nothing (the test data should give it work)"
    assert all(review_queue.get_proposal(conn, p)["status"] == "pending" for p in new)
    assert new == set(result.proposal_ids), f"{path} queued proposals its summary does not report"
    actions = {r["action"] for r in conn.execute("SELECT action FROM audit_log WHERE seq > ?", (before["seq"],))}
    assert actions <= ALLOWED_ACTIONS, f"{path} wrote {actions - ALLOWED_ACTIONS}"
    assert audit.verify_chain(conn).ok
    # Every proposal it queued is traceable to one automated run.
    from private_ledger.controls.priority import proposal_origins
    origins = proposal_origins(conn)
    assert {origins[p]["batch_id"] for p in new} == {getattr(result, "batch_id", None)}
    assert all(origins[p]["agent"] for p in new)


def test_automation_modules_name_no_writer_and_write_no_sql():
    """Static: the automation layer (runs, ordering, packs) cannot reach a writer or change a table."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "private_ledger"
    files = [root / "agents" / f for f in ("runctx.py", "document_batch.py", "close_pack.py", "hands_off.py",
                                            "statement_processor.py", "transaction_assembler.py", "judgment.py", "alternatives.py")]
    files += [root / "agents" / "period_close.py", root / "controls" / "priority.py", root / "reports" / "preparation.py",
              root / "reports" / "close_package.py", root / "reports" / "period_close.py"]
    writer = r"(approve|approve_batch|reject|_post_approved_entry|_record_approved_\w+|set_period_lock|acknowledge)"
    banned = re.compile(rf"(\.{writer}\b|\b{writer}\s*\(|import[^\n]*\b{writer}\b)|\b(INSERT|UPDATE|DELETE|DROP|REPLACE)\b")
    for f in files:
        code = "\n".join(line for line in f.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith(("#", "*", "-")))
        code = re.sub(r'"""[\s\S]*?"""', "", code)
        assert not banned.search(code), f"{f.name}: {banned.search(code).group(0)}"


def test_batch_reports_drafts_refused_by_the_checks_as_declined(client, tmp_path):
    svc, ws, conn, llm = client
    ids = []
    for name, text in (("inv3001.txt", "INVOICE 3001\nAcme bills Jones Co\nApril 5, 2026\nTotal due 500.00\n"),
                       ("memo.txt", "MEMO to file\nClient called about the April schedule.\n")):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        ids.append(svc.ingest(ws.id, [(path, name)])[0].document_id)
    r = svc.process_documents(ws.id, ids)
    by_name = {o.name: o for o in r.outcomes}
    assert by_name["inv3001.txt"].status == "declined" and "weak evidence" in by_name["inv3001.txt"].message
    assert by_name["memo.txt"].status == "summarized" and by_name["memo.txt"].proposal_ids == []
    assert r.entry_proposal_ids == [] and "1 declined or failed" in r.message
    # The refused draft becomes a "needs your judgment" note; the memo (no transaction) stays silent.
    assert by_name["memo.txt"].note_proposal_id is None
    note = review_queue.get_proposal(conn, by_name["inv3001.txt"].note_proposal_id)
    payload = json.loads(note["payload"])
    assert r.proposal_ids == [note["id"]] and note["kind"] == "review_note" and note["status"] == "pending"
    assert payload["rule"] == "document:needs_judgment" and payload["document_ids"] == [ids[0]]
    assert "amounts that are not in the document" in payload["finding"] and "voucher form" in payload["suggested_action"]
    assert '1 "needs your judgment" note(s)' in r.message
    # Run again: the same finding is not raised twice.
    assert svc.process_documents(ws.id, ids).note_proposal_ids == []


PAID = "PAYMENT RECEIPT\nSmith Co paid invoice 2041 in full on April 20, 2026\nAmount received 1,080.00\n"


def test_hands_off_assembles_related_documents_into_one_entry(books, tmp_path, monkeypatch):
    svc, ws, conn = books
    files = []
    for name, text in (("inv_2041.txt", INVOICE), ("paid_2041.txt", PAID), ("depot.txt", RECEIPT)):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        files.append((path, name))
    forbid_writers(monkeypatch)
    before = counts(conn)
    r = svc.prepare_everything(ws.id, files)
    assert counts(conn) == before
    (a,) = r.assemblies
    assert a.status == "proposed" and a.names == ["inv_2041.txt", "paid_2041.txt"] and len(a.proposal_ids) == 1
    # The two assembled documents are not drafted again one by one; the unrelated receipt is.
    assert [o.name for o in r.documents.outcomes] == ["depot.txt"]
    p = review_queue.get_proposal(conn, a.proposal_ids[0])
    assert p["status"] == "pending" and p["source"] == "agent:transaction-assembler"
    assert a.proposal_ids[0] in r.proposal_ids and "1 entry assembled from 2 related documents" in r.message
    text = workbook_text(r.export.saved)
    assert "inv_2041.txt + paid_2041.txt,assembled into one entry" in text
    from private_ledger.controls.priority import proposal_origins
    assert proposal_origins(conn)[a.proposal_ids[0]]["batch_id"] == r.batch_id
    # Assembly is optional.
    assert svc.prepare_everything(ws.id, assemble=False).assemblies == []
