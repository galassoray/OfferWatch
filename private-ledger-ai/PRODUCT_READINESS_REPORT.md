# Product Readiness Report

Three passes since the Connectivity & Actions Report: **archiving clients**, **investigating a
difference**, and a **polish and packaging** pass. Version **0.2.0**. No schema change. The
validator, triggers, audit chain, period lock, checkpoints and client isolation are untouched, and
no new path approves, posts, records or undoes a match, or locks a period.

**Quality gate result**
- **Tests:** 461 pass, 44 of them new since the last report:
  - archive and restore 12 (`test_archive.py`);
  - discrepancy investigation 8 (`test_investigation.py`);
  - polish and packaging 22 (`test_product_polish.py`);
  - 2 added to existing tests (`test_hardening.py`).

  Existing assertions were updated only where wording or behaviour changed on purpose: the
  checklist now also offers "Explain this difference" (`test_navigation.py`); error messages no
  longer show Python class names (`test_hardening.py`, `test_journal_drafter.py`,
  `test_reconciliation.py`); a busy port is now a note, not a blocker (`test_packaging.py`).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **461 passed**.
- **Browser walks** (Chromium, the real app, a local stand-in model, fresh data):
  - archive: 17 of 17 checks pass;
  - investigation: 20 of 20 checks pass;
  - polish: first screen, keyboard focus, What's new after a simulated update, practice client from
    System, window title, archive dialog focus, dark mode and the investigation card all pass.
  - Every walk: **0 console errors, 0 requests to any host other than this computer.**
- **Start-up recovery, tested live:** a second copy finds the first and exits; a port held by
  another program moves the app to the next free port; an unwritable data folder and a missing
  local AI each end in one next step.

---

## 1. Archive a client (never a deletion)

**In plain words.** Archiving takes a client out of the client list. Nothing is deleted: the whole
client folder (database, documents, search index, reports) moves to the `archived` folder inside
the data folder. **Restore** brings it back exactly as it was.

- **Where:** the header (**Archive client…**) and **System → Archived clients**, which lists each
  archived client with a **Restore** button.
- **Confirmation:** you type the client name exactly (capital letters count). **Cancel** changes
  nothing.
- **Recorded:** `client.archived`, `client.restored` (and `client.archive_cancelled` when a move is
  undone) in the client's own audit trail and in the client-list audit trail. An `archive.json` note
  inside the archived folder says who archived it and when.
- **Atomic:** the client's database is locked during the move. If moving the folder fails, it is moved
  back and the attempt is recorded.
- **Refused:** restoring when a client with the same name already exists, or when the original folder
  is occupied; restoring a backup over an archived client.

## 2. Investigate a difference

**In plain words.** Point at an account, a statement line or an amount. You get a card that says
what the books show, what the bank statement shows, the exact difference, the likely causes ranked
by confidence, and **one recommended next step**.

- **Entry points:**
  - **Close & Review → Investigate a difference**;
  - **Posted journal** filtered to one account → **Investigate this account**;
  - a **Bank Reconciliation** exception → **Explain this difference** (that line comes first);
  - **month-end checklist** items for reconciliation, holding (suspense) accounts and negative cash.
- **Every figure is a recorded fact.** No AI model is used. Every amount is a posted entry, a
  pending proposal, or a figure the reconciliation recorded, and each is cited as a link. When
  nothing explains an amount, it says so instead of guessing. When something cannot be read (a
  statement that is no longer searchable, a reconciliation that never ran), it says that too.
- **What it recognizes:**
  - a statement line missing from the books;
  - an entry booked on the wrong side;
  - the same entry recorded twice (including when the statement shows it once and the matcher could
    not choose);
  - an amount recorded through another account;
  - a possible duplicate charge by the bank;
  - transposed digits;
  - a difference of exactly twice an entry;
  - items in transit, and old items that never cleared;
  - balances left in a holding account, with where similar entries usually went;
  - drafts waiting for review that would close the difference;
  - a reconciliation that is out of date.
- **The fix:** each cause says whether a corrective proposal is already waiting, can be queued in
  one click through the existing actions (draft the entry for a line, prepare a reversal, process
  the statement again), or needs a person. **Draft the recommended entry** appears only when the
  journal drafter can create that one entry safely.
- **Period lock:** a locked item is explained, never proposed. The draft actions now refuse lines
  dated inside the lock, and reversals are dated on the first open day.
- **One review note per finding:** the conclusion goes to the Review Queue as a review note. Running
  it again, opening it from a statement line, or drafting the fix and running it again reports the
  existing note instead of adding one.

**Left for a person:** lines dated inside the lock (book in the first open period, or reopen the
period); transposed digits, wrong side and other-account cases (the right figure comes from the
source document); possible bank duplicates and lines several entries fit; reclassifying holding
balances; duplicates with no statement to confirm which is real; old items that never cleared.

## 3. Polish and packaging

### Visual and interaction
- **One application chrome:** header, client switcher and tab bar read as one unit. About 110 px of
  empty space above the tabs (empty message boxes) is gone: message areas take no space until they
  have something to say.
- **One spacing and type scale** (4–32 px; 22 / 17 / 15 / 14 / 13 / 12 px).
- **Tabs:** clear selected state and hover; sub-tabs quieter than main tabs.
- **Tables:** the interface font instead of a code font, aligned figures, denser rows, quiet headers;
  tables inside cards draw hairlines between rows instead of a full grid.
- **Keyboard:** a visible focus ring on every control; the first **Tab** offers *Skip to the current
  screen*; **Enter** follows links in cards and tables; the archive confirmation receives focus.
- **Dark mode, designed:** filled buttons use a deeper blue so white text meets WCAG AA contrast;
  links and accents use their own lighter tone; pills, badges and card tables use the dark palette.
- **Empty states:** each says what is missing and the exact next click.
- **Progress:** investigation, restore and the practice client show progress (indexing,
  reconciliation, archive and prepare-the-period already did).

### First run and discoverability
- **First screen:** three clear actions: *Create a client workspace*, *Open the practice client*,
  *What it will and will not do*.
- **Practice client:** also in **System → Sample data** and beside **+ New client**. It reopens the
  one you have instead of creating "Practice Co 2"; **Start a fresh practice client** begins again.
- **What's new:** a short note appears once after an update (never on a fresh installation).
  **Got it** dismisses it; System shows it again.

### Packaging
- **About (System):** version, one-sentence description, *Everything runs on this computer*, the data
  folder (with **Open the data folder**), the address, local AI status, the log folder and the
  installation check.
- **App icon** (SVG, PNG, ICO) used as the favicon and in the header. The window title follows the
  client ("Acme Plumbing LLC · Private Ledger AI").
- **Start-up recovery:**

  | Problem | What happens |
  |---|---|
  | The app is already running | Opens that copy and exits |
  | Another program uses the port | Starts on the next free port and prints the address |
  | The data folder cannot be written | One message with the next step |
  | The local AI is not running or not installed | The app opens anyway and says how to fix it |

  The status at the top refreshes every minute, so starting Ollama clears *Local AI not running*
  without a reload. `run.bat` no longer stops on a busy port.
- **Messages:** no Python class names, module names or tracebacks on screen. The AI drafter and
  the reconciliation report failures in plain words with the next step; the raw cause is kept in a
  separate `technical` field of the audit record for support. Help points to **System → Run the
  installation check**.

---

## Out of scope (next steps)
- An installer (MSI/MSIX) with Start-menu and desktop shortcuts (the ICO icon is ready for it).
- Code signing; update checks (they would conflict with offline-only).
- A full screen-reader audit, and full keyboard navigation inside Gradio's own data tables.
- A labelled spinner in place of Gradio's dimming overlay during long operations.
- Collapsing the remaining long help paragraphs into tips on every screen.
- Translations and per-firm branding.
