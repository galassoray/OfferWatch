# Polish report: professional UI pass

**Scope:** the user interface and the experience around it. **Controls unchanged:**
`controls/` (validator, review queue, ledger, period lock, reconciliation), `db.py`
(triggers, migrations), `agents/`, `workspaces.py` and `privacy.py` have no changes in this
pass (`git diff` is empty). All 131 earlier tests pass unchanged except the reconciliation
report test, whose column labels changed (see 6). 28 new tests bring the total to **159**.

## 1. Visual system and first impression
- **Design tokens** (`ui/theme.py`): separate light and dark palettes (neutral surfaces, one
  brand blue, colour only for meaning: success, warning, danger, info), a type scale
  (22/17/15/13 px), 8-px radii, hairline borders, system fonts (no web fonts).
- **Layout:** fixed full-width layout, capped at 1320 px; it previously changed width
  from screen to screen.
- **Header:** product name, current client (large), period-lock status, local-AI status and
  offline status, on a dark bar that reads the same in both modes.
- **Buttons:** one primary button per screen (blue). Secondary actions are outlined.
  **Reject** and **Clear lock** use the subordinate danger style.
- **Progress:** every long action shows what it is doing ("Reading and indexing
  march.pdf (1 of 2)…", "Drafting with the local model (can take a minute on a laptop)…").
- **Messages:** coloured banners directly under the control that caused them, with a
  plain-language title, a detail line and, where useful, a list of specific problems.

## 2. Navigation and dashboard
- **Tabs, in daily-workflow order:** Home · Documents · Ask · Journal Entries · Review
  Queue (with pending count) · Bank Reconciliation · Audit & Controls · System.
- **Home dashboard:**
  - cards for items waiting for review (split by type), searchable documents, period lock,
    audit trail (verified on every visit) and last activity;
  - a single **next step** with one button (upload documents → review proposals →
    reconcile…);
  - recent activity written in plain words.
- **Client switching:**
  - one dropdown in the client bar; the header shows the active client in large type, and a
    short notice confirms each switch;
  - every screen reloads for the selected client;
  - with no client selected, screens show a "No client selected" guide instead of empty
    controls.

## 3. Journal entries
- **Sub-tabs:** *Enter an entry* (voucher), *Draft with AI*, *Bulk upload*.
- **Voucher:**
  - account / debit / credit / line-memo column headings;
  - a large green or red balance badge;
  - a live "Before you can submit" checklist from the real validator, by line;
  - accounts shown as "code - name", with typed codes expanded;
  - amounts tidied on leaving a field (`1250` → `1,250.00`).
- **After submitting:** "Proposal #N is now in the Review Queue", the form clears, and an
  **Open Review Queue →** button appears.
- **Quick-entry grammar**, still deterministic and tested:
  - amount-first: `Debit 25.00 to 6100`;
  - account-first: `6100 Dr 25.00`;
  - accounting notation: `6100 25.00, 1000 (25.00)` or `1000 -25.00`;
  - brackets around amounts with an explicit side;
  - more date formats (`Apr 28, 2026`, `28 April 2026`, `2026/04/28`, `4/28/26`,
    `on …`, `dated …`);
  - dates inside memos are left alone.
- **JSON:** still available, collapsed as "Advanced: propose as JSON (for technical users)".

## 4. Bulk upload
- **Upload:** a drag-and-drop area stating "CSV (.csv) and Excel (.xlsx, first sheet)", one
  primary **Check and add to review queue**, and **CSV template** / **Excel template**
  downloads.
- **Results:** a headline count ("2 entries queued for review · 4 rejected"), the queued
  proposal numbers, and a table of problems with exact rows and plain reasons.
- **Duplicates:** a duplicate file is explained: it is recognised by its fingerprint, so the
  same entries can never be queued twice, and you resubmit corrected rows as a new file.

## 5. Review Queue
- **At a glance:** workload counts (pending, journal entries pending, bank matches pending,
  approved, rejected) and status and type filters.
- **Opening a proposal:** click a row (or type its number).
- **Summary:** a voucher table, or a statement-vs-ledger comparison, with who proposed it,
  validation in words, rationale, evidence, and the decision once taken.
- **Decision panel:** shown only for pending items. Reviewer name is required, with
  **Approve** (primary) and **Reject** (subordinate).
- **Feedback** appears directly under the buttons ("Approved and posted as journal entry
  #1", "Approval blocked by the validator. Nothing was posted.", or "Decision not recorded:
  enter your name").

## 6. Bank Reconciliation
- **Results:**
  - a summary line ("N matches proposed · N statement exceptions · N outstanding ledger
    items"), plus completeness, book balance and the audit event number;
  - three titled sections with counts and accountant-friendly columns, each with a "none"
    line when empty.
- **From an exception:** **Prepare a journal entry from this line** opens the voucher
  prefilled (date, memo, amount, cash side; you pick the other account). **Ask the AI
  drafter instead** hands the line to the journal-drafter.
- **CSV workpaper:**
  - columns *Section, Date, Description, Amount, Status / reason, Reference*;
  - a details block (client, statement, period, account with name, run time, prepared by,
    summary, completeness, book balance);
  - a **Total** row per section;
  - spreadsheet formulas neutralised.

## 7. Empty states and first run
- **Welcome:** a first-client form when no workspace exists.
- **Empty states:** guides for no documents, nothing to review, no filter results, no
  statements, and no reconciliation run yet.
- **Start-up window** prints the data folder, the local-AI status and the exact
  `ollama pull` command for any missing model. A port already in use gets a plain
  explanation (exit code 3).
- **`run.bat`** detects "Ollama not installed", "installed but not running" and "models
  missing", explains each, and still opens the app. **`setup.bat`** names exactly which
  models are missing.
- **README:** the first-run checklist was rewritten step by step against the new screens.

## 8. Trust signals
- **Audit integrity:** a primary button on Audit & Controls with a large success or failure
  banner, plus an always-verified card on Home.
- **Period lock:** visible in the header, on Home, on Journal Entries, on the Review Queue,
  and on Audit & Controls.
- **Agent runs:** every run's confirmation names its audit event ("Recorded in the audit
  trail as event #17"), and the dashboard lists the run.
- **Consistent formats:** one timestamp format (`2026-12-04 16:21 UTC`, with seconds in
  the audit trail) and one actor format ("AI agent (journal-drafter)", "Bulk upload", the
  person's initials).

## 9. Verification performed
- Full suite: **159 passed**, both in the repository and from a **clean unzip with a fresh
  virtual environment** built from `requirements.txt`.
- The README first-run checklist walked end to end in a browser on the clean-room copy with
  an empty data folder and a stand-in Ollama. Every step produced the documented result,
  with **no requests to any host other than this computer** and no browser errors.
- Light and dark screenshots were reviewed for every screen.

## Rough edges left for a future session
- **Not run on Windows or against real Ollama models in this session.** The batch files'
  logic was written for `cmd.exe` but could not be executed here.
- **Ask with the stand-in model:** it always cites `[S1]` and `[S2]`. When only one source
  is retrieved, the answer correctly carries an "invalid citation" warning. Real models
  were not exercised.
- **The header scrolls away** on long pages; it is not pinned.
- **Fixed voucher lines:** the voucher has 12 lines (Gradio needs a fixed set), and the
  account list cannot show the account type inline.
- **One request at a time:** long AI runs show progress but block other actions until they
  finish.
- **Not remembered:** the reviewer name and the light/dark choice are remembered only in
  the current browser session (the theme in the browser's storage).
- **No formal accessibility audit:** colour contrast was designed for WCAG AA but not
  measured with a tool, and no screen-reader pass was done.
- **Unchanged limits:** the reconciliation report is CSV only (no PDF); the trial balance has
  no date filter. Still out of scope as agreed: OCR, encryption at rest, multi-user
  permissions, learning from approvals, MCP server.
