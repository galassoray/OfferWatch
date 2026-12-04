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
   lines of a cash account, with exceptions and outstanding items listed;
7. enter journal entries **without JSON**: a voucher-style form, a plain-English quick-entry
   box, or a **bulk CSV upload**;
8. use a **human review queue**, the only path to the ledger and to recorded bank matches,
   backed by deterministic validators and an immutable ledger;
9. view a **hash-chained audit trail** and verify it.

It runs fully offline once the models have been pulled.

---

## Setup (Windows 10/11)

You need:

- **Python 3.10 to 3.13, 64-bit** (3.11 or 3.12 recommended) from python.org. Tick *"Add python.exe to PATH"* during install.
- **Ollama for Windows** from ollama.com.
- About **8 GB of free RAM** for the default chat model (16 GB recommended) and about 6 GB of disk for the models.

1. Install Ollama, then pull the two models. This is a one-time step and the only one that needs the internet:

   ```bat
   ollama pull llama3.1:8b
   ollama pull nomic-embed-text
   ```

2. In this folder, run:

   ```bat
   setup.bat
   ```

   This creates `.venv` and installs the Python dependencies.

3. Start the app:

   ```bat
   run.bat
   ```

   Your browser opens at http://127.0.0.1:7860. The UI is bound to this computer only.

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
  account (pick from the chart or type a code), a debit *or* a credit, and an optional line
  memo. **+ Add line** / **− Remove last line** change the number of lines, and a live total
  line shows whether the entry balances. The proposal source is `user:<name>`.
- **Quick entry.** Type, for example,
  `Debit 6100 25.00, Credit 1000 25.00, memo: Monthly service fee, date: 2026-04-28`, then
  click **Fill form from text**.
  - `Dr`/`Cr`, `$`, thousands separators, US dates and `(line memo)` after an amount all work.
  - Parsing is deterministic, with no AI involved.
  - It **only fills the form**, so you review the entry before clicking **Add to review
    queue**.
  - Anything it cannot read is quoted back to you, and the form is left as it was.
- **Bulk CSV.** Click **Upload journal entries (CSV)**; **Download example CSV template**
  shows the format.
  - Columns: `date, memo, account, debit, credit`, plus optional `entry` (which rows belong
    together) and `line_memo`. Without `entry`, consecutive rows with the same date and memo
    form one entry.
  - Valid entries are queued as `user:bulk-upload`. The rationale names the file, rows,
    SHA-256 and uploader, and the upload is audited as `bulk_upload.processed`.
  - Invalid entries are listed with their CSV row numbers and reasons, and are not queued.
  - Uploading the exact same file twice is refused. Limits: 5 MB and 5,000 rows.

Input cleanup is deliberately small: trimming spaces, dropping a leading `$`, converting US
`M/D/YYYY` dates to `YYYY-MM-DD`, and reducing `6100 - Name` to `6100`. Everything else
reaches the validator exactly as typed. The review form also shows each proposed entry as a
plain table (account, name, debit, credit, memo). The original JSON box is still available
under "Advanced".

### Schema v2 migration

Adding the `bank_match` proposal kind widened one database constraint. When a client
created by an earlier version is first opened:
1. the database is copied to `client.sqlite3.v1-backup-<timestamp>`;
2. in one transaction, the `proposals` table is rebuilt (SQLite's documented procedure) with
   its five triggers recreated from identical text, and the new table and triggers are added;
3. the migration is recorded as a `schema.migrated` audit event.

Existing proposals, posted entries and the audit chain are preserved, and every v1 rule is
still enforced. `tests/test_migration.py` checks this against a frozen copy of the v1 schema.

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
GPU. They cover both agents' and the form/quick-entry/bulk-CSV paths' inability to bypass the queue, the bank-match triggers, the v1 → v2
migration, the validator, the database triggers, tamper detection, workspace
isolation, PDF/CSV ingestion and citations, recovery when Ollama is down, the
embedding-model mismatch check, the Ollama client, the network guard and the layering
rules.

---

## Known limits and next steps

- **OCR**: scanned PDFs without a text layer are flagged, not read. Local OCR (Tesseract) is next.
- **Excel (.xlsx)** and structured OFX parsing are not supported yet.
- **Agents**: one agent (journal-drafter) drafts one entry per request. Batch drafting
  (e.g. every line of a statement), duplicate detection against already-posted entries and
  learning from past approvals are not built yet. Small local models will sometimes decline
  or pick the wrong account, which is why every draft goes through review.
- **Reconciliation**:
  - matching is one-to-one: one statement line to one ledger line, so batched deposits and
    split payments become exceptions;
  - a recorded match cannot be undone yet (matches are immutable); an "unmatch" proposal
    kind is the planned fix;
  - outstanding items are listed but not carried into a saved reconciliation report;
  - PDF completeness can only be proven when the statement prints opening and closing
    balances.
- **Ledger**: corrections need reversing entries (posted entries are immutable). Period
  locks, chart-of-accounts import and an optional "proposer cannot approve own entry"
  (segregation of duties) rule are planned.
- **Single local user**: actions are attributed to the OS user, and to the reviewer name typed
  at approval time. Multi-user sign-in is out of scope for this MVP.
- **Requests run one at a time** (`queue(default_concurrency_limit=1)`), so a large upload
  holds up chat until it finishes.
