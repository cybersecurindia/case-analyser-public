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
MX = 18 * mm                    # left/right margin
MT = 24 * mm                    # top margin (header above)
MB = 20 * mm                    # bottom margin (footer below)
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
        base = dict(fontName=SANS, fontSize=9.2, leading=13.2, textColor=TXT, splitLongWords=1, spaceAfter=0)
        base.update(kw)
        S[name] = ParagraphStyle(name, **base)
        S[name + "+"] = ParagraphStyle(name + "+", parent=S[name], shaping=1)

    st("body", spaceAfter=5)
    st("lead", fontSize=9.5, leading=13.8, textColor=_hex("#3a4350"), spaceAfter=6)
    st("muted", fontName=SANS_I, textColor=MUT, spaceAfter=5)
    st("small", fontSize=7.6, leading=10.4, textColor=MUT, spaceAfter=5)
    st("strong", fontName=SANS_B, spaceBefore=6, spaceAfter=2, keepWithNext=1)
    st("bullet", leftIndent=11, bulletIndent=2, spaceAfter=2.5, bulletFontName=SANS, bulletColor=ACC)
    st("h1", fontName=SANS_B, fontSize=16, leading=20, textColor=PRI, spaceAfter=12, keepWithNext=1)
    st("h2", fontName=SANS_B, fontSize=12.5, leading=16, textColor=PRI, spaceBefore=14, spaceAfter=7,
       keepWithNext=1)
    st("h3", fontName=SANS_B, fontSize=10.8, leading=14, textColor=TXT, spaceBefore=2, spaceAfter=3,
       keepWithNext=1, leftIndent=7)
    st("sub", fontName=SANS_B, fontSize=7.4, leading=10, textColor=ACC, spaceBefore=7, spaceAfter=2.5,
       keepWithNext=1)
    st("meta", fontSize=7.8, leading=11, textColor=MUT, spaceAfter=2, keepWithNext=1, leftIndent=7)
    st("k", fontName=SANS_B, fontSize=7.8, leading=10.4, textColor=MUT)
    st("v", fontSize=8.4, leading=11.2)
    st("vm", fontName=MONO, fontSize=7.8, leading=10.6)
    st("th", fontName=SANS_B, fontSize=7.4, leading=9.4, textColor=PRI)
    st("thr", fontName=SANS_B, fontSize=7.4, leading=9.4, textColor=PRI, alignment=TA_RIGHT)
    st("td", fontSize=7.6, leading=9.8)
    st("tdr", fontSize=7.6, leading=9.8, alignment=TA_RIGHT)
    st("tdm", fontName=MONO, fontSize=6.8, leading=9)
    st("statv", fontName=SANS_B, fontSize=12.5, leading=15, textColor=PRI)
    st("statk", fontSize=7.2, leading=9.2, textColor=MUT)
    st("note", fontSize=8.2, leading=11.2)
    st("comment", fontSize=9, leading=13, backColor=SHADE, borderColor=SHADE, borderWidth=0.1,
       borderPadding=(5, 6, 6, 6), leftIndent=6, rightIndent=6, spaceBefore=3, spaceAfter=9)
    st("quote", fontSize=9, leading=13.4, backColor=_hex("#fbfbf8"), borderColor=_hex("#d9d4c2"),
       borderWidth=0.6, borderPadding=(5, 6, 6, 6), leftIndent=6, rightIndent=6, spaceBefore=4, spaceAfter=10)
    st("chat_title", fontName=SANS_B, fontSize=8.2, leading=11, spaceAfter=2, keepWithNext=1)
    st("chat_ts", fontSize=7, leading=9.4, textColor=MUT)
    st("chat_snd", fontName=SANS_B, fontSize=7.8, leading=10)
    st("chat_txt", fontSize=8.2, leading=10.8)
    st("hex", fontName=MONO, fontSize=6.7, leading=8.6, spaceAfter=4)
    st("caption", fontSize=7.4, leading=10, textColor=MUT, spaceBefore=2, spaceAfter=6)
    st("kicker", fontName=SANS_B, fontSize=9, leading=12, textColor=ACC)
    st("ctitle", fontName=SANS_B, fontSize=24, leading=29, textColor=PRI, spaceBefore=6, spaceAfter=4)
    st("csub", fontSize=14, leading=18, textColor=MUT, spaceAfter=16)
    st("cstate", fontSize=7.8, leading=11, textColor=MUT)
    st("toctitle", fontName=SANS_B, fontSize=16, leading=20, textColor=PRI, spaceAfter=14)
    st("hdr", fontSize=7.2, leading=9, textColor=MUT)
    st("hdrr", fontSize=7.2, leading=9, textColor=MUT, alignment=TA_RIGHT)
    st("mark", fontName=SANS_B, fontSize=7.4, leading=9, textColor=MARK, alignment=TA_CENTER)
    return S


# ------------------------------------------------------------------------------- flowables
class Heading(Paragraph):
    """Paragraph that registers a PDF outline entry / TOC entry and draws an underline or a left bar."""

    def __init__(self, text_markup, style, level, key, plain, toc_markup=None, rule=None, bar=None):
        super().__init__(text_markup, style)
        self._bm = (level, key, plain, toc_markup)
        self._rule = rule
        self._bar = bar

    def draw(self):
        super().draw()
        c = self.canv
        if self._rule:
            width, color = self._rule
            c.saveState()
            c.setStrokeColor(color)
            c.setLineWidth(width)
            c.line(0, -3, self.width, -3)
            c.restoreState()
        if self._bar:
            c.saveState()
            c.setFillColor(self._bar)
            c.rect(0, -1, 3, self.height + 1, stroke=0, fill=1)
            c.restoreState()


class _PageCounter(Flowable):
    """Invisible indexing flowable: forces a second layout pass so 'Page X of Y' knows Y."""

    def __init__(self):
        super().__init__()
        self.last = None
        self.cur = None

    def isIndexing(self):
        return 1

    def isSatisfied(self):
        return self.cur is not None and self.cur == self.last

    def beforeBuild(self):
        self.last, self.cur = self.cur, None

    def afterBuild(self):
        pass

    def notify(self, kind, stuff):
        if kind == "PageCount":
            self.cur = stuff

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        pass


class _Doc(BaseDocTemplate):
    def __init__(self, filename, counter, **kw):
        super().__init__(filename, **kw)
        self._counter = counter

    def afterFlowable(self, fl):
        bm = getattr(fl, "_bm", None)
        if not bm:
            return
        level, key, plain, toc_markup = bm
        top = self.frame._y + fl.height + 4
        self.canv.bookmarkPage(key, fit="XYZ", left=0, top=min(top, PAGE_H))
        self.canv.addOutlineEntry(plain, key, level, closed=level >= 1)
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


# ------------------------------------------------------------------------------- renderer
class _R:
    def __init__(self, model: dict):
        self.m = model
        self.meta = model["meta"]
        self.S = _styles()

    def P(self, text, style="body", base=None):
        st = self.S[style]
        mk, deva = markup(text, base or st.fontName if st.fontName in _CMAP else SANS)
        return Paragraph(mk, self.S[style + "+"] if deva else st)

    # --- simple blocks
    def kv(self, rows, key_w=38 * mm, width=FRAME_W):
        if not rows:
            return Spacer(1, 0)
        data = []
        for r in rows:
            data.append([self.P(r["k"], "k"), self.P(r["v"], "vm" if r.get("mono") else "v")])
        t = Table(data, colWidths=[key_w, width - key_w], hAlign="LEFT", splitInRow=1)
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BACKGROUND", (0, 0), (0, -1), SHADE),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, ROWLINE),
            ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 2.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
        ]))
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
            ("BACKGROUND", (0, 0), (-1, 0), HEAD),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, ROWLINE),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ROWALT]),
            ("LEFTPADDING", (0, 0), (-1, -1), 3.2), ("RIGHTPADDING", (0, 0), (-1, -1), 3.2),
            ("TOPPADDING", (0, 0), (-1, -1), 2.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.8),
        ]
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
                avail = widths[ci] - 6.4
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
        return [t, Spacer(1, 6)]

    def stats(self, items):
        n = 4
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
        cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("GRID", (0, 0), (-1, -1), 3, colors.white)]
        for ri, r in enumerate(cells):
            for ci, cval in enumerate(r):
                if cval != "":
                    cmds.append(("BACKGROUND", (ci, ri), (ci, ri), SHADE))
        t.setStyle(TableStyle(cmds))
        return [t, Spacer(1, 8)]

    def note(self, text, tone):
        t = Table([[self.P(text, "note")]], colWidths=[FRAME_W], hAlign="LEFT")
        bar = ACC if tone != "warn" else _hex("#b26a00")
        bg = _hex("#eef4fb") if tone != "warn" else _hex("#fdf6ea")
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEBEFORE", (0, 0), (0, -1), 2.5, bar),
                               ("LEFTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 4),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        return [t, Spacer(1, 6)]

    def chat(self, b):
        out = [self.P(b["title"], "chat_title")]
        rows = [[self.P(x["ts"], "chat_ts"), self.P(x["sender"], "chat_snd"), self.P(x["text"], "chat_txt")]
                for x in b["lines"]]
        if rows:
            t = Table(rows, colWidths=[35 * mm, 27 * mm, FRAME_W - 62 * mm], hAlign="LEFT", splitInRow=1)
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("LINEBELOW", (0, 0), (-1, -1), 0.3, ROWLINE),
                                   ("BACKGROUND", (0, 0), (-1, -1), _hex("#fbfbf8")),
                                   ("LINEBEFORE", (0, 0), (0, -1), 2.5, _hex("#8a7f5a")),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            out += [t, Spacer(1, 4)]
        out.append(self.kv(b["hash_lines"]))
        return out

    def image(self, b):
        w, h = float(b["w"] or 1), float(b["h"] or 1)
        maxw, maxh = 62 * mm, 62 * mm
        sc = min(maxw / w, maxh / h)
        img = Image(io.BytesIO(b["jpeg"]), width=w * sc, height=h * sc, hAlign="LEFT")
        frame = Table([[img]], colWidths=[w * sc + 6], hAlign="LEFT")
        frame.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, RULE), ("LEFTPADDING", (0, 0), (-1, -1), 3),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 3),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        return [KeepTogether([frame, self.P(b["caption"], "caption")])]

    def blocks(self, blocks, in_finding=False):
        out = []
        for b in blocks:
            t = b["t"]
            if t == "p":
                st = b.get("style") or "normal"
                out.append(self.P(b["text"], {"normal": "body"}.get(st, st)))
            elif t == "subhead":
                out.append(self.P(b["text"].upper(), "sub"))
            elif t == "heading":
                mk, deva = markup(b["text"], SANS_B)
                st = self.S["h2+" if deva else "h2"]
                toc = mk if self._in_toc(b["anchor"]) else None
                out.append(CondPageBreak(40 * mm))
                out.append(Heading(mk, st, b["level"] - 1, b["anchor"], b["text"], toc, rule=(0.6, RULE)))
            elif t == "kv":
                out += [self.kv(b["rows"]), Spacer(1, 6)]
            elif t == "stats":
                out += self.stats(b["items"])
            elif t == "list":
                for x in b["items"]:
                    mk, deva = markup(x, SANS)
                    out.append(Paragraph(mk, self.S["bullet+" if deva else "bullet"], bulletText="\u2022"))
                out.append(Spacer(1, 4))
            elif t == "table":
                out += self.table(b)
            elif t == "note":
                out += self.note(b["text"], b.get("tone"))
            elif t == "meta":
                color = C.SIGNIFICANCE.get(b["sig"], ("", C.COLOR_ACCENT))[1]
                mk, deva = markup(b["text"], SANS)
                badge = (f'<font name="{SANS_B}" color="#ffffff" backColor="{color}">&nbsp;'
                         f'{b["sig_label"].upper()}&nbsp;</font>&nbsp;&nbsp;')
                out.append(Paragraph(badge + mk, self.S["meta+" if deva else "meta"]))
            elif t == "comment":
                out.append(self.P(b["text"], "comment"))
            elif t == "excerpt":
                out.append(self.P(b["text"], "quote"))
                out += [self.kv(b["lines"]), Spacer(1, 6)]
            elif t == "chat":
                out += self.chat(b)
                out.append(Spacer(1, 6))
            elif t == "hex":
                if b["rows"]:
                    # one table row per block of 32 dump lines: splits cleanly across pages
                    lines = [C.hex_line(r) for r in b["rows"]]
                    rows = [[Preformatted("\n".join(lines[i:i + 32]), self.S["hex"])] for i in range(0, len(lines), 32)]
                    box = Table(rows, colWidths=[FRAME_W], hAlign="LEFT")
                    box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), SHADE),
                                             ("BOX", (0, 0), (-1, -1), 0.4, ROWLINE),
                                             ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 1),
                                             ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                                             ("TOPPADDING", (0, 0), (-1, 0), 4), ("BOTTOMPADDING", (0, -1), (-1, -1), 3)]))
                    out += [box, Spacer(1, 3)]
                if b.get("note"):
                    out.append(self.P(b["note"], "small"))
                out += [self.kv(b["hash_lines"]), Spacer(1, 6)]
            elif t == "image":
                out += self.image(b)
            elif t == "finding":
                mk, deva = markup(b["heading"], SANS_B)
                st = self.S["h3+" if deva else "h3"]
                toc = mk if self._in_toc(b["anchor"]) else None
                color = _hex(C.SIGNIFICANCE.get(b["sig"], ("", C.COLOR_ACCENT))[1])
                out.append(CondPageBreak(55 * mm))
                out.append(Heading(mk, st, b["level"] - 1, b["anchor"], b["heading"], toc, bar=color))
                out += self.blocks(b["blocks"], True)
                out.append(Spacer(1, 4))
                out.append(HRFlowable(width="100%", thickness=0.5, color=RULE, spaceBefore=2, spaceAfter=10))
        return out

    def _in_toc(self, anchor) -> bool:
        return anchor in self._toc_anchors

    # --- page decorations
    def draw_page(self, canv, doc, cover: bool):
        m = self.meta
        total = doc._counter.last
        canv.saveState()
        if m.get("marking"):
            p = self.P(m["marking"], "mark")
            w, h = p.wrap(FRAME_W, 20)
            p.drawOn(canv, MX, PAGE_H - 10 * mm - h + 6)
            p = self.P(m["marking"], "mark")
            w, h = p.wrap(FRAME_W, 20)
            p.drawOn(canv, MX, 6 * mm)
        if not cover:
            left = self.P(m["case_name"], "hdr")
            right = self.P(m["report_code"] + " \u00b7 " + m["title"], "hdrr")
            lw, lh = left.wrap(FRAME_W * 0.48, 20)
            rw, rh = right.wrap(FRAME_W * 0.5, 20)
            y = PAGE_H - 17 * mm
            left.drawOn(canv, MX, y)
            right.drawOn(canv, MX + FRAME_W * 0.5, y)
            canv.setStrokeColor(RULE)
            canv.setLineWidth(0.5)
            canv.line(MX, y - 2.5, PAGE_W - MX, y - 2.5)
        canv.setStrokeColor(RULE)
        canv.setLineWidth(0.5)
        fy = 13 * mm
        canv.line(MX, fy + 9, PAGE_W - MX, fy + 9)
        left = self.P(f"{m['report_code']} \u00b7 generated {m['generated_utc']} \u00b7 {m['tool_line']}", "hdr")
        left.wrap(FRAME_W * 0.7, 20)
        left.drawOn(canv, MX, fy)
        pg = f"Page {doc.page} of {total if total else doc.page}"
        right = self.P(pg, "hdrr")
        right.wrap(FRAME_W * 0.3, 20)
        right.drawOn(canv, MX + FRAME_W * 0.7, fy)
        canv.restoreState()

    def story(self, counter):
        m, story = self.m, []
        self._toc_anchors = {t["anchor"] for t in m.get("toc_entries") or []}
        story.append(counter)
        cv = m.get("cover")
        if cv:
            story.append(Spacer(1, 18 * mm))
            story.append(HRFlowable(width="100%", thickness=4, color=PRI, spaceBefore=0, spaceAfter=10))
            story.append(self.P(cv["kicker"].upper(), "kicker"))
            story.append(self.P(cv["title"], "ctitle"))
            story.append(self.P(cv["subtitle"], "csub"))
            story.append(self.kv(cv["rows"], key_w=40 * mm, width=FRAME_W))
            story.append(TopPadder(self.P(cv["statement"], "cstate")))
            story.append(NextPageTemplate("body"))
            story.append(PageBreak())
        if m.get("toc"):
            story.append(self.P("Contents", "toctitle"))
            toc = TableOfContents(dotsMinLevel=0)
            toc.levelStyles = [
                ParagraphStyle("toc0", fontName=SANS_B, fontSize=9.6, leading=13, textColor=PRI, leftIndent=0,
                               firstLineIndent=0, spaceBefore=4, shaping=1),
                ParagraphStyle("toc1", fontName=SANS, fontSize=8.8, leading=13, textColor=TXT, leftIndent=12,
                               firstLineIndent=0, shaping=1),
                ParagraphStyle("toc2", fontName=SANS, fontSize=8.2, leading=12, textColor=MUT, leftIndent=24,
                               firstLineIndent=0, shaping=1),
            ]
            story.append(toc)
            story.append(NextPageTemplate("body"))
            story.append(PageBreak())
        for i, sec in enumerate(m["sections"]):
            if i > 0:
                story.append(PageBreak())
            mk, deva = markup(sec["heading"], SANS_B)
            toc = mk if self._in_toc(sec["anchor"]) else None
            story.append(Heading(mk, self.S["h1+" if deva else "h1"], 0, sec["anchor"], sec["heading"], toc,
                                 rule=(1.4, PRI)))
            story += self.blocks(sec["blocks"])
        return story


def render_pdf(model: dict) -> bytes:
    register_fonts()
    m = model["meta"]
    with _LOCK:
        r = _R(model)
        counter = _PageCounter()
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
