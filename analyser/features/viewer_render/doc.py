"""Word-processing rendering: DOCX (mammoth), ODT (content.xml), RTF (built-in parser), legacy DOC/WPS/other
(extracted-text approximation). Output kind 'document': {format, html (sanitised), fidelity, banner?, notices[],
headers[], footers[], comments[], revisions{insertions, deletions, deleted_text[]}, blocked[], removed[]}."""
from __future__ import annotations

import base64
import html
import io
import re
import zipfile
from xml.etree import ElementTree as ET

from .sanitize import sanitise_html

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
BROWSER_IMAGES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/bmp", "image/webp"}
MAX_IMAGE = 8 * 1024 * 1024


def _img_tag(content_type: str, data: bytes) -> str:
    ct = (content_type or "").lower()
    if ct in BROWSER_IMAGES and len(data) <= MAX_IMAGE:
        return f"data:{ct};base64,{base64.b64encode(data).decode()}"
    return f"ca-unsupported:{ct or 'unknown'}"


def _texts(el, tag) -> str:
    return "".join(t.text or "" for t in el.iter(tag))


# =========================================================== DOCX
_STYLE_MAP = "\n".join([
    "comment-reference => sup", "u => u", "strike => s",
    "p[style-name='Title'] => h1.doc-title:fresh", "p[style-name='Subtitle'] => p.doc-subtitle:fresh",
    "p[style-name='Quote'] => blockquote:fresh", "p[style-name='Intense Quote'] => blockquote.intense:fresh",
    "p[style-name='Caption'] => p.caption:fresh", "p[style-name='No Spacing'] => p.tight:fresh",
    "r[style-name='Strong'] => strong", "r[style-name='Emphasis'] => em",
])
def render_docx(data: bytes) -> dict:
    import mammoth
    from analyser.extract.formats.ooxml import is_strict, strict_to_transitional
    if is_strict(data):
        data = strict_to_transitional(data)

    def conv(image):
        with image.open() as f:
            b = f.read()
        return {"src": _img_tag(image.content_type, b)}

    notices: list[str] = []
    res = mammoth.convert_to_html(io.BytesIO(data), convert_image=mammoth.images.img_element(conv),
                                  style_map=_STYLE_MAP)
    body = res.value
    notices.append("Structure view: headings, paragraphs, lists, tables, bold/italic/underline, links and pictures "
                   "are reproduced; page layout, fonts, colours and alignment are not.")
    out = {"format": "docx", "fidelity": "structural", "headers": [], "footers": [], "comments": [],
           "revisions": None}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            doc = ET.fromstring(z.read("word/document.xml"))
            ins = len(doc.findall(f".//{W}ins"))
            dels = doc.findall(f".//{W}del")
            if ins or dels:
                deleted = [t for t in (_texts(d, f"{W}delText").strip() for d in dels) if t]
                out["revisions"] = {"insertions": ins, "deletions": len(dels), "deleted_text": deleted[:200]}
                notices.append(f"Tracked changes present: {ins} insertion(s), {len(dels)} deletion(s). The rendered "
                               "view shows insertions inline and hides deleted text; deleted text is listed below.")
            if "word/comments.xml" in names:
                cx = ET.fromstring(z.read("word/comments.xml"))
                for c in cx.findall(f"{W}comment"):
                    out["comments"].append({"id": c.get(f"{W}id"), "author": c.get(f"{W}author"),
                                            "date": c.get(f"{W}date"),
                                            "text": "\n".join(_texts(p, f"{W}t") for p in c.iter(f"{W}p")).strip()})
                if out["comments"]:
                    notices.append(f"{len(out['comments'])} comment(s) in the document — shown as numbered "
                                   "references in the text and listed below.")
            for kind in ("header", "footer"):
                for n in sorted(x for x in names if re.fullmatch(rf"word/{kind}\d*\.xml", x)):
                    x = ET.fromstring(z.read(n))
                    t = "\n".join(_texts(p, f"{W}t") for p in x.iter(f"{W}p")).strip()
                    if t and t not in out[kind + "s"]:
                        out[kind + "s"].append(t)
            if any(n.startswith("word/embeddings/") for n in names):
                notices.append("Embedded objects present — they appear as separate child items of this document.")
            if "word/vbaProject.bin" in names:
                notices.append("Document contains a VBA macro project (not executed, not shown).")
    except (zipfile.BadZipFile, KeyError, ET.ParseError):
        pass
    warn = sorted({m.message for m in res.messages if m.type == "warning"})
    if warn:
        unrecog = [w for w in warn if "Unrecognised" in w or "unrecognised" in w]
        if unrecog:
            notices.append(f"{len(unrecog)} paragraph/run style(s) rendered with default formatting.")
    san = sanitise_html(body)
    out.update(html=san["html"], blocked=san["blocked"], removed=san["removed"], notices=notices)
    return out


# =========================================================== ODT
_O = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}


def _oq(ns, tag):
    return "{%s}%s" % (_O[ns], tag)


def render_odt(data: bytes, pkg=None) -> dict:
    from analyser.extract.formats.odf import Package
    pkg = pkg or Package(data)
    root = pkg.content()
    names = pkg.names

    class _Z:   # image access for packaged documents (flat XML embeds images as office:binary-data)
        @staticmethod
        def read(n):
            return pkg.read(n) or b""
    z = _Z()
    styles: dict[str, str] = {}
    sroot = pkg.styles()
    for container in (root.find(_oq("office", "automatic-styles")), sroot):
        if container is None:
            continue
        for s in container.iter(_oq("style", "style")):
            css = []
            tp = s.find(_oq("style", "text-properties"))
            if tp is not None:
                if tp.get(_oq("fo", "font-weight")) == "bold":
                    css.append("font-weight:bold")
                if tp.get(_oq("fo", "font-style")) == "italic":
                    css.append("font-style:italic")
                if tp.get(_oq("style", "text-underline-style")) not in (None, "none"):
                    css.append("text-decoration:underline")
                c = tp.get(_oq("fo", "color"))
                if c and re.fullmatch(r"#[0-9a-fA-F]{6}", c):
                    css.append(f"color:{c}")
                fs = tp.get(_oq("fo", "font-size"))
                if fs and re.fullmatch(r"[\d.]+pt", fs):
                    css.append(f"font-size:{fs}")
            pp = s.find(_oq("style", "paragraph-properties"))
            if pp is not None:
                a = pp.get(_oq("fo", "text-align"))
                if a in ("center", "end", "right", "justify", "start", "left"):
                    css.append("text-align:" + {"end": "right", "start": "left"}.get(a, a))
            if css:
                styles[s.get(_oq("style", "name"))] = ";".join(css)
    out: list[str] = []

    def st(el) -> str:
        c = styles.get(el.get(_oq("text", "style-name")) or el.get(_oq("table", "style-name")) or "")
        return f' style="{html.escape(c, quote=True)}"' if c else ""

    def inline(el) -> str:
        parts = [html.escape(el.text or "")]
        for ch in el:
            tag = ch.tag
            if tag == _oq("text", "span"):
                parts.append(f"<span{st(ch)}>{inline(ch)}</span>")
            elif tag == _oq("text", "s"):
                parts.append("&nbsp;" * int(ch.get(_oq("text", "c"), "1")))
            elif tag == _oq("text", "tab"):
                parts.append("&emsp;")
            elif tag == _oq("text", "line-break"):
                parts.append("<br>")
            elif tag == _oq("text", "a"):
                href = ch.get(_oq("xlink", "href")) or ""
                parts.append(f'<a href="{html.escape(href, quote=True)}">{inline(ch)}</a>')
            elif tag == _oq("text", "note"):
                body = ch.find(_oq("text", "note-body"))
                parts.append(f"<sup title=\"{html.escape(''.join(body.itertext()) if body is not None else '', quote=True)}\">"
                             f"[{html.escape(''.join(ch.find(_oq('text', 'note-citation')).itertext()) if ch.find(_oq('text', 'note-citation')) is not None else '*')}]</sup>")
            elif tag == _oq("draw", "frame"):
                parts.append(frame(ch))
            else:
                parts.append(inline(ch))
            parts.append(html.escape(ch.tail or ""))
        return "".join(parts)

    def frame(fr) -> str:
        img = fr.find(_oq("draw", "image"))
        if img is not None:
            href = img.get(_oq("xlink", "href")) or ""
            emb = pkg.image(href, img) if pkg.flat else None
            if emb:
                return f'<img src="{_img_tag(emb[0], emb[1])}" alt="">'
            if href in names:
                ext = href.rsplit(".", 1)[-1].lower()
                ct = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
                      "bmp": "image/bmp", "webp": "image/webp"}.get(ext, "image/" + ext)
                return f'<img src="{_img_tag(ct, z.read(href))}" alt="">'
        tb = fr.find(_oq("draw", "text-box"))
        if tb is not None:
            return "<div>" + "".join(block(c) for c in tb) + "</div>"
        return ""

    def block(el) -> str:
        tag = el.tag
        if tag == _oq("text", "h"):
            lvl = max(1, min(6, int(el.get(_oq("text", "outline-level"), "1") or 1)))
            return f"<h{lvl}{st(el)}>{inline(el)}</h{lvl}>"
        if tag == _oq("text", "p"):
            return f"<p{st(el)}>{inline(el) or '&nbsp;'}</p>"
        if tag == _oq("text", "list"):
            items = []
            for li in el:
                if li.tag in (_oq("text", "list-item"), _oq("text", "list-header")):
                    items.append("<li>" + "".join(block(c) for c in li) + "</li>")
            return "<ul>" + "".join(items) + "</ul>"
        if tag == _oq("table", "table"):
            rows = []
            for r in el.iter(_oq("table", "table-row")):
                cells = []
                for c in r:
                    if c.tag == _oq("table", "table-cell"):
                        span = ""
                        cs = c.get(_oq("table", "number-columns-spanned"))
                        rs = c.get(_oq("table", "number-rows-spanned"))
                        if cs and cs != "1":
                            span += f' colspan="{int(cs)}"'
                        if rs and rs != "1":
                            span += f' rowspan="{int(rs)}"'
                        cells.append(f"<td{span}>" + "".join(block(x) for x in c) + "</td>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            return "<table>" + "".join(rows) + "</table>"
        if tag == _oq("text", "section"):
            return "".join(block(c) for c in el)
        if tag == _oq("draw", "frame"):
            return frame(el)
        return ""

    body = root.find(_oq("office", "body"))
    txt = body.find(_oq("office", "text")) if body is not None else None
    for el in (txt if txt is not None else []):
        out.append(block(el))
    san = sanitise_html("".join(out))
    return {"format": "odt", "fidelity": "medium", "html": san["html"], "blocked": san["blocked"],
            "removed": san["removed"], "headers": [], "footers": [], "comments": [], "revisions": None,
            "notices": ["OpenDocument text converted by the built-in converter: paragraphs, headings, lists, tables, "
                        "bold/italic/underline, colours and images. Page layout, fonts and fields are approximated."]}


# =========================================================== RTF
_RTF_TOKEN = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]+")
_SKIP_DEST = {b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"themedata", b"colorschememapping",
              b"latentstyles", b"datastore", b"xmlnstbl", b"listtable", b"listoverridetable", b"rsidtbl", b"generator",
              b"header", b"footer", b"headerl", b"headerr", b"headerf", b"footerl", b"footerr", b"footerf",
              b"fldinst", b"bkmkstart", b"bkmkend", b"pgdsctbl", b"filetbl", b"revtbl", b"mmathPr", b"listtext",
              b"pntext", b"pntxta", b"pntxtb", b"shp", b"nonshppict", b"blipuid", b"userprops", b"docvar", b"xe",
              b"tc"}


def rtf_to_html(data: bytes) -> tuple[str, list[str]]:
    """Small, defensive RTF → HTML converter: paragraphs, line breaks, tabs, bold/italic/underline/strike,
    colours from the colour table, table rows (cells separated). Fonts sizes/images are not reproduced."""
    notes: list[str] = []
    codepage = "cp1252"
    m = re.search(rb"\\ansicpg(\d+)", data[:4096])
    if m:
        codepage = f"cp{int(m.group(1))}"
        try:
            "".encode(codepage)
        except LookupError:
            codepage = "cp1252"
    # colour table
    colours: list[str | None] = []
    ct = re.search(rb"\{\\colortbl\s*(.*?)\}", data[:200000], re.S)
    if ct:
        for entry in ct.group(1).split(b";")[:-1]:
            r = re.search(rb"\\red(\d+)", entry)
            g = re.search(rb"\\green(\d+)", entry)
            b = re.search(rb"\\blue(\d+)", entry)
            colours.append("#%02X%02X%02X" % (int(r.group(1)) % 256, int(g.group(1)) % 256, int(b.group(1)) % 256)
                           if r and g and b else None)
    stack: list[dict] = []
    state = {"b": False, "i": False, "u": False, "s": False, "c": 0, "skip": False, "uc": 1}
    paras: list[str] = []
    cur: list[str] = []
    in_row: list[str] = []
    skip_chars = 0
    pending_dest = False
    pict_count = 0

    def emit(text: str):
        if state["skip"] or not text:
            return
        t = html.escape(text)
        css = []
        if state["c"] and state["c"] < len(colours) and colours[state["c"]]:
            css.append(f"color:{colours[state['c']]}")
        if state["b"]:
            t = f"<b>{t}</b>"
        if state["i"]:
            t = f"<i>{t}</i>"
        if state["u"]:
            t = f"<u>{t}</u>"
        if state["s"]:
            t = f"<s>{t}</s>"
        if css:
            t = f'<span style="{";".join(css)}">{t}</span>'
        cur.append(t)

    def end_para():
        nonlocal cur
        if in_row_active[0]:
            cur.append("<br>")
            return
        else:
            paras.append("<p>" + ("".join(cur) or "&nbsp;") + "</p>")
        cur = []

    in_row_active = [False]
    for mt in _RTF_TOKEN.finditer(data):
        word, arg, hexc, sym, brace, text = mt.groups()
        if brace == b"{":
            stack.append(dict(state))
            pending_dest = False
            continue
        if brace == b"}":
            if stack:
                state = stack.pop()
            continue
        if skip_chars and (text or hexc or sym):
            if text:
                n = min(skip_chars, len(text))
                text = text[n:]
                skip_chars -= n
                if not text:
                    continue
            else:
                skip_chars -= 1
                continue
        if sym is not None:
            if sym == b"*":
                pending_dest = True
            elif sym == b"~":
                emit("\u00a0")
            elif sym in (b"\\", b"{", b"}"):
                emit(sym.decode())
            elif sym == b"-":
                pass
            elif sym == b"_":
                emit("-")
            continue
        if hexc is not None:
            emit(bytes([int(hexc, 16)]).decode(codepage, "replace"))
            continue
        if text is not None:
            if mt.group(0)[:1] in (b"\r", b"\n"):
                continue
            emit(text.decode(codepage, "replace"))
            continue
        if word is None:
            continue
        if pending_dest or word in _SKIP_DEST:
            if word == b"pict":
                pict_count += 1
            state["skip"] = True
            pending_dest = False
            continue
        n = int(arg) if arg is not None else None
        if word == b"par" or word == b"sect":
            end_para()
        elif word == b"line":
            cur.append("<br>")
        elif word == b"tab":
            emit("\t")
        elif word == b"b":
            state["b"] = n != 0
        elif word == b"i":
            state["i"] = n != 0
        elif word in (b"ul", b"uld", b"uldb", b"ulw"):
            state["u"] = n != 0
        elif word == b"ulnone":
            state["u"] = False
        elif word in (b"strike", b"striked"):
            state["s"] = n != 0
        elif word == b"cf":
            state["c"] = n or 0
        elif word == b"plain":
            state.update(b=False, i=False, u=False, s=False, c=0)
        elif word == b"uc":
            state["uc"] = n or 0
        elif word == b"u" and n is not None:
            emit(chr(n % 65536 if n >= 0 else n + 65536))
            skip_chars = state["uc"]
        elif word in (b"emdash",):
            emit("\u2014")
        elif word in (b"endash",):
            emit("\u2013")
        elif word in (b"bullet",):
            emit("\u2022")
        elif word in (b"lquote",):
            emit("\u2018")
        elif word in (b"rquote",):
            emit("\u2019")
        elif word in (b"ldblquote",):
            emit("\u201c")
        elif word in (b"rdblquote",):
            emit("\u201d")
        elif word == b"trowd":
            in_row_active[0] = True
        elif word == b"cell":
            in_row.append("".join(cur))
            cur = []
        elif word == b"row":
            if cur:
                in_row.append("".join(cur))
                cur = []
            paras.append("<table><tr>" + "".join(f"<td>{c or '&nbsp;'}</td>" for c in in_row) + "</tr></table>")
            in_row.clear()
            in_row_active[0] = False
        elif word == b"intbl":
            in_row_active[0] = True
    if cur or in_row:
        if in_row:
            in_row.append("".join(cur))
            paras.append("<table><tr>" + "".join(f"<td>{c}</td>" for c in in_row) + "</tr></table>")
        else:
            paras.append("<p>" + "".join(cur) + "</p>")
    html_out = "".join(paras)
    html_out = re.sub(r"</table><table>", "", html_out)  # merge consecutive rows into one table
    if pict_count:
        notes.append(f"{pict_count} embedded picture(s) not shown.")
    return html_out, notes


def render_rtf(data: bytes) -> dict:
    body, notes = rtf_to_html(data)
    san = sanitise_html(body)
    return {"format": "rtf", "fidelity": "medium", "html": san["html"], "blocked": san["blocked"],
            "removed": san["removed"], "headers": [], "footers": [], "comments": [], "revisions": None,
            "banner": "Rich Text converted by the built-in parser: paragraphs, bold/italic/underline, colours and "
                      "tables are reproduced; fonts, sizes, page layout and pictures are approximated.",
            "notices": notes}


# =========================================================== legacy / text approximation
def render_text_approx(text: str, fmt: str, label: str, meta: dict | None) -> dict:
    paras = [p for p in re.split(r"\n\s*\n|\r\n\s*\r\n", text or "")]
    body = "".join("<p>" + html.escape(p.strip("\n")).replace("\n", "<br>") + "</p>" for p in paras if p.strip())
    if not body:
        body = "<p><i>No text could be extracted from this document.</i></p>"
    md = {k: meta[k] for k in ("title", "author", "last_author", "company", "created", "modified", "pages", "words",
                                 "revision", "application") if meta and meta.get(k) not in (None, "")}
    return {"format": fmt, "fidelity": "approximate", "html": body, "blocked": [], "removed": [], "headers": [],
            "footers": [], "comments": [], "revisions": None, "meta": md,
            "banner": f"{label}: layout approximated from extracted text — formatting, tables and images are not "
                      "reproduced. Use “Open native” to view the original.",
            "notices": []}
