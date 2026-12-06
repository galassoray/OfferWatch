"""Journal drafter v2: multi-line and multi-entry drafts, document and statement-line modes,
evidence checks, duplicate guard, books context. Still propose-only."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger.agents import journal_drafter as jd
from private_ledger.controls import audit, evidence, ledger, review_queue
from private_ledger.controls.validation import Line, ValidatedEntry
from private_ledger.services import Services

INVOICE = ("INVOICE 2041\nAcme Plumbing LLC bills Smith Co\nInvoice date: April 3, 2026\n"
           "Pipe repair services 1,000.00\nSales tax 8% 80.00\nTotal due 1,080.00\n")
SUPPLIES = "RECEIPT Office Depot April 9, 2026\nPrinter paper 120.00\nBank card fee 30.00\nPaid by debit card\n"
STATEMENT = """Date,Description,Amount,Balance
2026-03-01,Opening balance,,5000.00
2026-03-28,Monthly service fee,-25.00,4975.00
2026-03-31,Interest earned,1.25,4976.25
"""

INVOICE_ENTRY = {"date": "2026-04-03", "memo": "Invoice 2041 to Smith Co",
                 "lines": [{"account": "1100", "debit": "1080.00"}, {"account": "4000", "credit": "1000.00"},
                           {"account": "2200", "credit": "80.00"}],
                 "rationale": "Invoice 2041 bills 1,000.00 of services plus 80.00 sales tax, total 1,080.00 due.",
                 "citations": ["S1"]}
SUPPLIES_ENTRY = {"date": "2026-04-09", "memo": "Office Depot supplies and card fee",
                  "lines": [{"account": "6000", "debit": "120.00"}, {"account": "6100", "debit": "30.00"},
                            {"account": "1000", "credit": "150.00"}],
                  "rationale": "Receipt shows paper 120.00 and a card fee 30.00 paid by debit card.",
                  "citations": ["S1"]}


TWO_DOCS = ("Record invoice 2041 to Smith Co (services and sales tax) and the Office Depot receipt "
            "for printer paper and the bank card fee paid by debit card")


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def propose(*entries):
    return {"decision": "propose", "entries": list(entries)}


def both(entry):
    """In search mode the source order depends on ranking, so cite both documents."""
    return {**entry, "citations": ["S1", "S2"]}


@pytest.fixture
def make(settings, tmp_path):
    def _build(*replies, docs=(("invoice_2041.txt", INVOICE),), name="Acme"):
        llm = ScriptedLLM(*replies)
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
        ws = svc.workspaces.create(f"{name} {len(svc.workspaces.list())}")
        ids = []
        for fname, text in docs:
            path = tmp_path / fname
            path.write_text(text, encoding="utf-8")
            res = svc.ingest(ws.id, [(path, fname)])[0]
            assert res.status == "indexed", res
            ids.append(res.document_id)
        return svc, ws, llm, ids
    return _build


def counts(ws):
    conn = ws.connect()
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("journal_entries", "journal_lines", "bank_matches", "proposals")}
    finally:
        conn.close()


# ------------------------------------------------------------- multi-line from a document
def test_draft_from_a_document_proposes_a_multi_line_entry_with_strong_evidence(make):
    svc, ws, llm, (doc,) = make(propose(INVOICE_ENTRY))
    r = svc.draft_entry(ws.id, "", document_id=doc)
    assert r.status == "proposed" and r.mode == "document" and r.evidence == "strong", r.message
    assert counts(ws)["journal_entries"] == 0
    conn = ws.connect()
    row = review_queue.get_proposal(conn, r.proposal_id)
    assert row["status"] == "pending" and row["source"] == "agent:journal-drafter"
    assert len(json.loads(row["payload"])["lines"]) == 3
    cites = json.loads(row["citations"])
    assert cites[0]["document"] == "invoice_2041.txt"
    ev = cites[-1]
    assert ev["type"] == "evidence" and ev["strength"] == "strong" and ev["label"] == "Strong citations"
    prompt = llm.calls[0][0][1]["content"]
    assert "invoice_2041.txt" in prompt and "Draft the journal entries this document supports." in prompt
    assert "2200 - Sales tax payable" in prompt and "Books (already recorded" in prompt


def test_several_entries_in_one_run_and_only_the_failing_one_is_retried(make):
    bad = both({**SUPPLIES_ENTRY, "lines": [{"account": "6000", "debit": "120.00"},
                                            {"account": "1000", "credit": "125.00"}]})
    svc, ws, llm, _ = make(propose(both(INVOICE_ENTRY), bad), propose(both(SUPPLIES_ENTRY)),
                           docs=(("invoice_2041.txt", INVOICE), ("receipt.txt", SUPPLIES)))
    r = svc.draft_entry(ws.id, TWO_DOCS)
    assert r.status == "proposed" and len(r.proposal_ids) == 2 and r.attempts == 2, r.message
    feedback = llm.calls[1][0][-1]["content"]
    assert "Entry 2" in feedback and "unbalanced" in feedback and "Entry 1" not in feedback
    assert r.evidence == "moderate"          # supplies: the 150.00 cash total is derived, not printed
    supplies = review_queue.get_proposal(ws.connect(), r.proposal_ids[1])
    notes = json.loads(supplies["citations"])[-1]["notes"]
    assert "except the total 150.00 on account 1000" in notes[0]
    assert counts(ws)["journal_entries"] == 0


def test_a_draft_whose_amounts_are_not_in_the_cited_text_is_declined(make):
    invented = {**INVOICE_ENTRY, "lines": [{"account": "1100", "debit": "1100.00"},
                                           {"account": "4000", "credit": "1100.00"}]}
    svc, ws, llm, (doc,) = make(propose(invented))
    r = svc.draft_entry(ws.id, "", document_id=doc)
    assert r.status == "declined" and "weak evidence" in r.message and "1,100.00" in r.message
    assert len(llm.calls) == jd.MAX_ATTEMPTS and "weak evidence" in llm.calls[1][0][-1]["content"]
    assert counts(ws)["proposals"] == 0
    run = audit.recent(ws.connect(), 1)[0]
    details = json.loads(run["details"])
    assert run["action"] == "agent.run" and details["outcome"] == "declined" and "weak_evidence" in details["error_codes"]


# ----------------------------------------------------------------- duplicates and books
def test_already_posted_or_pending_entries_are_not_proposed_again(make):
    svc, ws, llm, (doc,) = make(propose(INVOICE_ENTRY))
    first = svc.draft_entry(ws.id, "", document_id=doc)
    again = svc.draft_entry(ws.id, "", document_id=doc)
    assert again.status == "declined" and f"proposal #{first.proposal_id} (waiting for review)" in again.message
    review_queue.approve(ws.connect(), first.proposal_id, "RG")
    third = svc.draft_entry(ws.id, "", document_id=doc)
    assert third.status == "declined" and "already in the books as journal entry #1" in third.message
    # The prompt showed the books: the posted entry is listed as already recorded.
    assert "journal entry #1, 2026-04-03, 'Invoice 2041 to Smith Co'" in llm.calls[-1][0][1]["content"]
    assert counts(ws)["proposals"] == 1


def test_a_near_match_is_queued_with_a_warning_for_the_reviewer(make):
    other = {**INVOICE_ENTRY, "date": "2026-04-08", "memo": "Invoice 2041 (again?)",
             "lines": [{"account": "1100", "debit": "1080.00"}, {"account": "4000", "credit": "1080.00"}]}
    svc, ws, llm, (doc,) = make(propose(INVOICE_ENTRY), propose(other))
    first = svc.draft_entry(ws.id, "", document_id=doc)
    r = svc.draft_entry(ws.id, "", document_id=doc)
    assert r.status == "proposed" and r.drafts[0].warnings
    assert f"possible duplicate of proposal #{first.proposal_id}" in r.drafts[0].warnings[0]
    notes = json.loads(review_queue.get_proposal(ws.connect(), r.proposal_id)["citations"])[-1]["notes"]
    assert any("possible duplicate" in n for n in notes)


def test_similar_past_entries_are_offered_as_context(make):
    svc, ws, llm, (doc,) = make(propose(INVOICE_ENTRY), {"decision": "no_entry", "reason": "nothing new"})
    review_queue.approve(ws.connect(), svc.draft_entry(ws.id, "", document_id=doc).proposal_id, "RG")
    svc.draft_entry(ws.id, "Record the Smith Co invoice for May")
    assert "Invoice 2041 to Smith Co" in llm.calls[-1][0][1]["content"]


# --------------------------------------------------------------------- statement lines
def _statement_line(svc, ws, doc_id, desc):
    conn = ws.connect()
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id = ?", (doc_id,)).fetchone()["id"]
    amount = {"Interest earned": "1.25", "Monthly service fee": "-25.00"}[desc]
    return {"date": "2026-03-31" if desc == "Interest earned" else "2026-03-28", "description": desc,
            "amount": amount, "chunk_id": chunk, "account": "1000", "document": "march.csv"}


INTEREST = {"date": "2026-03-31", "memo": "March interest earned",
            "lines": [{"account": "1000", "debit": "1.25"}, {"account": "4000", "credit": "1.25"}],
            "rationale": "The statement shows interest earned of 1.25 on March 31.", "citations": ["S1"]}


def test_draft_for_a_statement_line_must_record_that_line_on_cash(make):
    svc, ws, llm, (doc,) = make(propose(INTEREST), docs=(("march.csv", STATEMENT),))
    sl = _statement_line(svc, ws, doc, "Interest earned")
    r = svc.draft_entry(ws.id, "", statement_line=sl)
    assert r.status == "proposed" and r.mode == "statement_line", r.message
    prompt = llm.calls[0][0][1]["content"]
    assert "It must debit account 1000 with 1.25 and cite S1" in prompt
    notes = json.loads(review_queue.get_proposal(ws.connect(), r.proposal_id)["citations"])[-1]["notes"]
    assert any("records statement line 2026-03-31 'Interest earned' 1.25 on account 1000" in n for n in notes)


@pytest.mark.parametrize("entry, reason", [
    ({**INTEREST, "lines": [{"account": "1000", "credit": "1.25"}, {"account": "4000", "debit": "1.25"}]},
     "must debit account 1000 with 1.25"),
    ({**INTEREST, "date": "2026-02-01"}, "days from the statement line"),
    ({**INTEREST, "citations": ["S2"]}, "not provided"),
])
def test_statement_line_drafts_that_do_not_record_the_line_are_declined(make, entry, reason):
    svc, ws, llm, (doc,) = make(propose(entry), docs=(("march.csv", STATEMENT),))
    r = svc.draft_entry(ws.id, "", statement_line=_statement_line(svc, ws, doc, "Interest earned"))
    assert r.status == "declined" and reason in r.message, r.message
    assert counts(ws)["proposals"] == 0


# -------------------------------------------------------------------------- boundaries
def test_drafter_v2_only_enqueues_and_never_reaches_writers(make, monkeypatch):
    svc, ws, _, _ = make(propose(both(INVOICE_ENTRY), both(SUPPLIES_ENTRY)), docs=(("invoice_2041.txt", INVOICE),
                                                                       ("receipt.txt", SUPPLIES)))

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision or posting function")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"), (review_queue, "approve_batch"),
                         (ledger, "_post_approved_entry"), (review_queue, "_post_approved_entry")):
        monkeypatch.setattr(target, name, forbidden)
    before = counts(ws)
    r = svc.draft_entry(ws.id, TWO_DOCS)
    assert r.status == "proposed" and len(r.proposal_ids) == 2
    after = counts(ws)
    assert after["proposals"] == before["proposals"] + 2
    assert {k: after[k] for k in ("journal_entries", "journal_lines", "bank_matches")} == \
        {k: before[k] for k in ("journal_entries", "journal_lines", "bank_matches")}
    assert all(review_queue.get_proposal(ws.connect(), p)["status"] == "pending" for p in r.proposal_ids)


def test_drafter_cannot_read_another_clients_document_or_statement_line(make, settings, tmp_path):
    svc, beta, llm, (beta_doc,) = make(propose(INVOICE_ENTRY), name="Beta")
    alpha = svc.workspaces.create("Alpha Co")
    r = svc.draft_entry(alpha.id, "", document_id=beta_doc)
    assert r.status == "declined" and "not an indexed document of this client" in r.message
    chunk = beta.connect().execute("SELECT id FROM chunks LIMIT 1").fetchone()["id"]
    r2 = svc.draft_entry(alpha.id, "", statement_line={"date": "2026-04-03", "description": "x", "amount": "80.00",
                                                       "chunk_id": chunk, "account": "1000"})
    assert r2.status == "declined" and "not in this client's indexed documents" in r2.message
    assert llm.calls == [] and counts(alpha)["proposals"] == 0


def test_agent_run_audit_event_is_detailed(make):
    svc, ws, _, (doc,) = make(propose(INVOICE_ENTRY))
    r = svc.draft_entry(ws.id, "", document_id=doc)
    run = audit.recent(ws.connect(), 1)[0]
    d = json.loads(run["details"])
    assert run["action"] == "agent.run" and run["target"] == "agent:journal-drafter"
    assert d["mode"] == "document" and d["document_id"] == doc and d["proposal_ids"] == r.proposal_ids
    assert d["evidence"] == "strong" and d["drafts"][0]["status"] == "queued"
    assert d["source_labels"][0].startswith("invoice_2041.txt") and d["cited"]


# ---------------------------------------------------------------------- evidence (pure)
def _entry(day, *lines):
    return ValidatedEntry(day, "m", tuple(Line(i, a, d, c) for i, (a, d, c) in enumerate(lines, 1)))


def test_evidence_strengths_and_date_forms():
    text = "Paid on 4/9/2026: paper 120.00, card fee 30.00"
    strong = evidence.assess_entry(_entry("2026-04-09", ("6000", 12000, 0), ("1000", 0, 12000)), [text])
    assert strong.strength == evidence.STRONG
    derived = evidence.assess_entry(_entry("2026-04-09", ("6000", 12000, 0), ("6100", 3000, 0), ("1000", 0, 15000)),
                                    [text])
    assert derived.strength == evidence.MODERATE
    undated = evidence.assess_entry(_entry("2026-05-01", ("6000", 12000, 0), ("1000", 0, 12000)), [text])
    assert undated.strength == evidence.MODERATE and "not written" in undated.notes[1]
    weak = evidence.assess_entry(_entry("2026-04-09", ("6000", 9900, 0), ("1000", 0, 9900)), [text])
    assert weak.strength == evidence.WEAK and weak.unsupported[0]["amount"] == "99.00"
    assert evidence.assess_entry(_entry("2026-04-09", ("6000", 12000, 0), ("1000", 0, 12000)), []).strength == "weak"
    for written in ("April 9, 2026", "Apr 9 2026", "09 April 2026", "04/09/2026", "4/9/26", "2026-04-09"):
        assert evidence.date_appears_in(f"Dated {written}.", "2026-04-09"), written


# ------------------------------------------------------------------- plain-language UI
def test_results_and_declines_are_explained_in_plain_language(make):
    from private_ledger.entries.common import read_chart
    from private_ledger.ui import agent_view
    from private_ledger.ui.review_view import proposal_summary_md

    svc, ws, _, (doc,) = make(propose(INVOICE_ENTRY))
    r = svc.draft_entry(ws.id, "", document_id=doc)
    html = agent_view.drafter_result_html(r)
    assert "1 proposal drafted" in html and f"Proposal #{r.proposal_id}" in html and "Strong citations" in html
    row = dict(review_queue.get_proposal(ws.connect(), r.proposal_id))
    md = proposal_summary_md(row, read_chart(ws))
    assert "Evidence check (done in code before queuing)" in md and "🟢 **Strong citations**" in md

    again = svc.draft_entry(ws.id, "", document_id=doc)
    why, _ = agent_view.explain_decline(again.message, again.errors)
    assert why.startswith("Already recorded")
    weak_why, _ = agent_view.explain_decline("No proposal made: entry 1: weak evidence: x",
                                             [{"code": "weak_evidence"}])
    assert weak_why.startswith("Weak evidence - declined")
    nodoc, _ = agent_view.explain_decline("No proposal made: no relevant documents were found for this client", [])
    assert "Upload the supporting document" in nodoc
    lock, details = agent_view.explain_decline("x", [{"code": "period_locked", "where": "date",
                                                      "message": "date is in a locked period"}])
    assert "accounting checks" in lock and details == ["date: date is in a locked period"]
