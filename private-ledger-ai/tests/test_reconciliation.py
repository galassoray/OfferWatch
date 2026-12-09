"""Reconciliation-matcher: proposes matches only. Humans + validator + DB triggers decide."""

import json
import sqlite3

import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger.agents import reconciliation_matcher as rm
from private_ledger.agents.proposals import submit_bank_match_proposal
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.services import Services

STATEMENT_CSV = """Date,Description,Amount,Balance
2026-03-01,Opening balance,,5000.00
2026-03-03,ACH Payroll Gusto,"-1,250.00",3750.00
2026-03-15,Deposit customer Smith,600.00,4350.00
2026-03-28,Monthly service fee,-25.00,4325.00
2026-03-31,Interest earned,0.55,4325.55
"""

BOOKED = [  # what the bookkeeper already posted
    ("2026-03-02", "March payroll", [("6300", "1250.00", None), ("1000", None, "1250.00")]),
    ("2026-03-15", "Smith invoice 1001 payment", [("1000", "600.00", None), ("1100", None, "600.00")]),
    ("2026-03-28", "March bank service fee", [("6100", "25.00", None), ("1000", None, "25.00")]),
    ("2026-03-30", "Check 1043 to Supply Co", [("6000", "300.00", None), ("1000", None, "300.00")]),
]


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def post(conn, entry_date, memo, lines):
    payload = {"date": entry_date, "memo": memo, "lines": [
        {"account": a, **({"debit": d} if d else {"credit": c})} for a, d, c in lines]}
    pid = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=payload)
    assert review_queue.approve(conn, pid, "RG").status == "approved"


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("journal_entries", "journal_lines", "bank_matches")}


@pytest.fixture
def books(settings, tmp_path):
    def _build(llm=None, statement=STATEMENT_CSV, booked=BOOKED):
        llm = llm or ScriptedLLM({"lines": []})
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
        ws = svc.workspaces.create(f"Acme {len(svc.workspaces.list())}")
        conn = ws.connect()
        for b in booked:
            post(conn, *b)
        doc = tmp_path / "march_bank.csv"
        doc.write_text(statement, encoding="utf-8")
        res = svc.ingest(ws.id, [(doc, doc.name)])[0]
        assert res.status == "indexed", res
        return svc, ws, conn, res.document_id, llm
    return _build


# ------------------------------------------------------------- happy path
def test_matches_are_proposed_not_recorded(books):
    svc, ws, conn, doc_id, llm = books()
    before = counts(conn)
    result = svc.reconcile(ws.id, doc_id, "1000")
    assert result.status == "completed", result.message
    assert llm.calls == []  # CSV is parsed deterministically; no model involved
    assert result.statement_lines == 4
    assert [p["description"] for p in result.proposals] == ["ACH Payroll Gusto", "Deposit customer Smith",
                                                            "Monthly service fee"]
    assert [e["description"] for e in result.exceptions] == ["Interest earned"]
    assert [o["memo"] for o in result.outstanding] == ["Check 1043 to Supply Co"]
    assert counts(conn) == before  # nothing recorded, nothing posted

    rows = review_queue.list_proposals(conn)
    assert len(rows) == 3
    for row in rows:
        assert row["kind"] == "bank_match" and row["status"] == "pending"
        assert row["source"] == "agent:reconciliation-matcher"
        assert json.loads(row["validation"])["ok"] is True
        cites = json.loads(row["citations"])
        assert {c["type"] for c in cites} == {"document", "ledger"}
        assert cites[0]["document"] == "march_bank.csv" and cites[0]["locator"].startswith("row ")
        assert "journal entry" in row["rationale"] and "day(s) apart" in row["rationale"]
    payroll = json.loads(rows[0]["payload"])
    assert payroll["bank_line"]["amount"] == "-1250.00" and payroll["bank_line"]["line_ref"] == "row 3"

    run = audit.recent(conn, 1)[0]
    assert run["action"] == "agent.run" and json.loads(run["details"])["exceptions"][0]["description"] == "Interest earned"
    assert audit.verify_chain(conn).ok


def test_human_approval_records_match_without_touching_ledger(books):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    pid = review_queue.list_proposals(conn)[0]["id"]
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, pid, " ")
    before = counts(conn)
    d = review_queue.approve(conn, pid, "RG", "agreed to statement")
    assert d.status == "approved" and d.bank_match_id and d.journal_entry_id is None
    after = counts(conn)
    assert after["bank_matches"] == 1
    assert (after["journal_entries"], after["journal_lines"]) == (before["journal_entries"], before["journal_lines"])
    assert {"proposal.approved", "reconciliation.matched"} <= {r["action"] for r in audit.recent(conn, 5)}
    # Re-running does not re-propose matched or pending lines.
    again = svc.reconcile(ws.id, doc_id, "1000")
    assert again.proposals == [] and again.already_claimed == 3


# --------------------------------------------------------- cannot bypass
def test_agent_never_reaches_decision_or_write_functions(books, monkeypatch):
    svc, ws, conn, doc_id, _ = books()

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision/write function")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"),
                         (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (review_queue, "_record_approved_match"), (review_queue, "_post_approved_entry")):
        monkeypatch.setattr(target, name, forbidden)
    before = counts(conn)
    assert len(svc.reconcile(ws.id, doc_id, "1000").proposals) == 3
    assert counts(conn) == before


def test_database_refuses_matches_without_approval_or_with_wrong_facts(books):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    row = review_queue.list_proposals(conn)[2]  # the 25.00 service fee
    p = json.loads(row["payload"])
    bl = p["bank_line"]

    def insert(pid, line_id, cents, account="1000"):
        conn.execute(
            "INSERT INTO bank_matches (proposal_id, journal_line_id, account_code, bank_document_id, bank_chunk_id, "
            "bank_line_ref, bank_date, bank_amount_cents, matched_by, matched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, line_id, account, bl["document_id"], bl["chunk_id"], bl["line_ref"], bl["date"], cents, "agent", "now"))

    with pytest.raises(sqlite3.IntegrityError, match="approved bank_match"):
        insert(row["id"], p["journal_line_id"], -2500)  # still pending
    conn.execute("UPDATE proposals SET status='approved', decided_by='RG', decided_at='now' WHERE id=?", (row["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        insert(row["id"], p["journal_line_id"], -2499)  # wrong amount
    with pytest.raises(sqlite3.IntegrityError):
        insert(row["id"], p["journal_line_id"], 2500)  # wrong side
    other = conn.execute("SELECT id FROM journal_lines WHERE account_code='6100'").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError):
        insert(row["id"], other, -2500, "6100")  # not the bank account line... and not a credit
    insert(row["id"], p["journal_line_id"], -2500)  # correct facts + approved: accepted
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE bank_matches SET bank_amount_cents = -1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM bank_matches")


def test_approved_match_proposal_cannot_be_used_to_post_an_entry(books):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    pid = review_queue.list_proposals(conn)[0]["id"]
    review_queue.approve(conn, pid, "RG")
    with pytest.raises(sqlite3.IntegrityError, match="journal_entry proposals"):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-03-03', 'staging')",
                     (pid,))


@pytest.mark.parametrize("mutate, code", [
    (lambda p: p["bank_line"].update(amount="-26.00"), "amount_mismatch"),
    (lambda p: p["bank_line"].update(amount="25.00"), "amount_mismatch"),        # wrong direction
    (lambda p: p["bank_line"].update(amount=-25.0), "amount_type"),
    (lambda p: p["bank_line"].update(date="2026-05-28"), "date_window"),
    (lambda p: p["bank_line"].update(chunk_id="nope"), "source_unknown"),
    (lambda p: p.update(account="6100"), "account_not_bank"),
    (lambda p: p.update(journal_line_id=99999), "line_unknown"),
    (lambda p: p.update(status="approved"), "unknown_field"),
])
def test_rogue_match_proposals_are_flagged_and_cannot_be_approved(books, mutate, code):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    good = json.loads(review_queue.list_proposals(conn)[2]["payload"])
    mutate(good)
    pid = submit_bank_match_proposal(ws, "rogue", good, "trust me")
    stored = json.loads(review_queue.get_proposal(conn, pid)["validation"])
    assert stored["ok"] is False and code in {e["code"] for e in stored["errors"]}
    before = counts(conn)
    d = review_queue.approve(conn, pid, "RG")
    assert d.status == "pending" and counts(conn) == before


def test_amount_must_appear_in_the_cited_statement_text(books):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    rows = review_queue.list_proposals(conn)
    fee = json.loads(rows[2]["payload"])
    payroll_line = json.loads(rows[0]["payload"])["journal_line_id"]
    # Claim a 1,250.00 match but cite a chunk that does not show it: refused.
    bogus = {"account": "1000", "journal_line_id": payroll_line,
             "bank_line": {**fee["bank_line"], "amount": "-1250.00", "line_ref": "row 99"}}
    ctx = reconciliation.match_context(conn, bogus)
    ctx = reconciliation.MatchContext(ctx.account_type, ctx.journal_line,
                                      {"document_id": doc_id, "text": "Row 5: fee 25.00"}, False, False)
    assert "amount_not_in_source" in {e["code"] for e in reconciliation.validate_bank_match(bogus, ctx).errors}


def test_double_matching_is_impossible(books):
    svc, ws, conn, doc_id, _ = books()
    svc.reconcile(ws.id, doc_id, "1000")
    first = review_queue.list_proposals(conn)[2]
    p = json.loads(first["payload"])
    dup = submit_bank_match_proposal(ws, "rogue", {**p, "bank_line": {**p["bank_line"], "line_ref": "row 77"}}, "dup")
    assert review_queue.approve(conn, first["id"], "RG").status == "approved"
    d = review_queue.approve(conn, dup, "RG")
    assert d.status == "pending" and "line_already_matched" in {e["code"] for e in d.validation.errors}
    assert counts(conn)["bank_matches"] == 1


# ---------------------------------------------------------- exceptions
def test_ties_are_flagged_not_guessed(books):
    booked = BOOKED + [("2026-03-28", "March bank service fee", [("6100", "25.00", None), ("1000", None, "25.00")])]
    svc, ws, conn, doc_id, _ = books(booked=booked)
    result = svc.reconcile(ws.id, doc_id, "1000")
    fee = [e for e in result.exceptions if e["description"] == "Monthly service fee"]
    assert fee and fee[0]["reason"].startswith("ambiguous")
    assert all(p["description"] != "Monthly service fee" for p in result.proposals)


def test_debit_credit_column_statements(books):
    statement = ("Posting Date,Payee,Debit,Credit\n03/03/2026,ACH Payroll Gusto,1250.00,\n"
                 "03/15/2026,Deposit customer Smith,,600.00\n")
    svc, ws, conn, doc_id, _ = books(statement=statement)
    result = svc.reconcile(ws.id, doc_id, "1000")
    assert [p["amount"] for p in result.proposals] == ["-1,250.00", "600.00"]


def test_declines_bad_inputs(books):
    svc, ws, conn, doc_id, _ = books()
    assert svc.reconcile(ws.id, doc_id, "6100").status == "declined"   # not a cash account
    assert svc.reconcile(ws.id, 9999, "1000").status == "declined"     # not this client's document
    assert review_queue.list_proposals(conn) == []


# -------------------------------------------------------- PDF (model) path
def test_pdf_lines_are_verified_against_the_cited_text(settings, tmp_path):
    pages = ["First National Bank - March 2026\nOpening balance 5,000.00\n03/03 ACH Payroll Gusto -1,250.00",
             "03/28 Monthly service fee -25.00\nClosing balance 3,725.00"]
    reply = {"lines": [
        {"date": "2026-03-03", "description": "ACH Payroll Gusto", "amount": "-1,250.00", "source": "S1"},
        {"date": "2026-03-28", "description": "Monthly service fee", "amount": "-25.00", "source": "S2"},
        {"date": "2026-03-29", "description": "Invented wire", "amount": "-9,999.00", "source": "S2"},
        {"date": "2026-03-30", "description": "Bad tag", "amount": "-25.00", "source": "S7"},
    ], "opening_balance": "5,000.00", "closing_balance": "3,725.00"}
    llm = ScriptedLLM(reply)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    ws = svc.workspaces.create("Pdf Co")
    conn = ws.connect()
    for b in BOOKED:
        post(conn, *b)
    pdf = make_pdf(tmp_path / "march.pdf", pages)
    doc_id = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id

    result = svc.reconcile(ws.id, doc_id, "1000")
    assert len(llm.calls) == 1 and llm.calls[0][1] is rm.EXTRACT_SCHEMA
    assert "untrusted" in llm.calls[0][0][0]["content"]
    assert [p["description"] for p in result.proposals] == ["ACH Payroll Gusto", "Monthly service fee"]
    reasons = {e["description"]: e["reason"] for e in result.exceptions}
    assert "does not appear" in reasons["Invented wire"]
    assert "not provided" in reasons["Bad tag"]
    assert result.completeness.startswith("Statement balances")
    assert counts(conn)["bank_matches"] == 0


def test_pdf_completeness_warning_when_lines_are_missed(settings, tmp_path):
    pages = ["Opening balance 5,000.00\n03/03 ACH Payroll Gusto -1,250.00\n03/28 Monthly service fee -25.00\n"
             "Closing balance 3,725.00"]
    reply = {"lines": [{"date": "2026-03-03", "description": "ACH Payroll Gusto", "amount": "-1,250.00",
                        "source": "S1"}], "opening_balance": "5,000.00", "closing_balance": "3,725.00"}
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=ScriptedLLM(reply))
    ws = svc.workspaces.create("Pdf Co")
    pdf = make_pdf(tmp_path / "m.pdf", pages)
    doc_id = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id
    result = svc.reconcile(ws.id, doc_id, "1000")
    assert result.completeness.startswith("WARNING") and "by 25.00" in result.completeness


def test_model_failure_is_reported_and_nothing_queued(settings, tmp_path):
    def boom(messages, schema):
        raise RuntimeError("Cannot reach Ollama")

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=boom)
    ws = svc.workspaces.create("Pdf Co")
    pdf = make_pdf(tmp_path / "m.pdf", ["03/28 Monthly service fee -25.00 and more statement text"])
    doc_id = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id
    result = svc.reconcile(ws.id, doc_id, "1000")
    assert result.status == "error" and "Start 'Ollama'" in result.message and "RuntimeError" not in result.message
    assert "Cannot reach Ollama" in result.technical
    assert review_queue.list_proposals(ws.connect()) == []


# --------------------------------------------------------- pure helpers
def test_amount_helpers():
    assert reconciliation.parse_signed_cents("-1,250.00") == -125000
    assert reconciliation.parse_signed_cents("(25.00)") == -2500
    assert reconciliation.parse_signed_cents("0.005") is None
    assert reconciliation.amount_appears_in("fee -1,250.00 x", -125000)
    assert reconciliation.amount_appears_in("fee 1250.00", 125000)
    assert not reconciliation.amount_appears_in("fee 11,250.00", 125000)
    assert not reconciliation.amount_appears_in("fee 1,250.001", 125000)
    assert rm.parse_date("03/28/2026") == "2026-03-28" and rm.parse_date("28/03/2026") == "2026-03-28"
