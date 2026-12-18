"""Rich Text Format (RTF 1.0-1.9.1): own full parser.

* Unicode \\uN with \\ucN fallback skipping, \\'hh bytes decoded per font charset (\\fcharsetN -> code page, incl.
  double-byte CJK) or \\ansicpgN; Devanagari/Hindi arrives as \\uN and is preserved.
* Destinations: fonttbl/colortbl/stylesheet/info parsed; ignorable \\* groups skipped; headers/footers, footnotes,
  annotations (comments) captured as separate stories; fields keep the displayed result (HYPERLINK targets kept).
* Tables (\\trowd ... \\cell ... \\row, nested \\nestcell/\\nestrow) -> tab-separated text / HTML tables.
* Pictures (\\pict: PNG/JPEG/DIB/EMF/WMF, hex or \\bin) -> images; \\object\\objdata -> embedded OLE objects
  (exposed as child items of the document by the container expander).
"""
from __future__ import annotations

import base64
import html as H
import re
from typing import Optional

from .common import result

_TOK = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]+")

CHARSET_CP = {0: "cp1252", 1: "cp1252", 2: "symbol", 77: "mac_roman", 78: "cp932", 79: "cp949", 80: "cp936",
              81: "cp950", 128: "cp932", 129: "cp949", 130: "johab", 134: "cp936", 136: "cp950", 161: "cp1253",
              162: "cp1254", 163: "cp1258", 177: "cp1255", 178: "cp1256", 186: "cp1257", 204: "cp1251",
              222: "cp874", 238: "cp1250", 254: "cp437", 255: "cp850"}
DBCS = {"cp932", "cp936", "cp949", "cp950", "johab"}

SKIP_DEST = {b"fonttbl", b"colortbl", b"stylesheet", b"listtable", b"listoverridetable", b"rsidtbl", b"generator",
             b"themedata", b"colorschememapping", b"latentstyles", b"datastore", b"xmlnstbl", b"filetbl",
             b"revtbl", b"pgdsctbl", b"mmathPr", b"listtext", b"pntext", b"pntxta", b"pntxtb", b"bkmkstart",
             b"bkmkend", b"blipuid", b"userprops", b"docvar", b"xe", b"tc", b"nonshppict", b"fontemb", b"fontfile",
             b"falt", b"panose", b"protusertbl", b"wgrffmtfilter", b"defchp", b"defpap", b"ftnsep", b"ftnsepc",
             b"aftnsep", b"aftnsepc", b"ftncn", b"aftncn", b"atnid", b"atnauthor", b"atndate", b"atnref",
             b"atnicn", b"atnparent", b"atntime", b"objclass", b"objname", b"objalias", b"objsect", b"objtime",
             b"shpinst", b"sp", b"sn", b"sv", b"picprop", b"oldcprops", b"oldpprops", b"oldsprops", b"oldtprops",
             b"pgptbl", b"pgp", b"pn", b"pnseclvl", b"template", b"windowcaption", b"writereservation",
             b"passwordhash", b"password", b"private", b"ebcstart", b"ebcend", b"factoidname", b"hlinkbase",
             b"mmathPict", b"formfield", b"datafield", b"ffdeftext", b"ffformat", b"ffhelptext", b"ffstattext",
             b"ffentrymcr", b"ffexitmcr", b"ffname", b"fname", b"fldtype", b"txe", b"rxe", b"lchars", b"fchars",
             b"leveltext", b"levelnumbers", b"listname", b"liststylename", b"listpicture", b"bookmark",
             b"keycode", b"pxe", b"ud", b"upr", b"xform", b"xmlopen", b"xmlclose", b"xmlattrname",
             b"xmlattrvalue", b"xmlname", b"mailmerge", b"ts", b"tsc", b"g", b"ATXts", b"ATXtx"}
INFO_FIELDS = {b"title": "title", b"subject": "subject", b"author": "author", b"operator": "last_modified_by",
               b"company": "company", b"manager": "manager", b"category": "category", b"keywords": "keywords",
               b"doccomm": "comments", b"hlinkbase": "hyperlink_base"}
STORY_DEST = {b"header": "header", b"headerl": "header", b"headerr": "header", b"headerf": "header",
              b"footer": "footer", b"footerl": "footer", b"footerr": "footer", b"footerf": "footer",
              b"footnote": "footnote", b"annotation": "comment"}
_URL = re.compile(r'HYPERLINK\s+(?:\\l\s+)?"?([^"\s]+)"?', re.I)


class Doc:
    def __init__(self):
        self.blocks: list = []          # ("p", style, runs) | ("table", rows[[cell_html_runs]])
        self.stories: dict[str, list[str]] = {"header": [], "footer": [], "footnote": [], "comment": []}
        self.info: dict = {}
        self.dates: dict = {}
        self.pictures: list[dict] = []
        self.objects: list[dict] = []
        self.links: list[str] = []
        self.codepage = "cp1252"


def _cp_ok(cp: str) -> str:
    try:
        "".encode(cp)
        return cp
    except LookupError:
        return "cp1252"


def parse(data: bytes, max_chars: int = 5_000_000) -> Doc:
    doc = Doc()
    m = re.search(rb"\\ansicpg(\d+)", data[:4096])
    if m:
        doc.codepage = _cp_ok(f"cp{int(m.group(1))}")
    if data[:6] == b"{\\rtf1" and b"\\mac" in data[:64]:
        doc.codepage = "mac_roman"
    fonts: dict[int, str] = {}
    colours: list[Optional[str]] = []
    # pre-pass: font table charsets and colour table
    ft = re.search(rb"\{\\fonttbl(.*?)\}\s*(?:\{\\colortbl|\{\\stylesheet|\{\\\*|\\)", data[:500000], re.S)
    if ft:
        for fm in re.finditer(rb"\\f(\d+)[^;{}]*?\\fcharset(\d+)", ft.group(1)):
            fonts[int(fm.group(1))] = _cp_ok(CHARSET_CP.get(int(fm.group(2)), doc.codepage))
    ct = re.search(rb"\{\\colortbl\s*(.*?)\}", data[:500000], re.S)
    if ct:
        for entry in ct.group(1).split(b";")[:-1]:
            r = re.search(rb"\\red(\d+)", entry)
            g = re.search(rb"\\green(\d+)", entry)
            b = re.search(rb"\\blue(\d+)", entry)
            colours.append("#%02X%02X%02X" % (int(r.group(1)) % 256, int(g.group(1)) % 256, int(b.group(1)) % 256)
                           if r and g and b else None)
    deff = re.search(rb"\\deff(\d+)", data[:2000])
    state = {"f": int(deff.group(1)) if deff else -1, "b": False, "i": False, "u": False, "s": False, "c": 0,
             "uc": 1, "dest": None, "story": "main", "fs": 0, "super": False, "sub": False}
    stack: list[dict] = []
    para = {"runs": [], "align": None, "outline": None, "intbl": False, "list": False, "itap": 0}
    cell_runs: list[list] = []
    row: list[list] = []
    rows: list[list] = []
    skip = 0
    pending_star = False
    pos, n = 0, len(data)
    hexbuf = bytearray()
    capture: dict[int, dict] = {}      # group depth -> capture context (pict/objdata/fldinst/info/story)
    produced = 0
    story_buf: dict[int, list[str]] = {}

    def cur_cp() -> str:
        return fonts.get(state["f"], doc.codepage) if state["f"] >= 0 else doc.codepage

    def flush_hex():
        if hexbuf:
            cp = cur_cp()
            if cp == "symbol":
                t = "".join(chr(0xF000 + x) if x >= 0x20 else "" for x in hexbuf)
            else:
                t = bytes(hexbuf).decode(cp, "replace")
            hexbuf.clear()
            emit(t, raw=True)

    def target():
        for d in range(len(stack), -1, -1):
            c = capture.get(d)
            if c is not None:
                return c
        return None

    def emit(t: str, raw: bool = False):
        nonlocal produced
        if not t:
            return
        if state["dest"] == "skip":
            return
        c = target()
        if c is not None:
            if c["kind"] in ("pict", "objdata"):
                return
            c["text"].append(t)
            return
        if produced > max_chars:
            return
        produced += len(t)
        if state["story"] != "main":
            story_buf.setdefault(state["story_depth"], []).append(t)
            return
        run = [t, state["b"], state["i"], state["u"], state["s"],
               colours[state["c"]] if 0 < state["c"] < len(colours) else None, state["super"], state["sub"]]
        if para["runs"] and para["runs"][-1][1:] == run[1:]:
            para["runs"][-1][0] += t
        else:
            para["runs"].append(run)

    def end_para(kind="p"):
        nonlocal para
        if state["story"] != "main" or target() is not None:
            emit("\n")
            return
        if para["intbl"]:
            cell_runs.append(para["runs"] + [["\n", False, False, False, False, None, False, False]])
        else:
            if rows:
                flush_table()
            doc.blocks.append(("p", {"align": para["align"], "outline": para["outline"], "list": para["list"],
                                     "page": kind == "page"}, para["runs"]))
        para = {"runs": [], "align": para["align"], "outline": para["outline"], "intbl": para["intbl"],
                "list": para["list"], "itap": para["itap"]}

    def end_cell():
        nonlocal para, cell_runs
        merged = []
        for r in cell_runs:
            merged.extend(r)
        merged.extend(para["runs"])
        while merged and merged[-1][0] == "\n":
            merged.pop()
        row.append(merged)
        cell_runs = []
        para["runs"] = []

    def end_row():
        nonlocal row
        if para["runs"] or cell_runs:
            end_cell()
        rows.append(row)
        row = []

    def flush_table():
        nonlocal rows
        if rows:
            doc.blocks.append(("table", rows))
            rows = []

    while pos < n:
        mt = _TOK.match(data, pos)
        if mt is None:
            pos += 1
            continue
        pos = mt.end()
        word, arg, hexc, sym, brace, text = mt.groups()
        if hexc is None and hexbuf:
            flush_hex()
        if brace == b"{":
            stack.append(dict(state))
            pending_star = False
            continue
        if brace == b"}":
            pending_star = False
            depth = len(stack)
            c = capture.pop(depth, None)
            if c is not None:
                _finish_capture(c, doc, None)
            if state["story"] != "main" and state.get("story_depth") == depth:
                t = "".join(story_buf.pop(depth, [])).strip()
                if t:
                    doc.stories[state["story"]].append(t)
            if stack:
                state = stack.pop()
            continue
        c = target()
        if c is not None and c["kind"] in ("pict", "objdata"):
            if text is not None:
                c["hex"].append(text)
                continue
            if word == b"bin" and arg:
                ln = int(arg)
                c["bin"] = data[pos:pos + ln]
                pos += ln
                continue
            if word is not None and c["kind"] == "pict":
                if word in (b"pngblip", b"jpegblip", b"emfblip", b"wmetafile", b"dibitmap", b"wbitmap", b"macpict",
                            b"pmmetafile"):
                    c["fmt"] = word.decode()
                elif word in (b"picwgoal", b"pichgoal", b"picw", b"pich", b"picscalex", b"picscaley") and arg:
                    c[word.decode()] = int(arg)
            if word is None and sym is None and hexc is None:
                continue
            if word in SKIP_DEST or (sym == b"*"):
                state["dest"] = "skip"
            continue
        if skip and (text is not None or hexc is not None or sym is not None):
            if text is not None:
                k = min(skip, len(text))
                text = text[k:]
                skip -= k
                if not text:
                    continue
            else:
                skip -= 1
                continue
        if sym is not None:
            if sym == b"*":
                pending_star = True
            elif sym == b"~":
                emit("\u00a0")
            elif sym in (b"\\", b"{", b"}"):
                emit(sym.decode())
            elif sym == b"_":
                emit("\u2011")
            elif sym in (b"\n", b"\r"):
                end_para()
            continue
        if hexc is not None:
            if state["dest"] == "skip":
                continue
            hexbuf.append(int(hexc, 16))
            continue
        if text is not None:
            if mt.group(0)[:1] in (b"\r", b"\n"):
                continue
            if state["dest"] == "skip":
                continue
            cp = cur_cp()
            if cp == "symbol":
                emit("".join(chr(0xF000 + x) if x >= 0x20 else "" for x in text))
            else:
                emit(text.decode(cp, "replace"))
            continue
        if word is None:
            continue
        num = int(arg) if arg is not None else None
        if word == b"bin" and num:
            pos += num
            continue
        if state["dest"] == "skip":
            pending_star = False
            continue
        # destinations
        if word == b"pict" or word == b"objdata":
            capture[len(stack)] = {"kind": word.decode(), "hex": [], "fmt": None, "text": [], "bin": None,
                                   "objclass": state.get("objclass")}
            pending_star = False
            continue
        if word == b"object":
            state["objclass"] = None
            m2 = re.match(rb"(?:[^{}]|\{[^{}]*\})*?\{\\\*\\objclass ([^}]*)\}", data[pos:pos + 4000])
            if m2:
                state["objclass"] = m2.group(1).decode("latin-1", "replace").strip()
            continue
        if word == b"fldinst":
            capture[len(stack)] = {"kind": "fldinst", "text": []}
            pending_star = False
            continue
        if word in INFO_FIELDS and len(stack) >= 2:
            capture[len(stack)] = {"kind": "info", "key": INFO_FIELDS[word], "text": []}
            pending_star = False
            continue
        if word in (b"creatim", b"revtim", b"printim", b"buptim"):
            capture[len(stack)] = {"kind": "date", "key": word.decode(), "text": [], "parts": {}}
            continue
        if word in (b"yr", b"mo", b"dy", b"hr", b"min", b"sec"):
            c = target()
            if c is not None and c["kind"] == "date" and num is not None:
                c["parts"][word.decode()] = num
            continue
        if word in STORY_DEST:
            state["story"] = STORY_DEST[word]
            state["story_depth"] = len(stack)
            pending_star = False
            continue
        if word in SKIP_DEST or pending_star:
            if word == b"shppict" or word == b"shp" or word == b"shptxt" or word == b"shprslt":
                pending_star = False
                continue
            state["dest"] = "skip"
            pending_star = False
            continue
        if word == b"info":
            continue
        # character formatting
        if word == b"f" and num is not None:
            state["f"] = num
        elif word == b"b":
            state["b"] = num != 0
        elif word == b"i":
            state["i"] = num != 0
        elif word in (b"ul", b"uld", b"uldb", b"ulw", b"ulwave", b"uldash", b"ulth"):
            state["u"] = num != 0
        elif word == b"ulnone":
            state["u"] = False
        elif word in (b"strike", b"striked"):
            state["s"] = num != 0
        elif word == b"cf":
            state["c"] = num or 0
        elif word == b"fs":
            state["fs"] = num or 0
        elif word == b"super":
            state["super"] = num != 0
        elif word == b"sub":
            state["sub"] = num != 0
        elif word == b"nosupersub":
            state["super"] = state["sub"] = False
        elif word == b"plain":
            state.update(b=False, i=False, u=False, s=False, c=0, fs=0, super=False, sub=False)
        elif word == b"uc":
            state["uc"] = num if num is not None else 1
        elif word == b"u" and num is not None:
            emit(chr(num % 65536 if num >= 0 else num + 65536))
            skip = state["uc"]
        # paragraph formatting
        elif word == b"pard" and state["story"] != "main":
            pass
        elif word == b"pard":
            para["align"] = None
            para["outline"] = None
            para["intbl"] = False
            para["list"] = False
        elif word in (b"qc", b"qr", b"qj", b"ql"):
            para["align"] = {b"qc": "center", b"qr": "right", b"qj": "justify", b"ql": None}[word]
        elif word == b"outlinelevel" and num is not None:
            para["outline"] = num
        elif word == b"ls" or word == b"pnlvlblt":
            para["list"] = True
        elif word == b"intbl":
            para["intbl"] = True
        elif word == b"itap" and num is not None:
            para["intbl"] = num > 0
        elif word in (b"par",):
            end_para()
        elif word in (b"page",):
            end_para("page")
        elif word == b"sect":
            end_para()
        elif word == b"line":
            emit("\n")
        elif word == b"tab":
            emit("\t")
        elif word in (b"cell", b"nestcell"):
            if not para["intbl"]:
                para["intbl"] = True
            end_cell()
        elif word in (b"row", b"nestrow"):
            end_row()
            para["intbl"] = False
        elif word == b"emdash":
            emit("\u2014")
        elif word == b"endash":
            emit("\u2013")
        elif word == b"bullet":
            emit("\u2022")
        elif word == b"lquote":
            emit("\u2018")
        elif word == b"rquote":
            emit("\u2019")
        elif word == b"ldblquote":
            emit("\u201c")
        elif word == b"rdblquote":
            emit("\u201d")
        elif word in (b"emspace", b"enspace", b"qmspace"):
            emit(" ")
        elif word == b"chftn":
            emit("*")
    flush_hex()
    if para["runs"]:
        end_para()
    if row or cell_runs:
        end_row()
    flush_table()
    return doc


def _finish_capture(c: dict, doc: Doc, _story) -> None:
    k = c["kind"]
    if k == "pict":
        raw = c.get("bin")
        if raw is None:
            hx = re.sub(rb"[^0-9a-fA-F]", b"", b"".join(c["hex"]))
            try:
                raw = bytes.fromhex(hx[: len(hx) & ~1].decode())
            except ValueError:
                raw = b""
        if raw:
            fmt = c.get("fmt") or "unknown"
            ct = {"pngblip": "image/png", "jpegblip": "image/jpeg", "emfblip": "image/emf", "wmetafile": "image/wmf",
                  "dibitmap": "image/bmp", "wbitmap": "image/bmp", "macpict": "image/pict"}.get(fmt, "image/unknown")
            if ct == "image/bmp" and raw[:2] != b"BM":
                raw = _dib_to_bmp(raw)
            w = c.get("picwgoal") or (c.get("picw") or 0)
            doc.pictures.append({"type": ct, "data": raw, "width_twips": w, "height_twips": c.get("pichgoal") or 0})
    elif k == "objdata":
        hx = re.sub(rb"[^0-9a-fA-F]", b"", b"".join(c["hex"]))
        try:
            raw = c.get("bin") or bytes.fromhex(hx[: len(hx) & ~1].decode())
        except ValueError:
            raw = b""
        if raw:
            doc.objects.append({"class": c.get("objclass"), "data": raw})
    elif k == "fldinst":
        t = "".join(c["text"])
        m = _URL.search(t)
        if m and len(doc.links) < 500:
            doc.links.append(m.group(1))
    elif k == "info":
        t = "".join(c["text"]).strip()
        if t:
            doc.info[c["key"]] = t
    elif k == "date":
        p = c["parts"]
        if p.get("yr"):
            doc.dates[c["key"]] = "%04d-%02d-%02dT%02d:%02d:%02dZ" % (p.get("yr", 1970), p.get("mo", 1) or 1,
                                                                      p.get("dy", 1) or 1, p.get("hr", 0),
                                                                      p.get("min", 0), p.get("sec", 0))


def _dib_to_bmp(dib: bytes) -> bytes:
    import struct
    if len(dib) < 40:
        return dib
    hsize = struct.unpack_from("<I", dib, 0)[0]
    bpp = struct.unpack_from("<H", dib, 14)[0]
    clr = struct.unpack_from("<I", dib, 32)[0] if hsize >= 36 else 0
    pal = (clr or (1 << bpp if bpp <= 8 else 0)) * 4
    off = 14 + hsize + pal
    return b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, off) + dib


# ------------------------------------------------------------------ outputs
def _runs_text(runs) -> str:
    return "".join(r[0] for r in runs)


def to_text(doc: Doc) -> str:
    out = []
    for b in doc.blocks:
        if b[0] == "p":
            out.append(_runs_text(b[2]))
        else:
            for row in b[1]:
                out.append("\t".join(_runs_text(c).replace("\n", " ").strip() for c in row))
    text = "\n".join(out)
    if doc.objects:
        text += "\n\n[Embedded objects]\n" + "\n".join(o["class"] or "OLE object" for o in doc.objects)
    for key, label in (("header", "Headers"), ("footer", "Footers"), ("footnote", "Footnotes"),
                       ("comment", "Comments")):
        if doc.stories[key]:
            text += f"\n\n[{label}]\n" + "\n".join(dict.fromkeys(doc.stories[key]))
    return text


BROWSER_IMG = {"image/png", "image/jpeg", "image/bmp", "image/gif"}


def _runs_html(runs) -> str:
    buf = []
    for t, b, i, u, s, col, sup, sub in runs:
        x = H.escape(t).replace("\n", "<br>").replace("\t", "&emsp;")
        if not x:
            continue
        if b:
            x = f"<b>{x}</b>"
        if i:
            x = f"<i>{x}</i>"
        if u:
            x = f"<u>{x}</u>"
        if s:
            x = f"<s>{x}</s>"
        if sup:
            x = f"<sup>{x}</sup>"
        if sub:
            x = f"<sub>{x}</sub>"
        if col:
            x = f'<span style="color:{col}">{x}</span>'
        buf.append(x)
    return "".join(buf)


def to_html(doc: Doc) -> tuple[str, list[str]]:
    out: list[str] = []
    notes: list[str] = []
    in_list = False
    for b in doc.blocks:
        if b[0] == "table":
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append("<table>" + "".join("<tr>" + "".join(f"<td>{_runs_html(c) or '&nbsp;'}</td>" for c in row) +
                                           "</tr>" for row in b[1]) + "</table>")
            continue
        st, runs = b[1], b[2]
        body = _runs_html(runs)
        if st["list"]:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{body or '&nbsp;'}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        align = f' style="text-align:{st["align"]}"' if st["align"] else ""
        if st["outline"] is not None and 0 <= st["outline"] < 6 and body:
            lv = st["outline"] + 1
            out.append(f"<h{lv}{align}>{body}</h{lv}>")
        else:
            out.append(f"<p{align}>{body or '&nbsp;'}</p>")
        if st["page"]:
            out.append('<hr class="page-break">')
    if in_list:
        out.append("</ul>")
    if doc.objects:
        out.append("<ul>" + "".join(f"<li>Embedded object: {H.escape(o['class'] or 'OLE object')}</li>"
                                   for o in doc.objects) + "</ul>")
    shown = 0
    other = 0
    for p in doc.pictures:
        if p["type"] in BROWSER_IMG and len(p["data"]) <= 8 * 1024 * 1024:
            out.append(f'<p><img alt="" src="data:{p["type"]};base64,{base64.b64encode(p["data"]).decode()}"></p>')
            shown += 1
        else:
            other += 1
    if shown:
        notes.append(f"{shown} embedded picture(s) shown at the end of the document (original positions are not "
                     "reproduced).")
    if other:
        notes.append(f"{other} picture(s) in Windows metafile/other formats are not drawn.")
    if doc.objects:
        notes.append(f"{len(doc.objects)} embedded OLE object(s) — they appear as child items of this document.")
    for key, label in (("footnote", "Footnotes"), ("comment", "Comments")):
        if doc.stories[key]:
            out.append(f"<hr><h4>{label}</h4>" + "".join(f"<p>{H.escape(t)}</p>" for t in doc.stories[key]))
    return "".join(out), notes


def extract(data: bytes, opts) -> dict:
    from ..textutil import parse_iso, tidy
    doc = parse(data, getattr(opts, "max_text_chars", 5_000_000))
    meta = dict(doc.info)
    for k, key in (("creatim", "created"), ("revtim", "modified"), ("printim", "last_printed")):
        if doc.dates.get(k):
            meta[key] = doc.dates[k]
    if doc.pictures:
        meta["pictures"] = len(doc.pictures)
    if doc.objects:
        meta["embedded_objects"] = [o["class"] or "OLE object" for o in doc.objects][:100]
    if doc.links:
        meta["hyperlinks"] = list(dict.fromkeys(doc.links))[:200]
    meta["codepage"] = doc.codepage
    created = parse_iso(meta.get("created", "")) if meta.get("created") else None
    return result(tidy(to_text(doc)), "full", "Rich Text: full text, tables, headers/footers, footnotes, comments, "
                  "pictures and embedded objects extracted.", meta, doc_time=created)


def ole1_payload(data: bytes) -> Optional[tuple[str, bytes]]:
    """Unwrap an OLE1 ObjectHeader (RTF \\objdata): returns (class name, native data)."""
    import struct
    try:
        ver, fmt = struct.unpack_from("<II", data, 0)
        if fmt != 2:
            return None
        ln = struct.unpack_from("<I", data, 8)[0]
        cls = data[12:12 + ln].rstrip(b"\x00").decode("latin-1", "replace")
        p = 12 + ln
        ln = struct.unpack_from("<I", data, p)[0]
        p += 4 + ln          # topic
        ln = struct.unpack_from("<I", data, p)[0]
        p += 4 + ln          # item
        size = struct.unpack_from("<I", data, p)[0]
        native = data[p + 4:p + 4 + size]
        return cls, native
    except struct.error:
        return None


def package_payload(native: bytes) -> Optional[tuple[str, bytes]]:
    """OLE 'Package' object native data -> (file name, file bytes)."""
    import struct
    try:
        p = 2
        e = native.index(b"\x00", p)
        label = native[p:e].decode("latin-1", "replace")
        p = e + 1
        e = native.index(b"\x00", p)
        p = e + 1 + 4  # source path + 2 reserved words
        ln = struct.unpack_from("<I", native, p)[0]
        p += 4 + ln    # temp path
        size = struct.unpack_from("<I", native, p)[0]
        return label or "package.bin", native[p + 4:p + 4 + size]
    except (ValueError, struct.error):
        return None
