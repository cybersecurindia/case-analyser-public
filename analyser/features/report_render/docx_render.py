"""DOCX rendering of the report model with python-docx.

Fonts are named, not embedded: Calibri for text, Consolas for hashes/paths and "Nirmala UI" (Windows' Devanagari
face) for complex-script runs such as Hindi; Word/LibreOffice substitute when a face is missing. The table of
contents is a real TOC field pre-filled with the headings; Word refreshes it (with page numbers) on opening.
The package is re-zipped with fixed member timestamps so identical input gives identical bytes.
"""
from __future__ import annotations

import io
import time
import zipfile

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from . import common as C

FONT = "Calibri"
FONT_MONO = "Consolas"
FONT_CS = "Nirmala UI"
TEXT_W_MM = 174.0


def _rgb(h: str) -> RGBColor:
    return RGBColor.from_string(h.lstrip("#").upper())


def _hx(h: str) -> str:
    return h.lstrip("#").upper()


def _set_fonts(rpr_parent, ascii_font: str, cs_font: str = FONT_CS):
    """Set w:rFonts explicitly (removing theme fonts, which would override)."""
    rpr = rpr_parent.get_or_add_rPr() if hasattr(rpr_parent, "get_or_add_rPr") else rpr_parent
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if rf.get(qn(a)) is not None:
            del rf.attrib[qn(a)]
    rf.set(qn("w:ascii"), ascii_font)
    rf.set(qn("w:hAnsi"), ascii_font)
    rf.set(qn("w:cs"), cs_font)


def _style_font(style, font=FONT, size=None, bold=None, color=None, italic=None):
    _set_fonts(style.element, font)
    if size is not None:
        style.font.size = Pt(size)
        rpr = style.element.get_or_add_rPr()
        szcs = rpr.find(qn("w:szCs"))
        if szcs is None:
            szcs = OxmlElement("w:szCs")
            rpr.append(szcs)
        szcs.set(qn("w:val"), str(int(round(size * 2))))
    if bold is not None:
        style.font.bold = bold
    if italic is not None:
        style.font.italic = italic
    if color is not None:
        style.font.color.rgb = _rgb(color)


def _shade(el_pr, fill: str):
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), _hx(fill))
    el_pr.append(shd)


def _cell_shade(cell, fill: str):
    _shade(cell._tc.get_or_add_tcPr(), fill)


def _para_border(p, side: str, sz: int, color: str, space: int = 4):
    ppr = p._p.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr")
        ppr.append(bdr)
    b = OxmlElement(f"w:{side}")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), str(sz))
    b.set(qn("w:space"), str(space))
    b.set(qn("w:color"), _hx(color))
    bdr.append(b)


def _para_shade(p, fill: str):
    _shade(p._p.get_or_add_pPr(), fill)


def _table_props(table, borders: dict, cell_mar=(40, 70, 50, 70)):
    tblpr = table._tbl.tblPr
    lay = OxmlElement("w:tblLayout")
    lay.set(qn("w:type"), "fixed")
    tblpr.append(lay)
    b = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        spec = borders.get(side)
        if spec:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(spec[0]))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), _hx(spec[1]))
        else:
            el.set(qn("w:val"), "nil")
        b.append(el)
    tblpr.append(b)
    mar = OxmlElement("w:tblCellMar")
    for side, v in zip(("top", "left", "bottom", "right"), cell_mar):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(v))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tblpr.append(mar)


def _widths(table, mm_widths):
    grid = table._tbl.tblGrid
    for gc, w in zip(grid.findall(qn("w:gridCol")), mm_widths):
        gc.set(qn("w:w"), str(int(w / 25.4 * 1440)))
    for row in table.rows:
        for cell, w in zip(row.cells, mm_widths):
            cell.width = Mm(w)


def _repeat_header(row):
    trpr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    trpr.append(el)


def _field(paragraph, instr: str, placeholder: str = "1"):
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), instr)
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = placeholder
    r.append(t)
    fld.append(r)
    paragraph._p.append(fld)
    return fld


class _R:
    def __init__(self, model):
        self.m = model
        self.meta = model["meta"]
        self.doc = Document()
        self._setup()

    # --------------------------------------------------------------- setup
    def _setup(self):
        d = self.doc
        sec = d.sections[0]
        sec.page_width, sec.page_height = Mm(210), Mm(297)
        sec.left_margin = sec.right_margin = Mm(18)
        sec.top_margin = Mm(26)
        sec.bottom_margin = Mm(22)
        sec.header_distance = Mm(8)
        sec.footer_distance = Mm(7)
        st = d.styles
        normal = st["Normal"]
        _style_font(normal, FONT, 10, color=C.COLOR_TEXT)
        normal.paragraph_format.space_after = Pt(4)
        normal.paragraph_format.line_spacing = 1.12
        rpr = normal.element.get_or_add_rPr()
        lang = OxmlElement("w:lang")
        lang.set(qn("w:val"), "en-GB")
        lang.set(qn("w:bidi"), "hi-IN")
        rpr.append(lang)
        for name, size, color, before, after in (("Heading 1", 17, C.COLOR_PRIMARY, 0, 10),
                                                 ("Heading 2", 13, C.COLOR_PRIMARY, 14, 6),
                                                 ("Heading 3", 11, C.COLOR_TEXT, 10, 3)):
            s = st[name]
            _style_font(s, FONT, size, bold=True, color=color, italic=False)
            s.paragraph_format.space_before = Pt(before)
            s.paragraph_format.space_after = Pt(after)
            s.paragraph_format.keep_with_next = True
        _para_border_style = st["Heading 1"].element.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        b = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "12"), ("w:space", "4"), ("w:color", _hx(C.COLOR_PRIMARY))):
            b.set(qn(k), v)
        bdr.append(b)
        _para_border_style.append(bdr)
        bdr2 = OxmlElement("w:pBdr")
        b2 = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "4"), ("w:space", "3"), ("w:color", _hx(C.COLOR_RULE))):
            b2.set(qn(k), v)
        bdr2.append(b2)
        st["Heading 2"].element.get_or_add_pPr().append(bdr2)
        from docx.enum.style import WD_STYLE_TYPE as T

        def ps(name, size, bold=False, italic=False, color=C.COLOR_TEXT, font=FONT, before=0, after=4,
               keep=False):
            s = st.add_style(name, T.PARAGRAPH)
            s.base_style = normal
            _style_font(s, font, size, bold=bold, italic=italic, color=color)
            s.paragraph_format.space_before = Pt(before)
            s.paragraph_format.space_after = Pt(after)
            if keep:
                s.paragraph_format.keep_with_next = True
            return s
        ps("CA Lead", 10.2, color="#3a4350", after=6)
        ps("CA Muted", 9.5, italic=True, color=C.COLOR_MUTED)
        ps("CA Small", 8, color=C.COLOR_MUTED)
        ps("CA Strong", 10, bold=True, before=6, after=2, keep=True)
        s = ps("CA Subhead", 8, bold=True, color=C.COLOR_ACCENT, before=8, after=2, keep=True)
        s.font.all_caps = True
        ps("CA Meta", 8.5, color=C.COLOR_MUTED, after=3, keep=True)
        ps("CA Cell", 8, after=0)
        ps("CA Cell Mono", 7.2, font=FONT_MONO, after=0)
        ps("CA Cell Head", 8, bold=True, color=C.COLOR_PRIMARY, after=0)
        ps("CA KV Key", 8.5, bold=True, color=C.COLOR_MUTED, after=0)
        ps("CA KV", 9, after=0)
        ps("CA KV Mono", 8, font=FONT_MONO, after=0)
        ps("CA Quote", 10, after=8, before=4)
        ps("CA Comment", 10, after=8, before=2)
        ps("CA Hex", 7, font=FONT_MONO, after=6)
        ps("CA Caption", 8, color=C.COLOR_MUTED, after=8)
        ps("CA Stat Value", 14, bold=True, color=C.COLOR_PRIMARY, after=0)
        ps("CA Stat Label", 7.5, color=C.COLOR_MUTED, after=0)
        ps("CA Kicker", 9, bold=True, color=C.COLOR_ACCENT, after=4)
        ps("CA Cover Title", 26, bold=True, color=C.COLOR_PRIMARY, before=6, after=6)
        ps("CA Cover Sub", 14, color=C.COLOR_MUTED, after=18)
        ps("CA TOC Title", 17, bold=True, color=C.COLOR_PRIMARY, after=10)
        ps("CA Header", 8, color=C.COLOR_MUTED, after=0)
        ps("CA Marking", 8, bold=True, color=C.COLOR_MARK, after=0)
        for lvl, (size, bold, color) in enumerate(((10, True, C.COLOR_PRIMARY), (9.5, False, C.COLOR_TEXT),
                                                    (9, False, C.COLOR_MUTED)), start=1):
            s = ps(f"toc {lvl}", size, bold=bold, color=color, after=2, before=4 if lvl == 1 else 0)
            s.paragraph_format.left_indent = Mm(6 * (lvl - 1))
            s.paragraph_format.tab_stops.add_tab_stop(Mm(TEXT_W_MM), WD_TAB_ALIGNMENT.RIGHT)
        lb = st["List Bullet"]
        _style_font(lb, FONT, 10)
        lb.paragraph_format.space_after = Pt(3)
        cp = d.core_properties
        m = self.meta
        gen = time.gmtime(float(m["generated_at"]))
        import datetime as _dt
        when = _dt.datetime(*gen[:6])
        cp.title = f"{m['title']} \u2014 {m['case_name']}"
        cp.subject = f"Forensic examination report {m['report_code']}"
        cp.author = m.get("examiner") or ""
        cp.last_modified_by = m.get("examiner") or ""
        cp.keywords = f"{m['report_code']}, {m['case_name']}"
        cp.comments = f"Generated with {m['tool_line']} on {m['generated_utc']}"
        cp.category = "Forensic report"
        cp.identifier = m["report_code"]
        cp.created = when
        cp.modified = when
        cp.last_printed = when
        cp.revision = 1
        cp.language = "en-GB"
        cp.content_status = m.get("marking") or ""
        cp.version = m["tool_version"]

    # --------------------------------------------------------------- text helpers
    def runs(self, p, text, bold=None, italic=None, color=None, size=None, font=None):
        text = C.safe_text(text)
        parts = text.split("\n")
        for i, part in enumerate(parts):
            r = p.add_run(part)
            if i < len(parts) - 1:
                r.add_break()
            if bold is not None:
                r.bold = bold
            if italic is not None:
                r.italic = italic
            if color:
                r.font.color.rgb = _rgb(color)
            if size:
                r.font.size = Pt(size)
            if font:
                _set_fonts(r._r, font)
        return p

    def para(self, text, style="Normal", **kw):
        p = self.doc.add_paragraph(style=style)
        self.runs(p, text, **kw)
        return p

    def heading(self, text, level, page_break=False, bar_color=None):
        p = self.doc.add_paragraph(style=f"Heading {level}")
        self.runs(p, text)
        if page_break:
            p.paragraph_format.page_break_before = True
        if bar_color:
            _para_border(p, "left", 24, bar_color, space=6)
        return p

    # --------------------------------------------------------------- tables
    def kv(self, rows, key_w=38.0, width=TEXT_W_MM, container=None):
        if not rows:
            return None
        doc = container or self.doc
        t = doc.add_table(rows=len(rows), cols=2)
        t.alignment = WD_TABLE_ALIGNMENT.LEFT
        _table_props(t, {"bottom": (4, "#e3e8ef"), "insideH": (4, "#e3e8ef")})
        for row, r in zip(t.rows, rows):
            kc, vc = row.cells
            _cell_shade(kc, C.COLOR_SHADE)
            kp = kc.paragraphs[0]
            kp.style = self.doc.styles["CA KV Key"]
            self.runs(kp, r["k"])
            vp = vc.paragraphs[0]
            vp.style = self.doc.styles["CA KV Mono" if r.get("mono") else "CA KV"]
            self.runs(vp, r["v"])
        _widths(t, [key_w, width - key_w])
        if container is None:
            self._gap()
        return t

    def _gap(self, pts=3):
        p = self.doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_after = Pt(0)
        pf.space_before = Pt(0)
        r = p.add_run()
        r.font.size = Pt(pts)
        pf.line_spacing = Pt(pts)

    def table(self, b):
        cols = b["columns"]
        if not b["rows"]:
            if b.get("empty"):
                self.para(b["empty"], "CA Muted")
            return
        tw = sum(c.get("w", 10) for c in cols) or 1
        widths = [TEXT_W_MM * c.get("w", 10) / tw for c in cols]
        t = self.doc.add_table(rows=1, cols=len(cols))
        t.alignment = WD_TABLE_ALIGNMENT.LEFT
        _table_props(t, {"top": (4, C.COLOR_RULE), "bottom": (4, C.COLOR_RULE), "insideH": (2, "#e3e8ef")},
                     cell_mar=(30, 55, 40, 55))
        hdr = t.rows[0]
        _repeat_header(hdr)
        for cell, c in zip(hdr.cells, cols):
            _cell_shade(cell, C.COLOR_HEAD_BG)
            p = cell.paragraphs[0]
            p.style = self.doc.styles["CA Cell Head"]
            if c.get("align") == "right":
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            self.runs(p, c["label"])
        styles = self.doc.styles
        st_cell, st_mono = styles["CA Cell"], styles["CA Cell Mono"]
        for ri, row in enumerate(b["rows"]):
            cells = t.add_row().cells
            for cell, c, v in zip(cells, cols, row):
                p = cell.paragraphs[0]
                p.style = st_mono if c.get("mono") else st_cell
                if c.get("align") == "right":
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                self.runs(p, v)
                if ri % 2 == 1:
                    _cell_shade(cell, "#fafbfd")
        _widths(t, widths)
        self._gap(5)

    def stats(self, items):
        n = 4
        rows = (len(items) + n - 1) // n
        t = self.doc.add_table(rows=rows, cols=n)
        _table_props(t, {"insideH": (24, "#ffffff"), "insideV": (24, "#ffffff")}, cell_mar=(70, 110, 80, 110))
        for i, (k, v) in enumerate(items):
            cell = t.rows[i // n].cells[i % n]
            _cell_shade(cell, C.COLOR_SHADE)
            p = cell.paragraphs[0]
            p.style = self.doc.styles["CA Stat Value"]
            self.runs(p, v)
            p2 = cell.add_paragraph(style="CA Stat Label")
            self.runs(p2, k)
        _widths(t, [TEXT_W_MM / n] * n)
        self._gap(6)

    def note(self, text, tone):
        t = self.doc.add_table(rows=1, cols=1)
        bar = C.COLOR_ACCENT if tone != "warn" else "#b26a00"
        _table_props(t, {"left": (18, bar)}, cell_mar=(60, 120, 70, 120))
        cell = t.rows[0].cells[0]
        _cell_shade(cell, "#eef4fb" if tone != "warn" else "#fdf6ea")
        p = cell.paragraphs[0]
        p.style = self.doc.styles["CA KV"]
        self.runs(p, text)
        _widths(t, [TEXT_W_MM])
        self._gap(5)

    # --------------------------------------------------------------- blocks
    def blocks(self, blocks):
        for b in blocks:
            t = b["t"]
            if t == "p":
                st = {"normal": "Normal", "lead": "CA Lead", "muted": "CA Muted", "small": "CA Small",
                      "strong": "CA Strong"}.get(b.get("style") or "normal", "Normal")
                self.para(b["text"], st)
            elif t == "subhead":
                self.para(b["text"], "CA Subhead")
            elif t == "heading":
                self.heading(b["text"], b["level"])
            elif t == "kv":
                self.kv(b["rows"])
            elif t == "stats":
                self.stats(b["items"])
            elif t == "list":
                for x in b["items"]:
                    self.para(x, "List Bullet")
            elif t == "table":
                self.table(b)
            elif t == "note":
                self.note(b["text"], b.get("tone"))
            elif t == "meta":
                p = self.doc.add_paragraph(style="CA Meta")
                color = C.SIGNIFICANCE.get(b["sig"], ("", C.COLOR_ACCENT))[1]
                r = p.add_run(f"\u00a0{b['sig_label'].upper()}\u00a0")
                r.bold = True
                r.font.color.rgb = _rgb("#ffffff")
                _shade(r._r.get_or_add_rPr(), color)
                p.add_run("\u00a0\u00a0")
                self.runs(p, b["text"])
            elif t == "comment":
                p = self.para(b["text"], "CA Comment")
                _para_shade(p, C.COLOR_SHADE)
                _para_border(p, "left", 18, C.COLOR_PRIMARY, space=8)
            elif t == "excerpt":
                p = self.para(b["text"], "CA Quote")
                _para_shade(p, "#fbfbf8")
                for side in ("top", "bottom", "right"):
                    _para_border(p, side, 4, "#d9d4c2", space=4)
                _para_border(p, "left", 18, "#8a7f5a", space=8)
                self.kv(b["lines"])
            elif t == "chat":
                self.para(b["title"], "CA Strong")
                if b["lines"]:
                    tb = self.doc.add_table(rows=0, cols=3)
                    _table_props(tb, {"left": (18, "#8a7f5a"), "insideH": (2, "#e3e8ef")}, cell_mar=(30, 80, 40, 80))
                    for x in b["lines"]:
                        cells = tb.add_row().cells
                        for cell, (txt, stn, kw) in zip(cells, ((x["ts"], "CA Cell", {"color": C.COLOR_MUTED}),
                                                                (x["sender"], "CA Cell", {"bold": True}),
                                                                (x["text"], "CA KV", {}))):
                            _cell_shade(cell, "#fbfbf8")
                            p = cell.paragraphs[0]
                            p.style = self.doc.styles[stn]
                            self.runs(p, txt, **kw)
                    _widths(tb, [36, 28, TEXT_W_MM - 64])
                    self._gap(4)
                self.kv(b["hash_lines"])
            elif t == "hex":
                if b["rows"]:
                    p = self.para("\n".join(C.hex_line(r) for r in b["rows"]), "CA Hex")
                    _para_shade(p, C.COLOR_SHADE)
                if b.get("note"):
                    self.para(b["note"], "CA Small")
                self.kv(b["hash_lines"])
            elif t == "image":
                w, h = float(b["w"] or 1), float(b["h"] or 1)
                sc = min(62.0 / w, 62.0 / h)
                p = self.doc.add_paragraph()
                p.paragraph_format.keep_with_next = True
                p.add_run().add_picture(io.BytesIO(b["jpeg"]), width=Mm(w * sc), height=Mm(h * sc))
                self.para(b["caption"], "CA Caption")
            elif t == "finding":
                color = C.SIGNIFICANCE.get(b["sig"], ("", C.COLOR_ACCENT))[1]
                self.heading(b["heading"], 3, bar_color=color)
                self.blocks(b["blocks"])
                p = self.doc.add_paragraph()
                p.paragraph_format.space_after = Pt(8)
                _para_border(p, "bottom", 4, C.COLOR_RULE, space=1)

    # --------------------------------------------------------------- page furniture
    def header_footer(self, has_cover: bool):
        m = self.meta
        sec = self.doc.sections[0]
        tab_r = Mm(TEXT_W_MM)

        def fill_header(hdr, with_text: bool):
            p0 = hdr.paragraphs[0]
            if m.get("marking"):
                p0.style = self.doc.styles["CA Marking"]
                p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
                self.runs(p0, m["marking"])
            if with_text:
                p = hdr.add_paragraph(style="CA Header") if m.get("marking") else p0
                p.style = self.doc.styles["CA Header"]
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.tab_stops.add_tab_stop(tab_r, WD_TAB_ALIGNMENT.RIGHT)
                self.runs(p, m["case_name"])
                p.add_run("\t")
                self.runs(p, f"{m['report_code']} \u00b7 {m['title']}")
                _para_border(p, "bottom", 4, C.COLOR_RULE, space=2)

        def fill_footer(ftr):
            p = ftr.paragraphs[0]
            p.style = self.doc.styles["CA Header"]
            p.paragraph_format.tab_stops.add_tab_stop(tab_r, WD_TAB_ALIGNMENT.RIGHT)
            _para_border(p, "top", 4, C.COLOR_RULE, space=2)
            self.runs(p, f"{m['report_code']} \u00b7 generated {m['generated_utc']} \u00b7 {m['tool_line']}")
            p.add_run("\tPage ")
            _field(p, "PAGE", "1")
            p.add_run(" of ")
            _field(p, "NUMPAGES", "1")
            if m.get("marking"):
                q = ftr.add_paragraph(style="CA Marking")
                q.alignment = WD_ALIGN_PARAGRAPH.CENTER
                q.paragraph_format.space_before = Pt(3)
                self.runs(q, m["marking"])

        fill_header(sec.header, True)
        fill_footer(sec.footer)
        if has_cover:
            sec.different_first_page_header_footer = True
            fill_header(sec.first_page_header, False)
            fill_footer(sec.first_page_footer)

    def cover(self, cv):
        d = self.doc
        for _ in range(3):
            self._gap(14)
        p = d.add_paragraph()
        _para_border(p, "top", 36, C.COLOR_PRIMARY, space=1)
        self.para(cv["kicker"], "CA Kicker").runs[0].font.all_caps = True
        self.para(cv["title"], "CA Cover Title")
        self.para(cv["subtitle"], "CA Cover Sub")
        self.kv(cv["rows"], key_w=42.0, width=150.0)
        for _ in range(6):
            self._gap(14)
        self.para(cv["statement"], "CA Small")
        d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    def toc(self, entries):
        d = self.doc
        self.para("Contents", "CA TOC Title")
        # TOC field, pre-filled with the headings (Word updates it with page numbers when the document opens)
        first = True
        p_begin = None
        for e in entries or [{"level": 1, "text": "Contents", "anchor": ""}]:
            p = d.add_paragraph(style=f"toc {min(3, max(1, e['level']))}")
            if first:
                p_begin = p
                r = OxmlElement("w:r")
                fc = OxmlElement("w:fldChar")
                fc.set(qn("w:fldCharType"), "begin")
                fc.set(qn("w:dirty"), "true")
                r.append(fc)
                p._p.append(r)
                r = OxmlElement("w:r")
                it = OxmlElement("w:instrText")
                it.set(qn("xml:space"), "preserve")
                it.text = ' TOC \\o "1-3" \\h \\z \\u '
                r.append(it)
                p._p.append(r)
                r = OxmlElement("w:r")
                fc = OxmlElement("w:fldChar")
                fc.set(qn("w:fldCharType"), "separate")
                r.append(fc)
                p._p.append(r)
                first = False
            self.runs(p, e["text"])
        p = d.add_paragraph()
        r = OxmlElement("w:r")
        fc = OxmlElement("w:fldChar")
        fc.set(qn("w:fldCharType"), "end")
        r.append(fc)
        p._p.append(r)
        # ask Word to refresh fields (TOC page numbers, NUMPAGES) when the document is opened
        settings = d.settings.element
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        settings.append(uf)
        return p_begin

    def render(self) -> bytes:
        m = self.m
        self.header_footer(bool(m.get("cover")))
        if m.get("cover"):
            self.cover(m["cover"])
        if m.get("toc"):
            self.toc(m.get("toc_entries"))
        for sec in m["sections"]:
            self.heading(sec["heading"], 1, page_break=True)
            self.blocks(sec["blocks"])
        buf = io.BytesIO()
        self.doc.save(buf)
        return _normalise_zip(buf.getvalue(), float(self.meta["generated_at"]))


def _normalise_zip(data: bytes, when: float) -> bytes:
    """Re-zip with fixed member timestamps/attributes (python-docx stamps the current time)."""
    gt = time.gmtime(max(when, 315532800))
    dt = tuple(gt[:6])
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            zi.create_system = 0
            z.writestr(zi, src.read(info.filename))
    return out.getvalue()


def render_docx(model: dict) -> bytes:
    return _R(model).render()
