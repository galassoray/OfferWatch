# Limits Report

This pass added the corrections, chart, reconciliation-depth, reporting and audit features listed
below, without weakening any control. It covers what was added, how each safety property was kept
and proven, what was harder than expected, and what remains out of scope.

**Quality gate result:** 262 tests pass. A clean-room run (git archive → unzip → fresh venv →
`pip install -r requirements-dev.txt` → `pytest`) also gives **262 passed**. A Chromium walk of the
new features against the real app passed with **0 console errors and 0 requests to any host other
than this computer**.

---

## 1. What was added

| # | Feature | Where |
|---|---|---|
| 1 | **Reversing entries.** One action on a posted entry queues its exact opposite, dated by the user, with a reason, linked to the original. An entry can be reversed once. | `controls/corrections.py`; Posted journal → *Reverse this entry* |
| 2 | **Chart of accounts import** (CSV and Excel). New codes added; unused accounts updatable; invalid rows listed and not applied; audited with the file's SHA-256. | `controls/chart.py`, `entries/chart_file.py`; Audit & Controls → *Chart of accounts* |
| 3 | **Split matches** (one statement line = 2–3 ledger lines, or the reverse) and **undo a match**, both as proposals. One-to-one matching unchanged. The workpaper labels split matches and notes undone ones. | `controls/reconciliation.py`, `agents/reconciliation_matcher.py`; Reconcile → *Recorded matches* |
| 4 | **Trial balance** as of a date or for a period, with presets, debit/credit balance columns, totals, a balanced check, the period-lock status and an audited CSV export. | `reports/trial_balance.py`; Audit & Controls → *Trial balance* |
| 5 | **PDF reconciliation workpaper** (1–2 pages, sign-off block). One shared export module: Excel-friendly CSVs, formula-injection guard, evidence copy, SHA-256 in the audit event. | `reports/recon_pdf.py`, `reports/exports.py` |
| 6 | **Sticky header** (works; see §3). **Practice client** for first run. Every audit action has a plain-English description. Reconciliation errors are worded in plain language. | `ui/theme.py`, `practice.py`, `ui/components.py` |
| 7 | **Ambitious item: independent audit checkpoints.** These detect a consistent rewrite of a client's entire audit chain, which the hash chain alone cannot (see §4). | `controls/checkpoints.py`, `workspaces.py` |

Schema went from v3 to **v5** (v4: chart triggers; v5: split-match and unmatch tables and kinds).
Both upgrades back up the database first, run in one transaction, and are audited.

---

## 2. Safety properties preserved, and how each is proven

| Invariant | How it holds | Proof (tests) |
|---|---|---|
| Nothing affects the ledger or records/removes a match without the review queue | Reversals are ordinary `journal_entry` proposals. Split matches (`bank_match_group`) and undos (`bank_unmatch`) are new proposal kinds; their private writers are called only by `review_queue.approve`. The agent can only enqueue; undo is human-only. | `test_corrections.py`, `test_split_unmatch.py` (*proposed_not_recorded*, *agent_never_reaches_the_new_writers*), `test_architecture.py` (writers referenced only in controls; AI side never names the new tables) |
| Every new write path re-validates on approval | `approve()` re-runs the reversal check (`already_reversed`), the split-match validator (fresh active-match facts) and the unmatch validator (`already_undone`) inside the approval transaction | *second_unmatch…blocked_at_approval*, *freed_lines_are_matched_again* (`matched_before`), reversal-once tests |
| Database triggers cannot be bypassed by code | **v5**: split matches are born *staging*; each item is checked (posted, same account, exact amount, not in an active match); *recorded* only with equal totals; immutable afterwards. Undo rows need an approved `bank_unmatch` proposal and are immutable. One-to-one matches cannot reuse a line held by an active split. **v4**: no code changes, no name/type change on used accounts, no deletes. | *database_refuses_split_matches_without_approval_or_with_wrong_facts* (simulates code that marks a proposal approved), *one_to_one_trigger_refuses…*, *unmatch_cannot_be_recorded_without_approval*, *database_triggers_enforce_the_rule* |
| No history is deleted | An undo adds a void row that points at the match; the `bank_matches` row and its group items stay. A reversal leaves the original entry as it was. | *unmatch_is_a_proposal_and_keeps_history*, *unmatch_of_a_split_match_frees_every_line* |
| Pure validator untouched | `validate_journal_entry` is unchanged; the reversal conflict is checked beside it, not inside it | existing validation tests, unchanged |
| Audit chain intact | Every new action appends an event; `verify_chain` is asserted after each flow. Checkpoints *add* a second, independent check. | `verify_chain(...).ok` in every new test module; `test_checkpoints.py` |
| Period lock | Reversals and practice entries go through the same validator and triggers. The trial balance states whether its figures are final. | *period_lock_is_stated…*, existing lock tests |
| Workspace isolation | The chart import, practice client and checkpoints are per client | *import_is_isolated…*, practice test (real client untouched), *checkpoints_are_per_client…* |
| Exports are read-only and audited | Every export is saved first and records one event with the SHA-256 of the saved bytes; the ledger tables are unchanged by an export | `test_exports.py` (*audited_with_checksum*, *read_only*, PDF and CSV tests) |
| 100% local, offline | fpdf2 is pure Python with built-in fonts; no new network code. The Chromium walk logged 0 non-local requests. | `test_ollama_and_privacy.py`, `test_startup.py`, browser walk |
| Migrations are safe | The v5 rebuild copies every proposal row unchanged (the count is checked), recreates the triggers from identical text, and adds no change to earlier triggers | `test_migration.py` (v1→v5, v2→v5), *v3_database_upgrades_to_v4…*, *v4_database_upgrades_to_v5_keeping_every_proposal_and_trigger* |

**Chart-import rule (documented, safer than requested).** The brief allowed updating existing codes
"only if no posted lines". I applied that, and went further: accounts that already have lines keep
their name and type, but may still be **deactivated**. Codes are never renamed and accounts are
never deleted. The same rule is enforced by v4 triggers, not only in Python.

---

## 3. What was harder than expected

- **Widening proposal kinds again.** SQLite cannot alter a CHECK constraint, so v5 repeats the
  table rebuild from v2. It is now one shared, tested routine that checks the row count. A v1
  database passes through two rebuilds and still ends with the same trigger text as a fresh database
  (`test_fresh_and_migrated_schemas_have_the_same_triggers`).
- **Undo vs. `UNIQUE` constraints.** `bank_matches` keeps one row per line for good (UNIQUE), and
  relaxing that would weaken a v2 rule. So a line freed by an undo is re-matched as a one-to-one
  *split* match. The matcher does this automatically. A plain one-to-one proposal for such a line
  is refused with a clear reason, not a database error.
- **Trigger-level totals for split matches.** A row trigger cannot see the whole set being
  inserted. Solved with a staging → recorded status change: items are checked one by one, the
  totals at the status change.
- **Sticky header.** The previous attempt failed (the header scrolled to −353 px). The cause:
  Gradio sets `overflow: hidden` on `.gradio-container`, which makes it the sticky element's
  scroll container. `overflow: clip` clips the same way without creating one. Gradio field
  labels also use `z-index: 40`, so the header sits at 45, below Gradio's popups (50+). Measured
  in Chromium: after scrolling 600 px the header stays at the top, in light and dark mode, and
  dropdowns still open over it.
- **PDF on any Windows PC.** No font files can be assumed, so the PDF uses the built-in Helvetica.
  Text is reduced to Latin-1 (for example `↔` becomes `<->`), and the PDF is capped at two pages,
  stating what was cut.
- **Formula injection.** The old guard missed leading tab and carriage return. All CSVs now share
  one guard that also keeps signed numbers such as `-25.00` as numbers.

---

## 4. The ambitious item: independent audit checkpoints

**Problem.** A per-client hash chain detects an edited, removed or reordered event. It cannot
detect someone with file access who drops the append-only triggers, changes history and
recomputes every hash: the rewritten chain verifies. A truncated tail also still verifies.

**What was built.** At every export (journal, trial balance, CSV and PDF workpaper), every
period-lock change, and on **Record checkpoint now**, the client's chain head (event number and
hash) is recorded as `audit.anchored` in the **client-list database**. That is a separate file
with its own append-only hash chain. Reports print the checkpoint they were made at.
**Verify audit trail integrity** and the Home card check every checkpoint and report *Audit trail
REWRITTEN* if one no longer matches or is missing.

**Result: it works.** `test_checkpoints.py` performs the attack: it drops the triggers, changes
who approved an entry, and re-hashes the whole chain. `verify_chain` reports the chain as fine,
while the checkpoint check fails and names the event. Truncation is caught the same way.

**Honest limit.** Both databases live in the same data folder. Someone who rewrites the client
database, the client list, and every report already handed out, all consistently, is not
detected. Real tamper-proofing needs an anchor outside this machine (for example, printing the
checkpoint in the engagement file, or an external timestamp). The app prints the checkpoint on
every report for exactly that reason, but an external anchor is not built.

---

## 5. What remains out of scope (and why)

- **Full OCR, encryption-at-rest key management, multi-user authentication, MCP server.** Not
  attempted, as instructed. None could be added with zero risk in this pass. Encryption keys and
  multi-user sign-in in particular change who can approve, which touches the review invariant.
- **Many-to-many and large splits.** Splits stop at three lines to one, and are proposed only when
  the combination is unique. Larger batches become exceptions. That choice is deliberate: it keeps
  the search predictable and never guesses.
- **Undo is not blocked by the period lock.** Bank matches are not journal entries, so the lock
  does not apply to them (as before). The undo still needs a named reviewer and is audited.
  Locking reconciliations per period would be a policy decision for the firm.
- **Partial reversals.** A reversal swaps the whole entry; partial corrections go through the
  voucher (*Copy into the voucher instead*).
- **Segregation of duties** (a proposer cannot approve their own entry), **sub-accounts**, and
  **Excel workbook exports**: not built.
- **PDF characters outside Latin-1** print as `?` in the PDF (the CSV keeps them).
- **Automatic learning** from approvals: out of scope, as instructed.
