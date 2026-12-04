# Private Ledger AI (MVP)

A privacy-first desktop assistant for CPAs and bookkeepers. Everything runs on your
computer: **Ollama** runs the models, **Chroma** stores the vectors and **SQLite** holds
the structured data. Client documents never leave the machine.

This first vertical slice lets you:

1. create and switch between **isolated client workspaces**;
2. upload **PDF, CSV, TXT/MD and OFX/QFX** files into the selected client;
3. index them locally (Ollama embeddings and a per-client Chroma store);
4. ask questions over that client's documents, with **citations** to file and page or row;
5. use a **human review queue** that is wired to a deterministic double-entry validator and
   an immutable ledger (no AI agents submit to it yet);
6. view a **hash-chained audit trail** and verify it.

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
  controls/                  DETERMINISTIC LAYER (never imports llm/rag/agents)
    validation.py            pure double-entry validator
    review_queue.py          enqueue / approve / reject (approve re-validates + posts atomically)
    ledger.py                chart of accounts, private post function, trial balance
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
GPU. They cover the validator, the database triggers, tamper detection, workspace
isolation, PDF/CSV ingestion and citations, recovery when Ollama is down, the
embedding-model mismatch check, the Ollama client, the network guard and the layering
rules.

---

## Known limits and next steps

- **OCR**: scanned PDFs without a text layer are flagged, not read. Local OCR (Tesseract) is next.
- **Excel (.xlsx)** and structured OFX parsing are not supported yet.
- **Agents**: none ship yet. `agents/proposals.py` is where a categorization or
  reconciliation agent plugs in. It can only queue proposals.
- **Ledger**: corrections need reversing entries (posted entries are immutable). Period
  locks, chart-of-accounts import and an optional "proposer cannot approve own entry"
  (segregation of duties) rule are planned.
- **Single local user**: actions are attributed to the OS user, and to the reviewer name typed
  at approval time. Multi-user sign-in is out of scope for this MVP.
- **Requests run one at a time** (`queue(default_concurrency_limit=1)`), so a large upload
  holds up chat until it finishes.
