"""Navigation: targets, links, free-text linking, and resolution against the current client."""

import json

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM
from private_ledger import navigation as nav
from private_ledger import practice
from private_ledger.agents import month_end
from private_ledger.controls import review_queue
from private_ledger.services import Services


def test_links_are_escaped_and_parse_back():
    assert nav.a(nav.proposal(12), "#12 <b>") == '<a class="pla-link" href="#nav:proposal:12">#12 &lt;b&gt;</a>'
    assert nav.md(nav.account("1000"), "1000 Cash [main]") == r"[1000 Cash \[main\]](#nav:account:1000)"
    assert nav.act("act:draft_doc:3", "Draft").startswith('<a class="pla-act" href="#nav:act:draft_doc:3"')
    assert nav.parse("#nav:recon:3:1000|1712345") == ("recon", ["3", "1000"])
    assert nav.parse("proposal:7") == ("proposal", ["7"])


def test_linkify_links_only_unambiguous_references():
    text = ("Proposal 8 queued; notes #9, #10 explain it. Reverses journal entry #4. Invoice #2041 and check #101 "
            "are not proposals. Recorded in the audit trail as event #79. Account 1000 is overdrawn.")
    out = nav.linkify(text, accounts=frozenset({"1000"}), documents={"inv.txt": 3})
    assert nav.a("proposal:8", "8") in out and nav.a("proposal:9", "#9") in out and nav.a("proposal:10", "#10") in out
    assert nav.a("entry:4", "#4") in out and nav.a("screen:audit", "#79") in out
    assert nav.a("account:1000", "1000") in out
    assert "#2041" in out and "proposal:2041" not in out and "proposal:101" not in out
    md = nav.linkify("Entry #1 cites inv.txt", markdown=True, documents={"inv.txt": 3})
    assert md == r"Entry [\#1](#nav:entry:1) cites [inv.txt](#nav:document:3)"
    assert nav.linkify("<script>", accounts=frozenset()) == "&lt;script&gt;"
    # Whole words only: "po" (purchase order) inside "proposal" does not stop the link.
    assert nav.a("proposal:13", "#13") in nav.linkify("Proposal #13 added to the Review Queue")
    assert "proposal:7" not in nav.linkify("PO #7 and order #8") and "proposal:8" not in nav.linkify("order #8")


def test_resolve_finds_each_destination_in_this_client_only(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    other = svc.workspaces.create("Other Co")
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    d = nav.resolve(ws, "proposal:1")
    assert d.ok and (d.tab, d.queue_status, d.proposal) == ("review", "All", 1)       # approved: shown under All
    d = nav.resolve(ws, f"proposal:{r.proposal_ids[0]}")
    assert d.queue_status == "Pending"
    d = nav.resolve(ws, "entry:2")
    assert (d.tab, d.subtab, d.entry) == ("journal", "je_posted", 2)
    d = nav.resolve(ws, "account:1000")
    assert (d.tab, d.subtab, d.account) == ("journal", "je_posted", "1000") and "Operating cash" in d.message
    d = nav.resolve(ws, f"document:{doc}")
    assert (d.tab, d.document, d.document_name) == ("docs", doc, "practice_bank_statement.csv")
    d = nav.resolve(ws, f"run:{r.batch_id}")
    assert (d.tab, d.subtab, d.activity_filter) == ("audit", "au_activity", r.batch_id)
    d = nav.resolve(ws, f"recon:{doc}:1000")
    assert (d.tab, d.recon_document, d.recon_account) == ("recon", doc, "1000")
    assert nav.resolve(ws, "queue:notes").queue_kind == "Review notes"
    assert nav.resolve(ws, "screen:chart").subtab == "au_chart"
    # Foreign or unknown targets open nothing.
    for t in ("proposal:999", "entry:999", "account:9999", "document:999", "run:nope", "recon:999:1000", "bogus:1"):
        assert not nav.resolve(ws, t).ok, t
    assert not nav.resolve(other, f"document:{doc}").ok and not nav.resolve(other, "entry:2").ok


def test_checklist_items_lead_to_their_screen_and_offer_safe_actions(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(),
                   complete_fn=lambda m, s: '{"decision": "no_entry", "reason": "unclear"}')
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")
    cl = month_end.build_checklist(ws, "2026-03")
    links = {i.key: nav.checklist_links(ws, i, "2026-03") for i in cl.items}
    assert f"#nav:recon:{doc}:1000" in links["recon:1000"][0]
    assert links["recon:1000"][1] == ("[Explain this difference](#nav:investigate:1000:2026-03-01:2026-03-31) · "
                                      rf"[Draft entries for 1 missing line\(s\)](#nav:act:draft_missing:{doc}:1000)")
    assert "#nav:queue:pending" in links["queue"][0] and "#nav:screen:lock" in links["lock"][0]
    assert links["anomaly"][1] == "[Run the anomaly review now](#nav:act:anomaly:2026-03)"
    assert links["lock"][1] == "" and links["audit"][1] == ""            # never an action to lock or verify
