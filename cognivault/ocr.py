"""Optional OCR for image-only PDF pages (plan C003).

Used only when the ``tesseract`` program is installed. It runs as a
subprocess with a deadline, no shell and English printed text only. OCR
confidence is shown to the reader; it is not a probability that the text
is right. Without Tesseract, image-only pages stay empty with a warning.
"""

from __future__ import annotations

import shutil
import subprocess

from .parsers import Page, normalize

DPI = 250


def available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_png(png: bytes, timeout_s: float = 60) -> tuple[str, float]:
    """Run Tesseract on one PNG. Returns (text, mean word confidence 0..1)."""
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("tesseract is not installed")
    proc = subprocess.run(
        [exe, "stdin", "stdout", "-l", "eng", "--psm", "3", "tsv"],
        input=png,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("tesseract failed: " + proc.stderr.decode("utf-8", "replace")[:200])
    lines: dict[tuple, list[str]] = {}
    confs: list[float] = []
    for row in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or not cols[11].strip():
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if conf >= 0:
            confs.append(conf / 100)
        key = (int(cols[2]), int(cols[3]), int(cols[4]))  # block, paragraph, line
        lines.setdefault(key, []).append(cols[11])
    text, last_par = [], None
    for key in sorted(lines):
        if last_par is not None and key[:2] != last_par:
            text.append("")
        text.append(" ".join(lines[key]))
        last_par = key[:2]
    return normalize("\n".join(text)), (sum(confs) / len(confs) if confs else 0.0)


def ocr_empty_pages(pdf_bytes: bytes, pages: list[Page], warnings: list[str], render=None, run=None) -> list[Page]:
    """Fill image-only pages with OCR text when Tesseract is available."""
    empty = [p for p in pages if p.method == "empty"]
    if not empty:
        return pages
    run = run or (ocr_png if available() else None)
    if run is None:
        for p in empty:
            warnings.append(f"page {p.ordinal} has no text layer; install Tesseract to read scanned pages")
        return pages
    if render is None:
        from .pdfview import render_png

        def render(data, ordinal):
            return render_png(data, ordinal, scale=DPI / 72)

    for p in empty:
        try:
            text, conf = run(render(pdf_bytes, p.ordinal))
        except Exception as exc:  # OCR is best effort; the page stays visible as empty
            warnings.append(f"page {p.ordinal}: OCR failed ({exc})")
            continue
        if text:
            p.text, p.method, p.confidence = text, "ocr", round(conf, 3)
            if conf < 0.6:
                warnings.append(f"page {p.ordinal}: low OCR confidence ({conf:.0%}); check citations on this page")
    return pages
