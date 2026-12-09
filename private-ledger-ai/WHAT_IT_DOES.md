# What Private Ledger AI will and will not do

**In one sentence:** it reads your client's documents and books on this computer, prepares work
for you (entries, matches, reconciliations, review notes, checklists, workpapers), and records
nothing in the books until a named person approves it.

## It will

- **Keep everything on this computer.** Documents, the AI models, the books and the audit trail
  stay local. It needs the internet only during setup. Each client is kept in its own separate
  database and folder.
- **Prepare entries for you to approve.** From your description, a document, or a bank-statement
  line, the AI drafts balanced entries with the reason and the exact document lines it used.
  Before showing you a draft, it checks the accounting rules, checks that every amount appears in
  the cited document, and checks that the entry is not already in the books.
- **Reconcile bank statements.** It matches statement lines to posted cash entries (including one
  deposit made of several checks), explains every line it cannot match, and can draft entries
  for lines that are truly missing from the books.
- **Point out things to look at.** For example possible duplicate entries, postings into a
  closed month, negative cash, round manual amounts, or documents nothing uses. A month-end
  checklist shows what is still open.
- **Prepare a whole batch at once.** Drop a folder's worth of documents and a bank statement and
  it drafts the entries, matches the statement, raises notes for anything unusual, and lists
  everything waiting for you in a suggested order. It still only prepares: you approve each item.
- **Prepare the period close.** For a date range it assembles one entry from related documents (an
  invoice and its receipt), matches the bank statement, builds the checklists and workpapers,
  shows the cash position from posted entries, and tells you what to review first. When it is not
  sure, it says so in a "needs your judgment" note instead of guessing, with the figures, the
  likely explanations and, where your history suggests one, an alternative entry to consider.
- **Tell you how close you are.** One status for the period: needs documents, blocked by N items,
  ready for review, or ready to close. Each item says what approving it will do.
- **Produce workpapers.** Reconciliation workpaper (PDF and CSV), trial balance, posted journal,
  and month-end checklist exports. Each export is saved with a checksum and recorded.
- **Keep a tamper-evident record** of everything that happens. You can verify it at any time, and
  it is also checked against copies kept separately.
- **Let you back up and restore** each client in one file, and **archive** a finished client: it
  leaves the client list but nothing is deleted, and you can restore it at any time.

## It will not

- **Post, approve, match or change anything on its own.** Every entry, match, undo and finding
  waits in the Review Queue until a named reviewer approves it. The approval re-runs every check.
- **Change the past.** Posted entries cannot be edited or deleted. Corrections are reversing
  entries, which go through the same review. A locked period cannot receive new entries.
- **Guess.** When the documents do not clearly support an entry, the AI declines and says why,
  for example "weak evidence" or "already recorded".
- **Decide the accounting for you.** It proves the figures come from the documents. It cannot
  prove that the chosen account is right: that is your judgement at review.
- **Read scanned images.** PDFs without a text layer are flagged, not read (no OCR).
- **Encrypt your data or manage users.** Protect the computer (Windows login, disk encryption such
  as BitLocker). The app records reviewer names but has no logins of its own.
- **Back up automatically.** Use **Export client backup** regularly and copy the file off this
  computer.
- **Send anything anywhere.** No telemetry, no cloud services, no accounts.

## If something goes wrong

Run the **installation check**: Start menu → **Private Ledger AI → Check the installation** (or
**System → Run the installation check** in the app; from a source folder, `verify.bat`). It checks
the installation and every client's data, read-only, and says what to do. Every change is saved in one database transaction, so an error never leaves half-written data.
See *Troubleshooting* and *Backup and recovery* in the README.
