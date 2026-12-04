# Private Ledger AI (MVP)

A privacy-first desktop assistant for CPAs and bookkeepers. Everything runs on your
computer: **Ollama** runs the models, **Chroma** stores the vectors and **SQLite** holds
the structured data. Client documents never leave the machine.

This first vertical slice lets you:

1. create and switch between **isolated client workspaces**;
2. upload **PDF, CSV, TXT/MD and OFX/QFX** files into the selected client;
3. index them locally (Ollama embeddings and a per-client Chroma store);
4. ask questions over that client's documents, with **citations** to file and page or row;
5. ask the **journal-drafter agent** to propose a journal entry from the client's documents,
   with a rationale and citations;
6. run the **reconciliation-matcher agent** to match a bank statement against the posted
   lines of a cash account, with exceptions and outstanding items listed and a
   **downloadable reconciliation report (CSV)**;
7. enter journal entries **without JSON**: a voucher-style form with a live balance check, a
   plain-English quick-entry box, or a **bulk upload from CSV or Excel**;
8. use a **human review queue**, the only path to the ledger and to recorded bank matches.
   Every proposal is shown as a plain voucher or match summary. The queue is backed by
   deterministic validators, an immutable ledger and a **period lock**;
9. view a **hash-chained audit trail** and verify it.

It runs fully offline once the models have been pulled.

---

## Setup (Windows 10/11)

You need, once:

| What | Where | Notes |
|---|---|---|
| **Python 3.12, 64-bit** (3.10–3.13 also work) | python.org → Downloads → Windows | During install tick **"Add python.exe to PATH"** |
| **Ollama for Windows** | ollama.com/download | Runs in the system tray; listens on 127.0.0.1 only |
| ~8 GB free RAM (16 GB better) and ~6 GB disk | | For the default models |

Internet is needed **only during setup** (Python packages and models). After that, the
app runs fully offline.

1. **Unzip** `private-ledger-ai.zip` somewhere you keep programs, for example
   `C:\PrivateLedgerAI`. Client data is *not* stored here: it goes to
   `%LOCALAPPDATA%\PrivateLedgerAI`.
2. **Get the models.** Open *Command Prompt* and run these two commands once (about 5 GB):

   ```bat
   ollama pull llama3.1:8b
   ```
   ```bat
   ollama pull nomic-embed-text
   ```
3. **Install the app.** Double-click **`setup.bat`** in the unzipped folder. It:
   - finds 64-bit Python (3.12 is preferred);
   - creates a private `.venv` and installs the components;
   - checks that they import;
   - tells you whether Ollama and the two models are present.

   It is safe to run again at any time.
4. **Start the app.** Double-click **`run.bat`**. Your browser opens at
   http://127.0.0.1:7860. Keep the black window open while you work; close it to stop the
   app.

### First-run checklist

Do these once, in order, to confirm everything works end to end:

- [ ] **System tab:** Ollama shows *reachable* and both models show *installed*;
  *Offline network guard: ON*. The header chips are green.
- [ ] **Create a workspace:** type a client name (e.g. *Test Client*) and click **Create
  workspace**.
- [ ] **Documents tab:** upload a bank statement PDF or CSV. Its status becomes
  **indexed**.
- [ ] **Ask tab:** ask *"What was the ending balance?"*. The answer cites `[S1]`, and the
  source shows below it.
- [ ] **Review queue tab → New journal entry:** type
  `Debit 6100 25.00, Credit 1000 25.00, memo: Test fee, date: 2026-04-28` in **Quick
  entry**, click **Fill form from text**, enter your initials in **Proposed by** (the badge
  turns green), then click **Add to review queue**.
- [ ] **Review it:** the proposal appears in the queue with a plain summary. Enter your
  initials as reviewer and click **Approve**. The trial balance shows 25.00 on 6100 and 1000.
- [ ] **Bulk upload:** click **Upload journal entries (CSV or Excel)** and choose
  `samples\bulk_upload_test.csv` (or the `.xlsx`). Expect 2 entries queued and 4 rejected,
  each rejection listed with its row and reason.
- [ ] **Bank reconciliation tab:** pick the statement and account 1000, then click **Run
  matching**. Matches appear as proposals in the review queue, exceptions and outstanding
  items are listed, and **Download reconciliation report** gives a CSV.
- [ ] **Audit trail tab:** click **Verify integrity**. Expect *"Audit chain intact"*.

The test client can stay; create a fresh workspace for real work.

### Troubleshooting (Windows)

| Symptom | Fix |
|---|---|
| `setup.bat` says Python was not found | Install 64-bit Python 3.12 from python.org with "Add python.exe to PATH" ticked, then re-run `setup.bat`. |
| `setup.bat` fails while installing | Usually no internet or a company proxy during setup. Fix that and re-run (safe to repeat). |
| Chip says **Ollama not running** | Start *Ollama* from the Start menu (tray icon), then click **Check again** on the System tab. |
| Chip says **models missing** | Run the two `ollama pull` commands above. |
| `run.bat` says the port is in use | The app is already open in another window: use that browser tab. Or run `set PLA_PORT=7861` then `run.bat` in the same Command Prompt. |
| Browser did not open | Open http://127.0.0.1:7860 yourself. |
| An upload says "already uploaded" | That exact file was processed before; nothing was queued twice. |
| "Books are locked through …" | A period lock is set (Review queue → Period lock). Use a later date, or have someone move the lock with a reason. |
| Windows Defender SmartScreen warns about the `.bat` files | They are plain text: right-click → Edit to read them, then **More info → Run anyway**. |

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
  Gradio analytics, Chroma telemetry and the Hugging Face hub (`private_ledger/privacy.py`).
  The UI uses system fonts only, so it makes no Google Fonts requests.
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
  services.py, ui/           Gradio app (light/dark toggle), wiring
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
  "current client" state.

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

### The journal-drafter agent

On the **Review queue** tab, describe what to record (e.g. *"Record the March bank service
fee from the statement"*) and click **Draft proposal**. The agent:

1. retrieves the most relevant chunks of the **selected client's** documents with the same
   retriever as the Ask tab. If nothing is found, the model is not called;
2. sends the model the rules, the client's active chart of accounts, the sources tagged
   `[S1]`, `[S2]`… and your task. The reply is constrained to a JSON schema using Ollama
   structured outputs, at temperature 0 (Ollama 0.5+; older versions fall back to plain
   JSON mode);
3. keeps only `date`, `memo` and `lines` from the reply as the proposal payload. This is the
   validator's exact format, so extra fields such as `"status": "approved"` are dropped.
   Numbers the model writes as JSON numbers are kept as their exact text (`25.10` becomes
   `"25.10"`), so no float is ever created and the validator's rules apply unchanged;
4. requires a rationale and at least one citation. Citations must be tags that were actually
   provided, and each is stored with the chunk id, document, page or rows, and an excerpt.
   Otherwise it declines;
5. self-checks with the same pure validator (read-only). On failure it retries once with the
   error codes, then declines instead of queuing an entry that can never be approved;
6. submits through `agents/proposals.py` as `agent:journal-drafter`. The proposal is
   `pending` and is approved exactly like any other: by a named reviewer, after the
   validator runs again, with the database triggers as the final check.

Every run, whether it proposed, declined or failed, adds an `agent.run` audit event recording
who triggered it, the instruction, the sources shown, the citations used and the model.
Document text is treated as untrusted: a malicious document can at worst produce a wrong
*proposal*, which a human must still approve.

### The reconciliation-matcher agent

On the **Bank reconciliation** tab, pick a statement document and a cash account, then click
**Run matching**. The model reads; code matches:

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
   - **ties are flagged as "ambiguous", never guessed**.
4. **Output:**
   - each match is self-checked with the validator, then submitted through
     `agents/proposals.py` as a **`bank_match`** proposal (`agent:reconciliation-matcher`),
     with a rationale and two citations: the statement chunk and row or page, and the journal
     entry and line;
   - unmatched statement lines are listed as **exceptions**. Selecting one copies it into the
     journal-drafter, so a missing entry also goes through review;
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

### Entering journal entries (no JSON)

All three ways of entering an entry are on the **Review queue** tab. They build exactly the
payload the validator expects, pre-check it with that **pure validator**, and queue it with
`review_queue.enqueue`, the same call as every other proposal. Invalid input is explained
and **not queued**. Approval still needs a named reviewer and runs the validator again.
`entries/` may call only `review_queue.enqueue`; this is enforced by
`tests/test_architecture.py`.

- **Form.** Date picker, memo and "Proposed by", plus up to 12 lines. Each line has an
  account (pick from "code - name", or type a code, which is expanded to "code - name"), a
  debit *or* a credit, and an optional line memo. **+ Add line** / **− Remove last line**
  change the number of lines.
  - While you type, a large badge shows **Balanced** (green) or **Out of balance by X**
    (red).
  - A **"Before you can submit"** checklist runs the real validator and lists each problem
    by line (unknown account, both sides filled, locked period, missing date or name).
  - After a successful submit the form clears, so the same entry is not queued twice by
    accident.
  - The proposal source is `user:<name>`.
- **Quick entry.** Type, for example,
  `Debit 6100 25.00, Credit 1000 25.00, memo: Monthly service fee, date: 2026-04-28`, then
  click **Fill form from text**.
  - `Dr`/`Cr`, `$`, thousands separators, US dates and `(line memo)` after an amount all work.
  - Parsing is deterministic, with no AI involved.
  - It **only fills the form**, so you review the entry before clicking **Add to review
    queue**.
  - Anything it cannot read is quoted back to you, and the form is left as it was.
- **Bulk upload (CSV or Excel).** Click **Upload journal entries (CSV or Excel)**.
  **Download CSV template** / **Download Excel template** show the exact columns, and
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
under "Advanced: propose from JSON"; it is not the default path.

### Reviewing proposals (no JSON)

Selecting a proposal ID shows a plain summary:
- who proposed it (a person, a bulk upload, or an AI agent, marked as a machine suggestion);
- whether it passes validation, in words;
- for a journal entry, a voucher table with account names and debit/credit totals;
- for a bank match, a side-by-side table of the **statement line and the ledger line**, plus
  the note that approving creates no journal entry;
- the **rationale**, the **evidence** (document, page or row, excerpt, and ledger
  references), and the decision once taken.

The raw JSON is available in a collapsed "Raw proposal data" panel for auditors.

### Reconciliation report

After **Run matching**, **Download reconciliation report** gives a CSV that opens in Excel.
It holds:
- client, run time (UTC), statement, cash account, outcome, completeness, and book balance;
- the matches, with each proposal's status at export time;
- the statement exceptions;
- the outstanding ledger items;
- statement lines matched earlier or awaiting review.

The same file is saved in the client's folder (`clients/<id>/reports/`) and recorded as
`reconciliation.report_saved` with its SHA-256. Text that would run as a spreadsheet
formula is neutralised.

### Period lock (close the books)

Review queue tab → **Period lock**. Setting "lock entries on or before *date*" means no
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

### Schema migrations (v1 → v2 → v3)

- **v2** added the `bank_match` proposal kind, which widened one database constraint.
  SQLite cannot alter a constraint, so the `proposals` table is rebuilt with SQLite's
  documented procedure, its five triggers are recreated from identical text, and the
  bank-match table and triggers are added.
- **v3** adds only the two period-lock triggers.

When a client created by an earlier version is first opened:
1. the database is copied to `client.sqlite3.v<N>-backup-<timestamp>`;
2. every step runs in **one transaction**;
3. the upgrade is recorded as a `schema.migrated` audit event.

Existing proposals, posted entries and the audit chain are preserved, and no earlier rule is
relaxed. `tests/test_migration.py` checks this against frozen copies of the v1 and v2
schemas.

### Audit trail

Every workspace creation, upload, parse, index, chat answer, proposal and decision appends
a row to the audit log. Each row hashes the previous one. **Verify integrity** on the Audit tab
recomputes the chain and detects any row edited or removed outside the app. Chat
questions and answers are kept in `chat_log`, together with the chunk ids that were shown
to the model.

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
GPU. They cover:
- that no path can bypass the review queue or the database triggers: both agents, the form,
  quick entry, bulk CSV/Excel and the period lock;
- the validator, the bank-match and period-lock triggers, and the v1 → v3 and v2 → v3
  migrations;
- tamper detection, workspace isolation, PDF/CSV ingestion and citations;
- recovery when Ollama is down and the embedding-model mismatch check;
- the review summaries and the reconciliation report;
- the Ollama client, the network guard and the layering rules.

---

## Known limits and next steps

- **OCR**: scanned PDFs without a text layer are flagged, not read. Local OCR (Tesseract) is next.
- **Documents**: Excel is supported for bulk journal-entry upload, but not as a searchable
  document; structured OFX parsing is not built yet.
- **Agents**: one agent (journal-drafter) drafts one entry per request. Batch drafting
  (e.g. every line of a statement), duplicate detection against already-posted entries and
  learning from past approvals are not built yet. Small local models will sometimes decline
  or pick the wrong account, which is why every draft goes through review.
- **Reconciliation**:
  - matching is one-to-one: one statement line to one ledger line, so batched deposits and
    split payments become exceptions;
  - a recorded match cannot be undone yet (matches are immutable); an "unmatch" proposal
    kind is the planned fix;
  - PDF completeness can only be proven when the statement prints opening and closing
    balances.
- **Ledger**: corrections need reversing entries (posted entries are immutable). A
  chart-of-accounts import and an optional "proposer cannot approve own entry" (segregation
  of duties) rule are planned. The period lock is one date per client; it has no per-period
  open/close history beyond the audit trail.
- **Reports**: the reconciliation report is CSV only (no PDF).
- **Single local user**: actions are attributed to the OS user, and to the reviewer name typed
  at approval time. Multi-user sign-in is out of scope for this MVP.
- **Requests run one at a time** (`queue(default_concurrency_limit=1)`), so a large upload
  holds up chat until it finishes.
