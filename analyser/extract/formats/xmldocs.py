"""XML / JSON / package document formats that otherwise look like generic data:

  WordprocessingML 2003 (.xml, w:wordDocument)       full   text + document view
  SpreadsheetML 2003 (.xml, ss:Workbook)             full   cells + sheet view
  Uniform Office Format (.uot/.uos/.uop, uof:UOF)    text
  InDesign IDML (zip: Stories/Story_*.xml)           full   story text in spread order
  FrameMaker MIF (<MIFFile ...>)                     text   String/Char statements
  Jupyter notebook (.ipynb)                          full   markdown + code + text outputs, notebook view
  Safari .webarchive (binary plist)                  full   main resource HTML + sub-resources (children)
  RDF/XML, generic XML                               text   element text + attribute values
  LibreOffice Base (.odb)                            partial content/forms text + embedded HSQLDB script strings
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Optional

from .common import local, result, robust_strings, safe_xml, strip_tags

W03 = "http://schemas.microsoft.com/office/word/2003/wordml"
SS = "urn:schemas-microsoft-com:office:spreadsheet"


def xml_flavour(head: bytes) -> Optional[str]:
    h = head[:4096]
    if b"<w:wordDocument" in h or (W03.encode() in h and b"wordDocument" in h):
        return "wordml"
    if SS.encode() in h and b"Workbook" in h:
        return "spreadsheetml"
    if b"<uof:UOF" in h or b"uof:UOF" in h:
        return "uof"
    if b"<MIFFile" in head[:64]:
        return "mif"
    if b"<FictionBook" in h:
        return "fb2"
    if b"<office:document" in h and b"office:mimetype" in h:
        return "fodf"
    return None


# ------------------------------------------------------------------ WordML 2003
def wordml_paragraphs(data: bytes) -> list[tuple[str, str, list]]:
    """[(kind 'p'|'h1'..'h6'|'tr', text, runs[(text, b, i, u)])]"""
    root = safe_xml(data)
    out = []
    W = "{%s}" % W03
    body = root.find(f"{W}body")
    if body is None:
        return out

    def para(p):
        runs = []
        for r in p.iter(f"{W}r"):
            rp = r.find(f"{W}rPr")
            b = rp is not None and rp.find(f"{W}b") is not None
            i = rp is not None and rp.find(f"{W}i") is not None
            u = rp is not None and rp.find(f"{W}u") is not None
            t = "".join((x.text or "") if x.tag == f"{W}t" else "\t" if x.tag == f"{W}tab" else
                        "\n" if x.tag == f"{W}br" else "" for x in r)
            if t:
                runs.append((t, b, i, u))
        style = p.find(f"{W}pPr/{W}pStyle")
        sv = (style.get(f"{W}val") if style is not None else "") or ""
        m = re.match(r"(?:Heading|heading)\s*(\d)", sv)
        return ("h" + m.group(1) if m else "p"), "".join(r[0] for r in runs), runs

    for el in body.iter():
        if el.tag == f"{W}p":
            # skip paragraphs inside tables (handled per row)
            pass
    for el in body:
        _walk_w(el, W, para, out)
    return out


def _walk_w(el, W, para, out):
    if el.tag == f"{W}p":
        out.append(para(el))
    elif el.tag == f"{W}tbl":
        for tr in el.iter(f"{W}tr"):
            cells = []
            for tc in tr.findall(f"{W}tc"):
                cells.append(" ".join(para(p)[1] for p in tc.iter(f"{W}p")).strip())
            out.append(("tr", "\t".join(cells), cells))
    else:
        for ch in el:
            _walk_w(ch, W, para, out)


def extract_wordml(data: bytes, opts) -> dict:
    paras = wordml_paragraphs(data)
    meta: dict = {}
    try:
        root = safe_xml(data)
        dp = root.find("{urn:schemas-microsoft-com:office:office}DocumentProperties")
        if dp is not None:
            for el in dp:
                k = local(el.tag)
                if (el.text or "").strip() and k in ("Title", "Author", "LastAuthor", "Created", "LastSaved",
                                                     "Company", "Subject", "Pages", "Words"):
                    meta[{"LastAuthor": "last_modified_by", "LastSaved": "modified"}.get(k, k.lower())] = el.text.strip()
    except Exception:  # noqa: BLE001
        pass
    return result("\n".join(p[1] for p in paras), "full", "Word 2003 XML document: text, tables and properties "
                  "extracted.", meta)


def wordml_html(data: bytes) -> str:
    import html as H
    out = []
    rows = []
    for kind, text, runs in wordml_paragraphs(data):
        if kind == "tr":
            rows.append("<tr>" + "".join(f"<td>{H.escape(c)}</td>" for c in runs) + "</tr>")
            continue
        if rows:
            out.append("<table>" + "".join(rows) + "</table>")
            rows = []
        body = ""
        for t, b, i, u in runs:
            x = H.escape(t).replace("\n", "<br>")
            if b:
                x = f"<b>{x}</b>"
            if i:
                x = f"<i>{x}</i>"
            if u:
                x = f"<u>{x}</u>"
            body += x
        out.append(f"<{kind}>{body or '&nbsp;'}</{kind}>" if kind != "p" else f"<p>{body or '&nbsp;'}</p>")
    if rows:
        out.append("<table>" + "".join(rows) + "</table>")
    return "".join(out)


# ------------------------------------------------------------------ SpreadsheetML 2003
def spreadsheetml_sheets(data: bytes) -> list[tuple[str, list[list[str]]]]:
    root = safe_xml(data)
    S = "{%s}" % SS
    out = []
    for ws in root.iter(f"{S}Worksheet"):
        name = ws.get(f"{S}Name") or f"Sheet{len(out) + 1}"
        grid: list[list[str]] = []
        tbl = ws.find(f"{S}Table")
        r = 0
        for row in (tbl.findall(f"{S}Row") if tbl is not None else []):
            if row.get(f"{S}Index"):
                r = int(row.get(f"{S}Index")) - 1
            cells: list[str] = []
            c = 0
            for cell in row.findall(f"{S}Cell"):
                if cell.get(f"{S}Index"):
                    c = int(cell.get(f"{S}Index")) - 1
                d = cell.find(f"{S}Data")
                v = "".join(d.itertext()) if d is not None else ""
                while len(cells) < c:
                    cells.append("")
                cells.append(v)
                c += 1
            while len(grid) < r:
                grid.append([])
            grid.append(cells)
            r += 1
            if r > 200_000:
                break
        out.append((name, grid))
    return out


def extract_spreadsheetml(data: bytes, opts) -> dict:
    sheets = spreadsheetml_sheets(data)
    parts = []
    for name, grid in sheets:
        parts.append(f"=== Sheet: {name} ===")
        parts.extend("\t".join(r).rstrip("\t") for r in grid if any(r))
    return result("\n".join(parts), "full", "Excel 2003 XML workbook: all cell values extracted.",
                  {"sheets": [n for n, _ in sheets]})


# ------------------------------------------------------------------ UOF / MIF / generic XML
def xml_all_text(data: bytes, attrs: bool = True) -> str:
    try:
        root = safe_xml(data)
    except Exception:  # noqa: BLE001
        return strip_tags(data.decode("utf-8", "replace"))
    out = []
    for el in root.iter():
        if attrs:
            for k, v in el.attrib.items():
                v = v.strip()
                if v and not re.fullmatch(r"[-+#.\d\s%a-fA-F]*", v) and len(v) > 1 and \
                        local(k) not in ("id", "style-name", "name", "lang", "space"):
                    out.append(v)
        if el.text and el.text.strip():
            out.append(el.text.strip())
        if el.tail and el.tail.strip():
            out.append(el.tail.strip())
    return "\n".join(out)


def extract_uof(data: bytes, opts) -> dict:
    return result(xml_all_text(data, attrs=False), "text", "Uniform Office Format (UOF) document: text extracted "
                  "(layout not rendered).", {"format_variant": "UOF"})


def extract_mif(data: bytes, opts) -> dict:
    txt = data.decode("latin-1", "replace")
    parts = []
    for m in re.finditer(r"<String `((?:[^'\\]|\\.)*)'>|<Char (HardReturn|Tab|EmDash|EnDash)>|<ParaLine|</Para>", txt):
        if m.group(1) is not None:
            parts.append(re.sub(r"\\x([0-9a-f]{2}) ", lambda x: bytes([int(x.group(1), 16)]).decode("cp1252", "replace"),
                                m.group(1)).replace("\\>", ">").replace("\\q", "'").replace("\\Q", "`"))
        elif m.group(2):
            parts.append({"HardReturn": "\n", "Tab": "\t", "EmDash": "\u2014", "EnDash": "\u2013"}[m.group(2)])
        elif m.group(0) == "</Para>":
            parts.append("\n")
    return result(re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip(), "text",
                  "FrameMaker MIF: paragraph text extracted (page layout not rendered).", {"format_variant": "MIF"})


# ------------------------------------------------------------------ IDML
def idml_stories(data: bytes) -> list[str]:
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    order: list[str] = []
    if "designmap.xml" in names:
        try:
            for el in safe_xml(z.read("designmap.xml")).iter():
                src = el.get("src")
                if src and src.startswith("Stories/"):
                    order.append(src)
        except Exception:  # noqa: BLE001
            pass
    order += sorted(n for n in names if n.startswith("Stories/") and n.endswith(".xml") and n not in order)
    out = []
    for n in order:
        if n not in names:
            continue
        root = safe_xml(z.read(n))
        paras = []
        for psr in root.iter():
            if local(psr.tag) == "ParagraphStyleRange":
                t = "".join(("\n" if local(x.tag) == "Br" else (x.text or "")) for x in psr.iter()
                            if local(x.tag) in ("Content", "Br"))
                if t.strip():
                    paras.append(t.strip())
        if not paras:
            paras = ["".join(x.text or "" for x in root.iter() if local(x.tag) == "Content")]
        out.append("\n".join(p for p in paras if p))
    return [s for s in out if s.strip()]


def extract_idml(data: bytes, opts) -> dict:
    st = idml_stories(data)
    return result("\n\n".join(st), "full", "InDesign IDML: text of every story extracted.", {"stories": len(st)})


# ------------------------------------------------------------------ Jupyter
def notebook(data: bytes) -> dict:
    return json.loads(data.decode("utf-8", "replace"))


def extract_ipynb(data: bytes, opts) -> dict:
    nb = notebook(data)
    parts = []
    for c in nb.get("cells", []):
        src = c.get("source", "")
        src = "".join(src) if isinstance(src, list) else str(src)
        parts.append(f"[{c.get('cell_type', 'cell')}]\n{src}")
        for o in c.get("outputs", []) or []:
            t = o.get("text") or (o.get("data") or {}).get("text/plain")
            if t:
                parts.append("".join(t) if isinstance(t, list) else str(t))
    md = nb.get("metadata", {}) or {}
    meta = {"cells": len(nb.get("cells", [])),
            "kernel": (md.get("kernelspec") or {}).get("display_name") or (md.get("language_info") or {}).get("name")}
    return result("\n\n".join(parts), "full", "Jupyter notebook: markdown, code and text outputs extracted.", meta)


def ipynb_html(data: bytes) -> str:
    import html as H
    from .markup import md_to_html
    nb = notebook(data)
    out = []
    for c in nb.get("cells", []):
        src = c.get("source", "")
        src = "".join(src) if isinstance(src, list) else str(src)
        if c.get("cell_type") == "markdown":
            out.append(md_to_html(src))
        else:
            out.append(f"<pre><code>{H.escape(src)}</code></pre>")
            for o in c.get("outputs", []) or []:
                d = o.get("data") or {}
                if "image/png" in d:
                    b64 = "".join(d["image/png"]) if isinstance(d["image/png"], list) else d["image/png"]
                    out.append(f'<img alt="" src="data:image/png;base64,{b64.strip()}">')
                t = o.get("text") or d.get("text/plain")
                if t:
                    out.append(f"<pre>{H.escape(''.join(t) if isinstance(t, list) else str(t))}</pre>")
    return "".join(out)


# ------------------------------------------------------------------ Safari webarchive
def webarchive(data: bytes) -> tuple[Optional[dict], list[dict]]:
    import plistlib
    pl = plistlib.loads(data)
    main = pl.get("WebMainResource")
    subs = list(pl.get("WebSubresources") or [])
    for sf in pl.get("WebSubframeArchives") or []:
        if sf.get("WebMainResource"):
            subs.append(sf["WebMainResource"])
        subs.extend(sf.get("WebSubresources") or [])
    return main, subs


def _wa_text(res: dict) -> str:
    b = res.get("WebResourceData") or b""
    enc = res.get("WebResourceTextEncodingName") or "utf-8"
    try:
        return b.decode(enc, "replace")
    except LookupError:
        return b.decode("utf-8", "replace")


def extract_webarchive(data: bytes, opts) -> dict:
    main, subs = webarchive(data)
    if not main:
        return result(robust_strings(data), "partial", "Safari webarchive without a main resource.",
                      {"extraction": "strings"})
    from ..mail import html_to_text
    body, title = html_to_text(_wa_text(main))
    meta = {"url": main.get("WebResourceURL"), "subresources": len(subs)}
    if title:
        meta["title"] = title
    return result((title + "\n\n" if title else "") + body, "full", "Safari webarchive: page text extracted; "
                  "sub-resources are listed as child items.", meta)


def webarchive_html(data: bytes) -> tuple[str, dict]:
    import base64
    main, subs = webarchive(data)
    html = _wa_text(main) if main else ""
    res = {}
    for s in subs:
        u = s.get("WebResourceURL")
        mt = s.get("WebResourceMIMEType") or ""
        if u and mt.startswith("image/") and len(s.get("WebResourceData") or b"") < 8 * 1024 * 1024:
            res[u] = f"data:{mt};base64,{base64.b64encode(s['WebResourceData']).decode()}"
    for u, d in res.items():
        html = html.replace(f'"{u}"', f'"{d}"')
    return html, {"url": main.get("WebResourceURL") if main else None}


# ------------------------------------------------------------------ ODB
def extract_odb(data: bytes, opts) -> dict:
    z = zipfile.ZipFile(io.BytesIO(data))
    parts = []
    for n in z.namelist():
        if n == "content.xml" or (n.startswith("forms/") and n.endswith("content.xml")) or \
                (n.startswith("reports/") and n.endswith("content.xml")):
            parts.append(xml_all_text(z.read(n)))
        elif n == "database/script":
            parts.append(z.read(n).decode("utf-8", "replace"))
        elif n.startswith("database/"):
            parts.append(robust_strings(z.read(n)))
    return result("\n".join(p for p in parts if p), "partial", "LibreOffice Base: connection settings, forms, "
                  "queries and embedded HSQLDB script/strings extracted.", {"format_variant": "ODB"})
