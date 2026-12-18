"""DOCX output (editable): blanks and placeholders are highlighted so the signer sees what to complete."""
from __future__ import annotations

import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

MUTED = RGBColor(0x5B, 0x65, 0x73)
RED = RGBColor(0x9B, 0x1C, 0x1C)
FILL_BLANK = "_" * 34


def _shade(cell, hex_fill: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def _run(p, text, bold=False, italic=False, size=None, color=None, mono=False, highlight=None):
    r = p.add_run(text)
    r.bold, r.italic = bold, italic
    if size:
        r.font.size = Pt(size)
    if color is not None:
        r.font.color.rgb = color
    if mono:
        r.font.name = "Consolas"
    if highlight is not None:
        r.font.highlight_color = highlight
    return r


def _field_paragraph(doc, label, hint=None):
    p = doc.add_paragraph()
    _run(p, f"{label}: ", bold=True)
    _run(p, FILL_BLANK, highlight=WD_COLOR_INDEX.YELLOW)
    if hint:
        _run(p, f"  ({hint})", italic=True, size=8.5, color=MUTED)
    return p


def _footer(section, text):
    p = section.footer.paragraphs[0] if section.footer.paragraphs else section.footer.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _run(p, text + "  \u2014  page ", size=7.5, color=MUTED)
    r = p.add_run()
    for tag, txt in (("begin", None), (None, "PAGE"), ("end", None)):
        if tag:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), tag)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = txt
        r._r.append(el)
    r.font.size = Pt(7.5)


def render_docx(doc: dict) -> bytes:
    meta = doc.get("meta", {})
    d = Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = Mm(20)
    sec.top_margin = sec.bottom_margin = Mm(18)
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10)
    cp = d.core_properties
    cp.title = meta.get("title", "")
    cp.subject = meta.get("subject", "")
    cp.author = meta.get("author", "")
    cp.comments = meta.get("footer", "")
    if meta.get("header"):
        hp = sec.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        _run(hp, meta["header"], size=7.5, color=RED if meta.get("draft") else MUTED, bold=bool(meta.get("draft")))
    if meta.get("footer"):
        _footer(sec, meta["footer"])

    for b in doc.get("blocks", []):
        t = b.get("t")
        if t == "title":
            p = d.add_paragraph()
            _run(p, b["text"], bold=True, size=16)
        elif t == "h1":
            d.add_heading(b["text"], level=1)
        elif t == "h2":
            d.add_heading(b["text"], level=2)
        elif t == "p":
            p = d.add_paragraph()
            style = b.get("style")
            _run(p, b["text"], size=8.5 if style in ("small", "muted") else None,
                 color=MUTED if style == "muted" else None, mono=style == "mono")
        elif t == "notice":
            tbl = d.add_table(rows=1, cols=1)
            tbl.style = "Table Grid"
            c = tbl.cell(0, 0)
            _shade(c, "FFF4E5")
            p = c.paragraphs[0]
            _run(p, b.get("title", ""), bold=True, color=RED)
            for para in str(b.get("text", "")).split("\n"):
                _run(c.add_paragraph(), para, size=9)
            d.add_paragraph()
        elif t == "kv":
            tbl = d.add_table(rows=0, cols=2)
            tbl.style = "Table Grid"
            for row in b["rows"]:
                k, v = row[0], row[1]
                mono = len(row) > 2 and row[2]
                cells = tbl.add_row().cells
                _shade(cells[0], "F1F4F8")
                _run(cells[0].paragraphs[0], str(k), bold=True, size=9)
                _run(cells[1].paragraphs[0], "" if v is None else str(v), size=8.5 if mono else 9, mono=bool(mono))
                cells[0].width, cells[1].width = Mm(55), Mm(115)
            d.add_paragraph()
        elif t == "table":
            cols = b["cols"]
            mono = set(b.get("mono") or [])
            tbl = d.add_table(rows=1, cols=len(cols))
            tbl.style = "Table Grid"
            for i, h in enumerate(cols):
                _shade(tbl.rows[0].cells[i], "E8EDF4")
                _run(tbl.rows[0].cells[i].paragraphs[0], str(h), bold=True, size=8)
            for row in b["rows"]:
                cells = tbl.add_row().cells
                for i, v in enumerate(row):
                    _run(cells[i].paragraphs[0], "" if v is None else str(v), size=7.5, mono=i in mono)
            if b.get("widths"):
                total = 170
                for row in tbl.rows:
                    for i, w in enumerate(b["widths"]):
                        row.cells[i].width = Mm(total * w)
            d.add_paragraph()
        elif t == "blank":
            for _ in range(max(1, int(b.get("lines", 1)))):
                _field_paragraph(d, b["label"], b.get("hint"))
        elif t == "choices":
            p = d.add_paragraph()
            _run(p, f"{b['label']}: ", bold=True)
            _run(p, "   ".join("\u2610 " + o for o in b["options"]), highlight=WD_COLOR_INDEX.YELLOW)
            if b.get("hint"):
                _run(p, f"  ({b['hint']})", italic=True, size=8.5, color=MUTED)
        elif t == "placeholder":
            p = d.add_paragraph()
            _run(p, "[" + b["text"] + "]", italic=True, highlight=WD_COLOR_INDEX.YELLOW)
        elif t == "sign":
            if b.get("who"):
                p = d.add_paragraph()
                _run(p, b["who"], bold=True)
            for f in b["fields"]:
                _field_paragraph(d, f)
            d.add_paragraph()
        elif t == "pagebreak":
            d.add_page_break()
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()
