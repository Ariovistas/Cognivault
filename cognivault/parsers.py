"""Turn supported files into pages (or structural sections) of normalized text.

Plan C002/C003. Supported: PDF (text layer, optional OCR for image-only pages),
DOCX, HTML, Markdown and UTF-8 text.

Every file is checked against its claimed type before parsing: PDF magic
bytes, DOCX ZIP structure (entry count, expansion ratio, path traversal,
macros, remote templates), UTF-8 text with no NUL bytes. Binary formats are
parsed in a separate process with a time limit (see ``parse_isolated``).

Normalization keeps a map from every normalized character back to the raw
extracted text, so a citation's offsets can be turned into highlight boxes
on the rendered PDF page.
"""

from __future__ import annotations

import io
import multiprocessing as mp
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

NORMALIZATION_VERSION = "norm-v2"

SUPPORTED = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
BINARY = {".pdf", ".docx"}

# DOCX safety limits.
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_EXPANDED = 300 * 1024 * 1024
MAX_ZIP_RATIO = 120
_REMOTE_REL_TYPES = ("attachedTemplate", "oleObject", "subDocument", "frame", "externalLinkPath")


class UnsupportedFormat(ValueError):
    """A permanent intake failure: the user has to change the file."""


@dataclass
class Page:
    ordinal: int  # 1-based
    label: str  # "page 3" or "section 2: Heading"
    text: str
    method: str = "text"  # text | ocr | empty
    confidence: float | None = None


@dataclass
class ParseResult:
    mime: str
    pages: list[Page]
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ normalization
def _clusters(raw: str):
    """Yield (start, end) of grapheme-ish clusters: a base char plus combining marks."""
    i, n = 0, len(raw)
    while i < n:
        j = i + 1
        while j < n and unicodedata.combining(raw[j]):
            j += 1
        yield i, j
        i = j


def normalize_with_map(raw: str) -> tuple[str, list[int]]:
    """Normalization rule v2 with a source map.

    NFC per cluster, unix newlines, NBSP to space, tab to four spaces, no
    trailing spaces, at most one blank line in a row, trimmed. Returns the
    normalized text and, for each of its characters, the index in ``raw``.
    """
    chars: list[str] = []
    src: list[int] = []
    clusters = list(_clusters(raw))
    for s, e in clusters:
        seg = raw[s:e]
        if seg == "\r":
            if e < len(raw) and raw[e] == "\n":
                continue  # CRLF: keep only the LF
            seg = "\n"
        elif seg == "\u00a0":
            seg = " "
        elif seg == "\t":
            seg = "    "
        else:
            seg = unicodedata.normalize("NFC", seg)
        for ch in seg:
            chars.append(ch)
            src.append(s)
    # Strip trailing spaces on each line.
    out_c: list[str] = []
    out_s: list[int] = []
    pending_c: list[str] = []
    pending_s: list[int] = []
    for ch, s in zip(chars, src):
        if ch == " ":
            pending_c.append(ch)
            pending_s.append(s)
            continue
        if ch != "\n":
            out_c += pending_c
            out_s += pending_s
        pending_c, pending_s = [], []
        out_c.append(ch)
        out_s.append(s)
    # Collapse 3+ newlines to 2.
    c2: list[str] = []
    s2: list[int] = []
    run = 0
    for ch, s in zip(out_c, out_s):
        run = run + 1 if ch == "\n" else 0
        if run > 2:
            continue
        c2.append(ch)
        s2.append(s)
    # Trim.
    start, end = 0, len(c2)
    while start < end and c2[start].isspace():
        start += 1
    while end > start and c2[end - 1].isspace():
        end -= 1
    return "".join(c2[start:end]), s2[start:end]


def normalize(text: str) -> str:
    return normalize_with_map(text)[0]


def clean_display_name(name: str) -> str:
    """Original file names are shown as inert text: no paths, no control characters."""
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = " ".join(name.split())[:200].strip(" .")
    if not name:
        raise UnsupportedFormat("A usable file name is required.")
    return name


def _decode(data: bytes) -> str:
    if b"\x00" in data[:65536]:
        raise UnsupportedFormat("This looks like a binary file, not UTF-8 text.")
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise UnsupportedFormat("Text files must be UTF-8.")


# ------------------------------------------------------------------ signatures
def check_signature(ext: str, data: bytes) -> None:
    if ext == ".pdf":
        if b"%PDF-" not in data[:1024]:
            raise UnsupportedFormat("The file is named .pdf but is not a PDF.")
    elif ext == ".docx":
        check_docx_container(data)
    else:
        _decode(data)


def check_docx_container(data: bytes) -> None:
    if not data.startswith(b"PK"):
        raise UnsupportedFormat("The file is named .docx but is not a Word document.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise UnsupportedFormat("The Word document is damaged (bad ZIP structure).") from exc
    if len(infos) > MAX_ZIP_ENTRIES:
        raise UnsupportedFormat("The Word document has too many parts.")
    total = sum(i.file_size for i in infos)
    packed = max(sum(i.compress_size for i in infos), 1)
    if total > MAX_ZIP_EXPANDED or total / packed > MAX_ZIP_RATIO:
        raise UnsupportedFormat("The Word document expands to an unsafe size.")
    names = {i.filename for i in infos}
    for n in names:
        if n.startswith("/") or ".." in n.split("/") or "\\" in n:
            raise UnsupportedFormat("The Word document contains an unsafe path.")
    if "word/document.xml" not in names:
        raise UnsupportedFormat("The file is not a Word document (word/document.xml is missing).")
    if any(n.lower().endswith("vbaproject.bin") for n in names):
        raise UnsupportedFormat("Documents with macros are not accepted.")
    for n in names:
        if n.endswith(".rels"):
            rels = zf.read(n).decode("utf-8", "replace")
            for m in re.finditer(r"<Relationship\b[^>]*>", rels):
                tag = m.group(0)
                if 'TargetMode="External"' in tag and any(t in tag for t in _REMOTE_REL_TYPES):
                    raise UnsupportedFormat("Documents that load remote content are not accepted.")


# ------------------------------------------------------------------ formats
def _split_markdown(text: str) -> list[Page]:
    """Split markdown into sections at level 1 and 2 headings."""
    parts: list[tuple[str, list[str]]] = []
    title, buf = "", []
    for line in text.split("\n"):
        m = re.match(r"^(#{1,2})\s+(.*)$", line)
        if m and any(b.strip() and not b.lstrip().startswith("#") for b in buf):
            parts.append((title, buf))
            buf = []
        if m:
            title = m.group(2).strip()
        buf.append(line)
    if buf:
        parts.append((title, buf))
    pages: list[Page] = []
    for heading, lines in parts:
        body = normalize("\n".join(lines))
        if body:
            label = f"section {len(pages) + 1}" + (f": {heading}" if heading else "")
            pages.append(Page(len(pages) + 1, label, body))
    return pages


class _TextExtractor(HTMLParser):
    BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "table",
        "section",
        "article",
        "header",
        "footer",
        "pre",
        "blockquote",
    }
    SKIP = {"script", "style", "noscript", "template", "head", "svg", "iframe", "object", "embed", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
        elif tag in self.BLOCK and not self.skip_depth:
            self.out.append("\n\n" if tag.startswith("h") or tag == "p" else "\n")
            if tag in {"h1", "h2"}:
                self.out.append("# ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip_depth:
            self.skip_depth -= 1
        elif tag in self.BLOCK and not self.skip_depth:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.out.append(re.sub(r"[ \t\r\n]+", " ", data))


def _parse_pdf(data: bytes, max_pages: int, warnings: list[str]) -> list[Page]:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        msg = str(exc).lower()
        if "password" in msg:
            raise UnsupportedFormat("Encrypted PDFs are not accepted.") from exc
        raise UnsupportedFormat("The PDF could not be read (it may be damaged).") from exc
    try:
        if len(pdf) > max_pages:
            raise UnsupportedFormat(f"The PDF has {len(pdf)} pages; the limit is {max_pages}.")
        pages = []
        for i in range(len(pdf)):
            page = pdf[i]
            tp = page.get_textpage()
            raw = tp.get_text_range()
            text = normalize(raw)
            method = "text" if text else "empty"
            pages.append(Page(i + 1, f"page {i + 1}", text, method))
            tp.close()
            page.close()
        return pages
    finally:
        pdf.close()


def _parse_docx(data: bytes) -> list[Page]:
    import docx

    d = docx.Document(io.BytesIO(data))
    lines: list[str] = []
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            from docx.text.paragraph import Paragraph

            para = Paragraph(child, d)
            style = (para.style.name or "").lower() if para.style is not None else ""
            if style.startswith(("heading 1", "heading 2")) or style == "title":
                lines.append(f"# {para.text}")
            else:
                lines.append(para.text)
            lines.append("")
        elif tag == "tbl":
            from docx.table import Table

            for row in Table(child, d).rows:
                cells = [" ".join(c.text.split()) for c in row.cells]
                lines.append(" | ".join(cells))
            lines.append("")
    return _split_markdown(normalize("\n".join(lines)))


def parse_bytes(filename: str, data: bytes, max_pages: int = 2000) -> ParseResult:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED:
        raise UnsupportedFormat(f"Unsupported file type '{ext or filename}'. Supported: {', '.join(sorted(SUPPORTED))}")
    check_signature(ext, data)
    mime = SUPPORTED[ext]
    warnings: list[str] = []

    if ext in {".md", ".markdown"}:
        pages = _split_markdown(normalize(_decode(data)))
    elif ext == ".txt":
        text = normalize(_decode(data))
        pages = [Page(1, "section 1", text)] if text else []
    elif ext in {".html", ".htm"}:
        p = _TextExtractor()
        p.feed(_decode(data))
        text = "".join(p.out)
        text = "\n".join(ln.strip() for ln in text.split("\n"))
        pages = _split_markdown(normalize(text))
    elif ext == ".pdf":
        pages = _parse_pdf(data, max_pages, warnings)
    else:
        try:
            pages = _parse_docx(data)
        except UnsupportedFormat:
            raise
        except Exception as exc:  # python-docx raises many types on malformed XML
            raise UnsupportedFormat("The Word document could not be read.") from exc

    if len(pages) > max_pages:
        raise UnsupportedFormat(f"The document has {len(pages)} sections; the limit is {max_pages}.")
    if not any(p.text for p in pages):
        warnings.append("no extractable text found")
    return ParseResult(mime=mime, pages=pages, warnings=warnings)


# ------------------------------------------------------------------ isolation
def _child(conn, filename: str, data: bytes, max_pages: int) -> None:  # pragma: no cover - child process
    try:
        import resource

        limit = 1536 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        pass
    try:
        conn.send(("ok", parse_bytes(filename, data, max_pages)))
    except UnsupportedFormat as exc:
        conn.send(("unsupported", str(exc)))
    except Exception as exc:
        conn.send(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


class ParserTimeout(RuntimeError):
    pass


def parse_isolated(
    filename: str, data: bytes, timeout_s: float = 60, max_pages: int = 2000, isolate: bool = True
) -> ParseResult:
    """Parse PDF/DOCX in a child process with a memory cap and a deadline.

    Text formats are parsed inline: they never run third-party binary parsers.
    """
    if not isolate or Path(filename).suffix.lower() not in BINARY:
        return parse_bytes(filename, data, max_pages)
    ctx = mp.get_context("spawn")
    recv, send = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(send, filename, data, max_pages), daemon=True)
    proc.start()
    send.close()
    try:
        if not recv.poll(timeout_s):
            raise ParserTimeout(f"Parsing took longer than {timeout_s:.0f} s and was stopped.")
        kind, payload = recv.recv()
    except EOFError as exc:
        raise RuntimeError("The parser process exited unexpectedly.") from exc
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(5)
        recv.close()
    if kind == "ok":
        return payload
    if kind == "unsupported":
        raise UnsupportedFormat(payload)
    raise RuntimeError(payload)
