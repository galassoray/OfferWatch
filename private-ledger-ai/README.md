# Private Ledger AI (MVP)

A privacy-first desktop assistant for CPAs and bookkeepers. Everything runs on your
computer: **Ollama** runs the models, **Chroma** stores the vectors and **SQLite** holds
the structured data. Client documents never leave the machine.

This first vertical slice lets you:

1. create and switch between **isolated client workspaces**;
2. upload **PDF, CSV, TXT/MD and OFX/QFX** files into the selected client;
3. index them locally (Ollama embeddings and a per-client Chroma store);
4. ask questions over that client's documents, with **citations** to file and page or row;
5. ask the **journal-drafter agent** to propose balanced, multi-line entries from a description,
   a whole document or a bank-statement line, each with a rationale, citations and an evidence
   check done in code (weak evidence and duplicates are declined, never queued);
6. run the **reconciliation-matcher agent** to match a bank statement against the posted
   lines of a cash account, including **split matches** (one deposit = two checks, or two
   card swipes = one entry), with exceptions and outstanding items listed and a
   **reconciliation workpaper in Excel and PDF**. A recorded match can be **undone** through
   the review queue, with its history kept;
7. enter journal entries **without JSON**: a voucher-style form with a live balance check, a
   plain-English quick-entry box, or a **bulk upload from CSV or Excel**;
8. use a **human review queue**, the only path to the ledger and to recorded bank matches.
   Every proposal is shown as a plain voucher or match summary. The queue is backed by
   deterministic validators, an immutable ledger and a **period lock**;
9. run the **month-end checklist**, an **anomaly review** of the books and a **document
   summarizer/classifier**; process a bank statement **end to end** in one run. Every agent only
   proposes; see *Agents at a glance*;
   - run **automated preparation**: process a batch of documents, build a **month-end pack**, or
     **Prepare everything** (drop documents and a bank statement, get every proposal queued in a
     suggested review order). Automated runs only queue proposals; see *Automated runs*;
   - **Prepare Period Close** for a date range: entries assembled from related documents, matches,
     "needs your judgment" notes, checklists, workpapers, cash position and a prioritized review
     list in one run; see *Preparing the close*;
10. **reverse** any posted entry in one action, **import a chart of accounts** from CSV or
    Excel, and view a **trial balance** as of any date or for any period (Excel export);
11. view a **hash-chained audit trail** and verify it, including against **independent
    checkpoints** that detect a rewrite of the whole history.

**Installing:** run `PrivateLedgerAI-Setup-<version>.exe` (see *Install Private Ledger AI* below);
no Python or command line needed. Developers can still run it from source.

New to it? **Home → Open a Practice Client (Sample Data)** creates a separate sample client
whose entries wait in the Review Queue for you to approve, then reconcile exactly. Once you have
clients, the practice client stays one click away: **System → Sample Data** (or the button beside
**+ New Client**). Opening it again reuses the one you have; **Start a Fresh Practice Client** begins
again from the beginning.

**System → About** shows the version, the data folder (with a button to open it), the address and
the installation check. After an update, a short **What's new** note appears once at the top
(**Got It** dismisses it; System → *What's New in This Version* shows it again).

**Keyboard:** every control shows a visible focus ring; the first **Tab** offers *Skip to the current
screen*; links in cards and tables open with **Enter**; the archive confirmation receives focus when
it opens.

It runs fully offline once the models have been pulled.

**Start with `WHAT_IT_DOES.md`**: a one-page, plain-language summary of what this tool will and
will not do (also on the System tab).

---

## Install Private Ledger AI (Windows 10/11)

The recommended way for everyone who is not developing the app. No Python, no command line and no
administrator rights are needed.

1. **Download** `PrivateLedgerAI-Setup-<version>.exe` and double-click it.
   - The installer is **not code-signed yet**, so Windows warns on the first run:
     **Edge** may say the file "isn't commonly downloaded": click **…** → **Keep** → **Show more** →
     **Keep anyway**. **SmartScreen** then says "Windows protected your PC": click **More info** →
     **Run anyway**. If your firm distributes the file, compare its SHA-256 with the `.sha256` file
     (PowerShell: `Get-FileHash .\PrivateLedgerAI-Setup-<version>.exe`).
2. Click through **Welcome → About → Folder → Components → Install → Finish**. The defaults are right:
   - the program goes to `%LOCALAPPDATA%\Programs\PrivateLedgerAI` (just for you: no administrator
     rights);
   - **Desktop shortcut** is optional;
   - **Launch Private Ledger AI** on the last page opens it straight away.
3. Afterwards, start it from **Start → Private Ledger AI**. It opens in its own window. Pin it to the
   taskbar like any program.
4. For the AI features, install **Ollama for Windows** (ollama.com/download) and its two models once
   (about 5 GB): in Command Prompt run `ollama pull llama3.1:8b` and `ollama pull nomic-embed-text`.
   Without them, documents, journal entries, reviews and CSV bank reconciliation still work.

**Where things are.** Program files: `%LOCALAPPDATA%\Programs\PrivateLedgerAI`. **Your data:**
`%LOCALAPPDATA%\PrivateLedgerAI` (or the folder in `PLA_DATA_DIR`): clients, archived clients, backups,
logs. The data folder is created on first start and is **never read, moved, changed or deleted by
installing, upgrading or uninstalling**. Start menu → Private Ledger AI → **Check the installation**
runs the read-only check (the same as **System → Run the Installation Check**).

**Saving files.** Every **Download** button (workpapers, close packages, the posted journal, the trial
balance, checklists, backups, templates) saves the file straight into your **Downloads** folder under a
readable name with the date it was saved, for example `Acme Plumbing LLC - Bank reconciliation workpaper -
2026-12-09.pdf`, and
never overwrites an existing file (a second copy is named `... (2).pdf`). The message under the button
shows the full path with **Open** and **Show in Folder**. If the file cannot be saved (the folder is
not writable, the disk is full) the message says what to do. A copy of every export is also kept in
the client's own folder and recorded in the audit trail. When run from source in a browser, the
browser downloads the files as usual.

**The window** opens at a size that shows the whole main workflow and remembers its size, position and
maximized state from last time (a position on a monitor that is no longer connected is ignored).

**IT departments:** silent install `PrivateLedgerAI-Setup-<version>.exe /S` (add `/NODESKTOP` for no desktop
shortcut; `/ALLUSERS` from an elevated prompt installs for all users in Program Files); silent uninstall
`"%LOCALAPPDATA%\Programs\PrivateLedgerAI\uninstall.exe" /S`. Exit codes and details:
`installer/README.md`.

### Upgrading

1. Close Private Ledger AI.
2. Run the installer for the new version. It finds the existing installation, replaces the program
   files in the same folder and updates the shortcuts in place (pinned icons keep working). If the
   app is still open, it asks you to close it and click Retry.
3. Start the app as usual. Nothing to reconfigure: every client, archived client, backup, log and
   setting is where it was, because none of it is in the program folder. When the new version has
   release notes, a short **What's new** note appears once.

### Uninstalling

**Settings → Apps → Installed apps → Private Ledger AI → Uninstall** (or the silent command above).
It removes the program files, the Start menu and desktop shortcuts and the Installed apps entry, and
nothing else. **Your data folder is kept exactly as it is**: the uninstaller's last page says where it
is. Installing again later finds all your clients.

To remove your data as well (only if you are sure: export client backups first, and keep them
somewhere safe), close all programs and delete the folder `%LOCALAPPDATA%\PrivateLedgerAI` yourself in
File Explorer (paste `%LOCALAPPDATA%` in the address bar). The uninstaller never does this for you.

---

## Run from source (developers)

For developing the app, or on a computer where the installer cannot be used. Building the installer
itself: `installer/README.md`.

You need, once:

| What | Where | Notes |
|---|---|---|
| **Python 3.12, 64-bit** (3.10–3.13 also work) | python.org → Downloads → Windows | During install tick **"Add python.exe to PATH"** |
| **Ollama for Windows** | ollama.com/download | Runs in the system tray; listens on 127.0.0.1 only |
| ~8 GB free RAM (16 GB better) and ~6 GB disk | | For the default models |

Internet is needed **only during setup** (Python packages and models). After that, the
app runs fully offline.

1. **Extract** `private-ledger-ai.zip`: right-click it → **Extract All…** → choose a folder you
   own, for example `Documents\PrivateLedgerAI`. (Running `setup.bat` from *inside* the ZIP
   preview does not work; setup tells you if you try.) Client data is *not* stored here: it
   goes to `%LOCALAPPDATA%\PrivateLedgerAI`.
2. **Install Python 3.12 (64-bit)** from python.org with **"Add python.exe to PATH"** ticked,
   and **Ollama for Windows** from ollama.com/download.
3. **Double-click `setup.bat`.** In four numbered steps it:
   1. checks the folder is writable and finds a supported 64-bit Python (it explains exactly what
      to do if Python is missing, 32-bit, too new, or only the Microsoft Store placeholder);
   2. creates a private `.venv` and installs the components (a log is kept in `setup.log`; if it
      fails it explains internet, proxy and antivirus causes);
   3. finds Ollama (even if it was just installed and is not on PATH yet) and **offers to download
      the two models** (about 5 GB, once);
   4. runs the **installation check** (below) and tells you if anything still needs fixing.

   It is safe to run again at any time; it never touches client data.
4. **Double-click `run.bat`.** It runs a quick start-up check first (components, settings, data
   folder, port). If the app is **already running**, it simply opens it in your browser. Otherwise
   your browser opens at http://127.0.0.1:7860. Keep the black window open while you work;
   close it to stop the app.
5. **Double-click `verify.bat`** whenever something seems wrong. It checks, read-only: Python,
   components, configuration, the data folder (writable; warns if inside OneDrive/Dropbox), free
   space, the port, Ollama and both models, and **every client database** (integrity, schema
   version, audit trail, independent checkpoints, folder present). Every problem comes with a
   **Fix:** line. The same check is on the **System** tab (**Run the Installation Check**).

### First-run checklist

Do these once, in order. Each step names the exact button you will see.

- [ ] **Start-up window:** `run.bat` prints *Local AI: ready*. If it prints a warning instead,
  it says whether Ollama is not installed, not running, or missing a model, and what to do.
- [ ] **Header:** the dark bar at the top shows *No Client Selected* and the **Local AI ready**
  and **Offline** pills.
- [ ] **System → Run the Installation Check:** expect *Everything is ready* (or warnings with a
  fix each).
- [ ] **Try the practice client first (recommended):** on Home click **Open a practice client
  (sample data)**. Its Home page lists the steps: approve the 7 sample entries in the Review
  Queue, then on Bank Reconciliation choose `practice_bank_statement.csv` and **1000 -
  Operating cash** and click **Process End to End**. Expect *5 match proposal(s) and 1 journal
  proposal(s) queued*, and a reconciliation that agrees (*Unexplained difference 0.00*).
- [ ] **Create your real client:** click **+ New Client**, type the name and click **Create
  workspace** (on a fresh install you can also use the box on Home and **Create client
  workspace**). The header now shows the client's name and **No period lock**.
- [ ] **Documents:** drop a bank statement (PDF or CSV) on the upload area and click **Upload
  and index**. The list shows status **Ready**. Click the row, then **Summarize and Classify**
  to check the app read it correctly.
- [ ] **Journal Entries → Enter an Entry:** in **Quick entry**, type
  `Dr 6100 25.00, Cr 1000 25.00, memo: Test fee, date: 4/28/2026` and click **Fill
  voucher**. Enter your initials in **Proposed by**, then click **Add to Review Queue**.
- [ ] **Review Queue:** type your initials in **Reviewer** at the top, open the proposal, and
  click **Approve**. Expect *Proposal #… approved and posted as journal entry #…*.
- [ ] **Bank Reconciliation:** choose the statement and the cash account and click **Run
  matching** (or **Process End to End**). **Download Workpaper (PDF)** gives the signed-off
  workpaper.
- [ ] **Audit & Controls:** expect the green *Audit trail verified* message.
- [ ] **Back up:** **Audit & Controls → Backup → Export Client Backup** (see *Backup and
  recovery*). Do this regularly and keep the file off this computer.

### Common problems

Start with **`verify.bat`** (or **System → Run the Installation Check**): it checks everything
read-only and prints a **Fix:** line for each problem. Below, each entry quotes what the app shows,
then what to do.

**Local AI (Ollama)**
- If the start-up window says *"Ollama is NOT INSTALLED"*, or `verify.bat` says *"Ollama (local AI):
  not installed"* → install **Ollama for Windows** from https://ollama.com/download, open a **new**
  Command Prompt, and run `ollama pull llama3.1:8b` and `ollama pull nomic-embed-text` (or re-run
  `setup.bat` and answer **Y** when it offers the download).
- If it says *"Ollama is installed but NOT RUNNING"*, or the header shows **Local AI not running** →
  start **Ollama** from the Start menu (it appears in the system tray), then **System → Check Again**.
  Documents uploaded meanwhile say *"stored and parsed, but not yet searchable: Cannot reach Ollama
  at http://127.0.0.1:11434…"*: once Ollama runs, click **Documents → Maintenance → Index documents
  waiting for the AI**.
- If the header shows **AI models missing**, or the start-up window says *"Ollama is running but a
  model is missing. In Command Prompt run: ollama pull …"* → run that exact command in Command Prompt.

Without the local AI, documents, journal entries, reviews, reconciliation of CSV statements and
exports all keep working; Ask, the AI drafter, summaries and PDF statement reading wait for it.

**Starting the app**
- If `run.bat` says *"Note: another program is using port 7860"* → nothing to do: the app starts on the
  next free port by itself and prints the address (for example `http://127.0.0.1:7861`). To choose the
  port yourself, in a Command Prompt run `set PLA_PORT=7861` and then `run.bat` from that same window.
- If the window says *"The local AI (Ollama) is installed but not running"* → start **Ollama** from the
  Start menu. The app opens anyway; the status at the top turns to *Local AI ready* within a minute.
- If it says *"Private Ledger AI is already running at http://127.0.0.1:7860. Opening it in your
  browser."* → nothing is wrong: use that browser tab (or close the other `run.bat` window first).
- If `run.bat` says *"Setup has not been run in this folder yet"* → double-click `setup.bat` first.

**Python and setup**
- If `setup.bat` says *"Python was not found."*, *"Python 3.x is installed, but this app needs Python
  3.10 to 3.13"*, *"The Python found (…) is 32-bit"*, or *""python" here is only the Microsoft Store
  placeholder, not a real Python"* → install **Python 3.12 (64-bit)** from
  https://www.python.org/downloads/windows/ with **"Add python.exe to PATH"** ticked, then run
  `setup.bat` again. Other Python versions can stay installed.
- If it says *"You are running setup.bat from inside the ZIP file"* → right-click the ZIP → **Extract
  All…**, then run `setup.bat` in the extracted folder.
- If it says *"Installing the components failed. Details are in setup.log"* → check the internet
  connection; behind a company proxy run `set HTTPS_PROXY=http://your-proxy:port` and then `setup.bat`
  from that window; re-running is safe.
- If it says *"The .venv folder is damaged or was made with an unsupported Python"* → delete the
  `.venv` folder (no client data is in it) and run `setup.bat`.

**Antivirus, OneDrive and the data folder**
- If `verify.bat` says *"Data folder location: the data folder is inside a cloud-synced folder"* →
  OneDrive, Dropbox or Google Drive can lock or half-copy database files. Close the app, move the data
  folder to a local folder (for example `C:\PrivateLedgerData`), and point the app at it once with
  `setx PLA_DATA_DIR "C:\PrivateLedgerData"` (then open a new window and `run.bat`). Keep backups with
  **Export Client Backup** instead of syncing the live folder.
- If you see *"Private Ledger AI cannot save files in its data folder …"* or *"Data folder: … cannot be
  written"* → choose a folder you can write to (as above), or ask IT to allow writing there.
- If an action says *"A file could not be opened (another program, such as Excel or antivirus, may
  be using it, or the folder is not writable)"* → close the file in Excel, or ask IT to exclude the
  data folder (and the program's `.venv` folder) from real-time antivirus scanning; then try again.
  `setup.bat` says *"Antivirus blocking files in .venv"* for the same cause during installation.

**AI results**
- If the drafter says *"The AI did not propose an entry"* and *"Weak evidence - declined. The amounts
  the AI drafted do not appear in the documents it cited, so nothing was queued."* → this is the safe
  outcome, not an error. Upload the document that shows the amounts, or describe the transaction more
  precisely (date, amount, payee), or enter it on **Enter an Entry**.
- If it says *"Already recorded. The books already hold this entry (posted or waiting for review)"*
  → the entry is already posted or waiting in the Review Queue; nothing to do.
- If it says *"No document of this client mentions this."* → upload the supporting document first, or
  use the words the document uses.

**Backup and restore**
- If restore says *"Not restored: The client's folder still exists: … Close the app, rename that
  folder (for example add '.damaged' to its name) so nothing is lost, then restore again."* → do
  exactly that: close the app, rename the folder it names, and drag the ZIP onto `restore.bat` again.
- If restore says the backup *"does not match its checksum"* or *"is not a Private Ledger AI client
  backup"* → use another copy of the backup; that file is damaged or is not a backup.
- If, after a restore, **Ask** says *"I could not find anything relevant in this client's indexed
  documents"*, or the drafter says *"No document of this client mentions this"*, for documents you
  know are there, or you see *"This client's index was built with … Use Documents → Maintenance →
  Rebuild the search index."* → click **Documents → Maintenance → Rebuild the Search Index**. The
  database itself is always restored intact; only the search index may need rebuilding.

**Other messages**
- *"Books are locked through …"* → the period is closed (shown in the header). Use a later date, or
  change it on **Audit & Controls → Period Lock** (moving it earlier needs a reason).
- *"This file was already uploaded"* (bulk upload) → that exact file was processed before, so nothing
  was queued twice. Save corrected rows as a new file.
- *"Something went wrong while …"* followed by *"Details were saved to …"* → nothing was half-saved;
  try again. If it repeats, see *Error logs and getting help* below.
- Windows SmartScreen warns about the `.bat` files → they are plain text (right-click → Edit to read
  them); click **More info → Run anyway**.

### Error logs and getting help

When something unexpected goes wrong, the details are saved as one file per error in the **`logs`**
folder of the data folder: `%LOCALAPPDATA%\PrivateLedgerAI\logs\error-<date and time>.txt` (or under
`PLA_DATA_DIR` if you moved it). The message on screen, and the black `run.bat` window for a crash,
name the exact file, and **System → Error logs and getting help** shows the folder and the latest
file. Logs contain technical details only; review them before sending, as an error message can quote
a document name.

**If you need help, send the latest log file together with the result of System → Run the Installation Check (or verify.bat).**

### macOS / Linux

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
ollama pull llama3.1:8b && ollama pull nomic-embed-text
python -m private_ledger
```

### Choosing models

| Purpose    | Default            | Alternatives (set with env vars)                                            |
|------------|--------------------|-----------------------------------------------------------------------------|
| Chat       | `llama3.1:8b`      | `qwen2.5:7b-instruct`, `mistral-nemo` (better on 16 GB+), `llama3.2:3b` (low-RAM laptops) |
| Embeddings | `nomic-embed-text` | `mxbai-embed-large`, `snowflake-arctic-embed`                               |

If you change the embedding model after documents are indexed, the app refuses to mix
vectors from two models. It asks you to click **Rebuild index**, which re-embeds every
document from the text kept in SQLite.

---

## Configuration

All settings are optional environment variables. Set them before running `run.bat`, for
example `set PLA_CHAT_MODEL=qwen2.5:7b-instruct`.

| Variable                   | Default                               | Meaning |
|----------------------------|---------------------------------------|---------|
| `PLA_DATA_DIR`             | `%LOCALAPPDATA%\PrivateLedgerAI`      | Where all client data lives |
| `PLA_CHAT_MODEL`           | `llama3.1:8b`                         | Ollama chat model |
| `PLA_EMBED_MODEL`          | `nomic-embed-text`                    | Ollama embedding model |
| `PLA_OLLAMA_URL`           | `http://127.0.0.1:11434`              | Must be loopback unless `PLA_ALLOW_REMOTE_OLLAMA=1` |
| `PLA_TOP_K`                | `6`                                   | Chunks retrieved per question |
| `PLA_CHUNK_SIZE` / `PLA_CHUNK_OVERLAP` | `1200` / `150`            | Chunking, in characters |
| `PLA_MAX_UPLOAD_MB`        | `100`                                 | Per-file upload limit |
| `PLA_PORT`                 | `7860`                                | UI port (always bound to 127.0.0.1) |
| `PLA_UI_PASSWORD`          | *(unset)*                             | Require a password to open the UI. Use this on shared or terminal-server machines. |
| `PLA_NETWORK_GUARD`        | `1`                                   | Block all non-loopback connections from this process |
| `PLA_ALLOW_DATA_IN_REPO`   | `0`                                   | The app refuses a data folder inside a git repository |

---

## Privacy model

- **No telemetry.** At import time the app sets and overrides the kill switches for
  Gradio analytics, Chroma telemetry, the Hugging Face hub and OpenTelemetry (SDK disabled,
  no exporters, no auto-configuration) (`private_ledger/privacy.py`). FastAPI's built-in
  instrumentation is also switched off when the web server is created. The UI uses system
  fonts only, so it makes no Google Fonts requests. `tests/test_startup.py` launches the
  real server and checks every switch.
- **Offline network guard.** By default the Python process patches `socket.connect` so it can
  reach only loopback addresses (Ollama and the UI). Any blocked attempt is counted and shown
  on the **System** tab. The test suite runs under this guard.
- **No proxy for local traffic.** The Ollama client ignores system proxy settings, and
  `NO_PROXY` always includes localhost. A corporate proxy therefore never sees document text.
- **Uploads are not left in the system temp folder.** Gradio's upload staging is redirected
  into the app's data folder, and each staged file is deleted after ingestion.
- **Ollama is a separate program.** The network guard covers this app, not Ollama. Ollama
  listens on `127.0.0.1:11434` by default; do not set `OLLAMA_HOST=0.0.0.0`. The Ollama
  desktop app may check for its own updates. For a strictly air-gapped workstation, block
  Ollama's outbound traffic in Windows Firewall after pulling the models.
- **Encryption at rest is not built in yet.** Use BitLocker (or FileVault) on the drive that
  holds `PLA_DATA_DIR`.

---

## How it is built

```
private_ledger/
  privacy.py, config.py      offline env, network guard, settings, data-folder checks
  db.py                      per-client SQLite schema + integrity TRIGGERS
  workspaces.py              client registry, isolated folders, folder/DB identity check
  ingest/                    loaders (PDF/CSV/text) -> chunker -> pipeline (store, parse, embed, index)
  llm/ollama.py              the only code that talks to a model (loopback HTTP, no proxy)
  rag/                       embedder adapter, per-client Chroma store, cited Q&A
  agents/proposals.py        the ONLY ledger-affecting API agents get: submit to review queue
  agents/journal_drafter.py  agent: retrieve sources -> draft entry -> self-check -> submit proposal
  agents/reconciliation_matcher.py  agent: read statement -> deterministic matching -> submit bank_match proposals
  entries/                   human entry: form.py, quick_text.py, bulk_csv.py -> pre-check -> enqueue
  templates/                 example CSV for bulk upload
  controls/                  DETERMINISTIC LAYER (never imports llm/rag/agents)
    validation.py            pure double-entry validator
    review_queue.py          enqueue / approve / reject (approve re-validates + posts atomically)
    ledger.py                chart of accounts, private post function, trial balance
    reconciliation.py        bank-match validator, read-only cash-line views, private match writer
    audit.py                 append-only, SHA-256 hash-chained audit log
  services.py                wiring between the UI and the modules above
  ui/                        Gradio app
    theme.py                 visual system: light and dark palettes, type scale, status colours (system fonts)
    components.py            header, banners, empty states, dashboard cards; one format for time/actor/money
    queries.py               read-only data for the screens (dashboard, queue, audit in plain words)
    review_view.py           plain-language voucher / bank-match summaries for reviewers
    app.py                   layout and wiring only: Home, Documents, Ask, Journal Entries,
                             Review Queue, Bank Reconciliation, Audit & Controls, System
```

### Client isolation

Each client gets `clients/<client-id>/` with its own `client.sqlite3`, its own `documents/`
folder (originals stored read-only and named by SHA-256) and its own `vectors/` Chroma
database. No collection or table is shared between clients, so a query cannot return
another client's data. In addition:

- client ids are validated before they touch a path;
- each client database records its own id, and a folder whose database names a different
  client is refused;
- every Chroma result is checked for the right `client_id` tag;
- the UI resolves the client from the dropdown on every request. The server keeps no
  "current client" state;
- switching clients clears every unsent draft (voucher, quick entry, AI instruction, bulk
  file, question), so nothing typed for one client can be submitted to another client's
  books.

### Proposal → review → ledger

```
agent / user ──submit──▶ proposals (pending) ──human approve──▶ validator re-run ──▶ ledger (posted)
                              │                     │                                  │
                         immutable payload     named reviewer                 DB triggers re-check:
                                                required                      ≥2 lines, Dr = Cr,
                                                                              proposal approved
```

Three independent layers protect the ledger:

1. **Validator** (`controls/validation.py`). Pure and deterministic, with no LLM involved.
   Amounts are converted to integer cents, and JSON floats, more than 2 decimals, negative
   amounts, unknown or inactive accounts, lines with both or neither side filled, and
   unbalanced entries are all rejected. It runs when a proposal is queued *and again* when
   it is approved.
2. **Review queue** (`controls/review_queue.py`). The only caller of the ledger's private
   post function. Approval, posting and the audit rows happen in one SQLite transaction, so
   either all of them are saved or none are.
3. **SQLite triggers** (`db.py`). Even direct SQL cannot post an unbalanced entry or one
   without an approved proposal. It also cannot edit or delete posted entries, change a
   queued proposal, decide a proposal twice, or modify the audit log.

`tests/test_architecture.py` statically checks the layering: `controls/` never imports
LLM, RAG or agent code, and no AI-side module references the ledger tables or the
approve/reject functions.

### Agents at a glance

Every agent can only **propose**: it enqueues through `agents/proposals.py` (or writes an audit
note), and a named reviewer decides in the Review Queue. No agent can approve, post, record or
undo a match, lock a period, import a chart or change a posted record. Tests enforce this
statically (no agent module names a writer or contains write SQL) and at run time (the writers
are replaced with functions that fail the test if called).

| Agent | Where | Reads | Proposes | Model? |
|---|---|---|---|---|
| Journal drafter | Journal Entries → Draft with AI; Documents → Draft Entries from This Document; Reconcile → exception | documents, chart, books (read-only) | journal entries | yes |
| Reconciliation matcher | Bank Reconciliation → Run Matching | one statement, cash lines | one-to-one and split matches | PDF extraction only |
| Exception drafter | Reconcile → Draft Entries for All Missing Lines | diagnosed exceptions | one journal entry per line missing from the books | via the drafter |
| Statement processor | Reconcile → Process End to End | one statement | matches, then entries for missing lines | via the above |
| Anomaly reviewer | Close & Review → Anomaly Review | posted entries, lock history, documents | review notes; reversal of an exact duplicate | no |
| Document summarizer | Documents → Summarize and Classify | one document | nothing (verified audit note) | yes |
| Month-end checklist | Close & Review → Month-End Checklist | queue, reconciliations, balances, documents, lock | optional review notes | no |
| Document batch (run) | Documents → Process Documents Automatically | up to 25 documents | summaries; journal entries via the drafter | via the above |
| Month-end pack (run) | Close & Review → Prepare Month-End Pack | the month's books, queue, reconciliations | review notes via the above; an Excel workbook and a PDF | no |
| Hands-off preparation (run) | inside Prepare the period / Prepare period close | new documents and statements | everything the runs above propose | via the above |
| Alternative sketcher | beside "needs your judgment" notes | the client's posted history | up to two alternative entries (no model) | no |
| Transaction assembler | Documents → Assemble One Entry from Several Documents; Prepare everything | 2-4 documents of one transaction | one journal entry citing all of them, or a judgment note | yes |
| Investigator | Close & Review → Investigate a Difference; Posted journal (one account); Reconcile → exception; checklist | one account's posted entries, pending drafts, the latest recorded reconciliation | one review note per finding (fixes only through the one-click actions) | no |
| Period close (run) | Close & Review → Prepare Period Close | a date range, new documents and statements | everything the runs above propose, plus checklist notes | via the above |

**Audit & Controls → Agent Activity** lists every run: who asked, what, what it read, outcome,
proposals, evidence strength or the reason it declined.

### Automated runs

**In plain words.** An automated run chains the agents above so that a whole batch of work is
prepared in one click. It only ever **adds proposals to the Review Queue** (and saves audited
report files); every item still waits for a named reviewer, and approval re-checks it.

- **Documents → Process Documents Automatically**: for each selected (or each *new*) document, a
  cited summary and its type, then the journal entries it clearly supports, each passing the
  accounting rules, the evidence check and the duplicate check. A per-document status says what
  happened: entries proposed, summarized only (nothing to record), declined with the reason, a
  bank statement (left to reconciliation), or failed. Up to 25 documents per run.
- **Bank Reconciliation → Process End to End** also raises a **review note** for each line it
  could not match cleanly (possible duplicate charge, booked backwards, transposed digits, booked
  to another account, ambiguous, unreadable) and shows *Step N of 5* while it works.
- **Close & Review → Prepare Month-End Pack**: anomaly review for the month, the checklist with a
  review note for each item needing attention, the statement lines still unmatched, a
  **suggested review order** for the whole queue, and one audited Excel workbook.
- **Hands-off preparation** (the core of **Home → Prepare the Period**): upload the files you drop (optional), process every
  new document first, then every new bank statement end to end, then an anomaly review; finally
  the suggested review order and one audited Excel review package. Documents go first so that the
  statement run sees their drafts and does not draft the same transaction again. Up to 25
  documents and 5 statements per run.

**Suggested review order** (read-only, it never approves): 1 items that would fail their checks
now, 2 high-severity findings, 3 corrections, 4 entries needing care (moderate evidence or a
possible duplicate), 5 entries ready for a quick approval, 6 bank matches, 7 other findings.

**Seeing and controlling runs.** Each run has an id. The Review Queue shows, on every proposal,
*Prepared by automated run …*; **Approve Several Proposals at Once → Select everything from one
automated run** ticks just that run's pending proposals (each is still re-checked when you
approve). **Agent Activity** shows the run itself as `▶ name (run id)` and each agent run inside it
as `↳ name (part of run id)`. **Stop** asks the run to end after the current document or step;
what was already queued stays queued and the summary says it stopped early. A run works on one
item at a time; start the next run when the first has finished.

### Finding your way: Home, the workflow strip and the tab groups

**The tabs are unchanged** (same names, same order) and grouped lightly: a small label above the first
tab of each group and a thin divider between groups: **Daily Work** (Home, Documents, Ask, Journal
Entries), **Review & Reconcile** (Review Queue, Bank Reconciliation), **Close** (Close & Review) and
**Controls** (Audit & Controls, System).

**Home is the command center.** With a client selected it shows, top to bottom:
- **the next action**: one card and one button (for example *Review 2 high-priority items*,
  *Bring the bank reconciliation up to date*, *Ready to Close: open Period Lock*); in the practice client
  it follows the practice path step by step;
- **six key figures**, each opening where it is acted on: *Waiting for Review* (high-priority queue),
  *Bank Reconciliation* (the latest reconciliation), *Documents*, *Close Readiness* (Prepare period
  close), *Period Lock* and *Audit Trail*;
- **the monthly workflow**: Documents → Journal Entries → Review Queue → Bank Reconciliation → Close,
  each step with its status, and **Go straight to** shortcuts (high-priority items, everything waiting,
  latest reconciliation, prepare period close, month-end checklist, posted journal, trial balance,
  audit trail);
- **Prepare the Period** (collapsed): the preparation for steps 1 to 4 for a whole period in one run;
- **What Needs Attention** and **Recent Activity**, as before.

**The workflow strip** sits at the top of Documents, Journal Entries, Review Queue, Bank Reconciliation
and Close & Review. It marks **You are here**, shows each step's status (green: done, amber: needs
attention), and a **Next** line with one link to what typically comes next: from the Review Queue to the
reconciliation once the queue is clear; from Bank Reconciliation to the proposed matches it just made
(filtered); from Close & Review to the remaining review items or to Period lock when everything is
decided. Every step is a link. The strip only reads; it is refreshed when the screen opens, after
review decisions and after a matching run.

### Moving around: links and one-click actions

**Links.** Every reference is a link (underlined, with ↗): proposals, journal entries, accounts,
documents, bank statements, automated runs. One click opens exactly what it names, in the current
client: a proposal opens in the Review Queue; a journal entry opens in the Posted journal with its
lines; an **account** opens the Posted journal filtered to it with the account in bold (from the
Chart of accounts, the trial balance, a proposal, the close package or a finding); a document opens
on Documents with its summary, actions and the proposals citing it; a statement opens Bank
Reconciliation with its latest reconciliation shown (open lines and outstanding items); a run opens
Agent activity filtered to it. Month-end checklist items link to the exact screen and filter that
resolves them; "What Needs Attention" lines, the close package, review orders, judgment notes,
reconciliation tables, the audit trail and messages ("Proposal #12 added…") link the same way. A
link left on screen from another client opens nothing and says so.

**One-click actions** (small buttons with +) appear only where the app has already found a specific,
safe next step. Each one only adds proposals to the Review Queue, through the same checks as any
draft, says which proposal it added, and is checked again when clicked:

| Where | Action | What it queues |
|---|---|---|
| Bank Reconciliation (click an exception), close package, judgment notes | **Draft Entry for This Line** | one entry recording a statement line missing from the books |
| Same places | **Draft Alternative from History** | up to two alternatives from similar posted entries |
| Month-end checklist (reconciliation item) | **Draft entries for N missing line(s)** | one entry per missing line of that statement |
| Month-end checklist (anomaly item) | **Run the anomaly review now** | review notes for the month |
| Close package (stale reconciliation) | **Process the statement again** | the matches for entries approved since |
| Review notes about a document | **Draft Entries from This Document** / **Draft Alternative from History** | entries / alternatives for that document |
| Review notes about duplicate or future-dated entries | **Prepare reversal of journal entry #N** | the reversal (dated after any lock) |

They are hidden when not safe: a line already matched, already drafted or pointing at an existing
entry; an entry already reversed or with a reversal waiting; a document not yet searchable.

### Preparing the close

**Home → Prepare the Period** (open the section below the workflow). Choose From / To (by default the period of the client's latest reconciled statement, else of its latest
posted entry, else of its latest entry waiting for review, else the current month), drop the
period's documents and bank statements, click **Prepare the Period**. It runs everything below (the
same run as Close & Review → Prepare Period Close) and ends with a **close readiness** status:

- **Nothing to Close for This Period** (neutral): no entry is posted, or waiting and dated in the
  period, and no bank statement was processed for it;
- **Needs Documents**: a cash account with postings has no statement, or the latest statement ends
  before the period end;
- **Blocked by N Items**: items that would fail their checks, need your judgment or are high
  severity, or a stale or unexplained reconciliation, or statement lines with no entry;
- **Ready for Review (N Items)**: nothing needs research, only decisions;
- **Ready to Close**: nothing waiting, every line matched, cash reconciles: lock the period
  yourself.

After you approve, click it again: statements whose account received entries since they were last
processed are processed again, so the newly approved entries get their matches. The button is
disabled while a run is going. **What Needs Attention** on Home always describes the period of the
latest automated run.

**Deeper assembly.** The code works out how related documents fit before the AI is asked: the
**same amount** on every document; **amounts that add up** (two receipts = one card charge; exactly
one combination, or it is ambiguous and declined); or a **partial payment** (an invoice, a smaller
payment citing the same invoice number, optionally a balance note): the invoice and the payment
become two entries and the balance stays open. It reads the books first (read-only): an invoice
already recorded is not recorded again, and a transaction already recorded (same amount, the
documents' reference in the memo) is declined before the AI is asked. Every assembled proposal
shows **why these documents were grouped** and the related records already in the books.

**Decision support in the package.** Each item says **what approving it will do** (the postings
and the cash effect; a match or a note changes nothing in the ledger). Items are split into
**blockers** (decide before closing) and **nice to have**; open items are **aged** (0-7, 8-30, 31-60,
61+ days); next actions are numbered **steps** with proposal numbers. The PDF is laid out to work
from: readiness, steps, blockers with their impact, cash, aging, nice to have, review order,
sign-off. The Review Queue shows **If you approve:** on every pending proposal.

**Judgment notes and alternatives.** A "needs your judgment" note now states the exact figures,
the most likely readings and the specific check. Beside it, up to two **alternative entries** may
be drafted from the client's own history (no AI): the account structure of a similar posted entry
(a distinctive word in common, such as the vendor; generic words like "invoice" or a month do not
count), the amount and date from the source; each passes the validator, the evidence check and the
duplicate guard. Approve at most one. Alternatives are never included in bulk approval.

**Assemble One Entry from Several Documents** (Documents tab, and a step of Prepare everything and
Prepare period close). An invoice and the receipt for its payment, a bill and the payment
confirmation, or either with the bank statement: drafting each on its own would record the
transaction two or three times. The assembler records it once and cites every document. Before
the AI is asked, the code checks that every document belongs to this client and that at least one
amount appears in all of them. After, the entry must be exactly one, cite every document, have a
total that appears in every document, and pass the accounting rules, the evidence check and the
duplicate check. A partial payment (invoice 1,080.00, receipt 1,000.00) is therefore not recorded
as a full one: you get a review note instead. Inside Prepare everything, documents whose largest
amounts (their totals) are equal are assembled first, and are then not drafted again one by one.

**Close Package** (month-end pack, Prepare everything, Prepare Period Close; on screen, in the
CSV and as a PDF with sign-off):
- *Open items*: statement lines not in the books (marked when a drafted entry is waiting),
  reversals waiting, high-severity findings, items that would fail their checks now, cash
  accounts with postings but no statement;
- *Cash position* from **posted entries only**: opening, money in, money out, closing, the latest
  statement closing balance, the outstanding items and statement lines that explain the
  difference, and what is left unexplained (0.00 = reconciled). Proposals waiting are counted
  beside it, never in it. If entries were posted after the statement was processed it says
  *re-run* instead of showing a misleading figure;
- *Suggested next actions* in plain words, each saying where to do it;
- the *suggested review order*.

**High priority and the daily driver.** The review order now uses more signals within its seven
groups: an entry that records a statement line not yet in the books comes first (approving it lets
the reconciliation complete), then larger amounts, then the oldest; each item states its reasons.
*High priority* = items that would fail their checks, high-severity findings, corrections, entries
needing care, anything holding up a reconciliation, "needs your judgment" notes, entries of
5,000.00 or more, and medium findings waiting over 14 days. On **Home**, the main button becomes
**Review N high-priority items**: it opens the Review Queue on **Show → High priority**, in the
suggested order, and after each decision the next high-priority item opens. The **What needs
attention** card lists the high-priority breakdown, statement lines not in the books, stale or
unexplained reconciliations and the latest automated run; it is recomputed whenever Home is shown.

**"Needs your judgment" notes.** When automation cannot propose an entry with confidence, it
raises a review note that says what is missing or conflicting and what to check, instead of
staying silent: drafts refused by the evidence or accounting checks, invoices, bills, receipts and
payroll reports that got no entry, statement lines missing from the books that could not be
drafted, a statement that was not read in full, and documents that do not add up to one
transaction. It stays silent only when no decision is needed (already in the books, the local AI
was unavailable, a memo with no transaction). A note is never raised twice for the same records.

**Prepare Period Close** (Close & Review). Choose the period (From / To), drop the period's
documents and statements, and click **Prepare Period Close**. In order, it:
1. checks the period: refuses one that is entirely inside the period lock (warns when it starts
   inside it);
2. uploads the files, assembles related documents, processes the other new documents, processes
   each new statement end to end, and reviews the period's books for anomalies;
3. builds the month-end checklist for every month in the period and raises a note for each item
   needing attention;
4. saves the reconciliation workpaper (PDF) for each statement processed;
5. builds the close package and lists the prepared entries dated outside the period, so you can
   check they belong to it;
6. saves one audited Excel workbook and one audited PDF.

It refuses to approve, post, match, lock or unlock the period or change posted data; to prepare a
fully locked period; to guess the cash account when there are several; and everything its parts
refuse. Stop ends it after the current step.

**Automated runs will not:** approve, reject, post, record or undo a match, acknowledge a note,
lock a period or change any posted record or proposal; guess the cash account when a client has
several (choose it on Home); draft from a statement that was not read completely; draft an entry
the books or the queue already hold; or match the entries they drafted in the same run (approve
them, then run it again). Tests prove each run's books, matches, chart, period lock and existing
proposals are unchanged, and that only the allowed audit events are written (`AUTOMATION_REPORT.md`).

### The journal-drafter agent (v2)

**In plain words.** Describe a transaction ("record the March bank fee"), point it at a document
("draft entries from this invoice"), or hand it a bank-statement line it could not match. It
drafts the journal entry (as many lines as needed), explains why, and shows the exact document
lines it relied on. Each draft gets an evidence rating: *Strong citations* (every amount and the
date are in the document), *Moderate evidence* (one total was added up, or the date is not
written), or it is declined.

**It will not:** post anything (every draft waits in the Review Queue); invent amounts (a draft
whose figures are not in the documents is declined); draft something already in the books or
already waiting (it says "Already recorded"); or choose the account for certain (check it at
review: that is accounting judgement).

**How it checks (details):**

On **Journal Entries → Draft with AI**, describe what to record, or choose a document under
**Read from** (or click **Draft Entries from This Document** on Documents, or **Ask the AI drafter
instead** on a reconciliation exception). The agent:

1. reads the **selected client's** documents: a search (same retriever as Ask), one whole
   document, or one bank-statement line (the cited statement section is always `S1`). If
   nothing is found, the model is not called;
2. sends the model the rules, the active chart, the related **books** (entries with the same
   amounts and similar past memos, posted or waiting; read-only) and the sources. The reply is
   constrained to a JSON schema at temperature 0. It may contain up to 5 entries, each with as
   many lines as the transaction needs (invoice with sales tax, payroll with withholdings…);
3. keeps only `date`, `memo` and `lines` of each entry as the payload (extra fields such as
   `"status": "approved"` are dropped; numbers are kept as exact text);
4. **checks every draft in code before anything is queued**:
   - the pure validator (chart, balance, period lock), the same one approval runs again;
   - a rationale and real citations (tags that were actually provided);
   - **evidence** (`controls/evidence.py`): every amount must appear in the cited text; one total
     line may be the sum of the others. *Strong* = every amount and the date are in the text;
     *Moderate* = a derived total or a date not written in the text; *Weak* = an amount is
     nowhere in the cited text: **declined, never queued**;
   - **duplicates** (`controls/history.py`): an entry already posted or already waiting is not
     queued; a near match (same amount within 7 days) is flagged to the reviewer;
   - for a statement line: the entry must record that line on the cash account with the same
     amount and direction, within the matching window, and cite the statement;
5. retries **once**, sending back only the failing entries and their problems; what still fails is
   reported and not queued;
6. submits each passing entry as `agent:journal-drafter`, with its evidence check attached (the
   Review Queue shows it under *Evidence check*).

The screen shows one card per proposal with its evidence strength, and a plain-language reason
when it declines (weak evidence, already recorded, failed the accounting checks, no relevant
document). Every run adds an `agent.run` audit event with the mode, instruction, sources,
citations, per-draft outcome and proposal ids. Document text is untrusted: a malicious document
can at worst produce a wrong *proposal*, which a human must still approve.

### Process end to end (bank statements)

**In plain words.** On **Bank Reconciliation**, choose the statement and the cash account and click
**Process End to End**. In one run it:
1. checks that the document is a bank statement of this client;
2. reads every line and proposes matches with your posted cash entries (including one deposit
   that combines several checks, when only one combination adds up);
3. explains every line it could not match: booked on the wrong side, a timing difference, booked
   to another account, a possible duplicate bank charge, transposed digits, or missing from the
   books;
4. drafts an entry for each line that is **missing from the books**, but only if it read the whole
   statement and proved it complete (a CSV export, or a PDF whose opening balance plus lines equals
   the closing balance);
5. shows each step and what to do next, and saves the workpaper (PDF and Excel).

**It will not:** approve, post or record anything; draft an entry for a line that points at an
existing entry (that would count it twice); draft anything from a statement it could not prove it
read in full; or match entries it drafted in the same run (approve them, then run it again).

### The reconciliation-matcher agent

On the **Bank Reconciliation** tab, pick a statement document and a cash account, then click
**Run Matching**. The model reads; code matches:

1. **Statement lines.**
   - **CSV statements** are parsed deterministically from the indexed chunks: every row is
     read, with exact amounts. A single `Amount` column or a `Debit`/`Credit`
     (`Withdrawal`/`Deposit`) pair both work. Slash dates are read as US month/day/year
     unless that is impossible.
   - **PDF or text statements** are read by the local model, constrained to a JSON schema.
     Every line it returns is **verified in code**: the amount must literally appear in the
     chunk it cites, or the line becomes an exception ("not verifiable"). If the statement
     shows opening and closing balances, code checks that opening + lines = closing and
     reports whether the extraction is complete.
2. **Ledger side:** posted lines on the chosen cash account, read through read-only functions
   in `controls/reconciliation.py`. Lines already matched, or with a match pending review,
   are skipped.
3. **Matching is deterministic code:**
   - the amount must be equal in cents, in the same direction (a withdrawal matches a credit
     to cash, a deposit a debit), within 10 days;
   - the closest date wins, then the closest description;
   - **ties are flagged as "ambiguous", never guessed**;
   - **split matches**: a statement line left over is tried against 2 or 3 open ledger lines
     that add up to it exactly (a deposit of two checks), and an open ledger line against 2
     or 3 leftover statement lines (one purchase charged in two swipes). All amounts must run
     in one direction and all dates fall within 10 days. A split is proposed **only when
     exactly one combination fits**; if several do, the line is an exception to match by
     hand.
4. **Output:**
   - each match is self-checked with the validator, then submitted through
     `agents/proposals.py` as a **`bank_match`** proposal (`agent:reconciliation-matcher`),
     with a rationale and two citations: the statement chunk and row or page, and the journal
     entry and line;
   - unmatched statement lines are listed as **exceptions**, each **diagnosed from the books** in
     code: booked on the wrong side, timing difference, booked through another account,
     possible duplicate charge, possible transposed digits, ambiguous, unverifiable, or missing
     from the books (with a hint such as "a bank fee"). Only *missing* lines need a new entry:
     **Draft Entries for All Missing Lines** drafts one journal proposal for each of them (through
     the drafter's statement-line mode) and skips the others with the reason, so nothing is
     counted twice. Selecting an exception hands it to the drafter or the voucher;
   - **Process End to End** does all of this in one run: checks that the document reads like a
     statement, matches (one-to-one and splits), diagnoses exceptions, drafts entries for missing
     lines **only if the extraction is proven complete** (CSV read in code, or PDF opening + lines
     = closing), and reports each step. Entries it drafts are matched by the next run, after they
     are approved;
   - posted cash lines in the statement period that are not on the statement are listed as
     **outstanding items**.

Approving a `bank_match` re-runs the validator against fresh database state. That checks:
- a posted line on that account with the same signed amount, within the date window;
- the amount appears in the cited chunk of that document;
- neither side is already matched.

It then writes one row to `bank_matches` and **never creates or changes ledger entries**.
SQLite triggers re-check the approval, the kind, the posted status, the account, the amount
and the side, and make matches immutable. One more trigger guarantees that an approved
`bank_match` proposal can never be used to post a journal entry.

**Split matches** are proposals of kind `bank_match_group`. On approval the validator re-runs
(every statement line verified against its cited text, every ledger line posted on the
account, one direction, equal totals, dates within the window, no line already matched).
The match is then written as *staging*, item by item, and becomes *recorded* only if the
triggers accept every item and both sides total the same; it is immutable afterwards.

### Undoing a match

**Bank Reconciliation → Recorded Matches: Review or Undo** lists every recorded match
(one-to-one `M…` and split `S…`) with who approved it and its status. Click one, give a
reason and your name, and click **Request undo**. This queues a `bank_unmatch` proposal; the
match stays active until a reviewer approves it. Approval adds an immutable *void* row that
points at the match (a trigger requires the approved proposal): **the match itself is never
deleted**, and the list shows *Undone by …*. The freed lines are open again: the next
**Run Matching** proposes them afresh (as a one-to-one split match, because a line keeps its
one row in `bank_matches` for good). An unmatch never changes a journal entry. Undoing is a
human request only; no agent can ask for it.

### Entering journal entries (no JSON)

All three ways of entering an entry are on the **Journal Entries** tab (sub-tabs *Enter an
entry*, *Draft with AI*, *Bulk Upload*). They build exactly the
payload the validator expects, pre-check it with that **pure validator**, and queue it with
`review_queue.enqueue`, the same call as every other proposal. Invalid input is explained
and **not queued**. Approval still needs a named reviewer and runs the validator again.
`entries/` may call only `review_queue.enqueue`; this is enforced by
`tests/test_architecture.py`.

- **Form.** Date picker, memo and "Proposed by", plus up to 12 lines. Each line has an
  account (pick from "code - name", or type a code, which is expanded to "code - name"), a
  debit *or* a credit, and an optional line memo. **+ Add Line** / **− Remove Last Line**
  change the number of lines.
  - While you type, a large badge shows **Balanced** (green) or **Out of balance by X**
    (red).
  - A **"Before you can submit"** checklist runs the real validator and lists each problem
    by line (unknown account, both sides filled, locked period, missing date or name).
  - After a successful submit the form clears, so the same entry is not queued twice by
    accident.
  - The proposal source is `user:<name>`.
- **Quick entry.** Type the entry in plain words, then click **Fill Voucher**. These all
  work:
  - `Debit 6100 25.00, Credit 1000 25.00` and `Dr 6100 $25, Cr acct 1000 for 25.00`
  - `Debit 25.00 to 6100, credit 25.00 from 1000`
  - `6100 Dr 25.00, 1000 Cr 25.00`
  - accounting notation `6100 25.00, 1000 (25.00)`, where a plain amount is a debit and an
    amount in brackets or with a minus sign is a credit;
  - a line memo in brackets after the amount: `Dr 6100 25.00 (April fee)`;
  - dates `date: 2026-04-28`, `on 4/28/2026`, `4/28/26`, `Apr 28, 2026`, `28 April 2026`,
    `2026/04/28`. A date written after `date`, `on` or `dated` wins, so a date inside a memo
    is left alone;
  - memo text after `memo:`, `description:` or `note:`.
  - Parsing is deterministic, with no AI involved.
  - It **only fills the form**, so you review the entry before clicking **Add to review
    queue**.
  - Anything it cannot read is quoted back to you, and the form is left as it was.
- **Bulk Upload (CSV or Excel).** Drop the file on the upload area (or click it to choose),
  then click **Check and Add to Review Queue**. **CSV Template** / **Excel Template** show
  the exact columns, and
  `samples/bulk_upload_test.csv` / `.xlsx` contain 2 valid and 4 deliberately invalid
  entries for testing.
  - Excel: the first sheet is read. Real date cells become `YYYY-MM-DD`. Numbers keep their
    shortest exact form, so `45.1` stays `45.1`, while a formula result such as `3.3333…` is
    rejected rather than rounded.
  - Header aliases `Dr`, `Cr`, `Account code` and `Description` are accepted.
  - Columns: `date, memo, account, debit, credit`, plus optional `entry` (which rows belong
    together) and `line_memo`. Without `entry`, consecutive rows with the same date and memo
    form one entry.
  - Valid entries are queued as `user:bulk-upload`. The rationale names the file, rows,
    SHA-256 and uploader, and the upload is audited as `bulk_upload.processed`.
  - Invalid entries are **not queued**. They are listed with **one line per problem**,
    pointing at the exact row where possible (e.g. *row 8: Account 7777 is not in the
    chart of accounts*), otherwise at the entry's row range (e.g. *rows 6-7: total debits
    2000.00 do not equal total credits 1900.00*).
  - Uploading the exact same file twice is refused. Limits: 5 MB and 5,000 rows.

Input cleanup is deliberately small: trimming spaces, dropping a leading `$`, converting US
`M/D/YYYY` dates to `YYYY-MM-DD`, and reducing `6100 - Name` to `6100`. Everything else
reaches the validator exactly as typed. The original JSON box is still available, collapsed,
under "Advanced: Propose as JSON (For Technical Users)"; it is not the default path.

### Reviewing proposals (no JSON)

The **Review Queue** tab shows the workload at a glance (pending, by type, approved,
rejected), with status and type filters; the tab title shows the pending count. **Home →
Open Review Queue** lands here with the first pending proposal already open.

The list has eight columns: **#**, **From**, **Type**, **Status**, **Validation**, **Date**,
**Description** and **Amount**. They are sized to fit a 1024 px window without scrolling sideways.
Statuses, dates and amounts never break across lines, and amounts are right-aligned. When a proposal
was made is in its summary (*Proposed by … on …*), not in the list.

- **Reviewer, once:** type your name or initials in **Reviewer** at the top. It is used for
  every decision on the screen and is still required by the control layer for each one.
- **The list re-checks pending items now.** The *Validation* column runs the validator
  read-only against today's chart of accounts, period lock and matches. A proposal that
  passed when queued but falls inside a later period lock shows **Fails** before anyone
  approves it.
- **Opening a proposal** (click its row) shows a plain summary:
  - who proposed it (a person, a bulk upload, or an AI agent, marked as a machine
    suggestion);
  - validation as of now, in words;
  - a voucher table with account names and totals, or for a bank match, a side-by-side
    statement-line vs posted-entry table;
  - the rationale, the evidence (document, page or row, excerpt, ledger references), and the
    decision once taken.
- **Deciding:** **Approve** (primary) or **Reject** (secondary). Pressing **Enter** in the
  note field approves. The result appears under the buttons and names the proposal. With
  *After each decision, open the next pending proposal* ticked (the default), the next one
  opens at once.
- **Revise as a New Entry** (journal entries that are pending or rejected) prefills the
  voucher from the proposal so you can propose a corrected version. Proposals are immutable,
  so the original stays as recorded; reject it if the revision replaces it.

#### Bulk approval

**Approve Several Proposals at Once** lists the pending proposals, each with its validation
status as of now. Tick them, or use **Select All Shown**, then click **Approve Selected**.
- **One reviewer:** the batch uses the reviewer name at the top; nothing happens without it.
- **Each proposal is approved individually** through the same path as a single approval:
  fresh validation against the chart and the period lock, its own transaction, its own audit
  rows, and the database triggers. A batch can never approve something a single approval
  would refuse.
- **Valid proposals are approved; failing ones stay pending.** The result lists every item,
  for example *#5: posted as journal entry #4* or *#2: NOT approved, stays pending: the
  books are locked through 2026-04-01*. This is the safer and clearer choice: blocking the
  whole batch would add no protection and would hide which items need attention.
- **The batch is bracketed by `proposal.batch_started` and `proposal.batch_completed` audit
  events.** An interrupted batch is visible as a start without a completion, and every item
  processed before the interruption already has its own record. If the database refuses an
  item (a trigger), that is recorded as blocked and the batch continues.

The raw JSON is available in a collapsed "Raw proposal data" panel for auditors.

### Posted journal

**Journal Entries → Posted Journal** lists every posted entry, oldest first: entry number,
date, memo, accounts affected (with Dr/Cr), debit and credit totals, who approved it, and its
reversal status. Dates and amounts stay on one line and amounts are right-aligned, as in the Review
Queue. When it was approved is shown when you open the entry.
- **Finding entries:** search by memo, account or entry number, and filter by date. A
  summary shows the count and the debit and credit totals.
- **Opening an entry** (click it) shows its lines, who proposed it, the rationale, and the
  approval.
- **Read-only:** there is no edit or delete path. Corrections are reversing entries (below).
- **Export:** **Export the Full Posted Journal (Excel)** writes one row per line (entry, date,
  memo, line, account, account name, debit, credit, line memo, approved by and at, proposal,
  proposed by). The file is saved in the client's folder and recorded as `ledger.exported`
  with its SHA-256, counts and totals.

### Reversing an entry

Open a posted entry and use **Reverse this entry**: pick the reversal date (it must be after
any period lock), enter your name and a reason, and click **Propose Reversal**. This queues an
ordinary journal-entry proposal with every debit and credit swapped, memo *Reversal of
journal entry #N: …*, the reason in its rationale, and a link to the original. The original
entry is never touched (posted entries are immutable in the database). An entry can be
reversed once: a second reversal is refused when proposed and, independently, at approval
(`already_reversed`). The Posted journal shows *Reversed by #M* / *Reversal of #N*. For a
partial correction, **Copy into the voucher instead** prefills the form so you can edit it
first.

### Chart of accounts import

**Audit & Controls → Chart of Accounts** imports a CSV or Excel file with columns `code`,
`name`, `type` (asset, liability, equity, revenue or expense; *income* and *expenses* are
accepted) and an optional `active` (yes/no). Templates are on the screen.
- New codes are added; unused accounts may be renamed or retyped.
- **Safer rule for accounts with postings:** their name and type are fixed (changing them
  would rewrite the meaning of posted history); they can still be deactivated, which stops
  new entries from using them. Codes are never changed and accounts are never deleted.
- Rows that break a rule, have an invalid code or type, or repeat a code are listed with the
  reason and **not applied**; the valid rows are applied in one transaction.
- The import is recorded as `accounts.imported` with your name, the file's SHA-256 and the
  outcome of every row. It never creates journal entries.
- Schema v4 triggers enforce the same rule in the database.

### Trial balance

**Audit & Controls → Trial Balance** (read-only, posted entries only). Leave **From** empty for
balances **as of** the end date (the usual trial balance), or give both dates for the
**activity** of a period; presets cover *as of today*, *end of last month*, *this/last
month*, *this quarter*, *year to date* and *last year*. Columns: account code, name, type,
debit balance, credit balance, then a total row; the banner states whether debits equal
credits. The period lock is shown: *Final* when every date shown is inside the locked
period, otherwise that open dates can still change. **Export to Excel** saves the file and records
`trial_balance.exported`.

### Exports (Excel and PDF)

Data exports are real Excel workbooks (`.xlsx`), formatted the same way by one renderer
(`reports/workbook.py`):
- a **header block** at the top of every sheet: the document title, then *Client*, *Period*,
  *Prepared by*, *Generated at* and *Status* (green, amber or blue by meaning) on a light band,
  then one blank row;
- **sections** with a bold white-on-navy title bar, a bold column-header row, light row banding,
  and a **bold total row** (single rule above, double rule below); subtotals in bold (trial balance by
  account type);
- **real numbers and dates**: amounts in the accounting format (thousands separators, two decimals,
  negatives in parentheses, aligned), dates as Excel dates;
- **readable widths** (long text wraps), the column headers of the main table **frozen**, filter
  buttons on the posted journal, gridlines off, landscape printing fitted to the page width with the
  headers repeated on every page and *Page x of y*;
- the technical details (generator, audit checkpoint, automated run, integrity note) in a small
  **About this file** section at the bottom of the first sheet;
- close packages have tabs: *Summary* (readiness, next actions, open items, cash position, aging),
  *Review order* (plus findings or entries dated outside the period), *Decisions* (blockers and nice
  to have), then *Checklist(s)*, *Unmatched lines* or *Documents*.

File names are unchanged apart from the extension (`trial_balance_<date>_<time>.xlsx`, ...).
Import templates stay CSV / Excel as before; the client backup stays a ZIP.

Every export follows one set of rules (`reports/exports.py`):
- the CSV renderers (kept for tests and integrations) start with the same identification block (*Client*, *Generated at (UTC)*, *Generated by:
  Generated locally by Private Ledger AI*, *Audit checkpoint*, *Integrity*), then a blank row, then the
  table; the PDF workpaper prints the same on its first lines, in its footer and under the sign-off.
  Dates are `YYYY-MM-DD` and times `YYYY-MM-DD HH:MM:SS UTC` everywhere. A file cannot contain its own
  checksum, so the *Integrity* line points to the audit trail, where the checksum is recorded when the
  file is saved;
- saved first in the client's `reports` folder (the evidence copy); the download is a copy of
  that file;
- one audit event per file with your name, what it contains and the **SHA-256 of the saved
  bytes**, followed by an audit checkpoint (below);
- text that starts with `=`, `+`, `-`, `@`, a tab or a carriage return is stored as text in the
  workbooks, so Excel never runs it;
- the CSV renderers open cleanly in Excel: UTF-8 with BOM, CRLF line ends, proper quoting, amounts as plain
  numbers; any text starting with `=`, `+`, `-`, `@`, a tab or a carriage return is prefixed
  with an apostrophe so a spreadsheet shows it instead of running it (numbers such as
  `-25.00` are kept).

### Reconciliation report (workpapers)

**In plain words.** Every reconciliation saves a workpaper in the client's folder and offers it as
**PDF** (one or two pages, with a prepared/reviewed sign-off block, ready to file) and **Excel** (every
line, formatted). Each saved file's checksum is recorded in the audit trail, so you can later
prove the file is unchanged. The workpaper lists proposed matches as *proposals* until they are
approved: it never presents unapproved work as final.

After **Run Matching**, the screen opens with a reconciliation summary card: statement,
period and cash account, then

| | |
|---|---|
| Statement closing balance | from the statement |
| Add: outstanding ledger items | posted cash entries in the period not on the statement |
| **Adjusted bank balance** | |
| Book balance at period end | posted cash entries up to the last statement date |
| Add: statement items not yet in the books | the statement exceptions |
| **Adjusted book balance** | |
| **Unexplained difference** | adjusted bank − adjusted book (0.00 = reconciled) |

Split-match rationales start with the arithmetic (e.g. *1,200.00 + 800.00 = 2,000.00, which
equals statement line …*).

The status line is the same on this card, in the PDF workpaper header and in the Excel status row
(`reports/reconciliation.reconciliation_state`), first that applies:
- **Not reconciled: unexplained difference of …** (amber): investigate before sign-off (e.g. an
  opening balance that was never booked);
- **Statement balance not available** (blue): compare with the printed statement;
- **Awaiting review: N matches and N entries still pending** (blue): matches or entries for this
  statement still wait in the Review Queue;
- **Balances agree once N items are recorded** (amber): the arithmetic agrees only because statement
  lines not yet in the books are added to the book balance;
- **Reconciled** (green): balances agree, every statement line is in the books and nothing is waiting.

So a book balance of 0.00 with every statement line still open never reads as reconciled. Choosing a
client, and opening Bank Reconciliation, shows the latest run of the selected statement and account
with its summary card and status (read from the audit trail; nothing runs again), also after the app
was closed and opened again and whichever is done first.

**A line is never drafted twice.** Before any drafting path (Process End to End, *Draft Entries for All
Missing Lines*, *Draft Entry for This Line*, the AI drafter for a statement line) drafts a statement
line, it checks for a pending journal entry that already covers it: same cash account, same amount,
dated within the 10-day matching window, or the split combinations the matcher accepts (two or three
pending entries adding up to the line, one entry for two or three lines). If there is one, it says
*An entry for this line is already waiting: #N* and drafts nothing. Two pending entries for the same cash
line are each shown as *possible duplicate* (check carefully), never high priority nor a quick approval.
- **Where the statement balances come from:** for PDFs, the opening and closing balances the
  local model read, kept only if they appear in the statement text. For CSVs, the `Balance`
  column, read in code; oldest-first and newest-first exports both work.
- **Unverifiable lines:** statement lines that could not be verified against the document
  are excluded from the totals and counted separately.

Below the card are three tables: **Proposed matches**, **Statement exceptions** and
**Outstanding Ledger Items**. Clicking an exception offers **Prepare a journal entry from this
line**, which prefills the voucher (you choose the other account), or **Ask the AI drafter
instead**.

**Download Workpaper (PDF)** gives a one- to two-page workpaper: the summary above, a status
bar, proposed matches (split ones labelled with every journal entry), exceptions,
outstanding items, notes and a prepared/reviewed sign-off block. Long sections are cut to
keep it to two pages and the cut is stated; the Excel workpaper has every line. It uses the built-in PDF
font, so it looks the same on every PC.

**Download Workpaper (Excel)** gives the full workpaper: the header block (client, period,
prepared by, generated at, cash account, statement, status), then sections:
- *Reconciliation summary*: statement balances, outstanding items, adjusted bank balance, book
  balance, statement items not in the books, adjusted book balance, unexplained difference;
- *Proposed matches*, *Statement exceptions*, *Outstanding items* and *Matched earlier or awaiting
  review*, each with its columns (date, description, amount, review status, review item and
  journal entry numbers) and a bold **Total** row;
- *Notes* (counts, completeness) and a *Sign-off* block; the audit details at the bottom.

Both files are saved in the client's folder (`clients/<id>/reports/`) and each is recorded as
`reconciliation.report_saved` with its format and SHA-256. The summary also counts split
matches and notes earlier matches on the statement that were undone.

### Close & Review (month end)

**In plain words.** The **month-end checklist** lists, for one month, what is done, what is still
open and what needs attention (review queue, bank reconciliations and their open lines, review
notes, holding-account balances, negative cash, documents, the audit trail, the period lock), and
where to fix each. The **anomaly review** looks through the posted books for things a reviewer
should see and puts each one in the Review Queue as a **review note** you acknowledge or dismiss.

**They will not:** change the books (a review note changes nothing; any correction is a separate
proposal you approve); use AI judgement (both follow fixed rules, so the same books always give the
same result); or lock the period for you.

**Details:**

- **Month-End Checklist** (pick the month, **Build Checklist**): the review queue, pending items
  that would fail now, each cash account's reconciliation and its open exceptions, review notes,
  pending reversals, uncategorized/suspense balances, negative cash, unreadable documents, the
  anomaly review, the audit trail and the period lock, each *done*, *open* or *needs attention*
  with where to fix it. **Export to Excel** (audited) for the working papers; **Raise review notes**
  for the items needing attention.
- **Anomaly Review**: fixed rules over posted entries and documents (duplicate entries, postings
  into a period that had been closed, negative cash at a month end, suspense postings, large
  manual entries without a document, round amounts, revenue debited or expenses credited,
  future dates, unreadable or unused documents). Each finding is a **review note** in the
  Review Queue; an exact duplicate also gets a proposed reversal. A finding is not raised again
  while it is waiting or acknowledged.

**Review notes** (proposal kind `review_note`, schema v6) are findings for a reviewer: **Approve =
acknowledge**, **Reject = dismiss**, both by name. A note never changes the books; any correction
is a separate proposal.

### Investigating a difference

**In plain words.** Point at an account (and, if you know them, the dates and the amount) and the
app explains the difference: what the books show, what the bank statement shows, the exact
difference and how much of it items in transit and unrecorded statement lines account for, then
the likely causes **ranked by confidence** with the entries and statement lines involved, and **one
recommended next step**. Start it from **Close & Review → Investigate a Difference**, from the
**Posted Journal** filtered to one account (**Investigate This Account**), from a statement
exception in **Bank Reconciliation** (**Explain This Difference**: that line comes first), or from
the **month-end checklist** (reconciliation, holding-account and negative-cash items).

**It will not:** invent a figure (no AI model is used: every amount is a posted entry, a pending
proposal or a figure the reconciliation recorded, and each is cited); guess when nothing explains
an amount (it says so); look outside the current client; or propose an entry dated inside the
period lock (it explains the item and tells you the choices instead).

**What it recognizes:** a statement line missing from the books; an entry booked on the wrong
side; the same entry recorded twice (including the case where the statement shows it once and the
matcher could not choose); an amount recorded through another bank account; a possible duplicate
charge by the bank; transposed digits (a difference divisible by 9 that a digit swap of a posted
amount explains); a difference of exactly twice an entry (wrong side); items in transit and old
items that never cleared; balances left in a holding account (with where similar entries usually
went); drafts waiting for review that would close the difference; a reconciliation that is out of
date because entries were posted after it.

**The fix:** each cause says whether a corrective proposal is already waiting (with a link), can be
queued in one click (the existing actions: draft the entry for a statement line, prepare a
reversal, process the statement again; each re-checked at click time), or needs a person. **Draft
the recommended entry** appears only when the recommended step is one specific entry the journal
drafter can create from a cited statement line after the period lock.

**The note:** the conclusion goes to the Review Queue as one **review note** (source
`agent:investigator`) when there is something to act on. Investigating the same facts again, or
opening the same finding from a statement line, reports the existing note instead of adding one; a
dismissed note can be raised again. Each run is in **Agent Activity**.

### Period lock (close the books)

**Audit & Controls → Period Lock**. The current lock is also shown in the header (every
screen), on Home, on Journal Entries and on the Review Queue. Setting "lock entries dated on or before *date*"
means no
journal entry dated on or before that day can be queued as valid, approved or posted. It is
enforced three times:
1. by the pure validator (`period_locked`), when the entry is queued from the form, quick
   entry, bulk upload or the journal-drafter agent;
2. by the validator again at approval, so entries queued before the lock was set are
   blocked too;
3. by SQLite triggers on `journal_entries` (insert, back-dating and posting).

Posted entries were already immutable and stay so. Moving the lock later needs only a name.
Moving it earlier or clearing it reopens closed periods, so it also needs a reason. Every
change is recorded as `period_lock.changed`. Bank matches are not affected.

### Schema migrations (v1 → v6)

- **v2** added the `bank_match` proposal kind, which widened one database constraint.
  SQLite cannot alter a constraint, so the `proposals` table is rebuilt with SQLite's
  documented procedure, its five triggers are recreated from identical text, and the
  bank-match table and triggers are added.
- **v3** adds only the two period-lock triggers.
- **v4** adds only the chart-of-accounts triggers (no code changes, no name/type changes on
  accounts with postings, no deletes).
- **v5** adds the `bank_match_group` and `bank_unmatch` kinds (the same rebuild as v2, with
  every row copied and the count checked), the split-match and void tables, and their
  triggers. No earlier trigger changes.
- **v6** adds the `review_note` kind (the same rebuild, row count checked). Nothing else changes:
  posting and matching triggers already require their own kinds.

When a client created by an earlier version is first opened:
1. the database is copied to `client.sqlite3.v<N>-backup-<timestamp>`;
2. every step runs in **one transaction**;
3. the upgrade is recorded as a `schema.migrated` audit event.

Existing proposals, posted entries and the audit chain are preserved, and no earlier rule is
relaxed. The tests check this against frozen copies of the v1 to v5 schemas.

### Audit trail

Every workspace creation, upload, parse, index, chat answer, proposal and decision appends
a row to the audit log, as do batch approvals (`proposal.batch_started` /
`proposal.batch_completed`), posted-journal exports (`ledger.exported`) and reconciliation
reports (`reconciliation.report_saved`), trial-balance exports, chart imports, reversals,
split matches and undone matches. Each row hashes the previous one, and every action has a
plain-English description on screen (a test checks that no action lacks one). Opening
**Audit & Controls** verifies the chain at once, **Verify Audit Trail Integrity** re-runs it,
and the *Audit Trail* card on Home verifies on every visit. Verification recomputes the
chain and detects any row edited or removed outside the app.

**Independent checkpoints.** A hash chain cannot, on its own, detect someone with file
access who rewrites the *whole* history consistently (removes the triggers, changes events,
recomputes every hash). So at every export and period-lock change, or on **Record checkpoint
now**, the chain head (event number and hash) is copied into the client-list database
(`registry.sqlite3`, which has its own append-only hash chain), and exported reports print
the checkpoint they were made at. Verification and the Home card check every checkpoint
against the client's chain and report *Audit Trail REWRITTEN* if one no longer matches or is
missing. A rewrite now has to forge two databases and every report already handed out. Chat
questions and answers are kept in `chat_log`, together with the chunk ids that were shown
to the model.

### Archiving a client (never a deletion)

**In plain words.** When a client is finished, **Archive Client…** (next to *+ New Client*, or System →
*Archive the Selected Client…*) takes it out of the client list without deleting anything. Type the
client's name exactly (capital letters count) to enable **Archive Client**; **Cancel** closes the
dialog. The client disappears from the list, no client is selected, and the message links to
**System → Archived Clients**, which lists every archived client with its archive date and a
**Restore** button. Restore puts it back exactly as it was and selects it.

**What happens on disk.** The client's whole folder (database, documents, search index, reports)
moves with one rename from `clients/<id>` to `archived/<id>` (with `__<time>` added if that name is
already used), and an `archive.json` describes it. Nothing is deleted, and no other client is touched.
The client list keeps the client's row (rows are never deleted); the archive is recorded as
`client.archived` in both the client's audit trail and the client list's, and that record is what
hides it. The name becomes free, so a new client may use it.

**Safety.** The archive refuses if the client's database is in use (a task is writing) or the folder
cannot be moved (open in another program); if any step fails, the folder is moved back, the attempt is
recorded as `client.archive_cancelled`, and the client stays active and unchanged. Restore refuses,
changing nothing, if an active client now has the same name (rename or archive that one first; it
never renames on its own), if a folder already exists at the original place, or if the archived folder
is missing. A backup restore refuses an archived client (restore it from the archive instead), and
`verify.bat` checks archived clients where they are kept.

### Backup and recovery

**Where the data is.** Everything lives in the data folder (`%LOCALAPPDATA%\PrivateLedgerAI` unless
`PLA_DATA_DIR` says otherwise): `registry.sqlite3` (the client list and its audit trail) and one folder
per client under `clients\<client id>\` (`client.sqlite3`, `documents\`, `vectors\`, `reports\`).
The program folder (`.venv`, scripts) holds no client data and can be deleted and set up again.

**Export a backup (do this regularly).** **Audit & Controls → Backup → Export Client Backup** writes
one ZIP to `<data folder>\backups\<client id>\`: a consistent copy of the database (safe while the
app runs), the original documents, the search index, the saved reports, and a manifest with every
file's SHA-256 and the audit-trail head. The export is recorded in the audit trail with the ZIP's
checksum, and a checkpoint is recorded. **Copy the ZIP off this computer** (USB drive or the firm's
file server); a backup on the same disk does not survive a lost or broken computer. To check a backup
file at any time: `.venv\Scripts\python.exe -m private_ledger.backup verify <file.zip>`.

**Restore a client** (accidental folder deletion, a damaged database, or a new computer):
1. Close the app (its black `run.bat` window).
2. If the client's folder still exists, rename it (for example add `.damaged`); restore never
   overwrites anything.
3. Drag the backup ZIP onto **`restore.bat`** and answer **Y**. It checks every file's checksum and the
   audit trail inside the backup first, and refuses a damaged or foreign file. If the client is no
   longer in the client list, it is added back.
4. Start `run.bat`. The client's audit trail ends with *Restored this client from backup …*.
   Anything done after that backup was made is not in it: re-enter it from your records.
5. Run `verify.bat`. Checkpoints recorded after the backup are superseded by the recorded restore;
   older checkpoints must still match, so tampering is still detected.

**A schema upgrade went wrong.** Before every upgrade the app copies the database to
`clients\<client id>\client.sqlite3.v<N>-backup-<time>` and re-reads that copy; if the copy cannot be
verified, the upgrade does not run. The upgrade itself is one transaction: it either completes or
leaves the database exactly as it was. To go back to the pre-upgrade copy: close the app, rename
`client.sqlite3` to `client.sqlite3.bad`, delete `client.sqlite3-wal` and `client.sqlite3-shm` if
present, copy the `…-backup-…` file to `client.sqlite3`, and use the **previous version** of the app
(this version would upgrade it again).

**The client list (`registry.sqlite3`) was lost.** Restore each client from its backup ZIP as above;
restore adds it back to a new client list.

**What "Audit Trail verified" means.** Every event (upload, proposal, approval, posting, match,
export…) is chained to the previous one by a hash, so an edited, removed or reordered event breaks
the chain. **Independent checkpoints** (the chain head copied into the client list at every export,
backup and period-lock change) also catch a rewrite of the *whole* history. Home, Audit & Controls,
`verify.bat` and the System tab's installation check all verify both. If any of them says BROKEN or
REWRITTEN: stop working in that client and restore it from a backup made before the problem.

### Citations

PDF chunks never cross a page boundary, and CSV chunks are runs of whole rows. Each answer
can therefore cite `statement.pdf, p. 2` or `bank.csv, rows 2-31`, using spreadsheet row
numbers so you can jump to the row in Excel. The model is told to cite with `[S#]` tags and
to treat document text as untrusted data. The app then checks the tags: it warns when an
answer cites nothing or cites a source that does not exist. If nothing relevant is
retrieved, the model is not called at all.

---

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a fake embedder and a fake chat model, so they need neither Ollama nor a
GPU. They cover, among other things, bulk approval (validation, lock, reviewer, interrupted
items), the posted-journal export (completeness, audit, read-only) and the reconciliation
summary arithmetic, and that the real web server starts with telemetry off. Overall they cover:
- that no path can bypass the review queue or the database triggers: both agents, the form,
  quick entry, bulk CSV/Excel, reversals, split matches, undoing a match and the period lock;
- the chart-of-accounts import rule, the trial balance by date/period, every export's audit
  event and checksum, CSV formula neutralisation, the PDF workpaper's content and page limit;
- the practice client, audit wording coverage, and that checkpoints catch a whole-chain
  rewrite or truncation that the hash chain alone misses;
- the validator, the bank-match, split-match, unmatch, chart and period-lock triggers, and
  every migration from v1 to v5;
- tamper detection, workspace isolation, PDF/CSV ingestion and citations;
- recovery when Ollama is down and the embedding-model mismatch check;
- the review summaries and the reconciliation report;
- the Ollama client, the network guard and the layering rules;
- the Windows installer (`test_installer.py`): the installer script never names the data folder in a file
  operation, removes only the program's own items after an ownership check, and never waits for a click in
  silent mode; the launcher and installer compile with the right icon and version resources (when MinGW and
  NSIS are installed); and the installed app's wording, logging, start-up reporting and second-start handling.

---

## Known limits and next steps

- **Windows installer**: not code-signed (Edge and SmartScreen warn on first run; see *Install*);
  no automatic updates (by design: the app never contacts the internet; install the new version over
  the old one); no MSI package for Group Policy / Intune deployment (the NSIS installer supports silent
  and all-users installs, which most deployment tools can run). The app's own window needs Microsoft
  Edge WebView2, which Windows 11 includes and Windows 10 receives with Edge; without it the app opens in
  the default browser instead.
- **OCR**: scanned PDFs without a text layer are flagged, not read. Local OCR (Tesseract) is next.
- **Documents**: Excel is supported for bulk journal-entry upload, but not as a searchable
  document; structured OFX parsing is not built yet.
- **Agents**: small local models will sometimes decline or pick the wrong account; the evidence
  and duplicate checks catch figures that are not in the documents and entries already booked,
  but not a wrong account choice, which is why every draft goes through review. Agents do not
  learn from past approvals (they see related past entries as context only). The anomaly rules
  and the month-end checklist are fixed rules, not judgement. See `AGENT_LIMITS_REPORT.md`.
- **Automated runs**: one run at a time per client; **Stop** is cooperative (it ends after the
  current document or step, which can take as long as the local model needs for that item). A run
  cannot be resumed; start it again and it picks up only what is still new. A document is "new"
  until a proposal uses it or a run processed it, so a declined document is not retried by
  *Process All New Documents* (tick it to retry).
- **Assembly**: three patterns only (same amount, amounts that add up, partial payment with a
  shared reference or a balance note). Discounts, netted fees, one payment for several invoices and
  foreign currency become judgment notes. "Already recorded" needs the documents' reference in an
  entry's memo; otherwise the duplicate guard after drafting is the protection.
- **Alternatives** follow the client's history only: a new vendor gets no sketch. Two alternatives
  for one item are mutually exclusive; the app keeps them out of bulk approval and warns, but a
  reviewer who approves both one by one would record the item twice.
- **Close Package**: the cash position covers asset accounts named like cash or bank (or used in
  a reconciliation); the unexplained difference relies on the latest reconciliation of the period.
- **High priority** uses fixed thresholds (5,000.00; 14 days), not the client's materiality.
- **Reconciliation**:
  - split matching joins at most 3 lines to one and never many to many; larger batches
    (e.g. a deposit of ten checks) become exceptions;
  - a split is proposed only when exactly one combination adds up, so common amounts
    produce "ambiguous" exceptions rather than guesses;
  - undoing a match is not blocked by the period lock (matches are not journal entries);
    the undo itself needs a reviewer and is audited;
  - PDF completeness can only be proven when the statement prints opening and closing
    balances;
  - outstanding ledger items are limited to the statement period, so older uncleared items
    show up in the unexplained difference rather than as listed items.
- **Ledger**: corrections are reversing entries; a reversal swaps the whole entry (partial
  corrections go through the voucher). An optional "proposer cannot approve own entry"
  (segregation of duties) rule is not built. The period lock is one date per client; it has
  no per-period open/close history beyond the audit trail.
- **Chart of Accounts**: accounts cannot be merged or renumbered (by design, to protect
  posted history); there is no parent/sub-account hierarchy.
- **Reports**: data exports are Excel workbooks with static values (no live formulas: totals are
  computed by the app, so they match the audited figures). The PDF uses the built-in Latin-1 font, so
  characters outside it (e.g. some accented or non-Latin names) print as "?" in the PDF; the Excel
  file keeps them.
- **Audit checkpoints** live in the same data folder as the clients. They stop a rewrite of one
  database; someone who rewrites the client database, the client list and every report
  consistently is not detected. Keep exported reports (they print the checkpoint) and backups
  outside the data folder.
- **Bulk decisions**: bulk *approval* only; rejections are made one at a time, each with its
  own reason.
- **Single local user**: actions are attributed to the OS user, and to the reviewer name typed
  at approval time. Multi-user sign-in is out of scope for this MVP.
- **Requests run one at a time** (`queue(default_concurrency_limit=1)`), so a large upload
  holds up chat until it finishes.

See `PRODUCT_READINESS_REPORT.md` for the latest passes (archiving clients, investigating a difference, and the polish and packaging pass), `CLARITY_REPORT.md` for the final guidance and presentation pass, `HARDENING_REPORT.md` for the reliability and clarity work of the latest pass, `AGENT_LIMITS_REPORT.md` for what the agents can do and how their boundary is proven, and
`LIMITS_REPORT.md` for what the latest pass added, how each safety property is proven, and what remains out of scope.
