"""Small document renderer for court-readiness outputs (Section 63 certificate template, validation report).

A document is a dict:
    {"meta": {"title", "doc_id", "header", "footer", "draft": bool, "subject"},
     "blocks": [ ... ]}
Blocks:
    {"t": "title", "text"}                     {"t": "h1"|"h2", "text"}
    {"t": "p", "text", "style": None|"muted"|"small"|"mono"}
    {"t": "notice", "title", "text"}           boxed warning (shaded)
    {"t": "kv", "rows": [[k, v, mono?], ...]}
    {"t": "table", "cols": [...], "rows": [[...]], "widths": [fractions], "mono": [col indexes], "status_col": i}
    {"t": "blank", "label", "hint", "lines": 1}  field the signer must complete (highlighted in DOCX)
    {"t": "choices", "label", "options": [...], "hint"}  tick boxes
    {"t": "placeholder", "text"}               marked text the signer/legal counsel must replace
    {"t": "sign", "fields": [...], "who"}      signature block
    {"t": "pagebreak"}
Rendered with python-docx (editable DOCX) and reportlab (PDF) using the bundled Noto fonts.
"""
from __future__ import annotations

from .docx_out import render_docx
from .pdf_out import render_pdf

MEDIA = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "pdf": "application/pdf", "json": "application/json", "csv": "text/csv"}


def render(doc: dict, fmt: str) -> bytes:
    if fmt == "docx":
        return render_docx(doc)
    if fmt == "pdf":
        return render_pdf(doc)
    raise ValueError(f"unsupported format: {fmt}")


def plain_text(doc: dict) -> str:
    """Text of every block (tests / search / quick review)."""
    out = [doc.get("meta", {}).get("title", "")]
    for b in doc.get("blocks", []):
        t = b.get("t")
        if t in ("title", "h1", "h2", "p", "placeholder"):
            out.append(str(b.get("text", "")))
        elif t == "notice":
            out += [str(b.get("title", "")), str(b.get("text", ""))]
        elif t == "kv":
            out += [f"{r[0]}: {r[1]}" for r in b["rows"]]
        elif t == "table":
            out.append(" | ".join(map(str, b["cols"])))
            out += [" | ".join("" if c is None else str(c) for c in r) for r in b["rows"]]
        elif t == "blank":
            out.append(f"{b['label']}: ________")
        elif t == "choices":
            out.append(f"{b['label']}: " + " / ".join(b["options"]))
        elif t == "sign":
            out += [f"{f}: ________" for f in b["fields"]]
    return "\n".join(out)
