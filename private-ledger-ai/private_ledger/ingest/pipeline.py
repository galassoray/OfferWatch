"""Upload -> store original -> parse -> chunk -> embed -> index, with an audit row per step.

States in ``documents.status``:
    received  original stored, not yet parsed
    parsed    chunks in SQLite; vectors missing (e.g. Ollama was down) -> retry later
    indexed   searchable
    failed    could not be parsed (reason in ``error``)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from private_ledger.config import Settings
from private_ledger.controls import audit
from private_ledger.db import transaction
from private_ledger.ingest.chunker import chunk_segments
from private_ledger.ingest.loaders import SUPPORTED, LoadError, kind_for, load
from private_ledger.llm.ollama import OllamaError
from private_ledger.rag.embedder import Embedder
from private_ledger.rag.vectorstore import ClientVectorStore
from private_ledger.workspaces import Workspace


MAX_SECTIONS = 3000          # searchable sections per document (about 3 MB of text)

@dataclass
class IngestResult:
    name: str
    status: str  # indexed | parsed | duplicate | failed | rejected
    message: str
    document_id: int | None = None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _safe_display_name(name: str) -> str:
    name = Path(name.replace("\\", "/")).name  # never trust a client-supplied path
    return "".join(ch for ch in name if ch.isprintable())[:200] or "upload"


def ingest_file(
    ws: Workspace,
    src: Path,
    original_name: str,
    *,
    settings: Settings,
    embedder: Embedder,
    store: ClientVectorStore,
    actor: str,
) -> IngestResult:
    name = _safe_display_name(original_name)
    kind = kind_for(name)
    if kind is None:
        return IngestResult(name, "rejected", f"unsupported type; allowed: {', '.join(sorted(SUPPORTED))}")
    size = src.stat().st_size
    if size == 0:
        return IngestResult(name, "rejected", "file is empty")
    if size > settings.max_upload_mb * 1024 * 1024:
        return IngestResult(name, "rejected", f"larger than {settings.max_upload_mb} MB")

    digest = _sha256(src)
    stored_name = f"{digest}{Path(name).suffix.lower()}"
    conn = ws.connect()
    try:
        existing = conn.execute("SELECT id, original_name, status FROM documents WHERE sha256 = ?", (digest,)).fetchone()
        if existing:
            return IngestResult(name, "duplicate",
                                f"identical file already uploaded as '{existing['original_name']}' ({existing['status']})",
                                existing["id"])

        # 1. Preserve the original, content-addressed and read-only (evidence copy).
        dest = ws.documents_dir / stored_name
        if not dest.exists():
            tmp = dest.with_suffix(dest.suffix + ".part")
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)
            os.chmod(dest, stat.S_IREAD)
        with transaction(conn):
            cur = conn.execute(
                "INSERT INTO documents (sha256, original_name, stored_name, kind, size_bytes, uploaded_at, uploaded_by, status) "
                "VALUES (?,?,?,?,?,?,?, 'received')",
                (digest, name, stored_name, kind, size, audit.utc_now(), actor),
            )
            doc_id = int(cur.lastrowid)
            audit.record(conn, actor, "document.uploaded", f"document:{doc_id}",
                         {"name": name, "sha256": digest, "bytes": size, "kind": kind})

        # 2. Parse + chunk.
        try:
            loaded = load(dest, kind, settings.chunk_size)
            chunks = chunk_segments(loaded.segments, settings.chunk_size, settings.chunk_overlap)
            if not chunks:
                raise LoadError("no text could be extracted" + (f" ({'; '.join(loaded.warnings)})" if loaded.warnings else ""))
            if len(chunks) > MAX_SECTIONS:
                raise LoadError(f"the document is too long ({len(chunks)} sections; the limit is {MAX_SECTIONS}). "
                                "Split it into smaller files (for example one statement per month) and upload those")
        except LoadError as exc:
            with transaction(conn):
                conn.execute("UPDATE documents SET status = 'failed', error = ? WHERE id = ?", (str(exc), doc_id))
                audit.record(conn, actor, "document.failed", f"document:{doc_id}", {"stage": "parse", "error": str(exc)})
            return IngestResult(name, "failed", str(exc), doc_id)

        with transaction(conn):
            conn.executemany(
                "INSERT INTO chunks (id, document_id, ordinal, locator, label, text) VALUES (?,?,?,?,?,?)",
                [(f"{digest[:16]}-{c.ordinal:05d}", doc_id, c.ordinal, json.dumps(c.locator), c.label, c.text)
                 for c in chunks],
            )
            conn.execute(
                "UPDATE documents SET status = 'parsed', units = ?, chunks = ?, warnings = ? WHERE id = ?",
                (loaded.units, len(chunks), "; ".join(loaded.warnings) or None, doc_id),
            )
            audit.record(conn, actor, "document.parsed", f"document:{doc_id}",
                         {"units": loaded.units, "chunks": len(chunks), "warnings": loaded.warnings})
    finally:
        conn.close()

    # 3. Embed + index (may fail if Ollama is down; document stays 'parsed' for retry).
    return _index_document(ws, doc_id, name, embedder=embedder, store=store, actor=actor)


def _index_document(ws: Workspace, doc_id: int, name: str, *, embedder: Embedder,
                    store: ClientVectorStore, actor: str) -> IngestResult:
    conn = ws.connect()
    try:
        rows = conn.execute("SELECT id, text FROM chunks WHERE document_id = ? ORDER BY ordinal", (doc_id,)).fetchall()
        try:
            vectors = embedder.embed_documents([r["text"] for r in rows])
            store.upsert([r["id"] for r in rows], vectors, [doc_id] * len(rows))
        except (OllamaError, RuntimeError) as exc:
            with transaction(conn):
                conn.execute("UPDATE documents SET error = ? WHERE id = ?", (f"indexing pending: {exc}", doc_id))
                audit.record(conn, actor, "document.index_deferred", f"document:{doc_id}", {"error": str(exc)})
            return IngestResult(name, "parsed", f"stored and parsed, but not yet searchable: {exc}", doc_id)
        with transaction(conn):
            conn.execute("UPDATE documents SET status = 'indexed', embed_model = ?, error = NULL WHERE id = ?",
                         (embedder.model_id, doc_id))
            audit.record(conn, actor, "document.indexed", f"document:{doc_id}",
                         {"chunks": len(rows), "embed_model": embedder.model_id})
        return IngestResult(name, "indexed", f"ready to search ({len(rows)} section{'s' if len(rows) != 1 else ''})", doc_id)
    finally:
        conn.close()


def index_pending(ws: Workspace, *, embedder: Embedder, store: ClientVectorStore, actor: str) -> list[IngestResult]:
    conn = ws.connect()
    try:
        pending = conn.execute("SELECT id, original_name FROM documents WHERE status = 'parsed' ORDER BY id").fetchall()
    finally:
        conn.close()
    return [_index_document(ws, r["id"], r["original_name"], embedder=embedder, store=store, actor=actor)
            for r in pending]


def rebuild_index(ws: Workspace, *, embedder: Embedder, store: ClientVectorStore, actor: str) -> list[IngestResult]:
    """Re-embed every parsed/indexed document (e.g. after changing the embedding model)."""
    store.embed_model = embedder.model_id
    store.reset()
    conn = ws.connect()
    try:
        with transaction(conn):
            conn.execute("UPDATE documents SET status = 'parsed' WHERE status = 'indexed'")
            audit.record(conn, actor, "index.rebuild_started", f"client:{ws.id}", {"embed_model": embedder.model_id})
    finally:
        conn.close()
    return index_pending(ws, embedder=embedder, store=store, actor=actor)


def list_documents(ws: Workspace) -> list[dict]:
    conn = ws.connect()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT id, original_name, kind, units, chunks, status, uploaded_at, uploaded_by, sha256, warnings, error "
            "FROM documents ORDER BY id DESC")]
    finally:
        conn.close()
