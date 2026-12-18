"""PDF output (reportlab). Uses the court report renderer's bundled Noto fonts, per-character font fallback and
Devanagari shaping (analyser/features/report_render/pdf_render.py: register_fonts / markup), so Hindi text renders
like it does in court reports (shaped when the optional `uharfbuzz` package is installed)."""
from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from ..report_render.pdf_render import MONO, SANS, SANS_B, SANS_I, _LOCK, markup, register_fonts

W = A4[0] - 36 * mm
TXT, MUT, RED, RULE = colors.HexColor("#1d2733"), colors.HexColor("#5b6573"), colors.HexColor("#9b1c1c"), \
    colors.HexColor("#c9d1dc")
YEL = colors.HexColor("#fff3b0")


def _st(name, **kw):
    base = dict(fontName=SANS, fontSize=9.5, leading=13, textColor=TXT, spaceAfter=4, splitLongWords=1)
    base.update(kw)
    return ParagraphStyle(name, **base)


def _m(v, base: str = SANS) -> tuple[str, bool]:
    return markup("" if v is None else str(v), base)


class _P:
    """Paragraph factory: plain text -> markup with font fallback; shaped style variant for Devanagari."""

    def __init__(self, styles: dict):
        self.S = styles
        self.shaped = {k: ParagraphStyle(k + "+", parent=v, shaping=1) for k, v in styles.items()}

    def __call__(self, text, style: str = "p", pre: str = "", post: str = "") -> Paragraph:
        st = self.S[style]
        mk, deva = _m(text, st.fontName if st.fontName in (SANS, SANS_B, SANS_I, MONO) else SANS)
        return Paragraph(pre + mk + post, self.shaped[style] if deva else st)

    def parts(self, segments: list[tuple[str, str]], style: str = "p") -> Paragraph:
        """segments: (kind, text) with kind 'b' (bold), 't' (text), 'h' (small muted italic hint), 'raw'."""
        out, any_deva = [], False
        for kind, text in segments:
            if kind == "raw":
                out.append(text)
                continue
            mk, deva = _m(text, SANS_B if kind == "b" else SANS)
            any_deva |= deva
            out.append(f"<b>{mk}</b>" if kind == "b" else
                       f"<font size=7.5 color='#5b6573'><i>{mk}</i></font>" if kind == "h" else mk)
        st = self.S[style]
        return Paragraph("".join(out), self.shaped[style] if any_deva else st)


def render_pdf(doc: dict) -> bytes:
    register_fonts()
    meta = doc.get("meta", {})
    S = {
        "title": _st("t", fontName=SANS_B, fontSize=16, leading=20, spaceAfter=8),
        "h1": _st("h1", fontName=SANS_B, fontSize=13, leading=17, spaceBefore=10, spaceAfter=6),
        "h2": _st("h2", fontName=SANS_B, fontSize=11, leading=15, spaceBefore=8, spaceAfter=4),
        "p": _st("p"), "muted": _st("m", fontSize=8.5, leading=11.5, textColor=MUT),
        "small": _st("s", fontSize=8.5, leading=11.5), "mono": _st("mo", fontName=MONO, fontSize=8, leading=10.5),
        "cell": _st("c", fontSize=8, leading=10, spaceAfter=0), "cellb": _st("cb", fontName=SANS_B, fontSize=8,
                                                                            leading=10, spaceAfter=0),
        "cellm": _st("cm", fontName=MONO, fontSize=7, leading=9, spaceAfter=0),
        "ph": _st("ph", fontName=SANS_I, backColor=YEL, borderPadding=2),
        "nt": _st("nt", fontName=SANS_B, textColor=RED, fontSize=10.5), "nb": _st("nb", fontSize=9, leading=12),
    }
    P = _P(S)
    story = []
    for b in doc.get("blocks", []):
        t = b.get("t")
        if t == "title":
            story.append(P(b["text"], "title"))
        elif t in ("h1", "h2"):
            story.append(P(b["text"], t))
        elif t == "p":
            story.append(P(b["text"], b.get("style") or "p"))
        elif t == "notice":
            inner = [P(b.get("title", ""), "nt")]
            inner += [P(x, "nb") for x in str(b.get("text", "")).split("\n") if x.strip()]
            tb = Table([[inner]], colWidths=[W])
            tb.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 1, RED), ("BACKGROUND", (0, 0), (-1, -1),
                                                                       colors.HexColor("#fff4e5")),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                    ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            story += [tb, Spacer(1, 8)]
        elif t == "kv":
            rows = []
            for r in b["rows"]:
                mono = len(r) > 2 and r[2]
                rows.append([P(r[0], "cellb"), P(r[1], "cellm" if mono else "cell")])
            if rows:
                tb = Table(rows, colWidths=[W * 0.32, W * 0.68])
                tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f4f8"))]))
                story += [tb, Spacer(1, 8)]
        elif t == "table":
            cols, mono = b["cols"], set(b.get("mono") or [])
            widths = b.get("widths") or [1 / len(cols)] * len(cols)
            data = [[P(c, "cellb") for c in cols]]
            for r in b["rows"]:
                data.append([P(v, "cellm" if i in mono else "cell") for i, v in enumerate(r)])
            tb = Table(data, colWidths=[W * w for w in widths], repeatRows=1)
            style = [("GRID", (0, 0), (-1, -1), 0.4, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                     ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf4"))]
            sc = b.get("status_col")
            if sc is not None:
                for i, r in enumerate(b["rows"], 1):
                    v = str(r[sc]).upper()
                    if v.startswith("FAIL") or v.startswith("BROKEN"):
                        style.append(("BACKGROUND", (sc, i), (sc, i), colors.HexColor("#fde2e2")))
                    elif v.startswith("PASS") or v == "OK":
                        style.append(("BACKGROUND", (sc, i), (sc, i), colors.HexColor("#e3f5e8")))
            tb.setStyle(TableStyle(style))
            story += [tb, Spacer(1, 8)]
        elif t == "blank":
            for _ in range(max(1, int(b.get("lines", 1)))):
                segs = [("b", f"{b['label']}:"), ("raw", " " + "_" * 46)]
                if b.get("hint"):
                    segs += [("raw", " "), ("h", f"({b['hint']})")]
                story.append(P.parts(segs))
        elif t == "choices":
            segs = [("b", f"{b['label']}:"), ("raw", " ")]
            for i, o in enumerate(b["options"]):
                segs += [("raw", ("&nbsp;&nbsp;&nbsp;" if i else "") + "[&nbsp;&nbsp;]&nbsp;"), ("t", o)]
            if b.get("hint"):
                segs += [("raw", " "), ("h", f"({b['hint']})")]
            story.append(P.parts(segs))
        elif t == "placeholder":
            story.append(P("[" + str(b["text"]) + "]", "ph"))
        elif t == "sign":
            rows = [[P(f, "cellb"), ""] for f in b["fields"]]
            tb = Table(rows, colWidths=[W * 0.32, W * 0.68], rowHeights=[16] * len(rows))
            tb.setStyle(TableStyle([("LINEBELOW", (1, 0), (1, -1), 0.6, TXT), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
            parts = [P(b["who"], "h2")] if b.get("who") else []
            story.append(KeepTogether(parts + [tb, Spacer(1, 10)]))
        elif t == "pagebreak":
            story.append(PageBreak())

    def on_page(canv, d):
        canv.saveState()
        if meta.get("header"):
            canv.setFont(SANS_B if meta.get("draft") else SANS, 7.5)
            canv.setFillColor(RED if meta.get("draft") else MUT)
            canv.drawRightString(A4[0] - 18 * mm, A4[1] - 11 * mm, str(meta["header"])[:140])
        canv.setFont(SANS, 7)
        canv.setFillColor(MUT)
        canv.drawString(18 * mm, 10 * mm, str(meta.get("footer", ""))[:150])
        canv.drawRightString(A4[0] - 18 * mm, 10 * mm, f"page {d.page}")
        canv.restoreState()

    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=meta.get("title", ""), author=meta.get("author", ""),
                            subject=meta.get("subject", ""), creator=meta.get("creator", ""), invariant=1)
    with _LOCK:      # reportlab keeps per-font state: one PDF build at a time (shared with the report renderer)
        pdf.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
