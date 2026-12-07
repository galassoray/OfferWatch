# Hardening Report

This pass added no features and no agent behaviour. It made the existing product harder to
break, easier to install and recover, and clearer about what went wrong and what to do.

**Quality gate**
- **Tests:** 333 pass (32 new).
- **Clean room:** git archive → unzip → fresh venv → `pip install -r requirements-dev.txt` →
  `pytest` gives **333 passed**. The installation check also runs from that fresh install.
- **Browser walks (Chromium against the real app):**
  - *First-run and recovery, starting with no local AI:* welcome help, the installation check, the
    will/will-not summary, every empty state, an upload without the AI, the first entry through
    the queue, backup export, audit verification, a client switch, then starting the AI and
    retrying indexing.
  - *Agent-flow regression.*
  - Both: **0 console errors, 0 requests to any host other than this computer**.
- **Command line:** backup verify (OK), and restore over an existing folder (refused, with the
  instruction to move it aside).

The review queue, validator, triggers, audit chain, period lock, workspace isolation and
checkpoints were not weakened. No agent write path was added.

---

## 1. Windows packaging and first run

| Improvement | Where |
|---|---|
| **Installation check:** a read-only check of Python version and architecture, every component, configuration, the data folder (writable; warns if inside OneDrive/Dropbox), free disk space, the port (free / another program / the app already running), Ollama (not installed vs installed but not running), both models, the client list, and every client database (integrity, schema version, audit chain, checkpoints, folder present). Every problem has a *Fix:* line. Exit code 1 on failure. It never migrates or repairs. | `private_ledger/doctor.py`, `verify.bat`, System → *Run the installation check* |
| **setup.bat** detects and explains: running from inside the ZIP preview; an unwritable folder; Python missing, 32-bit, too new, or only the Microsoft Store placeholder; a damaged `.venv`; failed installs (log in `setup.log`, with internet, proxy and antivirus advice). It finds Ollama even before it is on PATH, offers to download missing models, and ends with the installation check. | `setup.bat` |
| **run.bat** runs a quick start-up check (components, settings, data folder, port). If the app is already running it opens the browser instead of failing, and it gives clear stop messages. | `run.bat`, `doctor --startup` |
| The app reports an unwritable data folder with the fix, and tells "Ollama not installed" apart from "not running". An unexpected crash prints a plain message and saves the details to `data/logs`. | `private_ledger/__main__.py` |
| README setup, first-run checklist (checked against the real UI in the walk) and troubleshooting, with recovery steps | `README.md` |

## 2. Data safety and recovery

| Improvement | Where |
|---|---|
| Every migration still backs up first, and now **re-reads the backup** (integrity, version) before upgrading. An unverifiable backup stops the upgrade. | `db.migrate_client_db` |
| **Export client backup:** one ZIP containing a consistent database snapshot (SQLite backup API, safe while running), the documents, the search index, the reports, and a manifest with every file's SHA-256, the audit head and the checkpoints. It is saved *outside* the client folder, recorded with its checksum, and checkpointed. | `private_ledger/backup.py`, Audit & Controls → Backup |
| **Restore:** verifies every checksum and the snapshot's audit chain, and refuses damaged or foreign files. It **never overwrites** (an existing folder must be moved aside first), re-registers a client missing from the client list, and records the restore in the client list's hash chain. | `restore.bat`, `python -m private_ledger.backup verify/restore` |
| **Checkpoints stay honest across a restore:** checkpoints recorded after the backup's audit head are superseded by the *recorded* restore; earlier ones must still match. A rewrite of older history is still detected (tested). | `controls/checkpoints.effective` |
| Recovery guide: where the data lives, regular export, restore steps, rolling back a migration, a lost client list, and what "verified" and "checkpoints" mean. The Audit trail tab explains it too. | README *Backup and recovery* |

## 3. Errors, empty states, long operations

| Improvement | Where |
|---|---|
| All 38 action handlers are guarded. An unexpected error becomes one message: what failed, the likely cause (busy database, safety rule, local AI not answering, disk full, file in use, memory), that **nothing was half-saved**, and where the details were logged. | `ui/errors.py` |
| Empty states on Home, Review Queue and Posted Journal name **one next action**, from shared logic. Reconciliation explains a missing statement or cash account. | `queries.next_step` |
| Uploads process each file on its own: one failing file never stops the rest, and each result is listed. | Documents |

## 4. Documentation and in-app guidance

| Improvement | Where |
|---|---|
| One-page **What this tool will and will not do** | `WHAT_IT_DOES.md`, System tab, welcome screen |
| Plain-language "In plain words / It will not" leads for the journal drafter, *Process end to end* (new section), Close & Review, and workpapers | README |
| In-app help on bulk approval (when to use, what it will not do), *Run matching* vs *Process end to end*, and chart import (example rows, rules) | Review Queue, Reconciliation, Chart of accounts |

## 5. Performance and robustness guardrails

| Improvement | Where |
|---|---|
| At most 20 files per upload batch; documents over 3,000 sections refused with "split it" | Documents, `pipeline.MAX_SECTIONS` |
| PDF statements: at most 60 sections read per run. A partial read is marked with a WARNING and is **never counted complete**, so the end-to-end flow will not draft from it. | `reconciliation_matcher.MAX_STATEMENT_SECTIONS` |
| Duplicate scan grouped by amount, so it stays fast on large books (tested on 150 entries) | anomaly reviewer |
| **Client switching:** selections that drive actions (posted entry, recorded match, document, checklist) remember their client, and handlers refuse a selection from another client. The walk also found the previous client's journal **staying on screen for 3–6 s** after a switch; one instant reset (outside the queue, no database access) now blanks every client-scoped panel at once, and it now clears in about 1 s. | `components.tag_for/owned_by`, client reset in `app.py` |
| Every declined or failed agent run leaves an `agent.run` event and a plain explanation. A too-short drafter instruction and a failing checklist build now do too. | `test_declined_and_failed_agent_runs_are_always_recorded` |

---

## Remaining rough edges

- **The `.bat` files have not run on a real Windows machine in this pass.** This environment is
  Linux. They are checked statically (CRLF, every `goto` has a label, every problem branch exists),
  and the Python checks they call are tested. The ZIP-preview, Store-placeholder and model-download
  branches still need one manual run on Windows 10 and 11.
- **The search index in a backup** is copied while the app may be writing to it. If a restored
  client's search looks wrong, use Documents → Maintenance → *Rebuild the search index*; the
  database snapshot itself is always consistent.
- **Backups are manual.** There is no scheduled backup, and copying the ZIP off the computer is up
  to the user (the screen says so).
- **Restore is a command-line step** (`restore.bat` by drag-and-drop), not an in-app button,
  because the app must be closed first.
- **A client switch** still takes about a second for the new client's data to appear (blank in
  between), because about 20 refresh handlers run in turn.
- **Unexpected-error messages** appear as a dismissible notice; the panel underneath keeps its
  previous content until the next action.
- **Not in scope, unchanged:** OCR, encryption at rest, multi-user sign-in, automatic learning.
