import io
import zipfile

import pytest

from cognivault import parsers
from cognivault.parsers import UnsupportedFormat, normalize, normalize_with_map, parse_bytes, parse_isolated

from .conftest import SAMPLE_DOCS


def test_markdown_split_into_sections():
    res = parse_bytes("notes.md", b"# Title\n\nIntro text.\n\n## Part A\n\nAlpha.\n\n## Part B\n\nBeta.\n")
    assert res.mime == "text/markdown"
    assert [p.ordinal for p in res.pages] == list(range(1, len(res.pages) + 1))
    assert any("Part A" in p.label for p in res.pages)
    assert any("Beta." in p.text for p in res.pages)


def test_text_file_is_one_section():
    res = parse_bytes("a.txt", "Line one.\r\nLine two.\u00a0Done.\t\n".encode())
    assert len(res.pages) == 1
    assert res.pages[0].text == "Line one.\nLine two. Done."


def test_html_strips_tags_and_scripts():
    html = b"<html><head><script>alert(1)</script><style>p{}</style></head><body><h1>Topic</h1><p>Body text.</p></body></html>"
    text = " ".join(p.text for p in parse_bytes("page.html", html).pages)
    assert "Body text." in text and "alert" not in text and "p{}" not in text


@pytest.mark.parametrize("name", ["virus.exe", "archive.zip", "noext"])
def test_unsupported_extensions(name):
    with pytest.raises(UnsupportedFormat):
        parse_bytes(name, b"hello")


def test_pdf_signature_is_checked():
    with pytest.raises(UnsupportedFormat, match="not a PDF"):
        parse_bytes("fake.pdf", b"hello world")


def test_binary_text_rejected():
    with pytest.raises(UnsupportedFormat):
        parse_bytes("a.txt", b"abc\x00def")


def test_non_utf8_rejected():
    with pytest.raises(UnsupportedFormat, match="UTF-8"):
        parse_bytes("a.txt", "caf\u00e9".encode("latin-1"))


def test_utf8_bom_accepted():
    assert parse_bytes("a.txt", b"\xef\xbb\xbfHello.").pages[0].text == "Hello."


def test_real_pdf_pages():
    res = parse_bytes("ml.pdf", (SAMPLE_DOCS / "machine-learning-basics.pdf").read_bytes())
    assert res.mime == "application/pdf"
    assert len(res.pages) == 3
    assert res.pages[0].label == "page 1"
    assert "gradient descent" in res.pages[2].text.lower()


def test_real_docx_includes_table_text():
    res = parse_bytes("se.docx", (SAMPLE_DOCS / "software-engineering.docx").read_bytes())
    text = "\n".join(p.text for p in res.pages)
    assert "unit test" in text.lower()
    assert res.pages


def _docx(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_docx_must_be_zip():
    with pytest.raises(UnsupportedFormat, match="not a Word"):
        parse_bytes("x.docx", b"not a zip")


def test_docx_without_document_xml():
    with pytest.raises(UnsupportedFormat, match="document.xml"):
        parse_bytes("x.docx", _docx({"hello.txt": b"hi"}))


def test_docx_macros_rejected():
    with pytest.raises(UnsupportedFormat, match="macros"):
        parse_bytes("x.docx", _docx({"word/document.xml": b"<x/>", "word/vbaProject.bin": b"x"}))


def test_docx_remote_template_rejected():
    rels = (
        b'<Relationships><Relationship Id="r1" Type="http://x/attachedTemplate" '
        b'Target="http://example.invalid/t.dotm" TargetMode="External"/></Relationships>'
    )
    with pytest.raises(UnsupportedFormat, match="remote"):
        parse_bytes("x.docx", _docx({"word/document.xml": b"<x/>", "word/_rels/settings.xml.rels": rels}))


def test_docx_zip_bomb_ratio_rejected():
    with pytest.raises(UnsupportedFormat, match="unsafe size"):
        parse_bytes("x.docx", _docx({"word/document.xml": b"<x/>", "word/big.xml": b"0" * 5_000_000}))


def test_docx_path_traversal_rejected():
    with pytest.raises(UnsupportedFormat, match="unsafe path"):
        parse_bytes("x.docx", _docx({"word/document.xml": b"<x/>", "../evil.txt": b"x"}))


def test_max_pages_limit():
    md = "".join(f"## S{i}\n\ntext {i}.\n\n" for i in range(30)).encode()
    with pytest.raises(UnsupportedFormat, match="limit"):
        parse_bytes("many.md", md, max_pages=5)


def test_empty_text_gives_warning():
    res = parse_bytes("e.md", b"   \n\n  ")
    assert "no extractable text found" in res.warnings


def test_normalize_rules():
    assert normalize("a  \t\nb\r\n\r\n\r\n\r\nc  ") == "a\nb\n\nc"
    assert normalize("caf\u0065\u0301") == "caf\u00e9"


def test_normalize_map_points_into_source():
    raw = "  Hello\u00a0wor\u0301ld\r\nnext  \n\n\n\nend "
    text, src = normalize_with_map(raw)
    assert len(text) == len(src)
    assert all(0 <= s < len(raw) for s in src)
    assert src == sorted(src)
    assert raw[src[0]] == "H"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\x\\report.pdf", "report.pdf"),
        ("bad\x07name.md", "badname.md"),
        ("  spaced   name.txt ", "spaced name.txt"),
    ],
)
def test_clean_display_name(raw, expected):
    assert parsers.clean_display_name(raw) == expected


def test_clean_display_name_empty():
    with pytest.raises(UnsupportedFormat):
        parsers.clean_display_name("...")


def test_parse_isolated_runs_pdf_in_child_process():
    res = parse_isolated("ml.pdf", (SAMPLE_DOCS / "machine-learning-basics.pdf").read_bytes(), timeout_s=60)
    assert len(res.pages) == 3


def test_parse_isolated_reports_unsupported_from_child():
    with pytest.raises(UnsupportedFormat):
        parse_isolated("bad.pdf", b"%PDF-1.4 garbage", timeout_s=60)


def test_parse_isolated_text_inline():
    assert parse_isolated("a.txt", b"Plain.", isolate=True).pages[0].text == "Plain."
