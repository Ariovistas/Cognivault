import pytest

from cognivault.chunker import chunk_id, chunk_page, sha256_text
from cognivault.parsers import parse_bytes
from cognivault.textutil import approx_tokens, content_terms, numbers, sentence_spans, stem

from .conftest import SAMPLE_DOCS


def _all_pages():
    for f in sorted(SAMPLE_DOCS.iterdir()):
        for p in parse_bytes(f.name, f.read_bytes()).pages:
            yield f.name, p.text


@pytest.mark.parametrize("name, text", list(_all_pages()))
def test_chunks_are_exact_slices_within_limit(name, text):
    chunks = chunk_page(text, 700)
    for c in chunks:
        assert c.text == text[c.start : c.end]
        assert len(c.text) <= 700
        assert c.text == c.text.strip()
    starts = [c.start for c in chunks]
    assert starts == sorted(starts)
    assert all(a.end <= b.start for a, b in zip(chunks, chunks[1:]))


@pytest.mark.parametrize("name, text", list(_all_pages()))
def test_no_words_are_lost(name, text):
    covered = " ".join(c.text for c in chunk_page(text, 300))
    assert set(text.split()) <= set(covered.split())


def test_long_run_without_spaces_is_hard_split():
    text = "x" * 2000
    chunks = chunk_page(text, 500)
    assert [len(c.text) for c in chunks] == [500, 500, 500, 500]


def test_headings_attach_to_chunks():
    text = "# Top\n\nIntro.\n\n## Second\n\n" + "Body sentence. " * 80
    chunks = chunk_page(text.strip(), 200)
    assert chunks[0].heading == "Top"
    assert chunks[-1].heading == "Second"


def test_wrapped_pdf_sentences_kept():
    text = ("Gradient descent repeatedly moves the parameters\nin the direction that lowers the loss. " * 20).strip()
    covered = " ".join(c.text for c in chunk_page(text, 150))
    assert covered.count("lowers the loss") == 20


def test_chunk_ids_are_deterministic_and_distinct():
    a = chunk_id(1, 1, 0, 10, "abc")
    assert a == chunk_id(1, 1, 0, 10, "abc")
    assert a != chunk_id(2, 1, 0, 10, "abc")
    assert a.startswith("c_") and len(a) == 18
    assert sha256_text("x") == sha256_text("x")


def test_textutil_helpers():
    assert stem("databases") == "databas" or stem("databases").startswith("databas")
    assert stem("running") == "runn"
    assert "the" not in content_terms("What is the stack?")
    assert approx_tokens("Hello, world!") == 4
    assert numbers("worth 40% and 1,200 points, not v2") == {"40%", "1200"}


def test_sentence_spans_skip_headings():
    text = "# Heading\nFirst sentence here. Second one!\n\n| a | b |"
    spans = [text[s:e] for s, e in sentence_spans(text)]
    assert "First sentence here." in spans
    assert all(not s.startswith("#") for s in spans)
