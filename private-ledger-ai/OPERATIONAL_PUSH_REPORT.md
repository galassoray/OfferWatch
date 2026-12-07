# Operational Push Report

This pass makes Private Ledger AI prepare the close. After uploading a period's documents and bank
statement, the user gets a prioritized, explained set of proposals:
- entries, including one entry assembled from several related documents;
- bank matches;
- "needs your judgment" notes where automation is not sure;
- checklists, workpapers, a cash position and suggested next actions.

The human still approves every item. No automated path gained any ability to approve, post, match,
undo a match, lock a period or change posted data. There is no new proposal kind and no schema
change.

**Quality gate result**
- **Tests:** 382 pass, 26 of them new:
  - assembly 8;
  - close package 4;
  - prioritization 3;
  - judgment notes 4;
  - period close 4;
  - automation 3 (hands-off assembly, plus the per-path proof for assembly and period close).

  Three existing tests were updated, because judgment notes now appear where a run used to stay
  silent.
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **382 passed**.
- **Browser walk** (Chromium, real app, local stand-in for the model). It starts from the practice
  client and runs **Prepare period close** for 2026-03 with four documents: an invoice, its payment
  receipt, an unreadable receipt and an unrelated invoice. It covers:
  - the run: 1 assembled entry, 5 matches incl. 2 splits, 1 entry for the missing statement line,
    judgment notes for the two documents;
  - the outputs: the close package card (cash 9,225.00 posted, statement 9,676.25, unexplained
    0.00), the CSV and PDF downloads, the reconciliation workpaper;
  - Home: "Review 3 high-priority items", which opens the High priority view on the first item,
    and the "What needs attention" card;
  - the other screens: an assembly of two unrelated documents (a judgment note, no AI call), the
    month-end pack PDF, and the ▶/↳ agent activity.

  Result: **0 console errors, 0 requests to any host other than this computer**. The walk found
  two real problems, both fixed and tested:
  - a garbage draft that also resembled an existing entry was treated as "already in the books",
    so the document got no judgment note;
  - the attention card did not count judgment notes.

---

## 1. Capabilities added

| # | Capability | Where | Composed of |
|---|---|---|---|
| 1 | **Multi-document transaction assembly**: one journal entry proposal from 2-4 documents of one transaction (invoice + receipt, bill + payment confirmation, either + the bank statement), citing every document. | Documents → *Assemble one entry from several documents*; optional first step of Prepare everything and Prepare period close (documents with equal totals). | `agents/transaction_assembler.py`: the journal drafter's prompt, chart, books context and checks (`_check_entry`), plus assembly checks |
| 2 | **Close package**: open items (statement lines not in the books, marked when a drafted entry waits; reversals waiting; high-severity findings; items that would fail now; unreconciled cash accounts), **cash position from posted entries only** with the standard reconciliation (statement + outstanding vs books + lines not in the books → unexplained), **suggested next actions**, the prioritized review list. On screen, in the audited CSV, and as an audited PDF with sign-off. | Month-end pack, Prepare everything, Prepare period close | `reports/close_package.py` (read-only; ledger reads through `controls/history`) |
| 3 | **Smarter prioritization and daily driver**: within the seven groups, items holding up a reconciliation first, then larger amounts, then the oldest; plain-language reasons on every item; a **High priority** flag. Home's main action is **Review N high-priority items** (opens the queue on *Show → High priority*, in order; the next high-priority item opens after each decision). A **What needs attention** card on Home. | Home, Review Queue | `controls/priority.py`, `ui/queries.attention` |
| 4 | **"Needs your judgment" notes** instead of silent declines: drafts refused by the checks, transaction documents (invoice, bill, receipt, payroll) with no entry, statement lines missing from the books that could not be drafted, statements not read in full, documents that are not one transaction. Each note says what is missing or conflicting and what to check; never raised twice; high priority. | Document batch, end to end, assembly, period close | `agents/judgment.py` (pure) + the existing `submit_review_note` |
| 5 | **Prepare period close** (ambitious item): date range + documents + statements → the fullest safe package. It checks the range, runs hands-off preparation for the range, builds a checklist (with notes) for every month, saves a reconciliation workpaper PDF per statement, builds the close package, lists prepared entries dated outside the period, and saves one audited CSV and PDF. | Close & Review → *Prepare period close* | `agents/period_close.py`: hands-off, month-end, reports |

### Exactly what Prepare period close automates
1. Checks the range: valid dates, at most 366 days; refuses a range entirely inside the period
   lock; warns when it starts inside the lock (those entries fail their checks and rank first, to
   reject or redate).
2. Uploads the files (each fingerprinted; duplicates recognised).
3. Assembles documents with equal totals into one entry (optional).
4. Processes every other new document: summary, then entries the document clearly supports, or a
   judgment note.
5. Processes every new bank statement end to end: matches incl. splits, a diagnosis of each line,
   entries for missing lines only when read completely, notes for lines needing judgment.
6. Reviews the period's posted books for anomalies → review notes.
7. Builds the month-end checklist for every month in the range; a note for each item needing
   attention.
8. Saves the reconciliation workpaper (PDF) for each statement processed.
9. Builds the close package and lists prepared entries dated outside the period.
10. Saves one audited CSV and one audited PDF; records one `agent.run` event for the run.

### Every refusal
- It never approves, rejects, posts, records or undoes a match, acknowledges or dismisses a note,
  locks or unlocks a period, imports a chart, or changes a posted record or an existing proposal.
- It refuses a period that is entirely locked, an invalid range, or a range over 366 days, before
  doing anything (no upload, no model call).
- It never guesses the cash account when the client has several cash or bank accounts.
- It drafts no entries from a statement it could not prove it read in full (it raises a note).
- It queues no entry whose amounts are not in the cited documents, and none already posted or
  waiting.
- It assembles nothing unless one amount appears in every document and the entry's total appears
  in every document (a partial payment becomes a judgment note).
- It reads no document of another client.
- It processes at most 25 documents and 5 statements per run, and at most 20 files per upload.

## 2. Safety proofs

| Boundary | Proof |
|---|---|
| **Every automated path only enqueues** | `test_automation.py::test_every_automated_path_only_enqueues` covers six paths: document batch, end-to-end statement, month-end pack, hands-off, **transaction assembly**, **period close**. Each runs with `approve`, `reject`, `approve_batch`, `_post_approved_entry` and the three `_record_approved_*` writers replaced by functions that fail the test. It then asserts that `journal_entries`, `journal_lines`, `bank_matches`, `bank_match_groups`, `bank_match_group_items`, `bank_match_voids`, `accounts` and `meta` (period lock, schema version) are row-for-row unchanged. It also asserts that existing proposals are byte-for-byte unchanged, every new proposal is pending, and the run reports exactly the proposals it queued. Only allowed audit actions may be written: `agent.run`, `proposal.queued`, `document.*` and the audited exports (incl. `period_close.exported`, `reconciliation.report_saved`). Finally, the audit chain verifies and every new proposal is traced to its run. |
| Assembly only enqueues and is isolated | `test_assembly.py`: writers forbidden, books unchanged, one pending proposal citing both documents with an `assembly` citation and the evidence check. Another client's documents are refused before any model call. The tests also cover: a document left uncited (repaired, or declined), two transactions (declined), a partial payment (declined with a note), invented amounts (declined), the model's doubts (a note), no shared amount (a note, zero model calls), no duplicate notes. |
| Period close never posts | `test_period_close.py`: a full run with writers forbidden; every table and existing proposal unchanged; none of `ledger.posted`, `proposal.approved/rejected`, `period_lock.changed` or `reconciliation.matched/group_matched` appears in the audit trail. Refusals happen before any upload or model call; a stop happens before the checklists; the lock is unchanged. |
| The close package is read-only and correct | `test_close_package.py`: building the package changes nothing. Its figures come from posted entries only (a pending entry is never in a balance), and the practice books reconcile to 0.00 unexplained. A reconciliation older than the postings asks for a re-run. Unreconciled cash accounts are flagged. An empty queue suggests that the user lock the period themselves. |
| Prioritization and attention are read-only | `test_prioritization.py`: reading the order and the attention card leaves the counts and every proposal unchanged; the signals and High priority view are tested. |
| Judgment notes only ask | `test_judgment.py`: every note is a pending `review_note` (which never changes the books, per the existing trigger tests); notes stay silent when no decision is needed; each document or statement line gets its own note. |
| No writer is reachable from the new code | `test_automation_modules_name_no_writer_and_write_no_sql` scans the new modules: `transaction_assembler`, `judgment`, `period_close`, `close_package`, `period_close` reports, `priority`. None calls, references or imports a decision, posting, matching, lock or acknowledge function, and none contains `INSERT`/`UPDATE`/`DELETE`/`DROP`/`REPLACE`. The existing `test_agent_transparency` and `test_architecture` scans cover every agent and report module. They caught one real issue during this pass: the close package first queried ledger tables directly, and was moved to read-only helpers in `controls/history`. |
| Approval unchanged | The approve path was not touched; every proposal is re-validated at approval as before. |

Nothing in this pass required weakening the review queue, so nothing had to be stopped and
documented as a bypass risk.

## 3. Remaining limits

- **Assembly is conservative by design.** It needs an amount common to all documents, and the
  entry's total must appear in every document. Partial payments, early-payment discounts, netted
  fees and multi-invoice payments become judgment notes, not entries. Automatic grouping in
  Prepare everything pairs documents only by equal largest amounts; other related sets must be
  assembled by hand from the Documents tab.
- **Cash position**: it covers active asset accounts whose names say cash, bank, checking,
  operating or savings, plus any account a statement was reconciled to. The unexplained difference
  relies on the latest reconciliation of the period. When entries were posted after it, the
  package says *re-run* rather than computing a figure.
- **High-priority thresholds are fixed** (5,000.00; 14 days). They are not the client's
  materiality and can't be configured yet.
- **The period close processes what is new.** A statement already processed earlier is not
  processed again inside the run (its matches are already waiting or recorded); the checklist and
  close package still report it. Statement periods are not compared with the chosen range.
  Instead, prepared entries dated outside the range are listed.
- **One run at a time per client** is the intended use but is not enforced. Stop is cooperative:
  it takes effect after the current item.
- **Judgment notes can overlap** with the anomaly reviewer's "document supports no entry yet"
  finding for the same document (different rules, both low cost to dismiss).
- **Tested with a stand-in model.** Draft quality with a real small local model is guarded by the
  existing checks (evidence, duplicates, validator) but was not measured in this pass. The `.bat`
  scripts were not run on Windows in this environment.
