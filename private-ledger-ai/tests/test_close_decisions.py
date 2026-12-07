"""Close package decision support: what approving does, blockers vs nice-to-have, aging, sequencing;
the PDF and CSV carry it. Read-only."""

from types import SimpleNamespace as NS

from pypdf import PdfReader

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, counts
from private_ledger import practice
from private_ledger.controls import corrections, review_queue
from private_ledger.controls.priority import impact
from private_ledger.entries.common import read_chart
from private_ledger.reports import close_package
from private_ledger.services import Services


def test_impact_says_what_approving_will_do(services):
    ws = services.workspaces.create("Impact Co")
    chart = read_chart(ws)
    entry = {"date": "2026-04-09", "memo": "Supplies", "lines": [{"account": "6000", "debit": "120.00"},
                                                                {"account": "6100", "debit": "30.00"},
                                                                {"account": "1000", "credit": "150.00"}]}
    text = impact("journal_entry", entry, [], chart)
    assert text.startswith("Posts an entry dated 2026-04-09 to the ledger: Dr 6000") and "Cr 1000" in text
    assert "cash goes down by 150.00" in text and "only reversed" in text
    assert "no cash account changes" in impact("journal_entry", {**entry, "lines": [
        {"account": "6000", "debit": "5.00"}, {"account": "2000", "credit": "5.00"}]}, [], chart)
    rev = impact("journal_entry", entry, [{"type": "reversal_of", "journal_entry_id": 4}], chart)
    assert rev.startswith("Posts the reversal of journal entry #4 (the original stays")
    assert "Nothing in the ledger changes" in impact("bank_match", {"bank_line": {}}, [], chart)
    assert "these 2 statement lines" in impact("bank_match_group", {"bank_lines": [{}, {}]}, [], chart)
    assert "Nothing in the books changes" in impact("review_note", {}, [], chart)


def item(**k):
    base = dict(proposal_id=1, rank=1, group=5, kind="journal_entry", what="x", amount="", judged=False, severity="",
                date="2026-03-15", impact="", age_days=0, amount_cents=0)
    return NS(**{**base, **k})


def test_tiers_separate_blockers_from_nice_to_have():
    t = lambda **k: close_package.tier(item(**k), "2026-03-01", "2026-03-31")[0]  # noqa: E731
    assert t() == "blocker" and t(date="2026-04-02") == "nice"
    assert t(group=1, date="2026-04-02") == "blocker"
    assert t(kind="review_note", severity="medium", group=7) == "nice"
    assert t(kind="review_note", severity="medium", group=7, judged=True) == "blocker"
    assert t(kind="review_note", severity="high", group=2) == "blocker"
    assert t(kind="bank_match", group=6) == "blocker"


def test_the_package_sequences_the_close_and_carries_it_to_csv_and_pdf(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    reversal = corrections.propose_reversal(conn, 2, "2026-03-30", "RG", "Rent booked to the wrong account")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    first = svc.process_statement(ws.id, doc, "1000")
    before = counts(conn), [tuple(p) for p in review_queue.list_proposals(conn)]
    pack = svc.prepare_month_end_pack(ws.id, "2026-03")
    pkg = pack.package
    assert counts(conn) == before[0]
    steps = pkg.next_actions
    assert [s.split(". ", 1)[0] for s in steps] == [f"Step {n}" for n in range(1, len(steps) + 1)]
    corr = next(i for i, s in enumerate(steps) if "correction(s)" in s)
    quick = next(i for i, s in enumerate(steps) if "strong citations" in s)
    matches = next(i for i, s in enumerate(steps) if "bank match(es)" in s)
    assert corr < quick < matches and f"#{reversal}" in steps[corr]
    assert "lock the period yourself" in steps[-1]
    blocker_ids = {b["proposal_id"] for b in pkg.blockers}
    assert reversal in blocker_ids and set(first.match_proposal_ids) <= blocker_ids
    assert all(n["kind"] == "review_note" for n in pkg.nice)
    rev = next(b for b in pkg.blockers if b["proposal_id"] == reversal)
    assert rev["impact"].startswith("Posts the reversal of journal entry #2")
    waiting = next(a for a in pkg.aging if a["category"].startswith("Waiting for review"))
    assert waiting["count"] == len(pkg.priority) and waiting["0-7 days"] == len(pkg.priority)
    outstanding = next(a for a in pkg.aging if a["category"].startswith("Outstanding items"))
    assert outstanding["count"] == 1 and outstanding["amount_cents"] == 45000
    text = pack.export.saved.read_text(encoding="utf-8-sig")
    for section in ("8. Blockers: decide these before the period closes", "9. Nice to have",
                    "10. Aging of open items (days outstanding as of 2026-03-31)"):
        assert section in text, section
    assert "Posts the reversal of journal entry #2" in text
    pdf = "\n".join(p.extract_text() for p in PdfReader(str(pack.export_pdf.saved)).pages)
    assert "Blockers: decide these before the period closes" in pdf and "If approved:" in pdf
    assert "Aging of open items" in pdf and "Step 1." in pdf
    # Building the package changed nothing.
    assert [tuple(p) for p in review_queue.list_proposals(conn)][:len(before[1])] == before[1]
