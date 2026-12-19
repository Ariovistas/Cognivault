"""Rendered PDF pages and highlight boxes for the source viewer (plan C003/C012).

Text was extracted with PDFium and normalized with a source map
(``parsers.normalize_with_map``). To highlight a citation we extract the same
page again, rebuild the map, translate the normalized offsets back to PDFium
character indices and ask PDFium for each character's box. Boxes come back
in normalized page coordinates (0..1, origin top-left) so the browser can
draw them over the rendered image at any zoom.

If the re-extracted text does not match the stored page text (a different
PDFium build, for example) no boxes are returned and the viewer falls back
to the text view; it never draws a highlight in the wrong place.
"""

from __future__ import annotations

import io

from .chunker import sha256_text
from .parsers import normalize_with_map

MAX_SCALE = 3.0


def render_png(pdf_bytes: bytes, page_ordinal: int, scale: float = 1.5) -> bytes:
    import pypdfium2 as pdfium

    scale = max(0.5, min(float(scale), MAX_SCALE))
    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        if not 1 <= page_ordinal <= len(pdf):
            raise IndexError("page out of range")
        page = pdf[page_ordinal - 1]
        bitmap = page.render(scale=scale)
        image = bitmap.to_pil()
        buf = io.BytesIO()
        image.save(buf, format="PNG", optimize=True)
        page.close()
        return buf.getvalue()
    finally:
        pdf.close()


def highlight_boxes(pdf_bytes: bytes, page_ordinal: int, page_text_sha256: str, start: int, end: int) -> dict:
    """Return {"boxes": [[x0, y0, x1, y1], ...], "status": ...} for a normalized span."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        if not 1 <= page_ordinal <= len(pdf):
            return {"boxes": [], "status": "page_out_of_range"}
        page = pdf[page_ordinal - 1]
        width, height = page.get_size()
        tp = page.get_textpage()
        raw = tp.get_text_range()
        norm, src = normalize_with_map(raw)
        if sha256_text(norm) != page_text_sha256:
            return {"boxes": [], "status": "text_mismatch"}
        if not 0 <= start < end <= len(norm):
            return {"boxes": [], "status": "out_of_bounds"}
        raw_idx = sorted({src[i] for i in range(start, end) if not norm[i].isspace()})
        rects: list[list[float]] = []
        n_chars = tp.count_chars()
        for ci in raw_idx:
            if ci >= n_chars:
                continue
            left, bottom, right, top = tp.get_charbox(ci)
            if right <= left or top <= bottom:
                continue
            box = [left / width, 1 - top / height, right / width, 1 - bottom / height]
            # Merge with the previous box when on the same line.
            if rects and abs(rects[-1][1] - box[1]) < 0.006 and box[0] - rects[-1][2] < 0.03:
                rects[-1][2] = max(rects[-1][2], box[2])
                rects[-1][1] = min(rects[-1][1], box[1])
                rects[-1][3] = max(rects[-1][3], box[3])
            else:
                rects.append(box)
        tp.close()
        page.close()
        return {"boxes": [[round(v, 5) for v in r] for r in rects], "status": "ok" if rects else "no_glyphs"}
    finally:
        pdf.close()
