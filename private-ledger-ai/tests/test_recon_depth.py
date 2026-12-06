"""Reconciliation depth: exceptions are diagnosed from the books, split rationales show the arithmetic,
and "Suggest entries for all exceptions" queues journal proposals only for lines missing from the books."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger import practice
from private_ledger.agents import exception_drafter
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.services import Services

STATEMENT = """Date,Description,Amount,Balance
2026-03-01,Opening balance,,0.00
2026-03-02,Owner deposit,10000.00,10000.00
2026-03-10,Office Depot card purchase,-300.00,9700.00
2026-03-12,Outgoing wire fee,-25.00,9675.00
2026-03-15,Check 1044 Supply Co,-81.00,9594.00
2026-03-20,Monthly service fee,-15.00,9579.00
2026-03-21,Monthly service fee,-15.00,9564.00
2026-03-31,Rent payment Landlord LLC,-2000.00,7564.00
2026-03-31,Interest earned,1.25,7565.25
"""
BOOKED = [
    ("2026-03-02", "Owner contribution", [("1000", "10000.00", None), ("3000", None, "10000.00")]),
    ("2026-03-10", "Office supplies on the company card", [("6000", "300.00", None), ("2100", None, "300.00")]),
    ("2026-03-12", "Wire fee", [("1000", "25.00", None), ("6100", None, "25.00")]),          # booked backwards
    ("2026-03-15", "Check 1044 Supply Co", [("6000", "18.00", None), ("1000", None, "18.00")]),  # 81 vs 18
    ("2026-03-20", "March service fee", [("6100", "15.00", None), ("1000", None, "15.00")]),
    ("2026-03-05", "March rent", [("6200", "2000.00", None), ("1000", None, "2000.00")]),   # 26 days early
]
INTEREST = {"decision": "propose", "entries": [{
    "date": "2026-03-31", "memo": "March interest earned",
    "lines": [{"account": "1000", "debit": "1.25"}, {"account": "4000", "credit": "1.25"}],
    "rationale": "The statement shows interest earned of 1.25 on March 31.", "citations": ["S1"]}]}


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def post(conn, day, memo, lines):
    payload = {"date": day, "memo": memo, "lines": [{"account": a, **({"debit": d} if d else {"credit": c})}
                                                    for a, d, c in lines]}
    assert review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                                                           payload=payload), "RG").status == "approved"


@pytest.fixture
def run(settings, tmp_path):
    llm = ScriptedLLM(INTEREST)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    ws = svc.workspaces.create("Depth Co")
    conn = ws.connect()
    for b in BOOKED:
        post(conn, *b)
    path = tmp_path / "march.csv"
    path.write_text(STATEMENT, encoding="utf-8")
    doc = svc.ingest(ws.id, [(path, path.name)])[0].document_id
    return svc, ws, conn, llm, svc.reconcile(ws.id, doc, "1000")


def test_every_exception_is_diagnosed_from_the_books(run):
    svc, ws, conn, llm, r = run
    by_desc = {e["description"]: e for e in r.exceptions}
    assert by_desc["Office Depot card purchase"]["category"] == "other_account"
    assert "through account 2100 instead of 1000" in by_desc["Office Depot card purchase"]["explanation"]
    assert by_desc["Outgoing wire fee"]["category"] == "booked_backwards"
    assert "opposite side (debit instead of credit)" in by_desc["Outgoing wire fee"]["explanation"]
    assert by_desc["Check 1044 Supply Co"]["category"] == "transposed_digits"
    assert "18.00, the same digits as 81.00" in by_desc["Check 1044 Supply Co"]["explanation"]
    assert by_desc["Rent payment Landlord LLC"]["category"] == "timing"
    assert "26 days from the statement date" in by_desc["Rent payment Landlord LLC"]["explanation"]
    assert by_desc["Interest earned"]["category"] == "not_in_books"
    assert by_desc["Interest earned"]["hint"] == "interest earned (revenue or other income)"
    dup = [e for e in r.exceptions if e["description"] == "Monthly service fee"]
    assert len(dup) == 1 and dup[0]["category"] == "possible_duplicate" and dup[0]["related_entry_id"] == 5
    assert llm.calls == []                     # diagnosis is deterministic code, no model


def test_suggest_entries_drafts_only_missing_lines_and_never_records_matches(run, monkeypatch):
    svc, ws, conn, llm, r = run

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision, posting or matching writer")

    for target, name in ((review_queue, "approve"), (review_queue, "approve_batch"), (review_queue, "reject"),
                         (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (reconciliation, "_record_approved_group"), (reconciliation, "_record_approved_unmatch")):
        monkeypatch.setattr(target, name, forbidden)
    tables = ("journal_entries", "bank_matches", "bank_match_groups", "bank_match_voids")
    before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    out = svc.suggest_exception_entries(ws.id, r.exceptions, "1000")
    assert [o.exception["description"] for o in out.by_status("proposed")] == ["Interest earned"]
    assert len(out.by_status("skipped")) == len(r.exceptions) - 1 and len(llm.calls) == 1
    skipped = {o.exception["description"]: o.message for o in out.by_status("skipped")}
    assert skipped["Outgoing wire fee"].startswith("No new entry: Journal entry #3")
    assert {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables} == before
    row = review_queue.get_proposal(conn, out.proposal_ids[0])
    assert row["kind"] == "journal_entry" and row["status"] == "pending" and row["source"] == "agent:journal-drafter"
    events = [e for e in audit.recent(conn, 5) if e["action"] == "agent.run"]
    assert events[0]["target"] == "agent:exception-drafter"
    assert json.loads(events[0]["details"])["proposal_ids"] == out.proposal_ids
    assert audit.verify_chain(conn).ok


def test_one_failing_line_does_not_stop_the_others(tmp_path):
    calls = []

    def draft(line, instruction):
        calls.append(line["description"])
        if line["description"] == "boom":
            raise RuntimeError("Ollama is not running")
        return type("R", (), {"status": "proposed", "message": "ok", "proposal_ids": [9], "evidence": "strong"})()

    class WS:  # minimal workspace stand-in for the audit write
        def connect(self):
            import sqlite3
            from private_ledger import db
            c = db.connect(tmp_path / "x.sqlite3")
            db.init_client_db(c)
            return c

    rows = [{"description": d, "category": "not_in_books", "chunk_id": "c", "date": "2026-03-01", "amount": "1.00"}
            for d in ("boom", "fine")]
    out = exception_drafter.suggest_entries_for_exceptions(WS(), rows, "1000", draft=draft, actor="RG", chat_model="m")
    assert calls == ["boom", "fine"] and [o.status for o in out.outcomes] == ["error", "proposed"]


def test_split_rationale_shows_the_arithmetic(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")
    rationales = [r["rationale"] for r in review_queue.list_proposals(conn) if r["kind"] == "bank_match_group"]
    assert any(r.startswith("Arithmetic: 1,200.00 + 800.00 = 2,000.00, which equals statement line") for r in rationales)
    assert any(r.startswith("Arithmetic: -180.00 + -120.00 = -300.00, which equals journal entry") for r in rationales)
