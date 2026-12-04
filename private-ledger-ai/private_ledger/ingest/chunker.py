"""Split segments into overlapping chunks without crossing segment boundaries."""

from __future__ import annotations

from dataclasses import dataclass

from private_ledger.ingest.loaders import Segment


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    text: str
    locator: dict
    label: str


def _split(text: str, size: int, overlap: int) -> list[str]:
    if len(text) <= size:
        return [text]
    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Prefer to break at a paragraph, then a line, then a sentence, then a space.
            window = text[start:end]
            for sep in ("\n\n", "\n", ". ", " "):
                cut = window.rfind(sep)
                if cut > size // 2:
                    end = start + cut + len(sep)
                    break
        parts.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [p for p in parts if p]


def chunk_segments(segments: list[Segment], size: int, overlap: int) -> list[Chunk]:
    chunks: list[Chunk] = []
    for seg in segments:
        for piece in _split(seg.text, size, overlap):
            chunks.append(Chunk(len(chunks), piece, seg.locator, seg.label))
    return chunks
