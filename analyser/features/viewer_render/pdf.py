"""PDF rendering with pypdfium2 (BSD/Apache, bundled PDFium): page count/sizes, page → PNG, find-in-document.

PDFium renders without JavaScript, forms are drawn flattened (no interaction), nothing is fetched."""
from __future__ import annotations

import io
import threading

_LOCK = threading.Lock()   # PDFium is not thread-safe


def _open(data: bytes, password: str | None = None):
    import pypdfium2 as pdfium
    return pdfium.PdfDocument(data, password=password)


def info(data: bytes) -> dict:
    import pypdfium2 as pdfium
    with _LOCK:
        try:
            doc = _open(data)
        except pdfium.PdfiumError as e:
            msg = str(e)
            enc = "password" in msg.lower()
            return {"format": "pdf", "pages": 0, "sizes": [], "error": "encrypted" if enc else "corrupt",
                    "detail": msg}
        try:
            n = len(doc)
            sizes = []
            for i in range(min(n, 5000)):
                w, h = doc.get_page_size(i)
                sizes.append([round(w, 2), round(h, 2)])
            meta = {}
            try:
                meta = {k: v for k, v in (doc.get_metadata_dict() or {}).items() if v}
            except Exception:  # noqa: BLE001
                pass
            return {"format": "pdf", "pages": n, "sizes": sizes, "meta": meta}
        finally:
            doc.close()


def page_png(data: bytes, page: int, dpi: float) -> bytes:
    with _LOCK:
        doc = _open(data)
        try:
            n = len(doc)
            if not 1 <= page <= n:
                raise IndexError(f"page {page} of {n}")
            pg = doc[page - 1]
            try:
                bm = pg.render(scale=dpi / 72.0, may_draw_forms=True, draw_annots=True)
                im = bm.to_pil()
                buf = io.BytesIO()
                im.save(buf, "PNG", optimize=False, compress_level=3)
                return buf.getvalue()
            finally:
                pg.close()
        finally:
            doc.close()


def page_text(data: bytes, page: int) -> str:
    with _LOCK:
        doc = _open(data)
        try:
            pg = doc[page - 1]
            tp = pg.get_textpage()
            try:
                return tp.get_text_range()
            finally:
                tp.close()
                pg.close()
        finally:
            doc.close()


def find(data: bytes, q: str, max_hits: int = 500) -> dict:
    """-> {q, hits: [{page, rects: [[x0, y0, x1, y1]] (fractions of page, top-left origin), snippet}], total}"""
    q = (q or "").strip()
    hits: list[dict] = []
    if not q:
        return {"q": q, "hits": [], "total": 0}
    with _LOCK:
        doc = _open(data)
        try:
            for i in range(len(doc)):
                pg = doc[i]
                tp = pg.get_textpage()
                try:
                    w, h = pg.get_size()
                    s = tp.search(q, match_case=False, match_whole_word=False)
                    while len(hits) < max_hits:
                        r = s.get_next()
                        if not r:
                            break
                        idx, cnt = r
                        rects = []
                        for k in range(tp.count_rects(idx, cnt)):
                            l, b, rr, t = tp.get_rect(k)
                            rects.append([round(l / w, 5), round(1 - t / h, 5), round(rr / w, 5), round(1 - b / h, 5)])
                        lo = max(0, idx - 50)
                        snip = tp.get_text_range(lo, max(0, min((idx - lo) + cnt + 60, tp.count_chars() - lo)))
                        hits.append({"page": i + 1, "rects": rects, "snippet": " ".join(snip.split())[:200]})
                    s.close()
                finally:
                    tp.close()
                    pg.close()
                if len(hits) >= max_hits:
                    break
            return {"q": q, "hits": hits, "total": len(hits), "capped": len(hits) >= max_hits}
        finally:
            doc.close()
