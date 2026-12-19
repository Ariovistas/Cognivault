"""Split page text into chunks with exact character offsets (plan C004).

Invariant (tested): page_text[chunk.start:chunk.end] == chunk.text.
That is what lets every citation point back to an exact place in the source.
Chunks never cross a page or section boundary, follow paragraph and sentence
boundaries, and respect a hard size cap.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .textutil import approx_tokens

CHUNK_POLICY = "chunk-v3"

_BLOCK = re.compile(r"(?:[^\n]+(?:\n|$))+")
_SENTENCE = re.compile(r"[^.!?]+(?:[.!?]+|$)")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)


@dataclass
class ChunkSpan:
    start: int
    end: int
    text: str
    heading: str

    @property
    def tokens(self) -> int:
        return approx_tokens(self.text)


def _hard_split(text: str, s: int, e: int, max_chars: int) -> list[tuple[int, int]]:
    """Split an overlong run at spaces so no piece exceeds max_chars."""
    out = []
    while e - s > max_chars:
        cut = text.rfind(" ", s, s + max_chars)
        if cut <= s:
            cut = s + max_chars
        out.append((s, cut))
        s = cut
        while s < e and text[s] == " ":
            s += 1
    if e > s:
        out.append((s, e))
    return out


def _blocks(text: str, max_chars: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for m in _BLOCK.finditer(text):
        s, e = m.start(), m.end()
        while e > s and text[e - 1] in "\n ":
            e -= 1
        if e <= s:
            continue
        if e - s <= max_chars:
            spans.append((s, e))
            continue
        # Long block: fall back to sentence spans inside it, then hard splits.
        for sm in _SENTENCE.finditer(text, s, e):
            ss, se = sm.start(), sm.end()
            while ss < se and text[ss] in " \n":
                ss += 1
            if se > ss:
                spans.extend(_hard_split(text, ss, se, max_chars))
    return spans


def chunk_page(text: str, max_chars: int = 700) -> list[ChunkSpan]:
    headings = [(m.start(), m.group(1).strip()) for m in _HEADING.finditer(text)]

    def heading_at(pos: int) -> str:
        current = ""
        for hpos, h in headings:
            if hpos <= pos:
                current = h
            else:
                break
        return current

    chunks: list[ChunkSpan] = []
    cur_start = cur_end = None
    for s, e in _blocks(text, max_chars):
        if cur_start is None:
            cur_start, cur_end = s, e
        elif e - cur_start <= max_chars:
            cur_end = e
        else:
            chunks.append(ChunkSpan(cur_start, cur_end, text[cur_start:cur_end], heading_at(cur_start)))
            cur_start, cur_end = s, e
    if cur_start is not None:
        chunks.append(ChunkSpan(cur_start, cur_end, text[cur_start:cur_end], heading_at(cur_start)))
    return chunks


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chunk_id(generation_id: int, page_ordinal: int, start: int, end: int, text_sha256: str = "") -> str:
    """Deterministic chunk ID from the generation, the source offsets and the content hash."""
    raw = f"{generation_id}:{page_ordinal}:{start}:{end}:{text_sha256}".encode()
    return "c_" + hashlib.sha256(raw).hexdigest()[:16]
