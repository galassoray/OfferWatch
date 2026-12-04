# Elevation report

From vertical slice to daily-driver: what changed, what is guaranteed, and what is left.

## Material improvements

### 1. Bulk approval (Review Queue)
- **"Approve several proposals at once":** pending proposals listed with their validation
  status *as of now*, **Select all shown** / **Clear selection**, an optional note, and one
  **Approve selected**.
- **Behaviour (chosen as the safer and clearer option, documented in code and README):**
  - every proposal goes through the existing single `review_queue.approve()`, so each gets
    fresh validation against the current chart and period lock, its own transaction, its own
    audit rows, and the database triggers;
  - valid items are approved; failing ones stay pending and are listed with the exact reason;
  - a database refusal of one item is recorded as blocked and the batch continues.
- **Recording:** the batch is bracketed by `proposal.batch_started` / `proposal.batch_completed`
  audit events, so an interrupted batch is visible as a start without a completion.
- **One reviewer name** at the top of the Review Queue serves single and bulk decisions; the
  control layer still requires it for each decision.

### 2. Posted journal (Journal Entries → Posted journal)
- **The list:** every posted entry with number, date, memo, accounts affected (Dr/Cr), debit
  and credit totals, approver and approval time. Search and date filters, plus a balanced
  total line.
- **Entry detail:** lines, proposer, rationale, approval.
- **Read-only:** no edit or delete path exists. **Prepare a reversing entry** prefills the
  voucher with sides swapped and goes through the queue.
- **Export:** a flat CSV of the full posted journal (one row per line), saved per client and
  audited as `ledger.exported` with its SHA-256, counts and totals.
- **Empty state:** explains that entries appear only after approval.

### 3. Workpaper-quality reconciliation
- **New facts read from the statement:**
  - opening and closing balance, from a CSV `Balance` column (oldest-first or newest-first
    exports) or from verified PDF text;
  - the statement period.
- **A pure `reconciliation_summary()`** produces the standard reconciliation: statement
  balance + outstanding items = adjusted bank; book balance + statement exceptions =
  adjusted book; **unexplained difference**. Unverifiable lines are excluded and counted.
- **The same summary leads both places:** the CSV workpaper (client, period, statement,
  account, every balance, status, counts, completeness, preparer) and the on-screen card.
- **CSV completeness check:** for CSVs, opening balance + transactions is now checked against
  the closing balance. In testing this correctly flagged an inconsistent hand-made sample.
- **Matching logic is unchanged.**

### 4. Daily-driver efficiency
- **Home's primary button** opens the Review Queue filtered to pending items with the first
  one already open.
- **After each decision** the next pending proposal opens (on by default). **Enter** in the
  note field approves.
- **Switching clients clears every unsent draft** (voucher, quick entry, AI instruction, bulk
  file, question), so nothing typed for one client can be submitted to another's books. All
  counts, badges and banners refresh.
- **One click from problem to proposed fix:**
  - statement exception → prefilled voucher;
  - blocked or rejected proposal → **Revise as a new entry**;
  - posted entry → **Prepare a reversing entry**.

### 5. Trust and audit clarity
- **New audit events,** with plain-language descriptions on Home and in the audit trail:
  `proposal.batch_started`, `proposal.batch_completed` and `ledger.exported`.
  `reconciliation.report_saved` (already present) now carries the workpaper.
- **Live validation:** the Review Queue list (*Validation* column) and the proposal summary
  re-check pending items **as of now** (read-only). A proposal that passed when queued but
  falls inside a later period lock can no longer show a stale "passes".
- **Audit & Controls verifies the chain the moment it is opened,** and shows the result at
  the top.
- **The period lock** stays visible in the header on every screen, and on Home, Journal
  Entries and the Review Queue.

### 6. Professional finish
- **Accounting language:**
  - "searchable sections" replaces chunks/passages;
  - "posted cash entry" replaces "ledger line";
  - bank matches are named by journal entry;
  - models are named by purpose ("Language model", "Search model").
- **Tables:** column widths set so headings no longer wrap mid-word. The reconciliation card
  has clean subtotal rules in both modes.
- **README:** the first-run checklist, Review Queue (including the bulk approval rules),
  Posted journal, reconciliation summary and isolation notes all match the screens.
  `setup.bat` and `run.bat` are unchanged and still diagnose Python, Ollama and model problems.

### Bugs found and fixed during verification
1. **Client list after reload:** the list was filled once at start-up, so a client created
   later did not appear after a page reload. It now refreshes on every page load.
2. **Wrong-screen messages:** two components shared the name `bulk_msg`, so bulk-upload
   results were sent to the Review Queue. Fixed, and a new test fails if any UI component
   name is ever bound twice. The test was proven to catch the original bug.
3. **Stale validation:** queue validation was shown from queue time (see 5).
4. **Start-up failure on a fresh install.** A new OpenTelemetry release (1.46) broke FastAPI's
   built-in telemetry, which switches itself on because Chroma's dependencies install an
   OpenTelemetry provider. The app could not start, although every unit test passed in an
   older environment. The clean-room install caught it.
   - **Fix:** OpenTelemetry is now forced off (SDK disabled, no exporters, no
     auto-configuration), and FastAPI's instrumentation is disabled when the server is created.
   - **Guard:** a new start-up test launches the real server. It fails without the fix in
     that environment and passes with it.
   - This is a privacy hardening as well as a fix: no instrumentation layer runs at all.

## Safety properties preserved (and how they are proven)

| Property | Status | Evidence |
|---|---|---|
| Nothing posts or records a match without a named human approval | Unchanged | `approve_batch` only calls `approve()`; tests prove a blank or one-letter reviewer stops the batch before any write |
| Every approval re-validates | Unchanged, now also per batch item | A test counts one fresh validator call per batched proposal; a test proves stored validation is not trusted |
| Period lock | Unchanged; enforced per batch item | Test: items in the locked period are blocked, later ones approved |
| Database triggers (balance, approval, kind, immutability, lock) | Unchanged (`db.py` identical) | Test: a database refusal inside a batch is recorded and nothing posts for that item |
| Audit hash chain | Unchanged; new events extend it | Chain verified after batches and exports in tests |
| Workspace isolation | Strengthened | Unsent drafts cleared on client switch (verified in the browser) |
| Posted data is immutable | Unchanged; new views are read-only | Tests: viewing and exporting leave every ledger and queue table unchanged; the UI package has no `INSERT`, `UPDATE` or `DELETE` |
| Local and offline | Unchanged; telemetry hardened | Browser walk: no request to any host other than this computer; OpenTelemetry and FastAPI instrumentation off, checked by a test that starts the real server |

**Control-layer diff this session:** `controls/review_queue.py` gained `approve_batch` and its
result types (additions only). `privacy.py` gained the OpenTelemetry kill switches (additions
only). `controls/validation.py`, `ledger.py`, `audit.py`, `period.py`,
`reconciliation.py`, `db.py` and `workspaces.py` are unchanged. The
reconciliation agent gained statement balances and clearer wording; `find_matches` is
untouched.

## Verification
- **Tests:** 184 pass (131 from the slice + 28 from the UI pass + 25 new: 11 bulk approval, 4
  posted journal, 7 reconciliation summary, 1 component-name guard, 2 start-up and telemetry).
- **Clean room:** a clean unzip with a fresh virtual environment from `requirements.txt` runs
  the full suite.
- **Browser walk:** the README first-run checklist, walked end to end against a stand-in
  Ollama on an empty data folder:
  - Home → open proposal → approve; bulk upload → batch approval;
  - posted journal → entry detail → export;
  - reconciliation card → workpaper → exception prefill;
  - revise as a new entry; client switch clears the draft;
  - audit verified on open.

  No external requests and no browser errors. Light and dark screens were reviewed.

## Remaining limits
- **Not run on Windows or against real Ollama models in this session;** the batch files'
  logic is unchanged since it was written for `cmd.exe`.
- **Bulk decisions:** bulk *approval* only; rejections stay one at a time, each with its own
  reason.
- **Reconciliation:**
  - outstanding items are limited to the statement period, so older uncleared items surface
    in the unexplained difference rather than as listed items;
  - matching remains one-to-one;
  - a recorded match cannot be undone.
- **Formats:** reports are CSV only (no PDF or Excel workbook). The voucher holds 12 lines,
  and the header scrolls with the page.
- **Single local user:** the reviewer name is typed, not authenticated.
- **Not done, as agreed:** OCR, encryption at rest, multi-user roles and an MCP server.
