# Agent Limits Report

This pass made the agents substantially more capable: they draft better-supported work, explain
what they find, and do more of a working bookkeeper's routine. None of them gained any power to
decide. This report covers what they can now do, the exact safety proofs, what was harder than
expected, and what remains out of reach.

**Quality gate result**
- **Tests:** 301 pass (39 new: 15 drafter v2, 4 reconciliation depth, 14 new agents, 2 transparency,
  4 end-to-end).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **301 passed**.
- **Browser walk:** Chromium against the real app, served by a local stand-in for the model, run
  end to end. It covers the practice client, summarize, draft from a document, process end to
  end twice, the checklist, the anomaly review and agent activity. Result: **0 console errors,
  0 requests to any host other than this computer**.

---

## 1. What the agents can now do

| Agent | What a CPA gets | Uses the model for | Can write |
|---|---|---|---|
| **Journal drafter v2** | Balanced entries with as many lines as each transaction needs (invoice + sales tax, payroll + withholdings, loan principal + interest), up to 5 per run. Three entry points: a description (search), **one whole document**, or **one bank-statement line**. Each proposal carries a rationale, citations to the exact document sections, and an **evidence check** done in code. | drafting | `journal_entry` proposals |
| **Reconciliation matcher** (deeper) | Every unmatched statement line **diagnosed from the books**: booked on the wrong side, timing difference, through another account, possible duplicate charge, possible transposed digits, ambiguous, unverifiable, or missing. Each diagnosis names the related entry and what to do. Split-match rationales show the **arithmetic**. | PDF extraction only | match proposals |
| **Exception drafter** | "Suggest entries for all exceptions": one drafted entry per line **missing from the books**; every other category is skipped with the reason, so nothing is counted twice. | via the drafter | `journal_entry` proposals |
| **Statement processor** (ambitious item) | "Process end to end": check, extract and match, diagnose, draft missing entries, report each step and the next steps. A second run after approval matches the new entries. | via the above | match and journal proposals |
| **Anomaly reviewer** | Fixed rules: duplicate entries, postings into a period that had been closed, negative cash at a month end, suspense postings, large manual entries without documents, round manual amounts, revenue debited or expense credited, future dates, unreadable or unused documents. Raises **review notes**, and proposes the reversal of an exact duplicate. | none | `review_note` and reversal proposals |
| **Document summarizer / classifier** | A 2–4 sentence cited summary, a document type, and key facts. Every citation and fact is verified against the text; unverified facts are dropped; the type is cross-checked by keywords. | summarizing | an audit note only |
| **Month-end checklist** | A client-specific list of open items, each with its status and where to fix it. Audited CSV export; optional review notes for items needing attention. | none | `review_note` proposals (optional) |

**Transparency.**
- Every run writes one `agent.run` audit event with the instruction, sources used, outcome and
  proposal ids (plus mode, per-draft results, evidence strength or steps).
- **Audit & Controls → Agent activity** shows all runs in plain words.
- Declines are explained in user terms: *Weak evidence - declined*, *Already recorded*, *failed
  the accounting checks*, *no document mentions this*, *extraction not proven complete*.

**New proposal kind.** `review_note` (schema v6). A reviewer acknowledges (approve) or dismisses
(reject) a finding by name. A note never changes the books.

---

## 2. Exact safety proofs

| Boundary | Mechanism | Proof |
|---|---|---|
| Agents only enqueue | Every agent writes through `agents/proposals.py` (`submit_journal_entry_proposal`, `submit_bank_match_proposal`, `submit_review_note`) or an audit note. Orchestrating agents receive *callables* for other agents, never a writer. | `test_agent_transparency.py::test_no_agent_module_names_a_decision_posting_or_matching_writer`: no agent module names `approve`, `reject`, `approve_batch`, `_post_approved_entry`, `_record_approved_*`, `set_period_lock`, `import_chart`, `propose_unmatch` or `anchor_checkpoint`, and none contains `INSERT INTO` / `UPDATE ` / `DELETE FROM` / `DROP `. `test_architecture.py`: agents never import the ledger module or name ledger or match tables. |
| Writers are unreachable at run time | — | The writers are replaced with functions that fail the test if called, then each agent runs and must succeed: `test_drafter_v2_only_enqueues_and_never_reaches_writers`, `test_suggest_entries_drafts_only_missing_lines_and_never_records_matches`, `test_anomaly_review_raises_notes_and_a_reversal_but_changes_nothing`, `test_end_to_end_run_only_queues_proposals`. Each also asserts that the ledger, match, group and void tables are unchanged. |
| No queued draft that cannot be approved | The validator (chart, balance, period lock) runs before queuing; evidence and duplicate checks too; one retry, then decline. The anomaly reviewer validates its reversal (including the lock) before queuing it. | `test_a_draft_whose_amounts_are_not_in_the_cited_text_is_declined`, `test_rogue_unbalanced_draft_is_not_queued_and_cannot_post`, the period-lock test in `test_finishing.py` |
| Approval still re-validates | Unchanged: `review_queue.approve` re-runs the validator (journal), the match validators (fresh facts), the note validator, and the reversal-once rule | `test_review_notes_never_change_the_books_and_cannot_post_or_match` (a second reversal of the same entry is blocked with `already_reversed`) |
| A review note cannot post or match | Triggers require `journal_entry` / `bank_match` / `bank_match_group` / `bank_unmatch` kinds; a note's id is refused by each | Same test: raw `INSERT` into `journal_entries` and `bank_match_voids` with a note's id fails |
| Workspace isolation | Every source comes from the selected client's database: retrieval filters on the client's chunks, `document_sources` and `chunk_sources` query only that client | `test_drafter_cannot_read_another_clients_document_or_statement_line`, `test_summarizer_cannot_read_another_clients_document`, `test_refuses_documents_that_are_not_statements_or_not_this_clients` (all with zero model calls) |
| Evidence is real | Amounts must appear in the cited text (`controls/evidence.py`); summary facts must appear in their section | `test_evidence_strengths_and_date_forms`, `test_summary_is_cited_facts_are_verified_and_nothing_is_proposed` |
| No double counting | Duplicate guard against posted entries and pending drafts; the exception drafter skips every category that points at an existing entry | `test_already_posted_or_pending_entries_are_not_proposed_again`, `test_every_exception_is_diagnosed_from_the_books` |
| End-to-end boundary | Entries are drafted only when the extraction is proven complete; non-statements and other clients' documents are refused before any model call | `test_no_entries_are_drafted_from_an_extraction_not_proven_complete` (the drafter is never called), `test_after_approval_a_second_run_matches_the_new_entries` |
| Every run is audited | Required keys on every `agent.run` event | `test_every_agent_records_instruction_sources_outcome_and_proposals` (runs six agents; the statement processor's event is asserted in `test_end_to_end_run_only_queues_proposals`) |
| Schema safety | v6 widens only the proposals CHECK, using the same rebuild as v5; the row count is checked and trigger text is identical | `test_v5_database_upgrades_to_v6_keeping_every_proposal`, `test_migration.py` |
| Audit chain, checkpoints, period lock | Untouched; new actions are appended and described | `verify_chain` asserted after each new flow; `test_audit_wording.py` caught both new actions until they were described |

### The ambitious item: what "Process end to end" refuses

1. Approving, rejecting, posting, recording or undoing a match, locking a period, or changing a
   posted record. It has no path to any of them; see the first two rows above.
2. Matching an entry it drafted in the same run. That entry is not posted, and match triggers
   require a posted line. The next run, after approval, matches it.
3. Drafting for a line that points at an existing entry (wrong side, timing, another account,
   possible duplicate charge, transposed digits), or for an ambiguous or unverifiable line.
4. Drafting anything when the statement extraction is not proven complete: only a CSV read in
   code, or a PDF whose opening balance + lines = closing balance, counts. This is the key gate:
   a misread PDF line could otherwise become a booked entry.
5. Processing a document that does not read like a statement, or that belongs to another client.
   This check is deterministic and runs before any model call.
6. Drafting more than 25 lines in one run.

---

## 3. What was harder than expected

- **"Real citations" needed a definition that code can check.** A tag pointing at a real
  section is not evidence by itself. The evidence check requires every amount to be written
  in the cited text. It allows exactly one derived total (the only line on its side), so cash paid
  for several expense lines still passes, and it rejects drafts where both sides are invented. The
  date is checked in the forms statements actually use (*Mar 28, 2026*, *3/28/26*…).
- **Retry without losing good work.** With several entries per reply, retrying the whole reply
  could break entries that had already passed. The drafter keeps accepted entries and sends back
  only the failing ones with their problems.
- **Duplicates across the model's blind spots.** The model cannot reliably tell that an entry
  already exists. The books section of the prompt helps, but the deterministic duplicate guard is
  what makes the result reliable. The browser walk shows it: drafting from the practice statement
  correctly declines the already-booked bank fee.
- **Diagnosis order matters.** A missing line's amount can appear on the wrong side, on another
  account, outside the window, or on an entry already matched to another line. The checks run
  from most to least specific. Lines claimed by pending proposals or by pairs earlier in the same
  run count as claimed; without that, the second of two identical bank charges looked "missing".
- **Review notes needed a proposal kind.** Notes could have been stored as audit events, but
  findings need an owner and a decision. Making them proposals reused the queue, the reviewer
  rule and bulk approval, at the cost of one more schema step (v6).
- **Test design.** In search mode, the source order depends on ranking, so a scripted reply
  citing "S1" can point at the wrong document. The evidence check caught exactly that in the
  first test run.

---

## 4. Remaining limits

- **Account choice is judgement.** Evidence and duplicate checks prove the figures, not that the
  expense account is right. The reviewer still decides, helped by the related past entries
  shown to the model.
- **Small local models.** Drafts depend on the model running in Ollama. With small models, expect
  more declines; the checks keep declines safe, not frequent.
- **No learning.** Agents do not learn from approvals or rejections; past entries are context only.
- **Rules are fixed.** The anomaly rules and checklist items are deterministic and generic.
  Thresholds (1,000.00 for "large", 3 days for duplicates) are not per-client settings.
- **Diagnosis scope.** Transposed-digit and other-account detection look within the matching
  window (and 45 days); older errors show as missing lines. Ambiguous lines cannot be matched by
  hand in the app yet.
- **Summaries.** Only the first 8 sections of a document are read; facts not written verbatim (for
  example a total the model computed) are dropped by design.
- **Statement processor.** It drafts at most 25 lines per run and needs a second run to match the
  entries it drafted.
- **Out of scope, as instructed:** full OCR, encryption at rest, multi-user authentication, an MCP
  server.
