"""PDF rendering of the report model with reportlab platypus.

* Fonts: bundled Noto Sans / Noto Sans Devanagari / Noto Sans Mono (SIL OFL 1.1, see fonts/). Text is segmented
  per character so Devanagari runs use the Devanagari face; characters no bundled face covers are shown as a
  visible "[U+XXXX]" token instead of an empty box. With the optional `uharfbuzz` package Devanagari is shaped
  (conjuncts, vowel-sign reordering); without it the glyphs are shown unshaped.
* Header/footer on every page: case name, report id, confidentiality marking, "Page X of Y" (Y comes from the
  previous layout pass; multiBuild repeats until the page count and the table of contents are stable).
* Deterministic: invariant mode with the creation date fixed to the model's generation time.
"""
from __future__ import annotations

import io
import os
import tempfile
import threading
import time

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.fonts import addMapping
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, Image, KeepTogether,
                                NextPageTemplate, PageBreak, PageTemplate, Paragraph, Preformatted, Spacer, Table,
                                TableStyle)
from reportlab.platypus.flowables import HRFlowable, TopPadder
from reportlab.platypus.tableofcontents import TableOfContents

from . import common as C

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
SANS, SANS_B, SANS_I = "CASans", "CASans-Bold", "CASans-Italic"
DEVA, DEVA_B, MONO = "CADeva", "CADeva-Bold", "CAMono"
FONT_FILES = {SANS: "NotoSans-Regular.ttf", SANS_B: "NotoSans-Bold.ttf", SANS_I: "NotoSans-Italic.ttf",
              DEVA: "NotoSansDevanagari-Regular.ttf", DEVA_B: "NotoSansDevanagari-Bold.ttf",
              MONO: "NotoSansMono-Regular.ttf"}
_CMAP: dict[str, frozenset] = {}
_LOCK = threading.RLock()       # reportlab keeps per-font state: one PDF build at a time

PAGE_W, PAGE_H = A4
MX = 25 * mm                    # left/right margin
MT = 27 * mm                    # top margin (header above)
MB = 25 * mm                    # bottom margin (footer below)
FRAME_W = PAGE_W - 2 * MX


def _hex(c: str):
    return colors.HexColor(c)


PRI, ACC, TXT, MUT = _hex(C.COLOR_PRIMARY), _hex(C.COLOR_ACCENT), _hex(C.COLOR_TEXT), _hex(C.COLOR_MUTED)
RULE, HEAD, SHADE, MARK = _hex(C.COLOR_RULE), _hex(C.COLOR_HEAD_BG), _hex(C.COLOR_SHADE), _hex(C.COLOR_MARK)
ROWALT = _hex("#fafbfd")
ROWLINE = _hex("#e3e8ef")


def shaping_available() -> bool:
    try:
        import uharfbuzz  # noqa: F401
        return True
    except ImportError:
        return False


def register_fonts() -> None:
    if _CMAP:
        return
    with _LOCK:
        if _CMAP:
            return
        cm = {}
        for name, fn in FONT_FILES.items():
            # Only the Devanagari faces are shaped: shaping Latin would turn ligatures into private-use
            # code points and spoil text extraction/search of the PDF.
            f = TTFont(name, os.path.join(FONT_DIR, fn), shapable=name in (DEVA, DEVA_B))
            pdfmetrics.registerFont(f)
            cm[name] = frozenset(f.face.charToGlyph)
        for fam, n, b, i in ((SANS, SANS, SANS_B, SANS_I), (DEVA, DEVA, DEVA_B, DEVA), (MONO, MONO, MONO, MONO)):
            addMapping(fam, 0, 0, n)
            addMapping(fam, 1, 0, b)
            addMapping(fam, 0, 1, i)
            addMapping(fam, 1, 1, b)
        try:   # never form Latin ligatures when a paragraph is shaped (keeps extracted text exact)
            from reportlab.pdfbase import ttfonts
            d = ttfonts.shapeFragWord.__defaults__
            if d and isinstance(d[0], dict):
                d[0]["liga"] = False
                d[0]["dlig"] = False
        except Exception:  # noqa: BLE001
            pass
        _CMAP.update(cm)


# ------------------------------------------------------------------------------- text -> markup
def _is_deva(cp: int) -> bool:
    return 0x0900 <= cp <= 0x097F or 0xA8E0 <= cp <= 0xA8FF or 0x1CD0 <= cp <= 0x1CFF


_ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}


def markup(text, base: str = SANS) -> tuple[str, bool]:
    """Paragraph markup for plain text: XML-escaped, newlines -> <br/>, space runs kept, per-character font
    fallback (Devanagari face for Devanagari, placeholder token for uncovered characters).
    Returns (markup, contains_devanagari)."""
    text = C.safe_text(text)
    deva = DEVA_B if base == SANS_B else DEVA
    cm_base, cm_sans, cm_deva, cm_mono = _CMAP[base], _CMAP[SANS], _CMAP[deva], _CMAP[MONO]
    out: list[str] = []
    run: list[str] = []
    cur = base
    has_deva = False
    prev_space = True

    def flush():
        if run:
            s = "".join(run)
            out.append(s if cur == base else f'<font name="{cur}">{s}</font>')
            run.clear()

    def put(font, piece):
        nonlocal cur
        if font != cur:
            flush()
            cur = font
        run.append(piece)

    for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
        cp = ord(ch)
        if ch == "\n":
            flush()
            out.append("<br/>")
            prev_space = True
            continue
        if ch == "\t":
            ch, cp = " ", 32
            for _ in range(3):
                put(base, "&nbsp;")
        if ch == " ":
            put(base, "&nbsp;" if prev_space else " ")
            prev_space = True
            continue
        prev_space = False
        if cp in (0x200C, 0x200D):            # ZWNJ/ZWJ matter inside Devanagari only
            if cur == deva:
                run.append(ch)
            continue
        if cp in (0xFE0E, 0xFE0F, 0xFEFF):     # variation selectors / BOM: invisible
            continue
        if _is_deva(cp) and cp in cm_deva:
            has_deva = True
            put(deva, ch)
        elif cp < 0x20 or 0x7F <= cp < 0xA0 or 0xD800 <= cp <= 0xDFFF:
            put(base, f"[U+{cp:04X}]")
        elif cp in cm_base:
            put(base, _ESC.get(ch, ch))
        elif cp in cm_sans:
            put(SANS, _ESC.get(ch, ch))
        elif cp in cm_mono:
            put(MONO, _ESC.get(ch, ch))
        elif cp in cm_deva:
            put(deva, ch)
        else:
            put(base, f"[U+{cp:04X}]")
    flush()
    return "".join(out), has_deva


def covered(text: str, font: str) -> bool:
    cm = _CMAP[font]
    return all(ord(ch) in cm and ord(ch) >= 0x20 for ch in text)


# ------------------------------------------------------------------------------- styles
def _styles() -> dict:
    S = {}

    def st(name, **kw):
        base = dict(fontName=SANS, fontSize=10.5, leading=15.6, textColor=TXT, splitLongWords=1, spaceAfter=0)
        base.update(kw)
        S[name] = ParagraphStyle(name, **base)
        S[name + "+"] = ParagraphStyle(name + "+", parent=S[name], shaping=1)

    st("body", spaceAfter=7)
    st("lead", fontSize=11, leading=16.6, spaceAfter=8)
    st("muted", fontName=SANS_I, textColor=MUT, spaceAfter=7)
    st("small", fontSize=8.6, leading=12.4, textColor=MUT, spaceAfter=6)
    st("strong", fontName=SANS_B, fontSize=10, leading=14, spaceBefore=10, spaceAfter=2, keepWithNext=1)
    st("strongc", fontName=SANS_B, fontSize=10, leading=14, spaceBefore=0, spaceAfter=2, keepWithNext=1)
    st("bullet", leftIndent=13, bulletIndent=2, spaceAfter=3.5, bulletFontName=SANS, bulletColor=MUT)
    st("h1", fontName=SANS_B, fontSize=19, leading=24, textColor=PRI, spaceAfter=16, keepWithNext=1)
    st("h2", fontName=SANS_B, fontSize=13.5, leading=18, textColor=PRI, spaceBefore=20, spaceAfter=8,
       keepWithNext=1)
    st("h3", fontName=SANS_B, fontSize=11.5, leading=15.5, textColor=TXT, spaceBefore=10, spaceAfter=1.5,
       keepWithNext=1)
    st("sub", fontName=SANS_B, fontSize=10.5, leading=14.5, textColor=PRI, spaceBefore=11, spaceAfter=3,
       keepWithNext=1)
    st("subt", fontName=SANS_B, fontSize=7.6, leading=10.5, textColor=MUT, spaceBefore=9, spaceAfter=2,
       keepWithNext=1)
    st("sig", fontSize=9.2, leading=13, spaceAfter=5, keepWithNext=1)
    st("source", fontSize=8.6, leading=12.6, textColor=MUT, spaceAfter=1.5)
    st("ident", spaceAfter=6)
    st("ref", fontName=SANS_B, fontSize=10.5, leading=14.5, spaceBefore=14, spaceAfter=4, keepWithNext=1)
    st("k", fontSize=8.6, leading=12, textColor=MUT)
    st("kd", fontName=SANS_B, fontSize=9.4, leading=13.4)
    st("v", fontSize=9.2, leading=12.8)
    st("vd", fontSize=9.6, leading=14)
    st("vm", fontName=MONO, fontSize=8, leading=11.6)
    st("th", fontName=SANS_B, fontSize=8.2, leading=11, textColor=MUT)
    st("thr", fontName=SANS_B, fontSize=8.2, leading=11, textColor=MUT, alignment=TA_RIGHT)
    st("td", fontSize=8.6, leading=12)
    st("tdr", fontSize=8.6, leading=12, alignment=TA_RIGHT)
    st("tdm", fontName=MONO, fontSize=7.4, leading=10.4)
    st("statv", fontName=SANS_B, fontSize=17, leading=21, textColor=PRI)
    st("statk", fontSize=8.4, leading=11.4, textColor=MUT)
    st("note", fontSize=9.2, leading=13)
    st("comment", spaceAfter=8)
    st("quote", fontSize=10, leading=14.8)
    st("chat_title", fontName=SANS_B, fontSize=9.2, leading=13, spaceAfter=3, keepWithNext=1)
    st("chat_ts", fontSize=7.6, leading=10.6, textColor=MUT)
    st("chat_snd", fontName=SANS_B, fontSize=9.2, leading=12.6)
    st("chat_txt", fontSize=10, leading=14.2)
    st("hex", fontName=MONO, fontSize=7, leading=9.4, spaceAfter=0)
    st("caption", fontSize=8.2, leading=11.4, textColor=MUT, spaceBefore=0, spaceAfter=2)
    st("more", fontName=SANS_I, fontSize=8.2, leading=11.4, textColor=MUT, spaceAfter=1)
    st("fl_ref", fontName=SANS_B, fontSize=9.6, leading=13.4, textColor=ACC)
    st("fl_title", fontName=SANS_B, fontSize=9.8, leading=13.6)
    st("fl_line", fontSize=8.8, leading=12.4, textColor=MUT)
    st("kicker", fontName=SANS_B, fontSize=9, leading=12, textColor=ACC)
    st("ctitle", fontName=SANS_B, fontSize=28, leading=33, textColor=PRI, spaceBefore=10, spaceAfter=6)
    st("csub", fontSize=15, leading=20, textColor=MUT, spaceAfter=18)
    st("clabel", fontSize=7.4, leading=10, textColor=MUT)
    st("cvalue", fontSize=12, leading=16.4)
    st("cstate", fontSize=8, leading=11.6, textColor=MUT)
    st("toctitle", fontName=SANS_B, fontSize=19, leading=24, textColor=PRI, spaceAfter=14)
    st("hdr", fontSize=7.4, leading=9.4, textColor=MUT)
    st("hdrr", fontSize=7.4, leading=9.4, textColor=MUT, alignment=TA_RIGHT)
    st("mark", fontName=SANS_B, fontSize=6.8, leading=9, textColor=MARK, alignment=TA_CENTER)
    return S


def _spaced(text: str) -> str:
    """Letter-spaced capitals for small labels (cover field labels, marking)."""
    return text.upper()


# ------------------------------------------------------------------------------- flowables
class Heading(Paragraph):
    """Paragraph that registers a PDF outline entry / TOC entry and optionally draws a hairline underneath."""

    def __init__(self, text_markup, style, level, key, plain, toc_markup=None, rule=None, above=None):
        super().__init__(text_markup, style)
        if key is not None:
            self._bm = (level, key, plain, toc_markup)
        self._rule = rule
        self._above = above          # (gap, width, colour): separator above, omitted at the top of a page
        self._top = False

    def wrap(self, aw, ah):
        self._top = ah >= PAGE_H - MT - MB - 1
        return super().wrap(aw, ah)

    def draw(self):
        super().draw()
        if self._above and not self._top:
            gap, width, color = self._above
            c = self.canv
            c.saveState()
            c.setStrokeColor(color)
            c.setLineWidth(width)
            c.line(0, self.height + gap, self.width, self.height + gap)
            c.restoreState()
        if self._rule:
            c = self.canv
            width, color = self._rule
            c.saveState()
            c.setStrokeColor(color)
            c.setLineWidth(width)
            c.line(0, -4, self.width, -4)
            c.restoreState()


class _PageCounter(Flowable):
    """Invisible indexing flowable: forces further layout passes until 'Page X of Y' and the page references of
    the executive summary are stable."""

    def __init__(self):
        super().__init__()
        self.last = None
        self.cur = None
        self.last_map: dict = {}
        self.cur_map: dict = {}

    def isIndexing(self):
        return 1

    def isSatisfied(self):
        return self.cur is not None and self.cur == self.last and self.cur_map == self.last_map

    def beforeBuild(self):
        self.last, self.cur = self.cur, None
        self.last_map, self.cur_map = self.cur_map, {}

    def afterBuild(self):
        pass

    def notify(self, kind, stuff):
        if kind == "PageCount":
            self.cur = stuff
        elif kind == "PageMap":
            self.cur_map[stuff[0]] = stuff[1]

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        pass


class _PageRef(Flowable):
    """Right-aligned page number of a bookmarked heading (known from the previous layout pass)."""

    def __init__(self, counter, key, style):
        super().__init__()
        self.counter, self.key, self.style = counter, key, style

    def wrap(self, aw, ah):
        self.width, self.height = aw, self.style.leading
        return aw, self.height

    def draw(self):
        pg = self.counter.last_map.get(self.key)
        c = self.canv
        c.setFont(self.style.fontName, self.style.fontSize)
        c.setFillColor(self.style.textColor)
        c.drawRightString(self.width, self.style.leading - self.style.fontSize, str(pg) if pg else "")


class _Doc(BaseDocTemplate):
    def __init__(self, filename, counter, **kw):
        super().__init__(filename, **kw)
        self._counter = counter

    def afterFlowable(self, fl):
        key = getattr(fl, "_dest", None)
        if key:                                   # link target only (annex block of a finding)
            self.canv.bookmarkPage(key, fit="XYZ", left=0, top=min(self.frame._y + fl.height + 6, PAGE_H))
            self.notify("PageMap", (key, self.page))
            return
        bm = getattr(fl, "_bm", None)
        if not bm:
            return
        level, key, plain, toc_markup = bm
        top = self.frame._y + fl.height + 6
        self.canv.bookmarkPage(key, fit="XYZ", left=0, top=min(top, PAGE_H))
        self.canv.addOutlineEntry(plain, key, level, closed=level >= 1)
        self.notify("PageMap", (key, self.page))
        if toc_markup is not None:
            self.notify("TOCEntry", (level, toc_markup, self.page, key))

    def afterPage(self):
        self.notify("PageCount", self.page)


class _FixedTS:
    def __init__(self, t: float):
        lt = time.gmtime(t)
        self.t = t
        self.lt = tuple(lt)
        self.YMDhms = tuple(lt)[:6]
        self.dhh = self.dmm = 0
        self.tzname = "UTC"


_PAD0 = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
         ("RIGHTPADDING", (-1, 0), (-1, -1), 0)]


# ------------------------------------------------------------------------------- renderer
class _R:
    def __init__(self, model: dict, counter=None):
        self.m = model
        self.meta = model["meta"]
        self.S = _styles()
        self.counter = counter
        self._dests = set()
        for sec in model["sections"]:
            self._collect_dests(sec["blocks"])
            self._dests.add(sec["anchor"])

    def _collect_dests(self, blocks):
        for b in blocks:
            if b["t"] in ("finding", "refblock", "heading"):
                self._dests.add(b["anchor"])
            if b["t"] in ("finding", "refblock"):
                self._collect_dests(b["blocks"])

    def P(self, text, style="body", base=None):
        st = self.S[style]
        mk, deva = markup(text, base or st.fontName if st.fontName in _CMAP else SANS)
        return Paragraph(mk, self.S[style + "+"] if deva else st)

    # --- simple blocks
    def kv(self, rows, key_w=38 * mm, width=FRAME_W, defs=False):
        if not rows:
            return Spacer(1, 0)
        if defs:
            key_w = 46 * mm
        data = []
        for r in rows:
            data.append([self.P(r["k"], "kd" if defs else "k"),
                         self.P(r["v"], "vm" if r.get("mono") else ("vd" if defs else "v"))])
        t = Table(data, colWidths=[key_w, width - key_w], hAlign="LEFT", splitInRow=1)
        pad = 5 if defs else 3
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, ROWLINE),
            ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad + 0.6),
        ] + _PAD0))
        return t

    def table(self, b):
        cols = b["columns"]
        if not b["rows"]:
            return [self.P(b["empty"], "muted")] if b.get("empty") else []
        tw = sum(c.get("w", 10) for c in cols) or 1
        widths = [FRAME_W * c.get("w", 10) / tw for c in cols]
        head = [self.P(c["label"], "thr" if c.get("align") == "right" else "th") for c in cols]
        data = [head]
        cmds = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.7, RULE),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, ROWLINE),
            ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.8),
        ] + _PAD0
        last = len(cols) - 1
        for ci, c in enumerate(cols):
            st = self.S["tdm" if c.get("mono") else ("tdr" if c.get("align") == "right" else "td")]
            cmds.append(("FONT", (ci, 1), (ci, -1), st.fontName, st.fontSize, st.leading))
            cmds.append(("TEXTCOLOR", (ci, 1), (ci, -1), TXT))
            if c.get("align") == "right":
                cmds.append(("ALIGN", (ci, 1), (ci, -1), "RIGHT"))
        for row in b["rows"]:
            cells = []
            for ci, (c, v) in enumerate(zip(cols, row)):
                v = "" if v is None else str(v)
                avail = widths[ci] - (0 if ci == last else 8) - 0.5
                st = self.S["tdm" if c.get("mono") else ("tdr" if c.get("align") == "right" else "td")]
                if c.get("hash") and C.is_hash(v) and pdfmetrics.stringWidth(v, st.fontName, st.fontSize) > avail:
                    split = None
                    for k in (2, 3, 4):      # break hashes into equal, aligned lines rather than ragged wraps
                        n = -(-len(v) // k)
                        parts = [v[i:i + n] for i in range(0, len(v), n)]
                        if pdfmetrics.stringWidth(parts[0], st.fontName, st.fontSize) <= avail:
                            split = "\n".join(parts)
                            break
                    if split:
                        cells.append(split)
                        continue
                if ("\n" not in v and covered(v, st.fontName)
                        and pdfmetrics.stringWidth(v, st.fontName, st.fontSize) <= avail):
                    cells.append(v)
                else:
                    cells.append(self.P(v, st.name))
            data.append(cells)
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle(cmds))
        return [t, Spacer(1, 9)]

    def stats(self, items):
        n = max(1, min(4, len(items)))
        cells, row = [], []
        cw = FRAME_W / n
        for k, v in items:
            row.append([self.P(v, "statv"), self.P(k, "statk")])
            if len(row) == n:
                cells.append(row)
                row = []
        if row:
            row += [""] * (n - len(row))
            cells.append(row)
        t = Table(cells, colWidths=[cw] * n, hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                               ("LINEABOVE", (0, 0), (-1, 0), 0.5, ROWLINE),
                               ("LINEBELOW", (0, -1), (-1, -1), 0.5, ROWLINE)] + _PAD0))
        return [Spacer(1, 2), t, Spacer(1, 6)]

    def note(self, text, tone):
        t = Table([[self.P(text, "note")]], colWidths=[FRAME_W], hAlign="LEFT")
        warn = tone == "warn"
        cmds = [("LINEBEFORE", (0, 0), (0, -1), 2.2, _hex("#b26a00") if warn else ACC),
                ("LEFTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if warn:
            cmds.append(("BACKGROUND", (0, 0), (-1, -1), _hex("#fdf6ea")))
        t.setStyle(TableStyle(cmds))
        return [t, Spacer(1, 7)]

    def _quoted(self, rows, widths, row_gap=0.0):
        """Shaded block with a left bar (verbatim material); one table row per line so it splits across pages."""
        t = Table(rows, colWidths=widths, hAlign="LEFT", splitInRow=1)
        cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), SHADE),
                ("LINEBEFORE", (0, 0), (0, -1), 2.2, RULE),
                ("LEFTPADDING", (0, 0), (-1, -1), 11), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), row_gap), ("BOTTOMPADDING", (0, 0), (-1, -1), row_gap),
                ("TOPPADDING", (0, 0), (-1, 0), 6), ("BOTTOMPADDING", (0, -1), (-1, -1), 7)]
        if row_gap:
            cmds.append(("LINEBELOW", (0, 0), (-1, -2), 0.8, colors.white))
        t.setStyle(TableStyle(cmds))
        return t

    def tail(self, b):
        out = []
        if b.get("more"):
            out.append(self.P(b["more"], "more"))
        if b.get("caption"):
            out.append(self.P(b["caption"], "caption"))
        return out

    def excerpt(self, b):
        lines = C.safe_text(b["text"]).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        rows = [[self.P(x if x.strip() else "\u00a0", "quote")] for x in lines] or [[self.P("\u00a0", "quote")]]
        out = [self._quoted(rows, [FRAME_W]), Spacer(1, 4)] + self.tail(b)
        if b.get("lines"):
            out += [Spacer(1, 3), self.kv(b["lines"])]
        out.append(Spacer(1, 7))
        return out

    def chat(self, b):
        out = [self.P(b["title"], "chat_title")]
        rows = [[[self.P(x["sender"], "chat_snd"), self.P(x["ts"], "chat_ts")], self.P(x["text"], "chat_txt")]
                for x in b["lines"]]
        if rows:
            out += [self._quoted(rows, [45 * mm, FRAME_W - 45 * mm], row_gap=4), Spacer(1, 4)]
        out += self.tail(b)
        if b.get("hash_lines"):
            out += [Spacer(1, 3), self.kv(b["hash_lines"])]
        out.append(Spacer(1, 7))
        return out

    def hexdump(self, b):
        out = []
        if b["rows"]:
            # one table row per block of 32 dump lines: splits cleanly across pages
            lines = [C.hex_line(r) for r in b["rows"]]
            rows = [[Preformatted("\n".join(lines[i:i + 32]), self.S["hex"])] for i in range(0, len(lines), 32)]
            out += [self._quoted(rows, [FRAME_W]), Spacer(1, 4)]
        out += self.tail(b)
        if b.get("note"):
            out.append(self.P(b["note"], "small"))
        if b.get("hash_lines"):
            out += [Spacer(1, 3), self.kv(b["hash_lines"])]
        out.append(Spacer(1, 7))
        return out

    def image(self, b):
        w, h = float(b["w"] or 1), float(b["h"] or 1)
        maxw, maxh = 70 * mm, 62 * mm
        sc = min(maxw / w, maxh / h)
        img = Image(io.BytesIO(b["jpeg"]), width=w * sc, height=h * sc, hAlign="LEFT")
        frame = Table([[img]], colWidths=[w * sc + 1], hAlign="LEFT")
        frame.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, RULE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        return [KeepTogether([frame, Spacer(1, 4), self.P(b["caption"], "caption")]), Spacer(1, 6)]

    def rich(self, b):
        style = b.get("style") or "body"
        st = self.S[style if style in self.S else "body"]
        out, any_deva = [], False
        for p in b["parts"]:
            base = MONO if p.get("mono") else (SANS_B if p.get("bold") else SANS)
            mk, deva = markup(p["text"], base)
            any_deva = any_deva or deva
            if base != SANS:
                mk = f'<font name="{base}"' + (' size="8"' if p.get("mono") else "") + f">{mk}</font>"
            color = p.get("color") or (C.COLOR_MUTED if p.get("muted") else None)
            if p.get("bold") and not color and style == "source":
                color = C.COLOR_TEXT
            if color:
                mk = f'<font color="{color}">{mk}</font>'
            if p.get("href") and p["href"] in self._dests:
                mk = f'<a href="#{p["href"]}" color="{C.COLOR_ACCENT}">{mk}</a>'
            out.append(mk)
        return Paragraph("".join(out), self.S[st.name + "+"] if any_deva else st)

    def findings_list(self, b):
        widths = [17 * mm, FRAME_W - 31 * mm, 14 * mm]
        data = [[self.P("Ref", "th"), self.P("Finding", "th"), self.P("Page", "thr")]]
        for r in b["rows"]:
            mk, deva = markup(r["ref"], SANS_B)
            ref = Paragraph(f'<a href="#{r["anchor"]}">{mk}</a>' if r["anchor"] in self._dests else mk,
                            self.S["fl_ref"])
            cell = [self.P(r["title"], "fl_title")]
            if r.get("line"):
                cell.append(self.P(r["line"], "fl_line"))
            data.append([ref, cell, _PageRef(self.counter, r["anchor"], self.S["tdr"])])
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 0.7, RULE),
                               ("LINEBELOW", (0, 1), (-1, -1), 0.4, ROWLINE),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)] + _PAD0))
        return [t, Spacer(1, 9)]

    def blocks(self, blocks, tech=False):
        """tech: annex / technical context (small upper-case sub-headings instead of body sub-headings)."""
        out = []
        prev = None
        for b in blocks:
            t = b["t"]
            if t == "p":
                st = b.get("style") or "normal"
                out.append(self.P(b["text"], {"normal": "body"}.get(st, st)))
            elif t == "subhead":
                out.append(self.P(b["text"].upper(), "subt") if tech else self.P(b["text"], "sub"))
            elif t == "heading":
                mk, deva = markup(b["text"], SANS_B)
                st = self.S["h2+" if deva else "h2"]
                toc = mk if self._in_toc(b["anchor"]) else None
                out.append(CondPageBreak(60 * mm))
                out.append(Heading(mk, st, b["level"] - 1, b["anchor"], b["text"], toc, rule=(0.5, RULE)))
            elif t == "kv":
                out += [self.kv(b["rows"], defs=b.get("style") == "defs"), Spacer(1, 8)]
            elif t == "stats":
                out += self.stats(b["items"])
            elif t == "list":
                for x in b["items"]:
                    mk, deva = markup(x, SANS)
                    out.append(Paragraph(mk, self.S["bullet+" if deva else "bullet"], bulletText="\u2022"))
                out.append(Spacer(1, 5))
            elif t == "table":
                out += self.table(b)
            elif t == "note":
                out += self.note(b["text"], b.get("tone"))
            elif t == "rich":
                out.append(self.rich(b))
            elif t == "comment":
                for para in b["text"].split("\n\n"):
                    if para.strip():
                        out.append(self.P(para.strip(), "comment"))
            elif t == "excerpt":
                out += self.excerpt(b)
            elif t == "chat":
                out += self.chat(b)
            elif t == "hex":
                out += self.hexdump(b)
            elif t == "image":
                out += self.image(b)
            elif t == "findings_list":
                out += self.findings_list(b)
            elif t == "refblock":
                out.append(CondPageBreak(42 * mm))
                mk, deva = markup(b["title"], SANS_B)
                p = Heading(f'<font color="{C.COLOR_PRIMARY}">{b["ref"]}</font>&nbsp;&nbsp;&nbsp;{mk}',
                            self.S["ref+" if deva else "ref"], 0, None, "", above=(6, 0.6, RULE))
                p._dest = b["anchor"]
                out.append(p)
                if b.get("note"):
                    out.append(self.P(b["note"], "small"))
                out += self.blocks(b["blocks"], True)
                out.append(Spacer(1, 8))
            elif t == "finding":
                mk, deva = markup(b["heading"], SANS_B)
                st = self.S["h3+" if deva else "h3"]
                toc = mk if self._in_toc(b["anchor"]) else None
                out.append(CondPageBreak(58 * mm))
                out.append(Heading(mk, st, b["level"] - 1, b["anchor"], b["heading"], toc,
                                   above=(9, 0.4, ROWLINE) if prev == "finding" else None))
                out += self.blocks(b["blocks"], self.m.get("layout") == "detailed")
                out.append(Spacer(1, 10))
            prev = t
        return out

    def _in_toc(self, anchor) -> bool:
        return anchor in self._toc_anchors

    # --- page decorations
    def draw_page(self, canv, doc, cover: bool):
        m = self.meta
        total = doc._counter.last
        canv.saveState()
        if m.get("marking"):
            for y in (PAGE_H - 11 * mm, 7.5 * mm):
                p = self.P(m["marking"], "mark")
                w, h = p.wrap(FRAME_W, 20)
                p.drawOn(canv, MX, y)
        canv.setStrokeColor(ROWLINE)
        canv.setLineWidth(0.4)
        if not cover:
            left = self.P(m["case_name"], "hdr")
            right = self.P(m["report_code"] + " \u00b7 " + m["title"], "hdrr")
            left.wrap(FRAME_W * 0.44, 20)
            right.wrap(FRAME_W * 0.54, 20)
            y = PAGE_H - 18.5 * mm
            if left.blPara is not None and len(getattr(left.blPara, "lines", [])) <= 1:
                left.drawOn(canv, MX, y)
            right.wrap(FRAME_W * 0.54, 20)
            if len(getattr(right.blPara, "lines", [])) <= 1:
                right.drawOn(canv, MX + FRAME_W * 0.46, y)
            canv.line(MX, y - 3.5, PAGE_W - MX, y - 3.5)
            fy = 14 * mm
            canv.line(MX, fy + 11, PAGE_W - MX, fy + 11)
            left = self.P(f"{m['report_code']} \u00b7 generated {m['generated_human']} \u00b7 {m['tool_line']}", "hdr")
            left.wrap(FRAME_W * 0.72, 20)
            left.drawOn(canv, MX, fy)
            pg = f"Page {doc.page} of {total if total else doc.page}"
            right = self.P(pg, "hdrr")
            right.wrap(FRAME_W * 0.28, 20)
            right.drawOn(canv, MX + FRAME_W * 0.72, fy)
        canv.restoreState()

    def cover(self, cv):
        story = [Spacer(1, 48 * mm), self.P(_spaced(cv["kicker"]), "kicker"), self.P(cv["title"], "ctitle"),
                 self.P(cv["subtitle"], "csub"),
                 HRFlowable(width="100%", thickness=0.6, color=RULE, spaceBefore=0, spaceAfter=18)]
        cells = [[self.P(_spaced(f["k"]), "clabel"), Spacer(1, 1.5), self.P(f["v"], "cvalue")] for f in cv["fields"]]
        if cells:
            if len(cells) % 2:
                cells.append("")
            rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]
            t = Table(rows, colWidths=[FRAME_W / 2] * 2, hAlign="LEFT")
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 18), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 14)]))
            story.append(t)
        story.append(TopPadder(self.P(cv["statement"], "cstate")))
        return story

    def section(self, sec):
        mk, deva = markup(sec["heading"], SANS_B)
        toc = mk if self._in_toc(sec["anchor"]) else None
        return [Heading(mk, self.S["h1+" if deva else "h1"], 0, sec["anchor"], sec["heading"], toc)] \
            + self.blocks(sec["blocks"], bool(sec.get("appendix")))

    def story(self, counter):
        m, story = self.m, []
        self.counter = counter
        self._toc_anchors = {t["anchor"] for t in m.get("toc_entries") or []}
        story.append(counter)
        cv = m.get("cover")
        if cv:
            story += self.cover(cv)
            story += [NextPageTemplate("body"), PageBreak()]
        for sec in m["sections"]:
            if sec.get("front"):
                story += self.section(sec)
                story += [NextPageTemplate("body"), PageBreak()]
        if m.get("toc"):
            story.append(self.P("Contents", "toctitle"))
            toc = TableOfContents(dotsMinLevel=0)
            toc.levelStyles = [
                ParagraphStyle("toc0", fontName=SANS_B, fontSize=10.5, leading=15, textColor=PRI, leftIndent=0,
                               firstLineIndent=0, spaceBefore=7, shaping=1),
                ParagraphStyle("toc1", fontName=SANS, fontSize=10, leading=15, textColor=TXT, leftIndent=14,
                               firstLineIndent=0, spaceBefore=2, shaping=1),
                ParagraphStyle("toc2", fontName=SANS, fontSize=9.2, leading=13.6, textColor=MUT, leftIndent=28,
                               firstLineIndent=0, shaping=1),
            ]
            story.append(toc)
            story += [NextPageTemplate("body"), PageBreak()]
        first = True
        for sec in m["sections"]:
            if sec.get("front"):
                continue
            if not first:
                story.append(PageBreak())
            first = False
            story += self.section(sec)
        return story


def render_pdf(model: dict) -> bytes:
    register_fonts()
    m = model["meta"]
    with _LOCK:
        counter = _PageCounter()
        r = _R(model, counter)
        fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="report-")
        os.close(fd)
        try:
            gen = float(m["generated_at"])

            class _Canvas(rl_canvas.Canvas):
                def __init__(self, *a, **k):
                    k["invariant"] = 1
                    super().__init__(*a, **k)
                    self._doc._timeStamp = _FixedTS(gen)

            doc = _Doc(tmp, counter, pagesize=A4, leftMargin=MX, rightMargin=MX, topMargin=MT, bottomMargin=MB,
                       title=f"{m['title']} \u2014 {m['case_name']}", author=m.get("examiner") or "",
                       subject=f"{m['case_name']} \u2014 forensic examination report {m['report_code']}",
                       creator=m["tool_line"], keywords=f"{m['report_code']}, {m['case_name']}",
                       invariant=1, lang=m.get("lang") or "en", initialFontName=SANS)
            frame = Frame(MX, MB, FRAME_W, PAGE_H - MT - MB, id="body", leftPadding=0, rightPadding=0,
                          topPadding=0, bottomPadding=0)
            doc.addPageTemplates([
                PageTemplate("cover" if model.get("cover") else "body0", frames=[frame],
                             onPage=lambda c, d: r.draw_page(c, d, bool(model.get("cover")))),
                PageTemplate("body", frames=[frame], onPage=lambda c, d: r.draw_page(c, d, False)),
            ])
            doc.multiBuild(r.story(counter), canvasmaker=_Canvas, maxPasses=12)
            with open(tmp, "rb") as f:
                return f.read()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
