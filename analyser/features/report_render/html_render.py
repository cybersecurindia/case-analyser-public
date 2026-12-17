"""Self-contained HTML rendering of the report model (inline CSS, images as data URIs, no external resources)."""
from __future__ import annotations

import base64
import html

from . import common as C

CSS = """
:root{--pri:%(pri)s;--acc:%(acc)s;--txt:%(txt)s;--mut:%(mut)s;--rule:%(rule)s;--head:%(head)s;--shade:%(shade)s;
--mark:%(mark)s}
*{box-sizing:border-box}
html{background:#e9edf2}
body{margin:0;color:var(--txt);font:10.5pt/1.5 "Noto Sans","Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",
Arial,"Nirmala UI","Noto Sans Devanagari",Mangal,sans-serif;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.mono,pre,code{font-family:"Noto Sans Mono",Consolas,"Cascadia Mono",Menlo,"DejaVu Sans Mono","Nirmala UI",monospace}
.marking{background:var(--mark);color:#fff;text-align:center;font-weight:700;letter-spacing:.06em;font-size:8.5pt;
padding:4px 8px;position:sticky;top:0;z-index:5}.marking.bottom{position:static}
.doc{max-width:210mm;margin:18px auto;background:#fff;padding:20mm 18mm;box-shadow:0 2px 12px rgba(20,30,50,.15)}
.cover{min-height:230mm;display:flex;flex-direction:column;border-top:6px solid var(--pri);padding-top:14mm}
.kicker{text-transform:uppercase;letter-spacing:.12em;font-size:9pt;color:var(--acc);font-weight:700}
.cover-title{font-size:26pt;line-height:1.2;font-weight:700;color:var(--pri);margin:6mm 0 2mm}
.cover-sub{font-size:14pt;color:var(--mut);margin-bottom:12mm}
.cover table.kv{max-width:150mm}.cover table.kv th{width:42mm}
.statement{margin-top:auto;font-size:8.5pt;color:var(--mut);border-top:1px solid var(--rule);padding-top:4mm}
.toc{page-break-before:always;break-before:page;padding-top:4mm}
.toc-title{font-size:17pt;font-weight:700;color:var(--pri);margin:0 0 6mm}
.toc ol{list-style:none;margin:0;padding:0}.toc li{margin:1.5mm 0}
.toc li.l1{font-weight:700;margin-top:3mm}.toc li.l2{padding-left:7mm}.toc li.l3{padding-left:14mm;font-size:9.5pt}
.toc a{color:var(--txt);text-decoration:none}.toc a:hover{color:var(--acc);text-decoration:underline}
section.sec{break-before:page;page-break-before:always;padding-top:4mm}
h1{font-size:17pt;color:var(--pri);margin:0 0 5mm;padding-bottom:2mm;border-bottom:2px solid var(--pri);
line-height:1.25}
h2{font-size:13pt;color:var(--pri);margin:9mm 0 3mm;padding-bottom:1mm;border-bottom:1px solid var(--rule);
break-after:avoid}
h3{font-size:11.5pt;color:var(--txt);margin:0 0 2mm;break-after:avoid}
h4.sub{font-size:8.5pt;text-transform:uppercase;letter-spacing:.07em;color:var(--acc);margin:4mm 0 1.5mm;
break-after:avoid}
p{margin:0 0 2.5mm}p.lead{color:#3a4350}p.muted{color:var(--mut);font-style:italic}p.small{font-size:8.5pt;
color:var(--mut)}p.strong{font-weight:700;margin-top:3mm;margin-bottom:1mm}
ul.list{margin:0 0 3mm;padding-left:6mm}ul.list li{margin:0 0 1.2mm}
table{border-collapse:collapse;width:100%%;margin:0 0 3mm}
table.kv th,table.kv td{text-align:left;vertical-align:top;padding:1.3mm 2.5mm;border-bottom:1px solid #e3e8ef;
font-size:9pt}
table.kv th{width:36mm;color:var(--mut);font-weight:600;background:var(--shade)}
table.kv td.mono{font-size:8.5pt;word-break:break-all}
table.grid{font-size:8.3pt;table-layout:fixed}
table.grid th{background:var(--head);color:var(--pri);text-align:left;font-weight:700;padding:1.4mm 1.8mm;
border-bottom:1px solid var(--rule)}
table.grid td{padding:1.2mm 1.8mm;border-bottom:1px solid #e3e8ef;vertical-align:top;overflow-wrap:anywhere}
table.grid td.mono{font-size:7.6pt;word-break:break-all}
table.grid .num{text-align:right;white-space:nowrap}
table.grid tbody tr:nth-child(even) td{background:#fafbfd}
tr{break-inside:avoid}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:2mm;margin:0 0 3mm}
.stat{border:1px solid var(--rule);border-radius:2mm;padding:2mm 2.5mm;background:#fff}
.stat b{display:block;font-size:13pt;color:var(--pri);line-height:1.2}.stat span{font-size:8pt;color:var(--mut)}
.note{border-left:3px solid var(--acc);background:#eef4fb;padding:2mm 3mm;margin:0 0 3mm;font-size:9pt}
.note.warn{border-color:#b26a00;background:#fdf6ea}
article.finding{border:1px solid var(--rule);border-left:4px solid var(--acc);border-radius:1.5mm;
padding:4mm 5mm 2mm;margin:0 0 6mm;break-inside:auto}
article.finding.sig-key{border-left-color:%(key)s}article.finding.sig-supporting{border-left-color:%(sup)s}
article.finding.sig-review{border-left-color:%(rev)s}
.fmeta{font-size:8.5pt;color:var(--mut);margin:0 0 2mm}
.badge{display:inline-block;border-radius:999px;padding:.3mm 2.6mm;margin-right:2mm;color:#fff;font-weight:700;
font-size:7.8pt;letter-spacing:.03em;text-transform:uppercase}
.badge.sig-key{background:%(key)s}.badge.sig-supporting{background:%(sup)s}.badge.sig-review{background:%(rev)s}
blockquote.comment{margin:0 0 2mm;padding:2mm 3.5mm;background:var(--shade);border-left:3px solid var(--pri);
white-space:pre-wrap}
figure{margin:0 0 3mm}
pre.quote{white-space:pre-wrap;word-break:break-word;background:#fbfbf8;border:1px solid #e2dfd3;border-left:3px solid
#8a7f5a;padding:2.5mm 3.5mm;margin:0 0 1.5mm;font:9.5pt/1.5 "Noto Sans","Segoe UI",system-ui,Arial,"Nirmala UI",
"Noto Sans Devanagari",sans-serif}
.chat-title{font-weight:700;font-size:9pt;margin-bottom:1mm}
table.chatlines td{font-size:8.8pt;padding:1mm 1.8mm;border-bottom:1px solid #eef0f3;vertical-align:top}
table.chatlines td.ts{white-space:nowrap;color:var(--mut);width:40mm;font-size:8pt}
table.chatlines td.snd{font-weight:700;width:30mm}
pre.hex{font-size:7.8pt;line-height:1.35;background:var(--shade);border:1px solid #e3e8ef;padding:2mm 3mm;
margin:0 0 1.5mm;overflow-x:auto;white-space:pre}
figure.img img{max-width:70mm;height:auto;border:1px solid var(--rule);display:block}
figcaption{font-size:8pt;color:var(--mut);margin-top:1mm;max-width:120mm}
.docfoot{margin-top:10mm;padding-top:3mm;border-top:1px solid var(--rule);font-size:8pt;color:var(--mut)}
@page{size:A4;margin:16mm 14mm}
@media print{html{background:#fff}.doc{box-shadow:none;margin:0;padding:0;max-width:none}.marking{position:static}
.cover{min-height:245mm}a{color:inherit;text-decoration:none}}
""" % {"pri": C.COLOR_PRIMARY, "acc": C.COLOR_ACCENT, "txt": C.COLOR_TEXT, "mut": C.COLOR_MUTED, "rule": C.COLOR_RULE,
       "head": C.COLOR_HEAD_BG, "shade": C.COLOR_SHADE, "mark": C.COLOR_MARK, "key": C.SIGNIFICANCE["key"][1],
       "sup": C.SIGNIFICANCE["supporting"][1], "rev": C.SIGNIFICANCE["review"][1]}
CSS = "".join(line.strip() for line in CSS.strip().splitlines())


def e(x) -> str:
    return html.escape(C.safe_text(x), quote=True)


def ebr(x) -> str:
    return e(x).replace("\r\n", "\n").replace("\n", "<br>")


def _kv(rows, cls="kv") -> str:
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
    out = ['<table class="grid"><colgroup>']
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
            out.append(_kv(b["rows"]))
        elif t == "stats":
            out.append('<div class="stats">' + "".join(
                f'<div class="stat"><b>{e(v)}</b><span>{e(k)}</span></div>' for k, v in b["items"]) + "</div>")
        elif t == "list":
            out.append('<ul class="list">' + "".join(f"<li>{ebr(x)}</li>" for x in b["items"]) + "</ul>")
        elif t == "table":
            out.append(_table(b))
        elif t == "note":
            out.append(f'<div class="note {e(b.get("tone") or "info")}">{ebr(b["text"])}</div>')
        elif t == "meta":
            out.append(f'<div class="fmeta"><span class="badge sig-{e(b["sig"])}">{e(b["sig_label"])}</span>'
                       f'{e(b["text"])}</div>')
        elif t == "comment":
            out.append(f'<blockquote class="comment">{e(b["text"])}</blockquote>')
        elif t == "excerpt":
            out.append(f'<figure class="excerpt"><pre class="quote">{e(b["text"])}</pre>{_kv(b["lines"])}</figure>')
        elif t == "chat":
            rows = "".join(f'<tr><td class="ts">{e(x["ts"])}</td><td class="snd">{e(x["sender"])}</td>'
                           f'<td class="msg">{ebr(x["text"])}</td></tr>' for x in b["lines"])
            out.append(f'<figure class="chat"><div class="chat-title">{e(b["title"])}</div>'
                       f'<table class="chatlines"><tbody>{rows}</tbody></table>{_kv(b["hash_lines"])}</figure>')
        elif t == "hex":
            body = "\n".join(e(C.hex_line(r)) for r in b["rows"])
            note = f'<p class="small">{e(b["note"])}</p>' if b.get("note") else ""
            out.append(f'<figure class="hexdump">{"<pre class=hex>" + body + "</pre>" if body else ""}{note}'
                       f'{_kv(b["hash_lines"])}</figure>')
        elif t == "image":
            data = base64.b64encode(b["jpeg"]).decode("ascii")
            out.append(f'<figure class="img"><img src="data:image/jpeg;base64,{data}" width="{int(b["w"])}" '
                       f'height="{int(b["h"])}" alt="{e(b["caption"])}"><figcaption>{e(b["caption"])}</figcaption>'
                       f"</figure>")
        elif t == "finding":
            out.append(f'<article class="finding sig-{e(b["sig"])}"><h3 id="{e(b["anchor"])}">{e(b["heading"])}</h3>'
                       f'{_blocks(b["blocks"])}</article>')
    return "".join(out)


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
    out.append('<main class="doc">')
    cv = model.get("cover")
    if cv:
        out.append(f'<header class="cover"><div class="kicker">{e(cv["kicker"])}</div>'
                   f'<div class="cover-title">{e(cv["title"])}</div><div class="cover-sub">{e(cv["subtitle"])}</div>'
                   f'{_kv(cv["rows"])}<p class="statement">{e(cv["statement"])}</p></header>')
    if model.get("toc"):
        out.append('<nav class="toc"><div class="toc-title">Contents</div><ol>')
        for t in model["toc_entries"]:
            out.append(f'<li class="l{t["level"]}"><a href="#{e(t["anchor"])}">{e(t["text"])}</a></li>')
        out.append("</ol></nav>")
    for sec in model["sections"]:
        out.append(f'<section class="sec"><h1 id="{e(sec["anchor"])}">{e(sec["heading"])}</h1>'
                   f'{_blocks(sec["blocks"])}</section>')
    out.append(f'<footer class="docfoot">{e(m["report_code"])} \u00b7 {e(m["case_name"])} \u00b7 generated '
               f'{e(m["generated_utc"])} with {e(m["tool_line"])}'
               + (f' \u00b7 {e(m["marking"])}' if m.get("marking") else "") + "</footer>")
    out.append("</main>")
    if m.get("marking"):
        out.append(f'<div class="marking bottom">{e(m["marking"])}</div>')
    out.append("</body></html>\n")
    return "\n".join(out).encode("utf-8")
