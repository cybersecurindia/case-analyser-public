"""Build the Arcanix MIRA documentation PDF from the Markdown chapters in docs/manual/src.

    .venv/bin/python docs/manual/build_manual.py [--out docs/manual/Arcanix_MIRA_Documentation.pdf]

The chapters are plain Markdown files (docs/manual/src/*.md, read in file-name order). Supported subset:

    # Part title                      part divider page (a part whose title starts with "Appendix" switches the
                                      chapter numbering to letters A, B, ...)
    ## Chapter title                  new page, numbered 1, 2, 3 ... (or A, B ... in the appendices)
    ### Section / #### Subsection     numbered 3.1 / unnumbered
    paragraphs, - / * bullets, 1. numbered lists (nested by two-space indentation)
    | pipe | tables |                 first row = header; column widths follow the text lengths
    ```fenced code```
    > **Note:** ... / > **Limit:** ... / > **Important:** ...     shaded call-out boxes
    ![Caption](img/file.jpg)          figure, numbered "Figure N", scaled to the text width
    ![Caption](img/file.jpg){width=60%}
    inline **bold**, *italic*, `code`, [text](link) (link shown as text)
    <!-- comments --> are ignored; a line "\\pagebreak" forces a new page.
    Text between a "# Part" heading and its first "##" chapter is printed on the part's divider page.

Devanagari words are set in Noto Sans Devanagari and shaped with uharfbuzz (keep them separated from Latin text by
spaces). Characters missing from Noto Sans (arrows, <=, >=) are taken from Noto Sans Mono. A figure that does not fit
on the rest of a page is scaled down to as little as 60 % before it is moved to the next page.

The title page shows the version from analyser/core/version.py, the build date and the git commit the
documentation was generated from. Fonts: the Noto fonts bundled with the report renderer
(analyser/features/report_render/fonts, SIL OFL 1.1). The build fails if a character used in the text has no glyph
in the font that renders it (so no "tofu" boxes reach the PDF).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import glob
import os
import re
import subprocess
import sys

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Preformatted, Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(HERE, "src")
FONTS = os.path.join(ROOT, "analyser", "features", "report_render", "fonts")
DEFAULT_OUT = os.path.join(HERE, "Arcanix_MIRA_Documentation.pdf")

# ------------------------------------------------------------------------------------------------ fonts
pdfmetrics.registerFont(TTFont("Noto", os.path.join(FONTS, "NotoSans-Regular.ttf"), shapable=False))
pdfmetrics.registerFont(TTFont("Noto-Bold", os.path.join(FONTS, "NotoSans-Bold.ttf"), shapable=False))
pdfmetrics.registerFont(TTFont("Noto-Italic", os.path.join(FONTS, "NotoSans-Italic.ttf"), shapable=False))
pdfmetrics.registerFont(TTFont("NotoMono", os.path.join(FONTS, "NotoSansMono-Regular.ttf"), shapable=False))
# Devanagari: shaped with uharfbuzz when it is installed (conjuncts, vowel-sign reordering), as in court reports
pdfmetrics.registerFont(TTFont("NotoDeva", os.path.join(FONTS, "NotoSansDevanagari-Regular.ttf"), shapable=True))
pdfmetrics.registerFont(TTFont("NotoDeva-Bold", os.path.join(FONTS, "NotoSansDevanagari-Bold.ttf"), shapable=True))
for _n in ("NotoDeva", "NotoDeva-Bold"):
    pdfmetrics.getFont(_n).hbFont(10)       # initialises the shaper state of the face
pdfmetrics.registerFontFamily("NotoDeva", normal="NotoDeva", bold="NotoDeva-Bold", italic="NotoDeva",
                              boldItalic="NotoDeva-Bold")
try:   # never form Latin ligatures when a paragraph is shaped (same setting as the court-report renderer)
    from reportlab.pdfbase import ttfonts as _ttf
    _d = _ttf.shapeFragWord.__defaults__
    if _d and isinstance(_d[0], dict):
        _d[0]["liga"] = False
        _d[0]["dlig"] = False
except Exception:  # noqa: BLE001
    pass
pdfmetrics.registerFontFamily("Noto", normal="Noto", bold="Noto-Bold", italic="Noto-Italic", boldItalic="Noto-Bold")
pdfmetrics.registerFontFamily("NotoMono", normal="NotoMono", bold="NotoMono", italic="NotoMono", boldItalic="NotoMono")


def _cmap(fname):
    from reportlab.pdfbase.ttfonts import TTFontFile
    return set(TTFontFile(os.path.join(FONTS, fname)).charToGlyph.keys())


_SANS_CMAP = _cmap("NotoSans-Regular.ttf")
_MONO_CMAP = _cmap("NotoSansMono-Regular.ttf")
#: characters missing from Noto Sans (arrows, <=, >=, ~=) are taken from Noto Sans Mono, which has them
FALLBACK = {chr(c) for c in _MONO_CMAP - _SANS_CMAP if c > 0x2000}
_DEVA_CMAP = _cmap("NotoSansDevanagari-Regular.ttf")
_DEVA_RE = re.compile("([\u0900-\u097F\uA8E0-\uA8FF\u1CD0-\u1CFF]+)")
_FALLBACK_RE = re.compile("([" + re.escape("".join(sorted(FALLBACK))) + "])") if FALLBACK else None

# ------------------------------------------------------------------------------------------------ colours / styles
INK = colors.HexColor("#1b1f24")
MUTED = colors.HexColor("#5b6470")
ACCENT = colors.HexColor("#2B2563")    # Arcanix indigo (packaging/branding, tools/branding/make_branding.py)
RULE = colors.HexColor("#c9d1db")
HEAD_BG = colors.HexColor("#e8eef5")
ZEBRA = colors.HexColor("#f6f8fa")
CODE_BG = colors.HexColor("#f3f4f6")
NOTE = {"note": (colors.HexColor("#eaf2fb"), colors.HexColor("#2f6fb3")),
        "tip": (colors.HexColor("#eaf7ef"), colors.HexColor("#2e8b57")),
        "limit": (colors.HexColor("#fff6e5"), colors.HexColor("#c57f00")),
        "important": (colors.HexColor("#fdecec"), colors.HexColor("#b42318"))}

PAGE_W, PAGE_H = A4
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 22 * mm, 20 * mm, 24 * mm, 22 * mm
FRAME_W = PAGE_W - MARGIN_L - MARGIN_R
FRAME_H = PAGE_H - MARGIN_T - MARGIN_B


def _ps(name, **kw) -> ParagraphStyle:
    base = dict(fontName="Noto", fontSize=9.6, leading=13.6, textColor=INK, spaceAfter=5)
    base.update(kw)
    return ParagraphStyle(name, **base)


ST = {
    "body": _ps("body"),
    "small": _ps("small", fontSize=8.2, leading=11, textColor=MUTED),
    "cell": _ps("cell", fontSize=8.2, leading=10.6, spaceAfter=0),
    "cellh": _ps("cellh", fontName="Noto-Bold", fontSize=8.2, leading=10.6, spaceAfter=0, textColor=ACCENT),
    "bullet": _ps("bullet", leftIndent=14, bulletIndent=3, spaceAfter=2.5),
    "bullet2": _ps("bullet2", leftIndent=28, bulletIndent=17, spaceAfter=2),
    "H1": _ps("H1", fontName="Noto-Bold", fontSize=20, leading=25, textColor=ACCENT, spaceBefore=0, spaceAfter=10),
    "H2": _ps("H2", fontName="Noto-Bold", fontSize=13.2, leading=17, textColor=ACCENT, spaceBefore=10, spaceAfter=5),
    "H3": _ps("H3", fontName="Noto-Bold", fontSize=10.6, leading=14, textColor=INK, spaceBefore=7, spaceAfter=3),
    "Part": _ps("Part", fontName="Noto-Bold", fontSize=28, leading=34, textColor=ACCENT, alignment=TA_LEFT),
    "PartNo": _ps("PartNo", fontName="Noto", fontSize=13, leading=16, textColor=MUTED, spaceAfter=6),
    "PartIntro": _ps("PartIntro", fontSize=10.5, leading=15, textColor=MUTED),
    "caption": _ps("caption", fontName="Noto-Italic", fontSize=8.4, leading=11, textColor=MUTED, alignment=TA_CENTER,
                   spaceBefore=3, spaceAfter=10),
    "code": _ps("code", fontName="NotoMono", fontSize=7.6, leading=9.8, textColor=INK),
    "note": _ps("note", fontSize=9, leading=12.6, spaceAfter=0),
    "toc_title": _ps("toc_title", fontName="Noto-Bold", fontSize=20, leading=25, textColor=ACCENT, spaceAfter=12),
}
TOC_STYLES = [
    _ps("toc0", fontName="Noto-Bold", fontSize=10.5, leading=14, spaceBefore=8, textColor=ACCENT, leftIndent=0),
    _ps("toc1", fontName="Noto-Bold", fontSize=9.4, leading=12.5, leftIndent=12, spaceBefore=2),
    _ps("toc2", fontSize=8.8, leading=11.4, leftIndent=30, spaceAfter=0, textColor=INK),
]


# ------------------------------------------------------------------------------------------------ inline markdown
def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITAL_RE = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def inline(s: str, wrap_code: bool = True) -> str:
    """Markdown inline -> ReportLab paragraph markup (code spans are protected from the other rules)."""
    codes: list[str] = []

    def keep(m):
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    s = _CODE_RE.sub(keep, s)
    s = _LINK_RE.sub(lambda m: m.group(1), s)
    s = esc(s)
    s = _BOLD_RE.sub(r"<b>\1</b>", s)
    s = _ITAL_RE.sub(r"<i>\1</i>", s)
    if _FALLBACK_RE:
        # the mono face draws arrows small; enlarge them so they sit at text size
        s = _FALLBACK_RE.sub(lambda m: '<font name="NotoMono" size="%s">%s</font>'
                             % ("+3" if 0x2190 <= ord(m.group(1)) <= 0x21FF else "+1", m.group(1)), s)

    def put(m):
        c = esc(codes[int(m.group(1))])
        # allow long paths / identifiers to wrap after separators
        if wrap_code:   # zero-width break points (not in shaped paragraphs, where they would show as spaces)
            c = re.sub(r"([/_.\\])", "\\1\u200b", c)
        return f'<font name="NotoMono" size="0.92em" color="#24292f">{c}</font>'

    s = re.sub("\x00(\\d+)\x00", put, s)
    s = _DEVA_RE.sub(r'<font name="NotoDeva">\1</font>', s)
    return s.replace("0.92em", "8.6")


def has_deva(s: str) -> bool:
    return bool(_DEVA_RE.search(s))


_SHAPED: dict[str, ParagraphStyle] = {}


def shaped(style: ParagraphStyle) -> ParagraphStyle:
    """Copy of a style with HarfBuzz shaping on (only for paragraphs that contain Devanagari)."""
    # ReportLab shapes a paragraph only when the style's own font is shapable, so the style font is the Devanagari
    # face and the Latin text is wrapped back into the style's original font (see P()).
    if style.name not in _SHAPED:
        _SHAPED[style.name] = ParagraphStyle(style.name + "+deva", parent=style, shaping=1, fontName="NotoDeva")
    return _SHAPED[style.name]


def P(md: str, style: ParagraphStyle, **kw) -> Paragraph:
    if has_deva(md):
        # ReportLab shapes a whole word with the font of its first character: a word mixing Latin and Devanagari
        # (e.g. a quoted Hindi word) would be shaped with the Latin face. Keep Devanagari words space-separated.
        for m in _DEVA_RE.finditer(md):
            a, b = m.start(), m.end()
            if (a and not md[a - 1].isspace()) or (b < len(md) and not md[b].isspace()):
                raise SystemExit(f"Devanagari word must be separated by spaces: ...{md[max(0, a - 20):b + 20]}...")
        return Paragraph(f'<font name="{style.fontName}">{inline(md, wrap_code=False)}</font>', shaped(style), **kw)
    return Paragraph(inline(md), style, **kw)


# ------------------------------------------------------------------------------------------------ flowables
class Rule(Flowable):
    def __init__(self, width, color=RULE, thickness=0.6, space=4):
        super().__init__()
        self.width, self.color, self.thickness, self.space = width, color, thickness, space

    def wrap(self, aw, ah):
        return self.width, self.space * 2

    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(0, self.space, self.width, self.space)


class Heading(Paragraph):
    """Paragraph that reports itself to the TOC / outline (level, plain text, key)."""

    def __init__(self, text, style, level, plain, key):
        super().__init__(text, style)
        self.toc_level, self.toc_text, self.toc_key = level, plain, key


class ChapterMark(Flowable):
    """Zero-size marker carrying the running-header text of the chapter that starts here."""

    def __init__(self, text):
        super().__init__()
        self.text = text

    def wrap(self, aw, ah):
        return 0, 0

    def draw(self):
        pass


class Figure(Flowable):
    """Picture with a thin frame and its caption. When the picture does not fit in the space left on the page but
    would fit at >= 60 % of its natural size, it is scaled down instead of leaving the rest of the page empty."""

    MIN_SCALE = 0.6

    def __init__(self, path, iw, ih, maxw, maxh, caption: Paragraph):
        super().__init__()
        self.path, self.caption = path, caption
        s = min(maxw / iw, maxh / ih)
        self.nw, self.nh = iw * s, ih * s
        self.w, self.h = self.nw, self.nh

    def wrap(self, aw, ah):
        _, ch = self.caption.wrap(aw, ah)
        self.ch = ch
        need = self.nh + ch + 12
        if need > ah and ah - ch - 12 >= self.MIN_SCALE * self.nh:
            f = (ah - ch - 12) / self.nh
        else:
            f = 1.0
        self.w, self.h = self.nw * f, self.nh * f
        self.aw = aw
        return aw, self.h + ch + 12

    def draw(self):
        c = self.canv
        x = (self.aw - self.w) / 2
        y = self.ch + 8
        c.drawImage(self.path, x, y, self.w, self.h)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.rect(x - 1, y - 1, self.w + 2, self.h + 2, stroke=1, fill=0)
        self.caption.drawOn(c, 0, 2)


# ------------------------------------------------------------------------------------------------ document
class ManualDoc(BaseDocTemplate):
    def __init__(self, filename, meta, **kw):
        super().__init__(filename, pagesize=A4, leftMargin=MARGIN_L, rightMargin=MARGIN_R, topMargin=MARGIN_T,
                         bottomMargin=MARGIN_B, title=meta["title"], author="Arcanix MIRA project",
                         subject="Product documentation", creator="docs/manual/build_manual.py", **kw)
        self.meta = meta
        self.chapter = ""
        frame = Frame(MARGIN_L, MARGIN_B, FRAME_W, FRAME_H, id="f", leftPadding=0, rightPadding=0, topPadding=0,
                      bottomPadding=0)
        self.addPageTemplates([
            PageTemplate(id="title", frames=[frame], onPage=self._title_page),
            PageTemplate(id="plain", frames=[frame], onPageEnd=self._plain_page),
            PageTemplate(id="body", frames=[frame], onPageEnd=self._body_page),
        ])

    # page decorations
    def _title_page(self, canv, doc):
        canv.saveState()
        canv.setFillColor(ACCENT)
        canv.rect(0, PAGE_H - 70 * mm, PAGE_W, 70 * mm, stroke=0, fill=1)
        mark = os.path.join(os.path.dirname(os.path.dirname(HERE)), "packaging", "branding", "arcanix-mira-mark.png")
        if os.path.isfile(mark):            # brand mark (tools/branding/make_branding.py), top right of the band
            canv.drawImage(mark, PAGE_W - MARGIN_R - 26 * mm, PAGE_H - 48 * mm, 26 * mm, 26 * mm, mask="auto")
        canv.restoreState()

    def _footer(self, canv, page_label):
        canv.saveState()
        canv.setStrokeColor(RULE)
        canv.setLineWidth(0.5)
        canv.line(MARGIN_L, MARGIN_B - 8 * mm, PAGE_W - MARGIN_R, MARGIN_B - 8 * mm)
        canv.setFont("Noto", 7.6)
        canv.setFillColor(MUTED)
        canv.drawString(MARGIN_L, MARGIN_B - 12 * mm,
                        f"Arcanix MIRA {self.meta['version']} documentation  \u00b7  commit {self.meta['sha']}")
        canv.drawRightString(PAGE_W - MARGIN_R, MARGIN_B - 12 * mm, page_label)
        canv.restoreState()

    def _plain_page(self, canv, doc):
        self._footer(canv, f"Page {doc.page}")

    def _body_page(self, canv, doc):
        canv.saveState()
        canv.setFont("Noto", 7.6)
        canv.setFillColor(MUTED)
        canv.drawString(MARGIN_L, PAGE_H - MARGIN_T + 9 * mm, "Arcanix MIRA \u2014 MIRA Process and MIRA Examine")
        canv.drawRightString(PAGE_W - MARGIN_R, PAGE_H - MARGIN_T + 9 * mm, self.chapter[:95])
        canv.setStrokeColor(RULE)
        canv.setLineWidth(0.5)
        canv.line(MARGIN_L, PAGE_H - MARGIN_T + 7 * mm, PAGE_W - MARGIN_R, PAGE_H - MARGIN_T + 7 * mm)
        canv.restoreState()
        self._footer(canv, f"Page {doc.page}")

    def afterFlowable(self, flowable):
        if isinstance(flowable, ChapterMark):
            self.chapter = flowable.text
        if isinstance(flowable, Heading):
            lvl, text, key = flowable.toc_level, flowable.toc_text, flowable.toc_key
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(text, key, level=lvl, closed=lvl >= 1)
            if lvl <= 2:
                self.notify("TOCEntry", (lvl, esc(text), self.page, key))


# ------------------------------------------------------------------------------------------------ markdown blocks
class Builder:
    def __init__(self, meta):
        self.meta = meta
        self.story: list = []
        self.part_no = 0
        self.chap_no = 0
        self.sec_no = 0
        self.fig_no = 0
        self.letters = False
        self.key_no = 0
        self.used_chars: dict[str, set[str]] = {"Noto": set(), "NotoMono": set(), "Heading": set()}
        self.missing_images: list[str] = []

    # helpers ------------------------------------------------------------------
    def _key(self):
        self.key_no += 1
        return f"k{self.key_no}"

    def _track(self, text, font="Noto"):
        self.used_chars[font].update(text)

    def para(self, md, style="body"):
        if getattr(self, "pending_part_intro", False):     # text between a part title and its first chapter
            style = "PartIntro"
        self._track(re.sub(r"`[^`]*`", "", md))
        for c in _CODE_RE.findall(md):
            self._track(c, "NotoMono")
        self.story.append(P(md, ST[style]))

    # block handlers -------------------------------------------------------------
    def part(self, title):
        self.part_no += 1
        if title.lower().startswith("appendi"):
            self.letters = True
            self.chap_no = 0
        roman = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"][self.part_no - 1]
        label = "" if self.letters else f"Part {roman}"
        self.story += [NextPageTemplate("plain"), PageBreak(), Spacer(1, 70 * mm)]
        if label:
            self.story.append(Paragraph(label, ST["PartNo"]))
        plain = f"{label} \u2014 {title}" if label else title
        self._track(plain, "Heading")
        self.story += [Heading(esc(title), ST["Part"], 0, plain, self._key()), Spacer(1, 4 * mm),
                       Rule(FRAME_W, ACCENT, 1.2), Spacer(1, 6 * mm)]
        self.pending_part_intro = True

    def chapter(self, title):
        self.pending_part_intro = False
        self.chap_no += 1
        self.sec_no = 0
        num = chr(64 + self.chap_no) if self.letters else str(self.chap_no)
        prefix = f"Appendix {num}" if self.letters else num
        self.cur_chap = num
        plain = f"{prefix}. {title}" if not self.letters else f"{prefix} \u2014 {title}"
        self._track(plain, "Heading")
        self.story += [NextPageTemplate("body"), PageBreak(), ChapterMark(plain),
                       Heading(esc(plain), ST["H1"], 1, plain, self._key()), Rule(FRAME_W, RULE, 0.8, 2),
                       Spacer(1, 3 * mm)]

    def section(self, title):
        self.sec_no += 1
        plain = f"{self.cur_chap}.{self.sec_no} {title}"
        self._track(plain, "Heading")
        self.story += [CondPageBreak(38 * mm), Heading(inline(plain), ST["H2"], 2, re.sub(r"[`*]", "", plain),
                                                       self._key())]

    def subsection(self, title):
        self._track(title)
        self.story += [CondPageBreak(25 * mm), Heading(inline(title), ST["H3"], 3, re.sub(r"[`*]", "", title),
                                                       self._key())]

    def bullets(self, items):
        for depth, ordered, n, text in items:
            style = "bullet" if depth == 0 else "bullet2"
            bullet = f"{n}." if ordered else ("\u2022" if depth == 0 else "\u2013")
            self._track(re.sub(r"`[^`]*`", "", text))
            for c in _CODE_RE.findall(text):
                self._track(c, "NotoMono")
            self.story.append(P(text, ST[style], bulletText=bullet))
        self.story.append(Spacer(1, 2.5))

    def code(self, lines):
        text = "\n".join(lines)
        self._track(text, "NotoMono")
        pre = Preformatted(text, ST["code"], maxLineLength=118, newLineChars="")
        t = Table([[pre]], colWidths=[FRAME_W])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODE_BG), ("BOX", (0, 0), (-1, -1), 0.4, RULE),
                               ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        self.story += [t, Spacer(1, 6)]

    def note(self, lines):
        text = " ".join(x.strip() for x in lines).strip()
        m = re.match(r"\*\*(Note|Tip|Limit|Limits|Caution|Important|Warning)[:.]?\*\*:?\s*", text, re.I)
        kind = "note"
        if m:
            w = m.group(1).lower()
            kind = {"limits": "limit", "caution": "limit", "warning": "important"}.get(w, w)
        bg, edge = NOTE[kind]
        self._track(re.sub(r"`[^`]*`", "", text))
        for c in _CODE_RE.findall(text):
            self._track(c, "NotoMono")
        p = P(text, ST["note"])
        t = Table([[p]], colWidths=[FRAME_W - 2])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEBEFORE", (0, 0), (0, -1), 3, edge),
                               ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                               ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        self.story += [Spacer(1, 2), t, Spacer(1, 7)]

    def table(self, rows):
        ncol = max(len(r) for r in rows)
        rows = [r + [""] * (ncol - len(r)) for r in rows]
        for r in rows:
            for c in r:
                self._track(re.sub(r"`[^`]*`", "", c))
                for cc in _CODE_RE.findall(c):
                    self._track(cc, "NotoMono")
        # column widths from text length (sqrt-damped), min 9 % each
        lens = []
        for j in range(ncol):
            longest = max(len(re.sub(r"[`*]", "", r[j])) for r in rows)
            avg = sum(len(r[j]) for r in rows) / len(rows)
            lens.append(max(4.0, (0.55 * avg + 0.45 * min(longest, 80)) ** 0.85))
        tot = sum(lens)
        w = [max(0.09, x / tot) for x in lens]
        s = sum(w)
        widths = [FRAME_W * x / s for x in w]
        # every column at least as wide as its longest word (so words are not broken), at most 40 % of the width
        mins = []
        for j in range(ncol):
            words = [t for r in rows for t in re.sub(r"[`*]", "", r[j]).split()]
            longest = max((pdfmetrics.stringWidth(t, "Noto-Bold", 8.2) for t in words), default=0) + 9
            mins.append(min(longest, FRAME_W * 0.4))
        for _ in range(5):
            short = [j for j in range(ncol) if widths[j] < mins[j]]
            if not short:
                break
            need = sum(mins[j] - widths[j] for j in short)
            rest = [j for j in range(ncol) if j not in short and widths[j] > mins[j]]
            spare = sum(widths[j] - mins[j] for j in rest)
            if spare <= 0:
                break
            take = min(need, spare)
            for j in short:
                widths[j] = widths[j] + (mins[j] - widths[j]) * take / need
            for j in rest:
                widths[j] -= (widths[j] - mins[j]) * take / spare
        data = [[P(c, ST["cellh"] if i == 0 else ST["cell"]) for c in r] for i, r in enumerate(rows)]
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        style = [("BACKGROUND", (0, 0), (-1, 0), HEAD_BG), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT),
                 ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        for i in range(2, len(rows), 2):
            style.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
        t.setStyle(TableStyle(style))
        self.story += [t, Spacer(1, 8)]

    def figure(self, caption, path, width_pct=None):
        self.fig_no += 1
        full = os.path.join(HERE, path)
        cap = f"Figure {self.fig_no}. {caption}"
        self._track(cap)
        if not os.path.exists(full):
            self.missing_images.append(path)
            self.para(f"[missing figure: {path}]")
            return
        from PIL import Image as PILImage
        with PILImage.open(full) as im:
            iw, ih = im.size
        maxw = FRAME_W * (width_pct / 100.0 if width_pct else 1.0)
        maxh = FRAME_H * 0.62
        self.story += [Spacer(1, 3), Figure(full, iw, ih, maxw, maxh, P(cap, ST["caption"]))]

    # parsing ------------------------------------------------------------------
    def feed(self, text: str):
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        lines = text.split("\n")
        i = 0
        para: list[str] = []

        def flush():
            if para:
                self.para(" ".join(x.strip() for x in para))
                para.clear()

        while i < len(lines):
            ln = lines[i]
            st = ln.strip()
            if not st:
                flush()
                i += 1
                continue
            if st == "\\pagebreak":
                flush()
                self.story.append(PageBreak())
                i += 1
                continue
            if st.startswith("```"):
                flush()
                buf = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    buf.append(lines[i].rstrip())
                    i += 1
                self.code(buf)
                i += 1
                continue
            m = re.match(r"^(#{1,4})\s+(.*)$", st)
            if m:
                flush()
                lvl, title = len(m.group(1)), m.group(2).strip()
                {1: self.part, 2: self.chapter, 3: self.section, 4: self.subsection}[lvl](title)
                i += 1
                continue
            m = re.match(r"^!\[(.*?)\]\((.*?)\)(\{width=(\d+)%\})?$", st)
            if m:
                flush()
                self.figure(m.group(1), m.group(2), int(m.group(4)) if m.group(4) else None)
                i += 1
                continue
            if st.startswith(">"):
                flush()
                buf = []
                while i < len(lines) and lines[i].strip().startswith(">"):
                    buf.append(lines[i].strip()[1:])
                    i += 1
                self.note(buf)
                continue
            if st.startswith("|"):
                flush()
                rows = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    cells = [c.strip() for c in re.split(r"(?<!\\)\|", lines[i].strip().strip("|"))]
                    cells = [c.replace("\\|", "|") for c in cells]
                    if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                        rows.append(cells)
                    i += 1
                self.table(rows)
                continue
            if re.match(r"^(\s*)([-*]|\d+\.)\s+", ln):
                flush()
                items = []
                while i < len(lines):
                    m2 = re.match(r"^(\s*)([-*]|(\d+)\.)\s+(.*)$", lines[i])
                    if m2:
                        depth = 1 if len(m2.group(1)) >= 2 else 0
                        items.append([depth, m2.group(3) is not None, m2.group(3), m2.group(4).strip()])
                        i += 1
                        continue
                    if lines[i].strip() and lines[i].startswith("  ") and items:   # continuation line
                        items[-1][3] += " " + lines[i].strip()
                        i += 1
                        continue
                    break
                self.bullets(items)
                continue
            para.append(ln)
            i += 1
        flush()


# ------------------------------------------------------------------------------------------------ front matter
def git(*args) -> str:
    try:
        r = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def read_meta() -> dict:
    sys.path.insert(0, ROOT)
    from analyser.core import version as v   # noqa: E402  (single source of the version)
    sha = git("rev-parse", "--short=7", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    return {"title": "Arcanix MIRA \u2014 Product Documentation", "version": v.__version__,
            "tool": getattr(v, "TOOL_NAME", "Arcanix MIRA"), "sha": sha, "dirty": dirty,
            "commit_date": git("log", "-1", "--format=%cs", "HEAD"),
            "date": _dt.datetime.now(_dt.timezone.utc).strftime("%d %B %Y")}


def front_matter(b: Builder):
    m = b.meta
    s = b.story
    white = ParagraphStyle("w", parent=ST["Part"], textColor=colors.white, fontSize=34, leading=40)
    s += [Spacer(1, 22 * mm), Paragraph("Arcanix MIRA", white),
          Paragraph("Multi-source Investigation &amp; Review Analyzer",
                    ParagraphStyle("wf", parent=ST["PartIntro"],
                                   textColor=colors.white, fontSize=11.5, leading=15)),
          Paragraph("MIRA Process and MIRA Examine",
                    ParagraphStyle("w2", parent=ST["PartIntro"], textColor=colors.white, fontSize=15, leading=20)),
          Spacer(1, 48 * mm),
          Paragraph("Product documentation", ParagraphStyle("t1", parent=ST["H1"], fontSize=22, leading=28)),
          Paragraph("Installation, processing, examination, review and court workflow, administration and "
                    "validation", ST["PartIntro"]),
          Spacer(1, 14 * mm)]
    rows = [["Product version", f"{m['version']} (analyser/core/version.py)"],
            ["Documentation built", m["date"]],
            ["Source", f"Documentation generated from the codebase at commit {m['sha']}"
                       + (f" (committed {m['commit_date']})" if m["commit_date"] else "")
                       + ("; the working tree had uncommitted changes when this PDF was generated" if m["dirty"]
                          else "")],
            ["Regenerate with", ".venv/bin/python docs/manual/build_manual.py"]]
    t = Table([[Paragraph(f"<b>{esc(a)}</b>", ST["cell"]), Paragraph(esc(c), ST["cell"])] for a, c in rows],
              colWidths=[42 * mm, FRAME_W - 42 * mm], hAlign="LEFT")
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    s += [t, Spacer(1, 16 * mm),
          Paragraph("This document describes only what exists in the code and in the project documentation at the "
                    "commit named above. Where a function has been tested only on synthetic data, or is an "
                    "investigative aid rather than a finding, the text says so. It is not an accreditation, a "
                    "certification or legal advice.", ST["small"])]
    for ch in "Arcanix MIRA Product documentation" + "".join(a + c for a, c in rows):
        b.used_chars["Noto"].add(ch)
    # table of contents
    toc = TableOfContents()
    toc.levelStyles = TOC_STYLES
    toc.dotsMinLevel = 1
    s += [NextPageTemplate("plain"), PageBreak(), Paragraph("Contents", ST["toc_title"]), toc]


# ------------------------------------------------------------------------------------------------ glyph check
def check_glyphs(b: Builder) -> list[str]:
    from reportlab.pdfbase.ttfonts import TTFontFile
    problems = []
    for font, fname in (("Noto", "NotoSans-Regular.ttf"), ("NotoMono", "NotoSansMono-Regular.ttf"),
                        ("Heading", "NotoSans-Bold.ttf")):
        ff = TTFontFile(os.path.join(FONTS, fname))
        cmap = set(ff.charToGlyph.keys())
        missing = sorted({c for c in b.used_chars[font] if ord(c) > 31 and ord(c) not in cmap
                          and c not in "\u200b\x00" and not (font == "Noto" and c in FALLBACK)
                          and not (font in ("Noto", "NotoMono") and ord(c) in _DEVA_CMAP and _DEVA_RE.match(c))})
        if font == "Heading" and missing:
            missing = sorted(set(missing))
        if missing:
            problems.append(f"{font}: no glyph for " + " ".join(f"U+{ord(c):04X}({c})" for c in missing))
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=DEFAULT_OUT)
    a = ap.parse_args(argv)
    meta = read_meta()
    b = Builder(meta)
    front_matter(b)
    files = sorted(glob.glob(os.path.join(SRC, "*.md")))
    if not files:
        sys.exit(f"no chapters in {SRC}")
    for f in files:
        with open(f, encoding="utf-8") as fh:
            b.feed(fh.read())
    probs = check_glyphs(b)
    if probs:
        sys.exit("Characters without a glyph (would print as boxes):\n  " + "\n  ".join(probs))
    if b.missing_images:
        sys.exit("Missing figure files: " + ", ".join(b.missing_images))
    doc = ManualDoc(a.out, meta)
    doc.multiBuild(b.story)
    print(f"{a.out}: {doc.page} pages, {b.fig_no} figures, {os.path.getsize(a.out) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
