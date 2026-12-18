"""Self-contained HTML rendering of the report model (inline CSS, images as data URIs, no external resources)."""
from __future__ import annotations

import base64
import html

from . import common as C

CSS = """
:root{--pri:%(pri)s;--acc:%(acc)s;--txt:%(txt)s;--mut:%(mut)s;--rule:%(rule)s;--head:%(head)s;--shade:%(shade)s;
--mark:%(mark)s;--hair:#e3e8ef}
*{box-sizing:border-box}
html{background:#eceff3}
body{margin:0;color:var(--txt);font:11pt/1.6 "Noto Sans","Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",
Arial,"Nirmala UI","Noto Sans Devanagari",Mangal,sans-serif;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.mono,pre,code{font-family:"Noto Sans Mono",Consolas,"Cascadia Mono",Menlo,"DejaVu Sans Mono","Nirmala UI",monospace}
.mono{font-size:.88em;overflow-wrap:anywhere;word-break:break-all}
.marking{color:var(--mark);background:#fff;text-align:center;font-weight:700;letter-spacing:.08em;font-size:8pt;
padding:5px 8px;border-bottom:1px solid var(--hair);position:sticky;top:0;z-index:5}
.marking.bottom{position:static;border-bottom:0;border-top:1px solid var(--hair)}
.doc{max-width:200mm;margin:16px auto;background:#fff;padding:22mm 25mm;box-shadow:0 1px 8px rgba(20,30,50,.12)}
.cover{min-height:225mm;display:flex;flex-direction:column;padding-top:30mm}
.kicker{text-transform:uppercase;letter-spacing:.14em;font-size:9pt;color:var(--acc);font-weight:700}
.cover-title{font-size:28pt;line-height:1.18;font-weight:700;color:var(--pri);margin:5mm 0 3mm}
.cover-sub{font-size:15pt;color:var(--mut);padding-bottom:10mm;margin-bottom:10mm;border-bottom:1px solid var(--rule)}
.cover-fields{display:grid;grid-template-columns:1fr 1fr;gap:7mm 12mm;margin:0}
.cover-fields dt{font-size:8pt;text-transform:uppercase;letter-spacing:.1em;color:var(--mut);margin:0 0 .5mm}
.cover-fields dd{margin:0;font-size:12pt}
.statement{margin-top:auto;font-size:8.5pt;line-height:1.5;color:var(--mut);padding-top:5mm}
.toc{page-break-before:always;break-before:page;padding-top:12mm}
.toc-title{font-size:19pt;font-weight:700;color:var(--pri);margin:0 0 7mm}
.toc ol{list-style:none;margin:0;padding:0}.toc li{margin:1.4mm 0}
.toc li.l1{font-weight:700;margin-top:4mm}.toc li.l2{padding-left:7mm}
.toc li.l3{padding-left:14mm;font-size:10pt;color:var(--mut)}
.toc a{color:inherit;text-decoration:none}.toc a:hover{color:var(--acc);text-decoration:underline}
section.sec{break-before:page;page-break-before:always;padding-top:14mm}
h1{font-size:19pt;color:var(--pri);margin:0 0 6mm;line-height:1.25;font-weight:700}
h2{font-size:14pt;color:var(--pri);margin:12mm 0 3mm;padding-bottom:1.5mm;border-bottom:1px solid var(--rule);
break-after:avoid;line-height:1.3}
h3{font-size:12pt;color:var(--txt);margin:0 0 .5mm;break-after:avoid;line-height:1.35}
h4.sub{font-size:10.5pt;color:var(--pri);margin:6mm 0 1.5mm;break-after:avoid}
.annex h4.sub,.refblock h4.sub,.detailed article.finding h4.sub{font-size:8.5pt;text-transform:uppercase;
letter-spacing:.08em;color:var(--mut);margin:4mm 0 1mm}
p{margin:0 0 3mm}p.lead{font-size:11.5pt}p.muted{color:var(--mut);font-style:italic}
p.small{font-size:9pt;color:var(--mut);line-height:1.5}p.strong{font-weight:700;margin-top:5mm;margin-bottom:1mm}p.strongc{font-weight:700;margin:0 0 1mm}
ul.list{margin:0 0 3mm;padding-left:6mm}ul.list li{margin:0 0 1.5mm}
table{border-collapse:collapse;width:100%%;margin:0 0 4mm}
table.kv th,table.kv td{text-align:left;vertical-align:top;padding:1.4mm 3mm 1.4mm 0;border-bottom:1px solid
var(--hair);font-size:9.5pt;line-height:1.45}
table.kv th{width:38mm;color:var(--mut);font-weight:400}
table.kv.defs th{width:48mm;color:var(--txt);font-weight:700}table.kv.defs td,table.kv.defs th{font-size:10pt;
padding-top:2mm;padding-bottom:2mm}
table.grid{font-size:9pt;line-height:1.45}
table.grid.fixed{table-layout:fixed}
table.grid th{color:var(--mut);text-align:left;font-weight:700;font-size:8.5pt;padding:1.4mm 3mm 1.4mm 0;
border-bottom:1px solid var(--rule)}
table.grid td{padding:1.4mm 3mm 1.4mm 0;border-bottom:1px solid var(--hair);vertical-align:top;
overflow-wrap:anywhere}
table.grid .num{text-align:right;white-space:nowrap;padding-right:0}
tr{break-inside:avoid}
.stats{display:flex;gap:10mm;margin:2mm 0 5mm;padding:3mm 0;border-top:1px solid var(--hair);
border-bottom:1px solid var(--hair)}
.stat b{display:block;font-size:17pt;color:var(--pri);line-height:1.2;font-weight:700}
.stat span{font-size:8.5pt;color:var(--mut)}
.note{border-left:3px solid var(--acc);padding:1mm 0 1mm 3.5mm;margin:0 0 3mm;font-size:9.5pt}
.note.warn{border-color:#b26a00;background:#fdf6ea;padding:2mm 3.5mm}
article.finding{margin:0 0 9mm;padding-top:7mm}
h2+article.finding,p+article.finding{padding-top:3mm}
article.finding+article.finding{border-top:1px solid var(--hair)}
p.rich{margin:0 0 2.5mm}p.rich.sig{font-size:9.5pt;margin-bottom:2.5mm}
p.rich.source{font-size:9pt;color:var(--mut);line-height:1.5;margin:0 0 1mm}
p.rich.source b{color:var(--txt)}p.rich .muted{color:var(--mut)}
p.rich a,table.flist a{color:var(--acc);text-decoration:none}
p.comment{white-space:pre-wrap;margin:0 0 3.5mm}
figure{margin:0 0 3.5mm}
.quote{white-space:pre-wrap;overflow-wrap:anywhere;border-left:3px solid var(--rule);background:var(--shade);
padding:2.5mm 4mm;margin:0;font:inherit;font-size:10.5pt}
figcaption,p.more{font-size:8.5pt;color:var(--mut);margin:1mm 0 0;line-height:1.45}
p.more{font-style:italic}
.chat-title{font-weight:700;font-size:9.5pt;margin-bottom:1mm}
table.chatlines{margin:0;border-left:3px solid var(--rule);background:var(--shade)}
table.chatlines td{font-size:10pt;padding:1.6mm 3mm 1.6mm 4mm;border-bottom:1px solid #fff;vertical-align:top;
line-height:1.45}
table.chatlines td.who{width:46mm}table.chatlines td.who b{display:block}
table.chatlines td.who span{font-size:8pt;color:var(--mut)}
pre.hex{font-size:8pt;line-height:1.4;background:var(--shade);border-left:3px solid var(--rule);padding:2mm 4mm;
margin:0;overflow-x:auto;white-space:pre}
figure.img img{max-width:75mm;height:auto;border:1px solid var(--rule);display:block}
table.flist td{font-size:10pt}table.flist td.ref{width:17mm;white-space:nowrap;font-weight:700}
table.flist td span{display:block;color:var(--mut);font-size:9pt}
.refblock{margin:0 0 8mm;padding-top:4mm;border-top:1px solid var(--rule)}
h4.ref{font-size:11pt;margin:0 0 2mm;color:var(--txt)}h4.ref b{color:var(--pri);margin-right:2mm}
.annex{font-size:10pt}
.docfoot{margin-top:14mm;padding-top:3mm;border-top:1px solid var(--hair);font-size:8pt;color:var(--mut)}
@page{size:A4;margin:20mm 22mm}
@media print{html{background:#fff}.doc{box-shadow:none;margin:0;padding:0;max-width:none}.marking{position:static}
.cover{min-height:240mm}a{color:inherit;text-decoration:none}}
""" % {"pri": C.COLOR_PRIMARY, "acc": C.COLOR_ACCENT, "txt": C.COLOR_TEXT, "mut": C.COLOR_MUTED, "rule": C.COLOR_RULE,
       "head": C.COLOR_HEAD_BG, "shade": C.COLOR_SHADE, "mark": C.COLOR_MARK}
CSS = "".join(line.strip() if line.rstrip().endswith((";", "{", "}", ",")) else line.strip() + " "
              for line in CSS.strip().splitlines())


def e(x) -> str:
    return html.escape(C.safe_text(x), quote=True)


def ebr(x) -> str:
    return e(x).replace("\r\n", "\n").replace("\n", "<br>")


def _kv(rows, cls="kv") -> str:
    if not rows:
        return ""
    out = [f'<table class="{cls}"><tbody>']
    for r in rows:
        td = ' class="mono"' if r.get("mono") else ""
        out.append(f"<tr><th>{e(r['k'])}</th><td{td}>{ebr(r['v'])}</td></tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _table(b) -> str:
    cols = b["columns"]
    if not b["rows"]:
        return f'<p class="muted">{e(b["empty"])}</p>' if b.get("empty") else ""
    tw = sum(c.get("w", 10) for c in cols) or 1
    out = ['<table class="grid fixed"><colgroup>']
    for c in cols:
        out.append(f'<col style="width:{c.get("w", 10) * 100 / tw:.2f}%">')
    out.append("</colgroup><thead><tr>")
    for c in cols:
        cls = ' class="num"' if c.get("align") == "right" else ""
        out.append(f"<th{cls}>{e(c['label'])}</th>")
    out.append("</tr></thead><tbody>")
    for row in b["rows"]:
        out.append("<tr>")
        for c, v in zip(cols, row):
            cl = []
            if c.get("mono"):
                cl.append("mono")
            if c.get("align") == "right":
                cl.append("num")
            cls = f' class="{" ".join(cl)}"' if cl else ""
            out.append(f"<td{cls}>{ebr(v)}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _rich(b) -> str:
    out = []
    for p in b["parts"]:
        t = e(p["text"])
        if p.get("mono"):
            t = f'<span class="mono">{t}</span>'
        if p.get("bold"):
            t = f"<b>{t}</b>"
        if p.get("color"):
            t = f'<span style="color:{e(p["color"])}">{t}</span>'
        elif p.get("muted"):
            t = f'<span class="muted">{t}</span>'
        if p.get("href"):
            t = f'<a href="#{e(p["href"])}">{t}</a>'
        out.append(t)
    return f'<p class="rich {e(b.get("style") or "")}">{"".join(out)}</p>'


def _tail(b) -> str:
    """'continues in the annex' note and caption shared by excerpt / chat / hex blocks."""
    out = ""
    if b.get("more"):
        out += f'<p class="more">{e(b["more"])}</p>'
    if b.get("caption"):
        out += f"<figcaption>{e(b['caption'])}</figcaption>"
    return out


def _blocks(blocks) -> str:
    out = []
    for b in blocks:
        t = b["t"]
        if t == "p":
            st = b.get("style") or "normal"
            cls = "" if st == "normal" else f' class="{st}"'
            out.append(f"<p{cls}>{ebr(b['text'])}</p>")
        elif t == "subhead":
            out.append(f'<h4 class="sub">{e(b["text"])}</h4>')
        elif t == "heading":
            out.append(f'<h{b["level"]} id="{e(b["anchor"])}">{e(b["text"])}</h{b["level"]}>')
        elif t == "kv":
            out.append(_kv(b["rows"], "kv defs" if b.get("style") == "defs" else "kv"))
        elif t == "stats":
            out.append('<div class="stats">' + "".join(
                f'<div class="stat"><b>{e(v)}</b><span>{e(k)}</span></div>' for k, v in b["items"]) + "</div>")
        elif t == "list":
            out.append('<ul class="list">' + "".join(f"<li>{ebr(x)}</li>" for x in b["items"]) + "</ul>")
        elif t == "table":
            out.append(_table(b))
        elif t == "note":
            out.append(f'<div class="note {e(b.get("tone") or "info")}">{ebr(b["text"])}</div>')
        elif t == "rich":
            out.append(_rich(b))
        elif t == "comment":
            out.append(f'<p class="comment">{e(b["text"])}</p>')
        elif t == "excerpt":
            out.append(f'<figure class="excerpt"><blockquote class="quote">{e(b["text"])}</blockquote>{_tail(b)}'
                       f'{_kv(b["lines"])}</figure>')
        elif t == "chat":
            rows = "".join(f'<tr><td class="who"><b>{e(x["sender"])}</b><span>{e(x["ts"])}</span></td>'
                           f'<td class="msg">{ebr(x["text"])}</td></tr>' for x in b["lines"])
            out.append(f'<figure class="chat"><div class="chat-title">{e(b["title"])}</div>'
                       f'<table class="chatlines"><tbody>{rows}</tbody></table>{_tail(b)}{_kv(b["hash_lines"])}'
                       f'</figure>')
        elif t == "hex":
            body = "\n".join(e(C.hex_line(r)) for r in b["rows"])
            note = f'<p class="small">{e(b["note"])}</p>' if b.get("note") else ""
            out.append(f'<figure class="hexdump">{"<pre class=hex>" + body + "</pre>" if body else ""}{_tail(b)}{note}'
                       f'{_kv(b["hash_lines"])}</figure>')
        elif t == "image":
            data = base64.b64encode(b["jpeg"]).decode("ascii")
            out.append(f'<figure class="img"><img src="data:image/jpeg;base64,{data}" width="{int(b["w"])}" '
                       f'height="{int(b["h"])}" alt="{e(b["caption"])}"><figcaption>{e(b["caption"])}</figcaption>'
                       f"</figure>")
        elif t == "findings_list":
            rows = "".join(
                f'<tr><td class="ref"><a href="#{e(r["anchor"])}">{e(r["ref"])}</a></td><td><b>{e(r["title"])}</b>'
                + (f'<span>{e(r["line"])}</span>' if r.get("line") else "") + "</td></tr>" for r in b["rows"])
            out.append(f'<table class="grid flist"><tbody>{rows}</tbody></table>')
        elif t == "refblock":
            note = f'<p class="small">{e(b["note"])}</p>' if b.get("note") else ""
            out.append(f'<div class="refblock" id="{e(b["anchor"])}"><h4 class="ref"><b>{e(b["ref"])}</b>'
                       f'{e(b["title"])}</h4>{note}{_blocks(b["blocks"])}</div>')
        elif t == "finding":
            out.append(f'<article class="finding sig-{e(b["sig"])}"><h3 id="{e(b["anchor"])}">{e(b["heading"])}</h3>'
                       f'{_blocks(b["blocks"])}</article>')
    return "".join(out)


def _section(sec) -> str:
    cls = "sec annex" if sec.get("appendix") else "sec"
    return (f'<section class="{cls}"><h1 id="{e(sec["anchor"])}">{e(sec["heading"])}</h1>'
            f'{_blocks(sec["blocks"])}</section>')


def render_html(model: dict) -> bytes:
    m = model["meta"]
    title = f"{m['title']} \u2014 {m['case_name']} ({m['report_code']})"
    out = ["<!DOCTYPE html>", f'<html lang="{e(m.get("lang") or "en")}"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           f'<meta name="generator" content="{e(m["tool_line"])}">',
           f'<meta name="report-id" content="{e(m["report_code"])}">',
           f'<meta name="generated" content="{e(m["generated_utc"])}">',
           f"<title>{e(title)}</title><style>{CSS}</style></head><body>"]
    if m.get("marking"):
        out.append(f'<div class="marking">{e(m["marking"])}</div>')
    out.append(f'<main class="doc {e(model.get("layout") or "readable")}">')
    cv = model.get("cover")
    if cv:
        fields = "".join(f"<div><dt>{e(f['k'])}</dt><dd>{e(f['v'])}</dd></div>" for f in cv["fields"])
        out.append(f'<header class="cover"><div class="kicker">{e(cv["kicker"])}</div>'
                   f'<div class="cover-title">{e(cv["title"])}</div><div class="cover-sub">{e(cv["subtitle"])}</div>'
                   f'<dl class="cover-fields">{fields}</dl><p class="statement">{e(cv["statement"])}</p></header>')
    for sec in model["sections"]:
        if sec.get("front"):
            out.append(_section(sec))
    if model.get("toc"):
        out.append('<nav class="toc"><div class="toc-title">Contents</div><ol>')
        for t in model["toc_entries"]:
            out.append(f'<li class="l{t["level"]}"><a href="#{e(t["anchor"])}">{e(t["text"])}</a></li>')
        out.append("</ol></nav>")
    for sec in model["sections"]:
        if not sec.get("front"):
            out.append(_section(sec))
    out.append(f'<footer class="docfoot">{e(m["report_code"])} \u00b7 {e(m["case_name"])} \u00b7 generated '
               f'{e(m["generated_human"])} with {e(m["tool_line"])}'
               + (f' \u00b7 {e(m["marking"])}' if m.get("marking") else "") + "</footer>")
    out.append("</main>")
    if m.get("marking"):
        out.append(f'<div class="marking bottom">{e(m["marking"])}</div>')
    out.append("</body></html>\n")
    return "\n".join(out).encode("utf-8")
