"""Build docs/testing/Arcanix_MIRA_Test_Plan.pdf from docs/testing/TEST_PLAN.md.

Reuses the manual's Markdown-to-PDF engine (docs/manual/build_manual.py) so both documents share one style.
Run:  .venv/bin/python docs/testing/build_test_plan.py
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "docs", "manual"))

import build_manual as bm  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import (NextPageTemplate, PageBreak, Paragraph, Spacer, Table,  # noqa: E402
                                TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

SRC = os.path.join(HERE, "TEST_PLAN.md")
OUT = os.path.join(HERE, "Arcanix_MIRA_Test_Plan.pdf")
PRODUCT = "Arcanix MIRA"


class PlanDoc(bm.ManualDoc):
    def _footer(self, canv, page_label):
        canv.saveState()
        canv.setStrokeColor(bm.RULE)
        canv.setLineWidth(0.5)
        canv.line(bm.MARGIN_L, bm.MARGIN_B - 8 * mm, bm.PAGE_W - bm.MARGIN_R, bm.MARGIN_B - 8 * mm)
        canv.setFont("Noto", 7.6)
        canv.setFillColor(bm.MUTED)
        canv.drawString(bm.MARGIN_L, bm.MARGIN_B - 12 * mm,
                        f"{PRODUCT} \u2014 Test & Validation Plan  \u00b7  commit {self.meta['sha']}")
        canv.drawRightString(bm.PAGE_W - bm.MARGIN_R, bm.MARGIN_B - 12 * mm, page_label)
        canv.restoreState()

    def _body_page(self, canv, doc):
        canv.saveState()
        canv.setFont("Noto", 7.6)
        canv.setFillColor(bm.MUTED)
        canv.drawString(bm.MARGIN_L, bm.PAGE_H - bm.MARGIN_T + 9 * mm, f"{PRODUCT} \u2014 Test & Validation Plan")
        canv.drawRightString(bm.PAGE_W - bm.MARGIN_R, bm.PAGE_H - bm.MARGIN_T + 9 * mm, self.chapter[:95])
        canv.setStrokeColor(bm.RULE)
        canv.setLineWidth(0.5)
        canv.line(bm.MARGIN_L, bm.PAGE_H - bm.MARGIN_T + 7 * mm, bm.PAGE_W - bm.MARGIN_R,
                  bm.PAGE_H - bm.MARGIN_T + 7 * mm)
        canv.restoreState()
        self._footer(canv, f"Page {doc.page}")


def front_matter(b, meta):
    st = bm.ST
    s = b.story
    white = ParagraphStyle("w", parent=st["Part"], textColor=colors.white, fontSize=34, leading=40)
    s += [Spacer(1, 22 * mm), Paragraph(PRODUCT, white),
          Paragraph("Multi-source Investigation &amp; Review Analyzer",
                    ParagraphStyle("wf", parent=st["PartIntro"],
                                   textColor=colors.white, fontSize=11.5, leading=15)),
          Paragraph("MIRA Process and MIRA Examine",
                    ParagraphStyle("w2", parent=st["PartIntro"], textColor=colors.white, fontSize=15, leading=20)),
          Spacer(1, 48 * mm),
          Paragraph("Test &amp; Validation Plan", ParagraphStyle("t1", parent=st["H1"], fontSize=22, leading=28)),
          Paragraph("Real-data validation by the human test team and research team, version 1.0 release",
                    st["PartIntro"]),
          Spacer(1, 14 * mm)]
    rows = [["Product version", meta["version"]],
            ["Plan date", meta["date"]],
            ["Source", f"docs/testing/TEST_PLAN.md at commit {meta['sha']}"
                       + ("; the working tree had uncommitted changes" if meta["dirty"] else "")],
            ["Templates", "docs/testing/templates/ (ground-truth log, scenario, test case, defect report, "
                          "comparison matrix)"],
            ["Regenerate with", ".venv/bin/python docs/testing/build_test_plan.py"]]
    t = Table([[Paragraph(f"<b>{bm.esc(a)}</b>", st["cell"]), Paragraph(bm.esc(c), st["cell"])] for a, c in rows],
              colWidths=[42 * mm, bm.FRAME_W - 42 * mm], hAlign="LEFT")
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, bm.RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    s += [t, Spacer(1, 16 * mm),
          Paragraph("Controlled document. Executed results, ground-truth logs and datasets produced under this plan "
                    "are laboratory records and are kept in the lab, not in the public repository.", st["small"])]
    for ch in PRODUCT + "MIRA Process and MIRA Examine Test & Validation Plan" + "".join(a + c for a, c in rows):
        b.used_chars["Noto"].add(ch)
    toc = TableOfContents()
    toc.levelStyles = bm.TOC_STYLES
    toc.dotsMinLevel = 1
    s += [NextPageTemplate("plain"), PageBreak(), Paragraph("Contents", st["toc_title"]), toc]


def prepare(md: str) -> str:
    """Adapt the plan's Markdown to the manual engine: the document title is on the cover, '## N. Title' becomes
    a numbered chapter (the engine numbers chapters itself), horizontal rules are dropped."""
    out = []
    for ln in md.splitlines():
        s = ln.strip()
        if s.startswith("# ") and not s.startswith("## "):
            out.append("# Test & Validation Plan")   # one top-level part (the engine needs a part above chapters)
            continue
        if s == "---":
            continue
        m = re.match(r"^##\s+\d+\.\s+(.*)$", s)
        if m:
            out.append("## " + m.group(1))
            continue
        out.append(ln)
    return "\n".join(out)


def main():
    meta = bm.read_meta()
    meta["title"] = f"{PRODUCT} \u2014 Test & Validation Plan"
    b = bm.Builder(meta)
    front_matter(b, meta)
    with open(SRC, encoding="utf-8") as fh:
        b.feed(prepare(fh.read()))
    probs = bm.check_glyphs(b)
    if probs:
        sys.exit("Characters without a glyph:\n  " + "\n  ".join(probs))
    doc = PlanDoc(OUT, meta)
    doc.multiBuild(b.story)
    print(f"{OUT}: {doc.page} pages, {os.path.getsize(OUT) / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
