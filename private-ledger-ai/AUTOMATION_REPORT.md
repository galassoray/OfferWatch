# Automation Report

This pass makes Private Ledger AI prepare whole batches of work: a folder of documents, a bank
statement, or a month's close, done in one run and ready to review. It adds no way to decide. Every
automated run is built from the existing propose-only agents. The only things it can write are
proposals in the Review Queue (`journal_entry`, `bank_match`, `bank_match_group`, `review_note`),
document intake records, its own audit events and audited report files.

**Quality gate result**
- **Tests:** 356 pass (16 new in `tests/test_automation.py`; one test updated for the new
  end-to-end step).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **356 passed**.
- **Browser walk:** Chromium against the real app, served by a local stand-in for the model. It
  covers the practice client, then **Prepare everything** with an invoice, a receipt and a memo.
  That run queued 14 proposals: 2 entries, 5 matches incl. 2 splits, 1 entry for a missing line,
  and 6 anomaly notes. The walk also covers the CSV review package, the run selector (it ticked
  14 of 14), the origin line on a proposal, the ▶/↳ activity rows, a second run with nothing
  new, Stop, the month-end pack and the document batch. Result: **0 console errors, 0 requests
  to any host other than this computer**. The walk found one wrong status, now fixed: a document
  whose draft failed the evidence check was shown as "summarized, no entry" instead of
  "declined".
- **No schema change**, no new proposal kind, no change to the validator, triggers, audit chain,
  period lock, checkpoints or workspace isolation.

---

## 1. New capabilities

| Run | Where | What it prepares | Composed of |
|---|---|---|---|
| **Document batch** | Documents → Process documents automatically | For each selected document, or each *new* one (no proposal uses it and no run processed it): a cited summary and its type, then the entries it clearly supports. Each entry is checked against the accounting rules and the evidence (every amount is in the document), and against the books and queue (not already there). A **per-document status** is shown: entries proposed / summarized, no entry / declined (with the reason) / bank statement (left to reconciliation) / not searchable / failed / not processed (stopped). Up to 25 documents per run. | document summarizer, journal drafter |
| **End-to-end statement** (stronger) | Bank Reconciliation → Process end to end | Same as before (matches incl. splits, diagnosis, entries for lines missing from the books when the statement was read completely), plus **a review note for each line that needs a reviewer's judgement**. That covers a possible duplicate charge and an entry booked backwards (both high), transposed digits, booked to another account, a timing difference, an ambiguous match and an unreadable line. Live progress shows *Step N of 5*. A second run after approval still matches the new entries. | reconciliation matcher, exception drafter, note raiser |
| **Month-end pack** | Close & Review → Prepare month-end pack | Anomaly review for the month, the checklist, a review note per checklist item needing attention, the statement lines still unmatched (from the latest reconciliations), a **suggested review order** for the whole queue, and **one audited CSV pack**. | anomaly reviewer, month-end checklist, note raiser, review order |
| **Hands-off preparation** (ambitious item) | Home → Prepare everything | Drop documents and bank statements (or use what is already uploaded). In order, it uploads each file, processes every new document, processes every new statement end to end, reviews the books for anomalies, orders everything waiting, and saves **one audited CSV review package**. Documents go first so that the statement run sees their pending drafts and the duplicate guard stops it drafting the same transaction twice. | all of the above |

**Suggested review order** (`controls/priority.py`, read-only). Seven groups, oldest first within
each: (1) items that would fail their checks now, (2) high-severity findings, (3) corrections
(reversals, undoing a match), (4) entries needing care (moderate evidence or a possible
duplicate), (5) entries ready for a quick approval (strong citations), (6) bank matches, (7) other
findings. Every row says why it is there and which run prepared it. The order is a suggestion: it
never approves, and the reviewer may ignore it.

## 2. Transparency and control

- **One summary per run.** Each run has an id (e.g. `86cf7711da`). Its banner and its CSV give
  the counts, the per-item results and the sentence *Nothing was approved, posted or matched*.
  Its single `agent.run` audit event (`"batch": true`) lists every proposal id, every source
  document and, for hands-off, each statement's result.
- **Which proposals came from which run.** Every agent run inside an automated run records the
  run's id (`agents/runctx.py`, a context variable; nested runs keep the outermost id). From
  those audit events, the Review Queue shows *🤖 Prepared by automated run: Hands-off preparation
  86cf7711da (time)* on each proposal. **Approve several proposals at once → Select everything
  from one automated run** ticks exactly that run's pending proposals, and each one is still
  re-validated on approval. No schema change was needed: provenance is derived read-only from the
  hash-chained audit trail.
- **Activity log.** **Audit & Controls → Agent activity** shows the run itself as `▶ Hands-off
  preparation (run 86cf7711da)` and every agent run inside it as `↳ Journal drafter (part of run
  86cf7711da)`.
- **Stop.** *Stop after the current document* and *Stop after the current step* set a per-client
  flag that the run checks between documents and between statements. It is **cooperative** and
  never kills the run mid-item: cancelling at the Gradio level could leave the worker thread
  running and writing after the UI said it stopped. Whatever was already queued stays queued.
  The run's summary says *Stopped early*, and the items not reached are listed as *not processed
  (stopped)*.

## 3. What the automation refuses to do

- approve, reject, post, record or undo a match, acknowledge or dismiss a note, lock a period,
  import a chart, or change any posted record or any existing proposal;
- guess the cash account: if the client has several cash or bank accounts and none was chosen,
  each statement is listed as *Choose the cash account …* and not processed;
- draft entries from a bank statement in the document batch (statements go to reconciliation,
  which knows which lines are already in the books);
- draft from a statement it could not prove it read in full;
- draft an entry already posted or already waiting in the queue, or one whose amounts are not in
  the cited document;
- match entries it drafted in the same run (approve them, then run it again);
- read another client's documents;
- take more than 25 documents or 5 statements in one run, or more than 20 files in one upload.

## 4. Safety proofs

| Boundary | Proof (tests) |
|---|---|
| **Every automated path only enqueues** | `test_every_automated_path_only_enqueues[document batch / end-to-end statement / month-end pack / hands-off preparation]`. Each path runs with `approve`, `reject`, `approve_batch`, `_post_approved_entry` and the three `_record_approved_*` writers replaced by functions that fail the test. It then asserts: `journal_entries`, `journal_lines`, `bank_matches`, `bank_match_groups`, `bank_match_group_items`, `bank_match_voids`, `accounts` and `meta` (which holds the period lock and schema version) are row-for-row unchanged; every existing proposal is byte-for-byte unchanged; every new proposal is `pending`; the run's reported proposal ids equal the new proposals exactly; only allowed audit actions were written (`agent.run`, `proposal.queued`, `document.*`, `month_end.pack_exported`, `preparation.exported`); the audit chain verifies; and every new proposal traces to that one run. |
| **No writer reachable in the automation code** | `test_automation_modules_name_no_writer_and_write_no_sql`: `runctx`, `document_batch`, `close_pack`, `hands_off`, `statement_processor`, `controls/priority` and `reports/preparation` never call, reference or import a decision, posting, matching, lock or acknowledge function, and contain no `INSERT`/`UPDATE`/`DELETE`/`DROP`/`REPLACE`. The existing `test_agent_transparency` and `test_architecture` scans cover every module in `agents/`, the new ones included. |
| Per-run behaviour | `test_batch_processing_only_queues_proposals_and_reports_each_document`, `test_end_to_end_raises_review_notes_for_lines_that_point_at_existing_entries`, `test_month_end_pack_prepares_everything_and_only_queues_review_notes`, `test_hands_off_prepares_a_complete_package_and_only_enqueues`: each with forbidden writers, the books unchanged and the run's audit record checked. |
| Refusals | `test_hands_off_will_not_guess_the_cash_account`, `test_batch_never_reads_another_clients_documents`, `test_batch_reports_drafts_refused_by_the_checks_as_declined`, plus the existing end-to-end refusals (`test_no_entries_are_drafted_from_an_extraction_not_proven_complete`, `test_refuses_documents_that_are_not_statements_or_not_this_clients`). |
| Stop | `test_batch_stops_between_documents_when_asked`, `test_hands_off_stops_between_documents_and_statements` (after a stop, the statement and anomaly steps must not run). |
| Traceability and review order | `test_runs_are_selectable_traceable_and_distinct_in_the_activity_log`, `test_review_order_puts_decisions_first_and_quick_approvals_later`. |
| Approval unchanged | The approve path was not touched. Each proposal from a run is re-validated on approval like any other (existing tests in `test_review_queue`, `test_bulk_approval`, `test_review_notes`). |
| Exports audited | The month-end pack and the review package go through `reports/exports.save_audited`: SHA-256 recorded in the audit trail, checkpoint printed in the file. |

## 5. Remaining limits

- **One run at a time is the intended use, but it is not enforced.** Two runs started at once for
  the same client each queue proposals. Neither can touch the books, but they could queue the same
  transaction twice, both pending; the reviewer rejects one. **Stop** is per client and stops
  whichever run is going.
- **Stop is cooperative.** It takes effect after the current document or step, which can take as
  long as the local model needs for that item. A stopped run cannot be resumed; running it again
  picks up whatever is still new.
- **"New" is a simple rule.** A document is new until a proposal uses it or a run processed it. A
  declined document is therefore not retried by *Process all new documents*: tick it to retry.
- **Speed is the local model's.** A batch makes about two model calls per document and one or more
  per statement. On a typical laptop, 25 documents can take many minutes. Progress is shown per
  item.
- **The review order is a heuristic.** It reflects the checks the code can make (validation now,
  severity, evidence strength, corrections). It does not judge which account is right.
- **Hands-off picks the cash account automatically only when there is exactly one** asset account
  whose name says cash, bank, checking or operating. Otherwise choose it on Home.
- **Tested with a stand-in model.** The browser walk used a local fake model. Draft quality with a
  real small model is covered by the existing checks (evidence, duplicates, validator), not by
  this pass. The `.bat` scripts were not run on Windows in this environment.
