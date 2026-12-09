from __future__ import annotations

import hashlib
import math
import re
import zlib
from pathlib import Path

import pytest

import private_ledger  # noqa: F401  (applies the no-telemetry environment)
from private_ledger.config import Settings
from private_ledger.privacy import install_network_guard
from private_ledger.services import Services

# The whole test session runs with the offline guard: any attempt by our code or
# a dependency (Chroma telemetry, Gradio analytics...) to reach the internet fails.
install_network_guard()


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder (no Ollama needed)."""

    model_id = "fake-embed"
    dims = 256

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dims
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            h = int(hashlib.md5(word.encode()).hexdigest(), 16)
            v[h % self.dims] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


class FakeChat:
    def __init__(self, reply="The ending balance was 4,210.55 [S1]."):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages):
        self.calls.append(messages)
        yield from (self.reply[i : i + 7] for i in range(0, len(self.reply), 7))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", chunk_size=400, chunk_overlap=50)


@pytest.fixture
def fake_chat() -> FakeChat:
    return FakeChat()


@pytest.fixture
def services(settings, fake_chat) -> Services:
    return Services(settings, embedder=FakeEmbedder(), chat_fn=fake_chat)


def make_pdf(path: Path, pages: list[str]) -> Path:
    """Write a minimal valid PDF with one text line per page (Helvetica)."""
    objs: list[bytes] = []
    n_pages = len(pages)
    page_ids = [3 + i * 2 for i in range(n_pages)]
    font_id = 3 + n_pages * 2
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        lines = safe.split("\n")
        ops = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({ln}) Tj T*" for ln in lines) + " ET"
        stream = zlib.compress(ops.encode("latin-1"))
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 {font_id} 0 R >> >> "
                    f"/Contents {page_ids[i] + 1} 0 R >>".encode())
        objs.append(f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n".encode() + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def workbook_text(path) -> str:
    """An Excel export flattened for assertions: one line per row, its non-empty cells joined by commas,
    each sheet introduced by '== <sheet name>'. Amounts read back as numbers (e.g. 1.25), dates as ISO."""
    from datetime import date, datetime

    from openpyxl import load_workbook
    wb = load_workbook(path)
    out = []
    for ws in wb:
        out.append(f"== {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = [v.date().isoformat() if isinstance(v, datetime) else v.isoformat() if isinstance(v, date)
                     else str(v) for v in row if v is not None and v != ""]
            if cells:
                out.append(",".join(cells))
    return "\n".join(out)
