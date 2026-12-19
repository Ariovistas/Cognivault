"""Small text helpers shared by retrieval, answering and study tools."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    """a an the and or but if then else of to in on at by for with from into onto over under
    is are was were be been being am do does did done doing have has had having can could
    should would will shall may might must this that these those it its it's i you he she
    we they me him her us them my your his our their what which who whom whose when where
    why how there here than too very just also not no nor so such about as up down out off
    again further once all any both each few more most other some own same only between
    through during before after above below explain describe tell give list define mean means
    meant use used using one two""".split()
)

_WORD = re.compile(r"[A-Za-z0-9]+(?:'[a-z]+)?")


def words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def stem(word: str) -> str:
    """A deliberately tiny suffix stripper (good enough for overlap checks)."""
    for suf in ("ization", "ations", "ation", "ingly", "ings", "ing", "edly", "ies", "es", "ed", "ly", "s"):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)] + ("y" if suf == "ies" else "")
    return word


def content_terms(text: str) -> list[str]:
    seen, out = set(), []
    for w in words(text):
        if w in STOPWORDS or len(w) < 2:
            continue
        s = stem(w)
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def term_set(text: str) -> set[str]:
    return {stem(w) for w in words(text)}


# A sentence may wrap over single line breaks (PDF text) but stops at blank lines.
_SENT = re.compile(r"[^.!?\s](?:[^.!?\n]|\n(?!\n))*[.!?]*")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Exact (start, end) spans of sentences in text.

    Markdown headings are skipped, and a short title line glued to the next
    sentence (common in PDF text) is trimmed off the front.
    """
    spans = []
    for m in _SENT.finditer(text):
        s, e = m.start(), m.end()
        while True:
            nl = text.find("\n", s, e)
            if nl == -1:
                break
            first = text[s:nl].strip()
            if first.startswith("#") or (
                len(first.split()) <= 8
                and not first.endswith((",", ";", ":"))
                and first[:1].isupper()
                and text[nl + 1 : nl + 2].isupper()
            ):
                s = nl + 1  # drop a heading or title line
            else:
                break
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s and not text[s].startswith(("#", "|")):
            spans.append((s, e))
    return spans


_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def approx_tokens(text: str) -> int:
    """Rough model-token count: words and punctuation marks (no tokenizer download needed)."""
    return len(_TOKEN.findall(text))


_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?:\s?%)?")


def numbers(text: str) -> set[str]:
    """Numbers in a sentence, normalised (used for conflict detection)."""
    return {n.replace(",", "").replace(" ", "") for n in _NUMBER.findall(text)}
