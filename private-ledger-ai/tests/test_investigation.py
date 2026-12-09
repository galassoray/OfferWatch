"""Account discrepancy investigation: cited, ranked explanations that never invent a figure, never
reach a decision/posting/matching writer, respect the period lock and stay inside one client."""

import json
import re

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, forbid_writers, snapshot
from private_ledger import actions, practice
from private_ledger import navigation as nav
from private_ledger.agents import investigator, month_end
from private_ledger.controls import period, review_queue
from private_ledger.services import Services
from private_ledger.ui import components as ui

FORBIDDEN_EVENTS = {"ledger.posted", "proposal.approved", "proposal.rejected", "reconciliation.matched",
                    "reconciliation.group_matched", "reconciliation.unmatched", "period_lock.changed"}


@pytest.fixture
def books(settings):
    """A practice client with everything approved: March cash statement with one line (interest 1.25)
    missing from the books and one check (450.00) not yet on the statement."""
    def make(duplicate=False, reconcile=True, name="RG"):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
        ws = svc.workspace(practice.create_practice_workspace(svc, name).client_id)
        conn = ws.connect()
        review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
        dup = None
        if duplicate:          # the March bank fee (entry #6) entered a second time
            pid = review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
                "date": "2026-03-28", "memo": "March bank service fee",
                "lines": [{"account": "6100", "debit": "25.00"}, {"account": "1000", "credit": "25.00"}]})
            review_queue.approve(conn, pid, "RG")
            dup = conn.execute("SELECT MAX(id) FROM journal_entries").fetchone()[0]
        doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
        if reconcile:
            svc.reconcile(ws.id, doc, "1000")
        return svc, ws, conn, doc, dup
    return make


def figures(inv) -> set[str]:
    """Every amount the investigation was allowed to read (formatted as in the report)."""
    cents = {inv.opening_cents, inv.debits_cents, inv.credits_cents, inv.closing_cents, inv.statement_closing_cents,
             inv.books_at_statement_end_cents, inv.difference_cents, inv.timing_cents, inv.unrecorded_cents,
             inv.unexplained_cents, inv.focus_amount_cents}
    cents |= {o["amount_cents"] for o in inv.outstanding} | {e["amount_cents"] for e in inv.open_lines}
    cents |= {e["effect_cents"] for e in inv.entries} | {p["effect_cents"] for p in inv.pending}
    cents |= {sum(d for _, d, _ in e["lines"]) for e in inv.entries}
    # the only derived figure allowed: a posted amount with two neighboring digits swapped (transposition)
    cents |= {t for e in inv.entries for t in investigator._swaps(e["effect_cents"])}
    out = set()
    for c in cents - {None}:
        for v in (c, -c, 2 * c, -2 * c):
            out.add(investigator.money(v))
            out.add(investigator.money(v).lstrip("-"))
    return out


MONEY = re.compile(r"-?\d{1,3}(?:,\d{3})*\.\d{2}\b")


def test_missing_statement_line_is_explained_and_links_to_the_draft_action(books, monkeypatch):
    svc, ws, conn, doc, _ = books()
    inv = svc.investigate(ws.id, "1000")
    # What the books show, what the statement shows, the exact difference.
    assert (inv.start, inv.end, inv.source, inv.document_id) == ("2026-03-01", "2026-03-31", "statement", doc)
    assert (inv.closing_cents, inv.statement_closing_cents, inv.difference_cents) == (922500, 967625, -45125)
    assert (inv.timing_cents, inv.unrecorded_cents, inv.unexplained_cents) == (-45000, 125, 0)
    top = inv.causes[0]
    act = actions.target("draft_line", doc, "1000", "row 9")
    assert (top.key, top.confidence, top.fix.kind, top.fix.target) == ("missing_line", "high", "action", act)
    assert "Interest earned" in top.title and "1.25" in top.why and "interest earned" in top.why
    assert inv.recommended.kind == "action" and inv.recommended.target == act and inv.recommended.drafts_entry
    assert actions.available(ws, act) == (True, "")
    timing = next(c for c in inv.causes if c.key == "timing")
    assert timing.confidence == "low" and timing.fix.kind == "none" and timing.refs[0].target == "entry:7"
    assert not inv.gaps and inv.note_status == "new"
    # The card: every record is a working link, the one-click draft is offered.
    html = ui.investigation_html(inv, *nav.context(ws))
    for t in ("#nav:account:1000", f"#nav:document:{doc}", f"#nav:recon:{doc}:1000", "#nav:entry:7",
              f"#nav:proposal:{inv.note_id}", "#nav:act:draft_line:"):
        assert t in html, t
    assert "Draft the recommended entry" in html and "<script" not in html
    # The draft action itself (re-checked at click time, enqueue only), then the investigation sees it.
    r = actions.perform(svc, ws.id, act)
    assert r.ok and len(r.proposal_ids) == 1
    again = svc.investigate(ws.id, "1000")
    top = again.causes[0]
    assert top.key == "missing_line" and top.fix.kind == "existing" and top.fix.target == f"proposal:{r.proposal_ids[0]}"
    assert again.recommended.kind == "existing" and not again.recommended.drafts_entry
    # Same problem, same records: the existing review note is reported, not raised again.
    assert (again.note_id, again.note_status) == (inv.note_id, "pending")


def test_duplicated_entry_is_identified_and_links_to_the_reversal_action(books):
    svc, ws, conn, doc, dup = books(duplicate=True)
    inv = svc.investigate(ws.id, "1000")
    top = inv.causes[0]
    assert (top.key, top.confidence) == ("duplicate_entry", "high")
    assert top.fix.target == actions.target("reverse", dup) and top.fix.kind == "action"
    assert [r.target for r in top.refs][:2] == [f"entry:{dup}", "entry:6"]
    assert any(r.label == "statement line row 7" or r.label.startswith("statement line") for r in top.refs)
    assert "only once" in top.why and "twice" in top.why
    # The statement line both copies fit is part of this cause, not a separate "ambiguous" one.
    assert not any(c.key == "ambiguous" for c in inv.causes)
    assert inv.recommended.target == actions.target("reverse", dup)
    assert inv.unexplained_cents == 0 and inv.difference_cents == 920000 - 967625
    html = ui.investigation_html(inv, *nav.context(ws))
    assert f"#nav:act:reverse:{dup}" in html and f"Prepare reversal of #{dup}" in html
    # Without any statement (an expense account), the books alone still show the duplicate.
    fee = svc.investigate(ws.id, "6100", "2026-03-01", "2026-03-31")
    assert fee.source == "none" and fee.causes[0].key == "duplicate_entry"
    assert fee.causes[0].fix.target == actions.target("reverse", dup)
    # Once the reversal is queued, the investigation points at it instead of offering another.
    r = actions.perform(svc, ws.id, actions.target("reverse", dup))
    assert r.ok
    after = svc.investigate(ws.id, "1000")
    assert after.causes[0].fix.kind == "existing" and after.causes[0].fix.target == f"proposal:{r.proposal_ids[0]}"
    assert after.note_id == inv.note_id and after.note_status == "pending"


def test_investigating_only_reads_and_queues_one_review_note(books, monkeypatch):
    svc, ws, conn, doc, dup = books(duplicate=True)
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    first = svc.investigate(ws.id, "1000")
    svc.investigate(ws.id, "1000")                                  # the same inputs again
    svc.investigate(ws.id, "1000", document_id=doc, line_ref="row 9", record=False)
    after = snapshot(conn)
    assert {k: v for k, v in after.items() if k not in ("proposals", "seq")} == \
        {k: v for k, v in before.items() if k not in ("proposals", "seq")}
    assert all(after["proposals"][p] == row for p, row in before["proposals"].items())
    new = set(after["proposals"]) - set(before["proposals"])
    assert new == {first.note_id}
    note = review_queue.get_proposal(conn, first.note_id)
    assert note["kind"] == "review_note" and note["status"] == "pending" and note["source"] == "agent:investigator"
    payload = json.loads(note["payload"])
    assert payload["rule"].startswith("investigation:1000:") and dup in payload["entry_ids"]
    assert payload["document_ids"] == [doc] and 10 <= len(payload["finding"]) <= 2000
    events = conn.execute("SELECT action, details FROM audit_log WHERE seq > ?", (before["seq"],)).fetchall()
    assert not {e["action"] for e in events} & FORBIDDEN_EVENTS
    runs = [json.loads(e["details"]) for e in events if e["action"] == "agent.run"]
    assert [r["outcome"] for r in runs] == ["proposed", "completed"]      # record=False writes nothing at all
    assert "already raised" in runs[1]["message"]


def test_locked_period_is_explained_without_proposing_an_entry_inside_the_lock(books):
    svc, ws, conn, doc, dup = books(duplicate=True)
    period.set_period_lock(conn, "2026-03-31", "RG")
    inv = svc.investigate(ws.id, "1000")
    missing = next(c for c in inv.causes if c.key == "missing_line")
    assert missing.fix.kind == "manual" and "locked period" in missing.fix.text and "2026-03-31" in missing.fix.text
    assert not any(c.fix.target.startswith(("act:draft_line", "act:draft_missing", "act:sketch_line"))
                   for c in inv.causes)
    assert not inv.recommended.drafts_entry
    html = ui.investigation_html(inv, *nav.context(ws))
    assert "#nav:act:draft_line" not in html and "Draft the recommended entry" not in html
    # The one-click actions refuse it too, even if called directly.
    act = actions.target("draft_line", doc, "1000", "row 9")
    ok, why = actions.available(ws, act)
    assert not ok and "locked period" in why
    assert not actions.perform(svc, ws.id, act).ok
    assert not actions.available(ws, actions.target("draft_missing", doc, "1000"))[0]
    # A reversal of the locked duplicate is dated on the first open day, never inside the lock.
    dupe = next(c for c in inv.causes if c.key == "duplicate_entry")
    assert dupe.fix.kind == "action" and "2026-04-01" in dupe.fix.text
    r = actions.perform(svc, ws.id, dupe.fix.target)
    assert r.ok and json.loads(review_queue.get_proposal(conn, r.proposal_ids[0])["payload"])["date"] == "2026-04-01"


def test_an_investigation_stays_inside_its_client(books):
    svc, ws_a, conn_a, doc, dup = books(duplicate=True, name="Client A")
    svc_b = svc
    ws_b = svc_b.workspace(practice.create_practice_workspace(svc_b, "Client B").client_id)
    conn_b = ws_b.connect()
    review_queue.approve_batch(conn_b, [p["id"] for p in review_queue.list_proposals(conn_b)], "RG")
    a_before = snapshot(conn_a)
    inv = svc.investigate(ws_b.id, "1000")
    # B has no reconciliation and no duplicate: nothing of A appears.
    assert inv.source == "none" and inv.document_id is None and [c.key for c in inv.causes] == ["no_statement"]
    assert inv.closing_cents == 922500 and inv.note_id is None           # a low-confidence hint raises no note
    # A document number that exists only in A is refused in B.
    foreign = svc.investigate(ws_b.id, "1000", document_id=999, line_ref="row 9")
    assert foreign.source == "none" and any("not in this client" in g for g in foreign.gaps)
    with pytest.raises(investigator.InvestigationError):
        svc.investigate(ws_b.id, "9999")
    # A's records are untouched; A's own investigation still finds A's duplicate only.
    after = snapshot(conn_a)
    assert after == a_before
    mine = svc.investigate(ws_a.id, "1000")
    assert mine.causes[0].key == "duplicate_entry" and mine.causes[0].refs[0].target == f"entry:{dup}"
    assert nav.resolve(ws_b, f"investigate:1000:2026-03-01:2026-03-31:{doc}:row 9").ok      # B's own account
    assert not nav.resolve(ws_b, "investigate:9999::").ok


def test_it_refuses_to_invent_numbers_and_says_what_it_could_not_read(books):
    svc, ws, conn, doc, dup = books(duplicate=True)
    for inv in (svc.investigate(ws.id, "1000"), svc.investigate(ws.id, "6100", "2026-03-01", "2026-03-31"),
                svc.investigate(ws.id, "6000", "2026-03-01", "2026-03-31", amount="90.00", record=False)):
        allowed = figures(inv)
        text = " ".join([investigator.finding_text(inv), inv.recommended.text, *(c.why + " " + c.fix.text
                                                                                for c in inv.causes)])
        for amount in MONEY.findall(text):
            assert amount in allowed, (amount, text)
    # An amount nothing explains: said plainly, no guess.
    lone = svc.investigate(ws.id, "6000", "2026-03-01", "2026-03-31", amount="12.34", record=False)
    assert not [c for c in lone.causes if c.fix.kind != "none"]
    assert lone.recommended.kind == "manual" and "No recorded fact explains 12.34" in lone.recommended.text
    assert "nothing is guessed" in lone.headline
    # A statement that can no longer be read, and a line that is not in the reconciliation.
    conn.execute("UPDATE documents SET status = 'failed' WHERE id = ?", (doc,))
    conn.commit()
    gone = svc.investigate(ws.id, "1000", document_id=doc, line_ref="row 99", record=False)
    assert any("not searchable" in g for g in gone.gaps)
    assert any("row 99" in g for g in gone.gaps)
    # A reconciliation that never happened is said, not filled in.
    svc2, ws2, *_ = books(reconcile=False, name="Fresh")
    fresh = svc2.investigate(ws2.id, "1000", "2026-03-01", "2026-03-31", record=False)
    assert fresh.source == "none" and fresh.statement_closing_cents is None and fresh.difference_cents is None
    assert any(c.key == "no_statement" for c in fresh.causes)
    with pytest.raises(investigator.InvestigationError):
        svc.investigate(ws.id, "1000", amount="about forty")


def test_entry_points_and_the_link_target(books):
    svc, ws, conn, doc, _ = books()
    t = nav.investigate("1000", "", "", doc, "row 9")
    assert t == f"investigate:1000:::{doc}:row 9"
    assert nav.parse(t + "|123") == ("investigate", ["1000", "", "", str(doc), "row 9"])
    assert nav.parse("investigate:1000:::1:p1:l3") == ("investigate", ["1000", "", "", "1", "p1:l3"])
    d = nav.resolve(ws, t)
    assert d.ok and (d.tab, d.subtab) == ("close", "cl_investigate") and d.extra["investigate"][0] == "1000"
    # "Explain this difference" on a statement exception: that line comes first and is marked.
    inv = svc.investigate(ws.id, "1000", document_id=doc, line_ref="row 9", record=False)
    assert inv.focus_line["line_ref"] == "row 9" and inv.causes[0].focus and inv.causes[0].key == "missing_line"
    # Opening the same finding from a statement line reports the existing note, it does not add one.
    whole = svc.investigate(ws.id, "1000")
    focused = svc.investigate(ws.id, "1000", document_id=doc, line_ref="row 9")
    assert whole.note_status == "new" and (focused.note_id, focused.note_status) == (whole.note_id, "pending")
    # Month-end checklist: a reconciliation item with an open line offers the investigation.
    cl = month_end.build_checklist(ws, "2026-03")
    item = next(i for i in cl.items if i.key == "recon:1000")
    assert "#nav:investigate:1000:2026-03-01:2026-03-31" in nav.checklist_links(ws, item, "2026-03")[1]


def test_suspense_balance_is_explained_with_where_similar_entries_went(books):
    svc, ws, conn, doc, _ = books(reconcile=False)
    for memo, acct in (("Printer paper Staples", "6000"), ("Staples toner and paper", "6900")):
        review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
            "date": "2026-03-20", "memo": memo, "lines": [{"account": acct, "debit": "40.00"},
                                                          {"account": "1000", "credit": "40.00"}]}), "RG")
    inv = svc.investigate(ws.id, "6900", "2026-03-01", "2026-03-31")
    assert inv.difference_cents == 4000 and "holding account" in inv.difference_label
    c = inv.causes[0]
    assert c.key == "suspense" and c.fix.kind == "manual" and "6000" in c.why
    assert "account:6000" in [r.target for r in c.refs]
    assert inv.note_status == "new"
    cl = month_end.build_checklist(ws, "2026-03")
    item = next(i for i in cl.items if i.key == "suspense")
    assert "#nav:investigate:6900:2026-03-01:2026-03-31" in nav.checklist_links(ws, item, "2026-03")[1]
