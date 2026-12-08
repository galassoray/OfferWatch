# Connectivity & Actions Report

The application now behaves as one workspace. Every reference to another object is a link that
opens that object directly, with the right screen, filter and item. Wherever the app has already
diagnosed a specific, safe next step, a one-click action queues the proposal for it. Actions only
enqueue: nothing approves, posts, records or undoes a match, or alters posted data. No schema change;
validator, triggers, audit chain, period lock, checkpoints and client isolation are untouched.

**Quality gate result**
- **Tests:** 417 pass, 16 of them new:
  - navigation 4 (`test_navigation.py`);
  - one-click actions 7 (`test_actions.py`);
  - linked views 5 (`test_linked.py`).

  Six existing assertions were updated because plain text became links (`test_finishing.py`,
  `test_close_package.py`).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **417 passed**.
- **Browser walk** (Chromium, real app, local stand-in model; fresh data): **14 of 14 checks
  pass, 0 console errors, 0 requests to any host other than this computer.**
  - **A** Chart of accounts → Posted journal filtered to account 6100, the account in bold.
  - **D** Month-end checklist: the one-click "Run the anomaly review now" (5 notes added), and the
    reconciliation item → Bank Reconciliation with the latest run shown.
  - **E** Reconciliation: "Draft entry for this line" → "Proposal #18 added to the Review Queue";
    the button then disables itself.
  - **F** Cross-links: the message's proposal link → the proposal; the proposal's account link →
    the filtered journal; an audit trail event → its proposal.
  - **G** The Home "latest run" link → Agent activity filtered to that run.
  - **H** "What needs attention" links; a stale navigation message clears when you change tabs.
  - **I** Dark mode: links coloured from the theme (`rgb(75, 138, 216)`), readable.
  - **J** Client switch: a link to the previous client's proposal opens nothing ("Proposal #18
    does not exist in this client").

  The walk found five real problems, all fixed:
  1. A link inside a table was not followed (the table re-renders the cell on mouse-down): links
     are now followed on pointer-down, and keyboard Enter still works.
  2. "Proposal #13" did not link, because the keyword "po" (purchase order) matched inside
     "proposal": keywords now match whole words only, with tests.
  3. Statement exceptions carried no statement id, so "Draft entry for this line" stayed
     disabled: each row now carries its statement.
  4. The link marker glyph was garbled, and the checklist lost its new column to the old widths.
  5. Navigation messages lingered on other screens, and my first fix cleared them too early
     (Gradio fires `.select` on programmatic tab changes): only messages older than a few seconds
     are cleared on a tab change.

---

## 1. How it works (one pattern everywhere)

- **Links** look like links: dotted underline with ↗, in the theme's brand colour in light and dark
  mode. **One click** opens the target. **Actions** look like small outlined buttons with "+".
- Every link is an anchor whose `href` is `#nav:<target>`, in HTML cards, banners, Markdown proposal
  details and table cells (Markdown columns). One page script hands the target to a hidden field. One
  router resolves it against the **current client** (`private_ledger/navigation.py`) and opens the
  destination, or runs the action (`private_ledger/actions.py`), with immediate feedback. Feedback is
  a message under the header (with links to what was added) and a toast; the Review Queue and Home
  refresh.
- Target grammar: `proposal:N`, `entry:N`, `account:CODE`, `document:N`, `docname:NAME`, `run:ID`,
  `recon:DOC:ACCOUNT`, `queue:high|pending|notes|entries|matches|all`, `screen:NAME`, `act:...`.

## 2. Every navigable reference added

| Where | Reference | Opens |
|---|---|---|
| Audit & Controls → **Chart of accounts** | account code (accounts with postings) and "yes: view postings" | Posted journal filtered to the account, account in bold, with its debits, credits and balance |
| Audit & Controls → **Trial balance** | account code | the same |
| Journal Entries → **Posted journal** | every account in the Accounts column; account in an entry's lines; "proposal #N" in the entry detail; references in the rationale | account view; the proposal |
| Journal Entries → **Posted journal** | new **Account** filter and `#N` entry search | (filters; links set them) |
| **Review Queue**, proposal detail | accounts in the voucher table; journal entries (reversal of, match ledger lines, split match lines, undo match entries, note entries); documents (citations, assembly, notes); the automated run that prepared it; references in the finding, suggested action, rationale and books context; **Go to:** the reconciliation of a bank match or statement finding | entry / account / document / run / reconciliation |
| **Bank Reconciliation** tables | proposed matches: proposal and journal entries; exceptions: source document and entries named in "what the books show"; outstanding items: journal entry; earlier lines: proposal; recorded matches: journal entries | proposal / entry / document |
| **Bank Reconciliation** latest-run view (opened by any `recon:` link) | proposals the latest run made | proposals |
| **Close & Review → Month-end checklist** | every item's "Where to fix it": queue (pending, high priority, notes), the reconciliation of the account's statement, the suspense or overdrawn accounts, Documents, Anomaly review, Audit trail, Period lock | the exact screen and filter |
| **Close & Review → Anomaly review** | entries; review note and reversal proposals | entry / proposal |
| **Month-end pack / Prepare period close / Home one-click** tables | suggested review order: proposal, "what" text, run; item tables: documents, proposals (incl. alternatives and notes), notes text; statement lines not in the books: account | proposal / document / run / account |
| **Close package card** (all three runs) | next steps (proposals, accounts, documents); blockers and nice-to-have (proposal links, linked "what"); cash table: account and the statement balance (→ reconciliation); statement lines → reconciliation | as named |
| **Home → What needs attention** | title → high priority; each line → its destination (high priority, entries, the reconciliation, Bank Reconciliation); latest run → its activity | as named |
| **Home → Recent activity** and **every message** (`ui.banner`) | "proposal #N", "Proposal N", "journal entry #N", "event #N" (→ audit trail), "account CODE" | as named |
| **Documents** | selecting a document (or a link to it) shows the proposals citing it, as links; batch results: document and proposals | proposal / document |
| **Journal Entries → Draft with AI** results | proposal; cited documents | proposal / document |
| **Ask** sources | each source document | document |
| **Audit & Controls → Audit trail** | "What happened" references; the Event cell opens what the event is about (proposal, document, journal entry, agent activity, recorded matches, chart) | as named |
| **Audit & Controls → Agent activity** | run id (▶ run / ↳ part of run); proposals; source documents; new **Filter** box (run id, agent, proposal, text) | run filter / proposal / document |

## 3. Every one-click action added (all enqueue only)

| Action | Where offered | Queues, through | Hidden or refused when |
|---|---|---|---|
| **Draft entry for this line** | Bank Reconciliation (click an exception), close package "Fix in one click", statement judgment notes | one journal entry for the line: journal drafter in statement-line mode (validator, evidence, duplicate checks; same amount, direction and date window; cites the line) | line already matched or a match pending; an entry for it already waiting; the line points at an existing entry (booked backwards, timing, other account, duplicate, transposed, ambiguous); no cited source; not in the latest reconciliation |
| **Draft alternative from history** | the same places | up to two alternatives (alternative sketcher: distinctive-word history, validator, evidence, duplicates) | as above; nothing in the client's history fits |
| **Draft entries for N missing line(s)** | Month-end checklist, reconciliation item | one entry per missing line (exception drafter) | no missing line without a drafted entry |
| **Run the anomaly review now** | Month-end checklist, anomaly item (when not run this month) | review notes (anomaly reviewer) | already run this month (item done) |
| **Process the statement again** | close package, when entries were posted to the account after its statement was processed | matches and notes (statement processor) | no reconciliation of that statement and account |
| **Draft entries from this document** / **Draft alternative from history** | review notes about a document (judgment notes, unused documents) | entries (journal drafter, document mode) / alternatives | document not searchable |
| **Prepare reversal of journal entry #N** | review notes on duplicate or future-dated entries | the reversal (`controls.corrections.propose_reversal`: same path as Posted journal → Reverse), dated the entry's date or the first open day after the lock, reason = the note's title, proposer = the reviewer name entered (else the local user) | entry not posted here; already reversed; a reversal already waiting |

Every action shows "Proposal #N added to the Review Queue" with links (or exactly why nothing was
added), is checked again at click time (`actions.available`), and then disables or disappears.

## 4. Safety proofs

| Boundary | Proof |
|---|---|
| **Each action only enqueues** | `test_actions.py` runs every action (`draft_line`, `draft_missing`, `sketch_line`, `draft_doc`, `anomaly`, `reverse`) with the approve, reject, approve_batch, post and match/unmatch writers replaced by functions that fail the test. It asserts that `journal_entries`, `journal_lines`, `bank_matches`, `bank_match_groups`, `bank_match_group_items`, `bank_match_voids`, `accounts` and `meta` (period lock) are row-for-row unchanged. It also asserts that existing proposals are unchanged, new proposals are exactly those the action reports and are pending, and no `ledger.posted`, `proposal.approved/rejected`, `reconciliation.*` or `period_lock.changed` event was written. The `process` action composes the statement processor, which is already proven in `test_automation.py::test_every_automated_path_only_enqueues`. |
| Refusals | Drafting a line that points at an existing entry is refused (booked-backwards case built from real data); unknown or foreign actions do nothing; a second click finds the line already drafted or the reversal already waiting; a reversal in a locked period is dated after the lock and the lock is unchanged. |
| Navigation is read-only and client-scoped | `navigation.resolve` only reads. `test_navigation.py` checks every target kind; foreign or unknown targets (another client's document or entry, a missing proposal) resolve to nothing. The browser walk checks the same after a real client switch. |
| Linking never invents references | Keyword rules link "#N" only after proposal / note / item / entry / event words, as whole words. Invoice, check, PO and order numbers never link (tested). Text is escaped before links are added (tested). |
| Approval path unchanged | `review_queue`, `ledger`, `reconciliation` writers, triggers and the validator were not modified. Actions call only `agents.proposals` (through the existing agents) or `corrections.propose_reversal` (the existing user path). |

## 5. Intentional gaps (left non-navigable or without an action, and why)

- **List rows** in the Review Queue, Documents and Posted journal tables open their item with a
  click on the row, the established list → detail gesture. Their ids are not separate links.
- **A single statement line** opens its statement's reconciliation with the open lines listed,
  not the one row highlighted. The Gradio table cannot scroll to or highlight a row from outside.
- **Report files** (`report:` audit targets) are not links. They are files in the client folder,
  offered as downloads where produced.
- **Recorded match ids** (M3, S2) have no separate destination: the row is the match, and undoing
  it is already a row action.
- **Bulk-approval batch ids** are not linked: a batch is a decision event, visible in the audit
  trail.
- **[S1] tags inside an Ask answer** are not linked. The Sources panel below lists and links each
  document.
- **No one-click action** for:
  - suspense postings (reclassifying needs your choice of account);
  - negative cash (needs investigation);
  - missing support (needs a document from you);
  - undoing a match (needs a stated reason; it stays a short form);
  - a declined assembly (redrafting each document separately could double-count; the note's
    document links lead to each document's own actions);
  - locking a period (the app never locks).
- **PDF and CSV packages** are static documents. They carry proposal numbers but no links.
- **Concurrency:** a link clicked while a client switch is still refreshing can be overwritten by
  the switch's blanking step. Clicking again works. The app processes events one at a time, so
  this needs very fast clicking right after a switch.
