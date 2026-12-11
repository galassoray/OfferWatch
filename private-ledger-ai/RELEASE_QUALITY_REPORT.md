# Release Quality Report (0.2.0, installed build)

This pass fixes what testing the installed build revealed:
- downloads that produced nothing;
- clipped button labels;
- a window that did not fit its content;
- exports that were not yet ready for a client file.

No schema change. The validator, triggers, audit chain, period lock and client isolation are untouched,
and no new path posts, matches or locks. Navigation links and one-click actions work as before.

## 1. Downloads (critical)

**What was broken.** Every download in the installed app's own window. The window uses Windows' WebView2
engine through pywebview, whose `ALLOW_DOWNLOADS` setting is off by default; its download handler then
cancels the download silently (`args.Cancel = True`). That hit every `DownloadButton` and file link:

- reconciliation workpaper (PDF and CSV);
- close package (CSV and PDF) from Home → Prepare the period and from Close & Review → Prepare period close;
- month-end pack CSV and its close package PDF;
- the month-end checklist, the posted journal and the trial balance;
- the client backup ZIP;
- the reconciliation workpapers in the period-close file lists;
- the journal-entry and chart-of-accounts templates (CSV and Excel).

Downloads in a browser (running from source) were not affected.

**How it is fixed.** The installed app no longer relies on the window's browser engine:
- Each download button has a server-side handler that copies that exact file into the person's
  **Downloads** folder. The folder is found through the Windows known-folder API, so a Downloads folder
  that was moved is still found.
- The copy gets a readable name (`<client> - <document> - <date>.<ext>`; templates have no client name)
  and never overwrites: a second copy is `... (2)`.
- The message under the button shows the full path with **Open** and **Show in folder**, plus a short
  confirmation toast.
- Open and Show in folder act only on files the app itself saved (a token registry), never on a path
  sent by the page.
- Failures are explained with the next step: folder not writable or blocked by antivirus, disk full,
  folder missing, file no longer available.
- From source in a browser, nothing changes: the browser downloads the file. If the installed app falls
  back to the browser (no WebView2), it does the same and saves no second copy.
  `PLA_DELIVERY=downloads|browser` overrides this, for support.

Code: `private_ledger/ui/delivery.py`, the wiring at the end of `ui/app.py`, and `desktop.py`. Also fixed:
the checklist export had lost its error handler, because a decorator was attached to the wrong function.

## 2. Button labels and layout

A measuring audit opens every main tab and sub-tab at four window widths, in light and dark mode, after
running the practice workflow so the result buttons appear. For every visible button it checks clipped
text and overflow outside its row, and it checks the page for sideways scrolling.

| Finding | Cause | Fix |
|---|---|---|
| "Suggest entries for all exceptions missing from the books" clipped at every width | Action-row buttons were capped at 46 px high, so a wrapped second line was cut off | No height caps. Buttons grow to fit their label (balanced wrapping only when narrow) and rows wrap onto a second line. Shorter label "Draft entries for all missing lines", with its full meaning written beside it |
| "Process end to end" clipped at 900–1100 px | The button shrank inside a row of dropdowns | Fixed minimum widths for both reconciliation buttons |
| Close & Review, Audit & Controls and System hidden in an overflow menu at 900–1000 px | Gradio measures a hidden copy of the tab buttons, which kept the wide padding | Compact tab sizes apply to the measuring copy too; all nine tabs fit at 900 px and wider |
| Data tables in a code font | Gradio 6 table rows set a monospace font | Interface font with aligned figures |
| Statement exceptions and audit trail tables 773 / 1,635 px wider than the window | No column widths, so columns sized to the longest text | Proportional column widths; text wraps inside the columns |
| Header words split mid-word ("Amou / nt") | Uppercase, letter-spaced headers | Normal-case headers that never break inside a word |

Final audit at 1024 px (the window's minimum) and 1360 px, light and dark: **no clipped label, no
overflow, no sideways scrolling, no table wider than its space.**

**Window.**
- First start: 85% of the screen, at most 1480 × 980, centred.
- Minimum size 1024 × 680.
- Size, position and maximized state are remembered in the data folder's `ui-state.json` (a settings
  file, not client data). A remembered position on a monitor that is gone is ignored.

## 3. Exports that now meet the professional standard

**PDFs:** reconciliation workpaper; close package (month-end pack, period close, prepared work package).
- A running header on every page: document · client on the left, period · generation time on the right.
- A footer with "Page x of y" and "Private Ledger AI · prepared on this computer · confidential client
  information".
- A summary box at the top of page 1: *What this is*, the *Key figure* or *Status*, and the single *Next
  step*. For a reconciliation this is, in order: find an unexplained difference; record the statement
  items missing from the books; approve the proposed matches; or have the reviewer sign.
- No raw identifiers in the main view:
  - the automated run id, audit checkpoint and checksum note moved to a small "Verification" note at
    the end;
  - match references read "#8 · entry 1" instead of "#8: JE #1";
  - amounts are no longer printed twice in two formats;
  - "Not a proposal" became "Also to resolve".

**CSVs:**
- Reconciliation workpaper, close packages, posted journal, trial balance, month-end checklist and
  month-end pack.
- Each starts with the same identification block: document, Client, **Period**, Generated at, Generated
  by Private Ledger AI, then the audit reference. One blank row follows, then the data.
- UTF-8 with BOM and CRLF line endings; amounts as plain numbers (`1234.56`), so Excel reads them as
  numbers; formula injection neutralised.
- The reconciliation CSV previously had no identification block in front of its table; it now does.

**Also delivered:** client backup ZIP (unchanged content), templates.

## 4. Wording

- Export and backup messages no longer show truncated SHA-256 hashes or automated run ids. They say
  which button saves the file, that a copy is kept in the client's folder, and they link the audit
  trail event.
- Batch identifiers were removed from the month-end pack and period-close headlines.
- The JSON proposal form keeps the word "JSON", because it is the labelled advanced option for people
  who want it.

## 5. Verification

- **Installed-window path.** I ran the real installed entry point (`private_ledger.desktop`) from a
  staged install layout (with its `installed.json` marker), with delivery set as in the WebView2
  window, and drove it with Chromium. Every major export saved a real file to Downloads with the
  expected name, and the message showed its full path:
  - reconciliation PDF and CSV;
  - posted journal;
  - journal-entry templates (CSV and Excel);
  - month-end checklist;
  - month-end pack CSV and close package PDF;
  - trial balance;
  - chart-of-accounts template;
  - client backup;
  - period close CSV and PDF;
  - a workpaper picked from the file list.

  Show in folder answered, and there were no console errors. All 14 files open: the PDFs parse with
  their running header, the CSVs read, the ZIP passes its integrity test and the Excel template loads.
- **Labels and layout:** the audit above, at default and minimum width, light and dark.
- **Not possible here:** the WebView2 window itself, which needs Windows. `installer/TEST_CHECKLIST.md`
  now includes it: B8a (every download, Open, Show in folder) and B8b (window size and position memory).

## 6. Tests

**491 pass**, 13 of them new (`tests/test_downloads.py`):
- for each export (posted journal, trial balance, month-end checklist, reconciliation CSV and PDF,
  close package CSV and PDF, client backup, templates): a file in Downloads with the expected name,
  non-zero size and the same bytes as the export, plus its basic content (CSV block with period, blank
  row, data with plain numbers; PDF header on every page, summary box, page numbers, no raw
  identifiers);
- no overwriting, and Windows-safe names;
- plain-language errors with a next step;
- Open / Show in folder only for files the app saved;
- installed app → Downloads, source → browser;
- every download button in the layout is wired to delivery;
- window size and position memory.

Four existing tests were adjusted where the format or wording changed on purpose, with their
assertions unchanged:
- `test_recon_summary.py` and `test_finishing.py` (two places) now skip the new identification block
  before reading the reconciliation CSV table;
- `test_exports.py` expects "entries 4, 5" instead of "JE #4, #5".

## 7. Excel exports (formatting pass)

Every data export the app offers is now a formatted Excel workbook (`.xlsx`, openpyxl), built by one
renderer (`reports/workbook.py`) so they all look the same. Figures, calculations, file-name stems,
audit events and Downloads delivery are unchanged; only the presentation changed.

| Export | Layout |
|---|---|
| Bank reconciliation workpaper | Header block with cash account, statement and Reconciled / Not reconciled status; *Reconciliation summary* with adjusted bank and book balances and the unexplained difference in bold; *Proposed matches*, *Statement exceptions*, *Outstanding items*, *Matched earlier*, each with a bold total; *Notes*; *Sign-off* |
| Trial balance | Grouped by account type with bold subtotals (Total assets, ...), grand total with a double rule, Debit / Credit in the accounting format, period lock in the header, Balanced status, frozen headers |
| Posted journal | One row per line, real dates, Debit / Credit as numbers, bold totals, frozen headers and filter buttons; *Proposed by* in words ("Bulk upload", "AI agent (...)") |
| Month-end checklist | Status coloured (Done / Open / Needs attention), "Where to fix it" names the screen (Review Queue, Bank Reconciliation, ...) instead of internal keys |
| Month-end pack | Tabs: Summary (readiness, next actions, open items, cash position, aging), Review order (+ findings), Decisions (blockers, nice to have), Checklist, Unmatched lines |
| Period close package | Tabs: Summary, Review order (+ entries dated outside the period), Decisions, Documents (documents and statements), Checklists |
| Prepared work package (Home → Prepare the period) | Tabs: Summary, Review order, Decisions, Documents |

Common to all: header block on a light band (Client, Period, Prepared by, Generated at, Status) then a
blank row; navy section bars; accounting number format; real dates; bold totals with a double rule;
frozen column headers on the main table; widths sized to content (long text wraps; no sheet is wider
than 180 characters, so normal columns need no sideways scrolling at 100%); gridlines off; landscape
print fitted to width with repeated headers and *Page x of y*. Generator, audit checkpoint, run id
and the integrity note sit in *About this file* at the bottom of the first sheet. Text that would
look like a formula is stored as text.

Unchanged on purpose: the PDFs (accepted), the import templates (CSV and Excel), the client backup
(ZIP), and the CSV renderers in code (`render_csv`, kept as plain-data forms for tests and
integrations; the app no longer offers them as downloads).

Tests: `tests/test_workbooks.py` (new: header block on every sheet, section bars, numbers and dates,
bold totals and subtotals, frozen headers and widths, technical details at the bottom and no
shorthand, formula safety); `tests/test_downloads.py` now delivers the `.xlsx` files; the package
tests read workbooks through `conftest.workbook_text`.

## 8. Navigation and wayfinding

The tab model is kept (same nine tabs, names and order); wayfinding is added on top of it.

- **Tab groups**: four small labels above the tab bar (Daily work, Review & reconcile, Close, Controls)
  with thin dividers; pure CSS on the existing tabs, accessible names unchanged.
- **Home as command center**: one next-action card with one button (routed through the existing `#nav:`
  router, so it opens the exact filtered view), six clickable key figures (review, bank reconciliation,
  documents, close readiness, period lock, audit trail), the monthly workflow with status per step,
  **Go straight to** shortcuts, then Prepare the period (collapsed), What needs attention and Recent
  activity.
- **Workflow strip** on Documents, Journal Entries, Review Queue, Bank Reconciliation and Close & Review:
  You are here, status per step, and a Next line with one link.
- New `#nav:` screens: `screen:draft` (Journal Entries → Draft with AI) and `screen:bulk` (Bulk upload).
- Read-only: `ui/queries.workflow`, `flow_next` and `primary_action` only read the books, the queue and
  the latest close package. No business logic, agent or export changed.

Moved entry point: **Prepare the period** on Home is now a collapsed section below the workflow strip
(one click to open; Close & Review → Prepare period close is unchanged). Everything else is where it was.

Tests: `tests/test_wayfinding.py` (workflow states through a practice close, every wayfinding target
resolves to a real screen, the strip's markup and escaping, tab names/order and grouping CSS, the strips
are wired and refreshed, a new client is sent to Documents first). Browser walkthrough: new user
(practice client) and returning user, following only the Next pointers from Home through Review Queue,
Bank Reconciliation and Close; every main tab and sub-tab reachable; light and dark; 1024 px and 1360 px;
keyboard focus order: tabs, then the strip's steps and Next link, then the screen's own controls.

## 9. Status accuracy and duplicate drafts (design-partner review)

- **C1** - a statement line already covered by a pending entry (same cash account and amount within the
  10-day matching window, or a split combination) is never drafted again on any path; the message is
  *An entry for this line is already waiting: #N*. Two pending entries for one cash line are "possible
  duplicate", never high priority or quick approval. One definition: `controls.history.pending_entries_for_line`.
- **C2** - three display states (*Reconciled*, *Balances agree once N items are recorded*, *Awaiting
  review*) plus *Not reconciled* and *Statement balance not available*, identical on the card, the PDF
  header (and its colour) and the Excel status row; the audit record of each saved workpaper keeps the state.
- **H1** - *Nothing to close for this period* when the period has no entry and no processed statement.
- **H2** - every close action refreshes the queue, the workflow strips and Home when it finishes.
- **H3** - period defaults follow the client's records (the practice client opens on March 2026).
- **H5** - Bank Reconciliation shows the latest run of the selected statement and account when opened.

Tests: `tests/test_status_accuracy.py` (22). Re-run of the review's sequences in the browser: all pass.

## 10. Restart regression and Title Case

- **H5 after a restart** - on a real Windows install, after the app was closed and opened again, Bank
  Reconciliation showed *No reconciliation run yet* although a completed run existed. Cause: the run
  was loaded only when the tab was opened; when the tab was already on screen and the client was
  chosen afterwards (the order a reopened window gives), the client switch blanked the area and no
  "tab opened" event followed. Fix: the client switch's own first, instant step now reads the latest
  run of the client's first statement and cash account and shows its summary card, status and
  results in the same screen update (read-only: one audit-trail read; nothing is matched or
  drafted). Opening the tab and picking another statement or account still load it too; a newer run
  replaces the one on screen. If the read fails, the area says *Loading the latest reconciliation…*
  and opening the tab retries; it never claims there is no run.
- **Title Case** for buttons, download buttons, main tabs and sub-tabs, tab-group labels, collapsible
  section headers, page and section titles, empty-state titles, close readiness labels (e.g. *Nothing
  to Close for This Period*, *Ready for Review (3 Items)*), workflow-strip steps and Next links,
  Home's action button and shortcuts, and one-click action links. Guidance text that names a control
  quotes the new label. Sentences, messages, table cells and exported report titles are unchanged.

Tests: `tests/test_restart_reconciliation.py` (a run made, then a NEW Python process on the same data
folder builds the app and performs the client switch exactly as wired: the latest run, its card and
its three-state status are shown and nothing in the database changes; the load is the switch's first
step; a failed read never blocks the switch; a newer run replaces the shown one). Browser: after a
full restart of the app, both orders (tab first, then client; client first, then tab) show the card,
never *No reconciliation run yet*. 1024 px, light and dark: Home, Review Queue, Bank Reconciliation,
Close & Review (4 sub-tabs) and Audit & Controls (6 sub-tabs) have no lower-case label, no clipped
button or tab and no horizontal scroll.

## 11. Review Queue table layout

- **Cause of the clipped headers** ("Statu", "Validat", "Amour" at 1024 px): an app-wide rule padded
  both a header cell and the text inside it, so every header had 48 px less room than its column.
  The padding is now on the cell only, for every table; headers also line up with their column text.
- **Review Queue:** eight columns with explicit proportional widths (`QUEUE_WIDTHS`) that fit 1024 px
  without horizontal scrolling. *Proposed* (the time a proposal was made) left the table; its summary
  still says *Proposed by … on … UTC*. *From* names an agent briefly (*Reconciliation matcher (AI)*,
  not *AI agent (reconciliation-matcher)*, which broke at the hyphen).
- **One-line values:** #, Status, Validation, Date and Amount never break inside a value. A review
  note shows the first date of its period in the table (the summary shows the whole period).
- **Amounts:** right-aligned, with one format (bank-match amounts were raw statement text such as
  *-2000.00*; now *-2,000.00*, like every other amount).
- **Posted Journal:** the same rules. Entry #, Date, Debits and Credits stay on one line, and Debits and
  Credits are right-aligned. The approval time left the table; the entry detail still says *Approved and
  posted by … on …*.

Tests: `tests/test_queue_table_layout.py`. Contract tests cover columns, widths, the one-line and
right-alignment rules, row formats, and the detail views keeping what left the tables. The browser
test starts the app on a practice client with pending, approved and rejected proposals, renders it in
Chromium at 1024 px (light) and 1360 px (dark), and measures the rendered text of both tables: no
clipped header, no wrapped status, validation, date or amount, amounts right-aligned, no horizontal
scrolling. It is skipped where Playwright for Node is not installed. Manual check: 1024 and 1360 px,
light and dark, all clean.

## Remaining limitations

- The WebView2 download path has not been exercised on Windows in this environment (see Verification).
- File names carry the date the file was saved; the document's period is printed inside every file.
- The browser path (running from source) still uses the browser's own file names.
- Gradio's progress overlay dims the result area during long operations instead of showing a labelled
  spinner.
