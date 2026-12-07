# Final Operational Report

This is the last operational pass before user testing. A bookkeeper chooses a period, drops its
documents and bank statements on Home, and clicks **Prepare the period**. They get back:
- entries, including entries assembled from related documents (partial payments as invoice plus
  payment);
- bank matches;
- "needs your judgment" notes that state the figures, the likely readings and the check to make,
  with alternative entries from the client's own history where they are safe;
- checklists and workpapers;
- a cash position, a close package with blockers, aging and numbered steps;
- one **close readiness** status.

A second click after approving proposes the matches for what was approved.

No automated path gained any ability to approve, post, record or undo a match, lock a period or
change posted data. There is no schema change and no new proposal kind. Everything is a pending
proposal in the Review Queue or an audited report.

**Quality gate result**
- **Tests:** 401 pass, 19 of them new:
  - extended assembly 7;
  - decision support 3;
  - alternatives and richer notes 6;
  - readiness and one-click 3.

  Four existing assertions were updated for the new wording (numbered steps, "an entry totals…",
  the period shown on Home).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **401 passed**.
- **Browser walk** (Chromium, real app, local stand-in for the model). It runs the practice
  client, then **Home → Prepare the period** for 2026-03 with four documents: an invoice, its
  receipt, an unreadable receipt and an unrelated invoice. What it saw:
  - the button disabled while the run worked;
  - "Blocked by 2 items" (two judgment notes), with a blockers list showing what approving each
    item does;
  - "What needs attention" with the readiness, and "Review 3 high-priority items" opening the
    first item with its **If you approve:** line;
  - on the assembled entry, "Why these documents were grouped: every document shows 1,080.00; all
    refer to 2041".

  Then it approved everything and clicked again: the statement was processed again and 1 match was
  proposed. After approving that, Home showed **Ready to close**. Result: **0 console errors, 0
  requests to any host other than this computer**. The walk found three real problems, all fixed
  and tested:
  1. alternatives were sketched from generic word overlaps ("invoice", a month name), which
     produced implausible entries;
  2. "Select all shown" approved two alternatives for one document;
  3. the readiness label said "high-priority" with a different count than Home.

---

## 1. Capabilities added

| # | Capability | What the bookkeeper gets | Module |
|---|---|---|---|
| 1 | **Deeper assembly** | Three patterns, worked out in code before the AI is asked. **Same amount** (invoice + receipt): one entry. **Amounts that add up** (two receipts = one card charge or deposit; exactly one combination, else declined as ambiguous): one entry for the total. **Partial payment** (invoice + smaller payment citing the same invoice number, optionally a balance note): the invoice and the payment as two entries, with the balance left open. **Books context** (read-only): posted entries and pending proposals with the same amounts. With the documents' reference in their memo, an invoice already recorded is not recorded again (the payment is booked against it), and a transaction already recorded is declined before any AI call. Every assembled proposal states **why the documents were grouped** and what the books already hold. Prepare everything also groups partial payments and sums automatically. | `agents/transaction_assembler.py` |
| 2 | **Decision support** | Every pending item states **what approving it will do** (postings, cash effect; matches and notes change no ledger), in the Review Queue, package, CSV and PDF. **Blockers** (decide before closing) vs **nice to have**. **Aging** of waiting proposals, statement lines not in the books and outstanding items (0-7 / 8-30 / 31-60 / 61+ days). Next actions as **numbered steps with proposal numbers**: fix → judgment → corrections → care → quick approvals → matches → reconciliation → findings → lock it yourself. A PDF laid out to work from. | `controls/priority.py` (impact), `reports/close_package.py` |
| 3 | **Actionable judgment notes + alternatives** | Notes state the exact figures (what the document or statement line shows, what the draft used), the most likely readings, and the specific check. **Alternative entries** (no AI): up to two beside a note, copying the account structure of a similar posted entry (a distinctive word in common), with the amount and date from the source. They are evidence-checked, duplicate-checked and validated, marked "approve at most one", ranked under "check carefully", and kept out of bulk approval. When the summary fails, the document type comes from keywords, so receipts still get their note. | `agents/judgment.py`, `agents/alternatives.py` |
| 4 | **Close readiness and Home in sync** | One status: **Needs documents** / **Blocked by N items** / **Ready for review (N items)** / **Ready to close**, in the card, CSV, PDF, banners and audit events. Home's "What needs attention" shows the readiness for the **period of the latest automated run**, and every automated button refreshes Home when it finishes. Run buttons are disabled while running. | `reports/close_package.readiness`, `ui/queries.attention` |
| 5 | **One-click period preparation** | **Home → Prepare the period** runs the full period close for a date range (default last month). On a second click, statements whose account received entries since they were processed are **processed again**, so the matches for newly approved entries are proposed. | `agents/period_close.py`, Home |

## 2. Every automation in one click (in order)

1. **Check the range:** valid dates, at most 366 days; refuse a range entirely inside the lock;
   warn when it starts inside it.
2. **Upload** each dropped file: fingerprinted, duplicates recognised, at most 20.
3. **Assemble** related new documents (same amount / amounts that add up / partial payment with a
   shared reference), using the books as read-only context. Assembled documents are not drafted
   again one by one.
4. **Process each other new document:** a cited summary, then the entries it clearly supports.
   Otherwise a judgment note, with alternatives from history where safe.
5. **Process each new bank statement end to end:**
   - matches, including split matches;
   - a diagnosis of every line not matched;
   - entries for missing lines (only from a statement read in full);
   - review notes for lines needing judgment, with alternatives from history;
   - one note if the statement was not read in full.
6. **Process statements again** whose account received postings since they were last processed.
7. **Anomaly review** of the period's posted books → review notes.
8. **Month-end checklist** for each month in the range → a note per item needing attention.
9. **Reconciliation workpaper (PDF)** for each statement processed, saved and audited.
10. **Close package:**
    - readiness;
    - blockers and nice-to-have, each with what approving it will do;
    - other blockers that are not proposals;
    - aging;
    - the cash position from posted entries, explained;
    - numbered steps;
    - prepared entries dated outside the period;
    - the review order with reasons.
11. **One audited CSV and one audited PDF;** one `agent.run` event for the run, with every
    proposal id.

## 3. Every hard refusal

- It never approves, rejects, posts, records or undoes a match, acknowledges or dismisses a note,
  locks or unlocks a period, imports a chart, or changes a posted record or an existing proposal.
- **Range:** it refuses a fully locked period, an invalid range or one over 366 days, before any
  upload or AI call.
- **Cash account:** it never guesses when the client has several (statements are listed as
  "choose the cash account").
- **Statements:** it drafts no entry from a statement not proven read in full (a note says so).
- **Entries:** it queues no entry whose amounts are not in the cited text, and none already posted
  or waiting (exact or likely duplicate).
- **Assembly:**
  - no group unless the code finds one of the three patterns;
  - an ambiguous sum is declined;
  - the entry totals must be the pattern's amounts, and every document must be cited (except an
    invoice already in the books);
  - at most two entries (partial payment);
  - a transaction already recorded is declined before the AI is asked;
  - it never records a remaining balance.
- **Alternatives:**
  - none without a similar posted entry sharing a distinctive word;
  - none that would be weak, invalid or a duplicate;
  - at most two;
  - never included in bulk approval (even when ticked).
- **Isolation:** it never reads another client's documents (every source comes from this client's
  database).
- **Limits per run:** at most 25 documents and 5 statements; one run at a time from the UI (the
  button is disabled while running).

## 4. Safety proofs

| Boundary | Proof |
|---|---|
| **Every automated path only enqueues** | `test_automation.py::test_every_automated_path_only_enqueues` covers six paths: document batch, end to end, month-end pack, hands-off, transaction assembly, period close. They now include the new behaviour: partial-payment assembly, alternatives, judgment notes, readiness, processing statements again. With every decision, posting and matching writer replaced by a function that fails the test, it asserts that `journal_entries`, `journal_lines`, `bank_matches`, `bank_match_groups`, `bank_match_group_items`, `bank_match_voids`, `accounts` and `meta` (period lock) are row-for-row unchanged. It also asserts that existing proposals are unchanged, every new proposal is pending and reported by the run, only allowed audit actions were written, the chain verifies, and every proposal is traced to its run. |
| One-click twice never posts | `test_readiness.py::test_one_click_twice_matches_what_was_approved_and_reaches_ready`: the second click runs with writers forbidden; every table is unchanged; the only new rows are pending proposals (the match for the approved entry); readiness reaches "Ready to close" only after a person approves. |
| Assembly patterns only enqueue | `test_assembly_patterns.py`: partial payment (two pending entries), invoice already in the books (one entry, the model told), balance note, sum (one entry; a wrong amount is refused), ambiguous sums and recorded transactions declined with zero AI calls, notes with figures and readings, candidate groups. Writers are forbidden in the enqueue tests. |
| Alternatives only enqueue, evidence-checked | `test_alternatives.py`: statement-line and document sketches are pending `journal_entry` proposals with a strong evidence check, the past entry they follow, mutual "approve only one" warnings, "check carefully" ranking and the reconciliation link. There is no sketch without history, for an item already booked, or from generic words. Alternatives are excluded from bulk selection and from run selection. Writers are forbidden. |
| Decision support and readiness are read-only | `test_close_decisions.py`, `test_readiness.py`: building the package, readiness and Home's attention changes no table or proposal. Impact wording, tiers, aging, step order, CSV sections and PDF text are checked. |
| No writer reachable | `test_automation_modules_name_no_writer_and_write_no_sql` now scans `alternatives.py`, `judgment.py`, `transaction_assembler.py` and the other automation modules. The existing `test_agent_transparency` and `test_architecture` scans cover every agent and report module (no writer named, no write SQL, ledger reads only through `controls/history`). |
| Approval path unchanged | Not touched in this pass. The bulk-approval change is a UI filter that only removes alternatives from a selection; it never approves anything itself, and every approval is still re-validated by `review_queue.approve`. |

Nothing in this pass needed a control to be weakened, so nothing was stopped and documented as a
bypass risk.

## 5. Remaining limits

- **Assembly covers three patterns.** Discounts, netted fees, one payment for several invoices,
  deposits combining more than four documents, and foreign currency become judgment notes.
  "Already recorded" relies on the documents' reference appearing in an entry's memo. Without it,
  the duplicate guard after drafting is the protection.
- **Alternatives** come only from the client's posted two-line entries that share a distinctive
  word: a new vendor gets a note but no sketch. Two alternatives for the same item are mutually
  exclusive. The app warns on both and keeps them out of bulk approval, but a reviewer who approves
  both one by one would record the item twice. This is the one remaining way to double-count, and
  it needs two deliberate approvals.
- **Readiness** is a rule, not judgement. "Ready to close" means nothing is waiting, every line is
  matched and the cash reconciles for the cash accounts the app recognises: asset accounts named
  like cash, bank, checking, operating or savings, or any account reconciled to a statement.
  Thresholds are fixed (5,000.00 large amount; 14 days stale).
- **Reprocessing** happens only when entries were posted to a reconciled account after its last
  run. A corrected statement file must be uploaded as a new document.
- **Not enforced:** "one run at a time" is enforced only in the UI (disabled button), not across
  two browser tabs; Stop takes effect after the current item.
- **Not tested:** draft quality with a real small local model (the stand-in model was used); the
  `.bat` scripts on Windows.
