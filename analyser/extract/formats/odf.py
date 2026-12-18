"""OpenDocument (ODF 1.0-1.3): packaged (odt/ods/odp/odg/odf/odc/odm/oth + templates ott/ots/otp/otg) and flat XML
(fodt/fods/fodp/fodg), StarOffice/OOo 1.x XML (sxw/sxc/sxi/sxd), encrypted packages (Blowfish-CFB / AES-256-CBC,
decrypted with the case password list), text + metadata + notes/annotations/headers/footers.
"""
from __future__ import annotations

import base64
import hashlib
import io
import re
import zipfile
import zlib
from typing import Callable, Optional
from xml.etree import ElementTree as ET

from .common import local, result, safe_xml

NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
    "dc": "http://purl.org/dc/elements/1.1/",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
}


def q(ns: str, tag: str) -> str:
    return "{%s}%s" % (NS[ns], tag)


class OdfEncrypted(Exception):
    def __init__(self, algo: str):
        super().__init__(f"encrypted OpenDocument ({algo})")
        self.algo = algo


class Package:
    """Uniform access to packaged / flat / encrypted ODF."""

    def __init__(self, data: bytes, passwords: Optional[list] = None):
        self.flat = not data.startswith(b"PK")
        self.mimetype = ""
        self.decrypted = False
        self.encryption = None
        self._files: dict[str, bytes] = {}
        if self.flat:
            self.doc = data
            m = re.search(rb'office:mimetype="([^"]+)"', data[:8192])
            self.mimetype = m.group(1).decode() if m else ""
            self.names: set = set()
            return
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.names = set(self.z.namelist())
        try:
            self.mimetype = self.z.read("mimetype").decode("ascii", "replace").strip()
        except KeyError:
            self.mimetype = ""
        self._enc: dict[str, dict] = {}
        if "META-INF/manifest.xml" in self.names:
            self._manifest(self.z.read("META-INF/manifest.xml"))
        if self._enc:
            self.encryption = sorted({e["algo"] for e in self._enc.values()})[0]
            ok = False
            for pw in list(passwords or []):
                try:
                    self._files = {n: self._decrypt(n, pw) for n in self._enc
                                   if n in ("content.xml", "styles.xml", "meta.xml")}
                    ok = True
                    self.decrypted = True
                    self.password_index = (list(passwords or []).index(pw))
                    break
                except Exception:  # noqa: BLE001 - wrong password -> checksum / inflate failure
                    self._files = {}
            if not ok:
                raise OdfEncrypted(self.encryption)

    # ---------------------------------------------------------- encryption
    def _manifest(self, x: bytes):
        root = safe_xml(x)
        for fe in root.iter(q("manifest", "file-entry")):
            ed = fe.find(q("manifest", "encryption-data"))
            if ed is None:
                continue
            path = fe.get(q("manifest", "full-path"))
            alg = ed.find(q("manifest", "algorithm"))
            kd = ed.find(q("manifest", "key-derivation"))
            sk = ed.find(q("manifest", "start-key-generation"))
            if alg is None or kd is None:
                continue
            aname = alg.get(q("manifest", "algorithm-name")) or ""
            self._enc[path] = {
                "algo": "AES-256-CBC" if "aes256" in aname.lower() else ("Blowfish-CFB" if "blowfish" in aname.lower()
                                                                          else aname),
                "aname": aname,
                "iv": base64.b64decode(alg.get(q("manifest", "initialisation-vector")) or ""),
                "salt": base64.b64decode(kd.get(q("manifest", "salt")) or ""),
                "iter": int(kd.get(q("manifest", "iteration-count")) or "1024"),
                "klen": int(kd.get(q("manifest", "key-size")) or "16"),
                "kdf": kd.get(q("manifest", "key-derivation-name")) or "PBKDF2",
                "start": (sk.get(q("manifest", "start-key-generation-name")) if sk is not None else "SHA1"),
                "cks": base64.b64decode(ed.get(q("manifest", "checksum")) or ""),
                "cktype": ed.get(q("manifest", "checksum-type")) or "",
            }

    def _decrypt(self, name: str, pw: str) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers import Cipher, modes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        e = self._enc[name]
        start = hashlib.sha256 if "256" in (e["start"] or "") else hashlib.sha1
        seed = start(pw.encode("utf-8")).digest()
        key = PBKDF2HMAC(algorithm=hashes.SHA1(), length=e["klen"], salt=e["salt"], iterations=e["iter"]).derive(seed)
        raw = self.z.read(name)
        if e["algo"] == "AES-256-CBC":
            from cryptography.hazmat.primitives.ciphers import algorithms
            dec = Cipher(algorithms.AES(key), modes.CBC(e["iv"])).decryptor()
            plain = dec.update(raw) + dec.finalize()
            plain = plain[: len(plain) - plain[-1]] if plain and plain[-1] <= 16 else plain
        else:
            try:
                from cryptography.hazmat.decrepit.ciphers.algorithms import Blowfish
            except ImportError:  # older cryptography
                from cryptography.hazmat.primitives.ciphers.algorithms import Blowfish
            dec = Cipher(Blowfish(key), modes.CFB(e["iv"])).decryptor()
            plain = dec.update(raw) + dec.finalize()
        if e["cks"]:
            h = hashlib.sha256 if "256" in e["cktype"] else hashlib.sha1
            if h(plain[:1024]).digest() != e["cks"]:
                raise ValueError("wrong password")
        return zlib.decompress(plain, -15)

    # ---------------------------------------------------------- access
    def read(self, name: str) -> Optional[bytes]:
        if self.flat:
            return self.doc if name in ("content.xml", "styles.xml", "meta.xml") else None
        if name in self._files:
            return self._files[name]
        if name in self.names:
            if name in getattr(self, "_enc", {}):
                return None
            return self.z.read(name)
        return None

    def content(self) -> ET.Element:
        c = self.read("content.xml")
        if c is None:
            raise KeyError("content.xml")
        return safe_xml(_ooo1(c))

    def styles(self) -> Optional[ET.Element]:
        if self.flat:
            return None
        s = self.read("styles.xml")
        try:
            return safe_xml(_ooo1(s)) if s else None
        except ET.ParseError:
            return None

    def image(self, href: str, el: Optional[ET.Element] = None) -> Optional[tuple[str, bytes]]:
        if el is not None:
            bd = el.find(q("office", "binary-data"))
            if bd is not None and bd.text:
                try:
                    data = base64.b64decode(re.sub(r"\s+", "", bd.text))
                except ValueError:
                    return None
                return _sniff_img(data), data
        if not href or self.flat:
            return None
        href = href.lstrip("./")
        b = self.read(href)
        return (_sniff_img(b), b) if b else None


OOO1 = [(b"http://openoffice.org/2000/office", NS["office"]), (b"http://openoffice.org/2000/text", NS["text"]),
        (b"http://openoffice.org/2000/table", NS["table"]), (b"http://openoffice.org/2000/drawing", NS["draw"]),
        (b"http://openoffice.org/2000/presentation", NS["presentation"]),
        (b"http://openoffice.org/2000/style", NS["style"]), (b"http://openoffice.org/2000/meta", NS["meta"]),
        (b"http://www.w3.org/1999/XSL/Format", NS["fo"]), (b"http://www.w3.org/2000/svg", NS["svg"])]


def _ooo1(b: bytes) -> bytes:
    """StarOffice/OpenOffice.org 1.x XML (sxw/sxc/sxi/stw): map its namespaces onto ODF so one converter serves."""
    if b and b"http://openoffice.org/2000/" in b[:8192]:
        for a, t in OOO1:
            b = b.replace(a, t.encode())
    return b


def _sniff_img(b: bytes) -> str:
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if b[:2] == b"BM":
        return "image/bmp"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b"<svg" in b[:512]:
        return "image/svg+xml"
    return "application/octet-stream"


# ------------------------------------------------------------------ text
_PARA = {"p", "h", "span", "a", "list-item", "ruby", "ruby-base", "meta", "bookmark-ref", "reference-ref",
         "note-citation", "title", "desc", "number", "date", "time", "page-number", "sheet-name", "file-name",
         "author-name", "chapter", "sequence", "text-input", "drop-down", "variable-get", "user-field-get"}
_FIELDS = {"page-number", "page-count", "sheet-name", "date", "time", "file-name", "title", "chapter"}


def _text_walk(el: ET.Element, out: list, depth: int = 0, fields: bool = True, in_para: bool = False):
    tag = local(el.tag)
    if depth > 200:
        return
    if not fields and tag in _FIELDS:
        return
    in_para = in_para or tag in _PARA
    if el.text and in_para:
        out.append(el.text)
    for ch in el:
        t = local(ch.tag)
        if t == "s":
            out.append(" " * int(ch.get(q("text", "c"), "1") or 1))
        elif t == "tab":
            out.append("\t")
        elif t == "line-break":
            out.append("\n")
        elif t in ("binary-data", "annotation-end", "sequence-decls", "variable-decls", "forms", "tracked-changes"):
            pass
        elif t in ("annotation", "note"):
            buf: list = []
            _text_walk(ch, buf, depth + 1, fields)
            label = "Comment" if t == "annotation" else "Note"
            out.append(f" [{label}: " + " ".join("".join(buf).split()) + "] ")
        elif t in ("table-cell", "covered-table-cell"):
            buf = []
            _text_walk(ch, buf, depth + 1, fields)
            out.append(" ".join(x.strip() for x in "".join(buf).split("\n") if x.strip()) + "\t")
        else:
            _text_walk(ch, out, depth + 1, fields, in_para)
            if t in ("p", "h", "table-row", "page"):
                if t == "table-row" and out and out[-1].endswith("\t"):
                    out[-1] = out[-1][:-1]
                out.append("\n")
        if ch.tail and in_para:
            out.append(ch.tail)


def _meta(pkg: Package) -> tuple[dict, Optional[float]]:
    from ..textutil import iso, parse_iso
    meta: dict = {}
    created = None
    raw = pkg.read("meta.xml")
    if not raw:
        return meta, None
    try:
        root = safe_xml(raw)
    except ET.ParseError:
        return meta, None
    m = root.find(q("office", "meta"))
    if m is None:
        return meta, None
    for el in m:
        k = local(el.tag)
        v = (el.text or "").strip()
        if k == "title" and v:
            meta["title"] = v
        elif k == "initial-creator" and v:
            meta["author"] = v
        elif k == "creator" and v:
            meta["last_modified_by"] = v
        elif k == "creation-date" and v:
            created = parse_iso(v)
            meta["created"] = iso(created) if created else v
        elif k == "date" and v:
            t = parse_iso(v)
            meta["modified"] = iso(t) if t else v
        elif k in ("subject", "description", "keyword") and v:
            meta[{"keyword": "keywords"}.get(k, k)] = v
        elif k == "generator" and v:
            meta["application"] = v
        elif k == "editing-cycles" and v:
            meta["revision"] = v
        elif k == "editing-duration" and v:
            meta["editing_duration"] = v
        elif k == "print-date" and v:
            meta["last_printed"] = v
        elif k == "document-statistic":
            for a, key in (("page-count", "pages"), ("word-count", "words"), ("table-count", "tables"),
                           ("image-count", "images")):
                vv = el.get(q("meta", a))
                if vv and vv.isdigit():
                    meta[key] = int(vv)
        elif k == "user-defined" and v:
            meta.setdefault("custom", {})[el.get(q("meta", "name")) or "?"] = v
    return meta, created


def kind_of(mimetype: str) -> str:
    m = mimetype or ""
    if "spreadsheet" in m or "sun.xml.calc" in m:
        return "ods"
    if "presentation" in m or "sun.xml.impress" in m:
        return "odp"
    if "graphics" in m or "sun.xml.draw" in m:
        return "odg"
    return "odt"


def _child(el, name: str):
    if el is None:
        return None
    for c in el:
        if local(c.tag) == name:
            return c
    return None


HINT = {"odt": "odt", "fodt": "odt", "ods": "ods", "fods": "ods", "odp": "odp", "fodp": "odp", "odg": "odg",
        "fodg": "odg"}


def extract(data: bytes, opts, hint: str | None = None) -> dict:
    pw = list(getattr(opts, "passwords", []) or [])
    try:
        pkg = Package(data, pw)
    except OdfEncrypted as e:
        return result("", "detected", f"Password-protected OpenDocument ({e.algo}); none of the case passwords "
                      "worked.", {"encryption": e.algo}, status="encrypted",
                      status_detail=f"password-protected OpenDocument ({e.algo})")
    meta, created = _meta(pkg)
    if pkg.decrypted:
        meta["encryption"] = pkg.encryption
        meta["decrypted"] = True
    root = pkg.content()
    body = _child(root, "body")
    out: list = []
    kind = kind_of(pkg.mimetype) if pkg.mimetype else HINT.get(hint or "", "odt")
    if body is not None:
        if kind in ("odp", "odg"):
            pages = [x for x in body.iter() if local(x.tag) == "page"]
            meta["slides" if kind == "odp" else "pages"] = len(pages)
            for i, pg in enumerate(pages, 1):
                out.append(f"\n--- {'Slide' if kind == 'odp' else 'Page'} {i}"
                           f"{(': ' + pg.get(q('draw', 'name'))) if pg.get(q('draw', 'name')) and kind == 'odg' else ''} ---\n")
                notes = next((x for x in pg if local(x.tag) == "notes"), None)
                if notes is not None:
                    pg.remove(notes)
                _text_walk(pg, out)
                if notes is not None:
                    nb: list = []
                    _text_walk(notes, nb, fields=False)
                    nt = "".join(nb).strip()
                    if nt:
                        out.append("\n[Notes]\n" + nt + "\n")
        else:
            if kind == "ods":
                meta["sheets"] = [next((v for kk, v in t.attrib.items() if local(kk) == "name"), "")
                                  for t in body.iter() if local(t.tag) == "table"]
            _text_walk(body, out)
    # headers / footers from master pages
    hf: list = []
    st = pkg.styles() if not pkg.flat else root
    if st is not None:
        for tag in ("header", "footer", "header-left", "footer-left", "header-first", "footer-first"):
            for el in st.iter(q("style", tag)):
                b: list = []
                _text_walk(el, b, fields=False)
                t = "\n".join(x.strip() for x in "".join(b).split("\n") if x.strip() and x.strip("?() /:0,") != ""
                              and not re.fullmatch(r"(Page|Seite|Página|Pagina)?[\s/\d]*", x.strip()))
                if t and t not in hf:
                    hf.append(t)
    text = "".join(out)
    if not text.strip():      # formula / chart / image documents, empty templates: any element text
        text = _all_text(body if body is not None else root)
        if not text.strip() and pkg.styles() is not None:
            text = _all_text(pkg.styles())
        if not text.strip() and meta.get("title"):
            text = meta["title"]
    macros = basic_macros(pkg, root)
    if macros:
        meta["macros"] = True
        meta["contains_macros"] = True
        meta["basic_modules"] = [n for n, _ in macros][:200]
        text += "\n\n" + "\n\n".join(f"--- Basic module: {n} ---\n{src}" for n, src in macros)
    if not text.strip():
        names = []
        for src in ((pkg.styles(),) if not pkg.flat else (root,)):
            for el in (src.iter() if src is not None else []):
                for k, v in el.attrib.items():
                    if local(k) in ("display-name", "name") and local(el.tag) == "style" and v not in names:
                        names.append(v)
        text = "[No body text] Styles defined: " + ", ".join(names[:300]) if names else ""
        meta["empty_body"] = True
    events = [v for el in root.iter() for k, v in el.attrib.items()
              if local(k) == "href" and v.startswith("vnd.sun.star.script:")]
    if events:
        meta["macro_event_bindings"] = sorted(set(events))[:50]
        meta["contains_macros"] = True
    if hf:
        text += "\n\n[Headers/Footers]\n" + "\n".join(hf)
    from ..textutil import tidy
    lvl_note = {"odt": "OpenDocument text", "ods": "OpenDocument spreadsheet", "odp": "OpenDocument presentation",
                "odg": "OpenDocument drawing"}[kind]
    if pkg.flat:
        meta["flat_xml"] = True
    if any(n.lower().startswith("basic/") for n in pkg.names):
        meta["macros"] = True
        meta["contains_macros"] = True
    emb = sorted(n.rstrip("/") for n in pkg.names if re.match(r"Object \d+/?$", n.split("/")[0] + "/")
                 and n.count("/") <= 1)
    if emb:
        meta["embedded"] = sorted({n.split("/")[0] for n in emb})[:100]
    return result(tidy(text)[: getattr(opts, "max_text_chars", 5_000_000)], "full",
                  f"{lvl_note}: full text, notes, comments, headers/footers and metadata extracted.", meta,
                  doc_time=created)


def _all_text(el) -> str:
    out: list[str] = []

    def walk(e, depth=0):
        if local(e.tag) in ("binary-data", "font-face-decls", "font-decls") or depth > 200:
            return
        if e.text and e.text.strip():
            out.append(e.text.strip())
        for c in e:
            walk(c, depth + 1)
            if c.tail and c.tail.strip():
                out.append(c.tail.strip())
    walk(el)
    return "\n".join(out)


def basic_macros(pkg: Package, root) -> list[tuple[str, str]]:
    """LibreOffice/OpenOffice Basic modules: Basic/<lib>/<module>.xml (package) or office:scripts (flat XML)."""
    out: list[tuple[str, str]] = []
    if pkg.flat:
        for el in root.iter():
            if local(el.tag) == "module":
                name = next((v for k, v in el.attrib.items() if local(k) == "name"), "module")
                src = "".join(el.itertext()).strip()
                if src:
                    out.append((name, src))
        return out
    for n in sorted(pkg.names):
        if n.startswith("Basic/") and n.endswith(".xml") and not n.rsplit("/", 1)[-1].startswith("script-l"):
            b = pkg.read(n)
            if not b:
                continue
            try:
                el = safe_xml(b)
                src = "".join(el.itertext()).strip()
            except ET.ParseError:
                src = b.decode("utf-8", "replace")
            if src:
                out.append((n[6:-4], src))
    return out


# ------------------------------------------------------------------ presentation / drawing render
def _len_frac(v: Optional[str], total_cm: float) -> float:
    if not v:
        return 0.0
    m = re.match(r"(-?[\d.]+)\s*(cm|mm|in|pt|px|pc)?", v)
    if not m:
        return 0.0
    n = float(m.group(1))
    cm = n * {"cm": 1, "mm": 0.1, "in": 2.54, "pt": 2.54 / 72, "px": 2.54 / 96, "pc": 2.54 / 6, None: 1}[m.group(2)]
    return cm / total_cm if total_cm else 0.0


def _to_cm(v: Optional[str], default: float) -> float:
    f = _len_frac(v, 1.0)
    return f or default


def render_slides(data: bytes) -> dict:
    pkg = Package(data)
    root = pkg.content()
    st = pkg.styles() if not pkg.flat else root
    pw, ph = 28.0, 21.0
    if st is not None:
        for pl in st.iter(q("style", "page-layout-properties")):
            w, h = pl.get(q("fo", "page-width")), pl.get(q("fo", "page-height"))
            if w and h:
                pw, ph = _to_cm(w, pw), _to_cm(h, ph)
                break
    body = root.find(q("office", "body"))
    slides = []
    emu_w, emu_h = int(pw / 2.54 * 914400), int(ph / 2.54 * 914400)
    pt_w = pw / 2.54 * 72
    for i, pg in enumerate(body.iter(q("draw", "page")) if body is not None else [], 1):
        notes_el = pg.find(q("presentation", "notes"))
        shapes = []
        title = ""
        for fr in pg:
            if fr.tag == q("presentation", "notes"):
                continue
            geo = {"x": round(_len_frac(fr.get(q("svg", "x")), pw), 4), "y": round(_len_frac(fr.get(q("svg", "y")), ph), 4),
                   "w": round(max(0.01, _len_frac(fr.get(q("svg", "width")), pw)), 4),
                   "h": round(max(0.01, _len_frac(fr.get(q("svg", "height")), ph)), 4)}
            cls = fr.get(q("presentation", "class")) or ""
            img = fr.find(q("draw", "image"))
            if img is not None:
                im = pkg.image(img.get(q("xlink", "href")) or "", img)
                if im and im[0].startswith("image/") and im[0] != "image/svg+xml" and len(im[1]) < 8 * 1024 * 1024:
                    shapes.append({"type": "picture", **geo,
                                   "src": f"data:{im[0]};base64,{base64.b64encode(im[1]).decode()}"})
                    continue
            paras = []
            is_title = cls in ("title",)
            pt = 32 if is_title else 18
            for p in fr.iter():
                if p.tag in (q("text", "p"), q("text", "h")):
                    b: list = []
                    _text_walk(p, b)
                    t = "".join(b).strip()
                    lvl = 0
                    paras.append({"level": lvl, "bullet": cls in ("outline",) and bool(t),
                                  "runs": [{"t": t, "sz": round(pt / pt_w, 5), **({"b": 1} if is_title else {})}]})
            if any(r["runs"][0]["t"] for r in paras):
                if is_title and not title:
                    title = " ".join(r["runs"][0]["t"] for r in paras)
                shapes.append({"type": "text", **geo, "paras": paras})
            elif fr.tag == q("draw", "table") or fr.find(q("table", "table")) is not None:
                rows = []
                for r in fr.iter(q("table", "table-row")):
                    cells = []
                    for c in r:
                        b = []
                        _text_walk(c, b)
                        cells.append("".join(b).strip())
                    rows.append(cells)
                shapes.append({"type": "table", **geo, "rows": rows})
        notes = ""
        if notes_el is not None:
            nb: list = []
            for fr in notes_el:
                if fr.get(q("presentation", "class")) == "notes":
                    _text_walk(fr, nb, fields=False)
            notes = "".join(nb).strip()
        slides.append({"index": i, "title": title, "hidden": pg.get(q("presentation", "visibility")) == "hidden",
                       "layout": pg.get(q("draw", "name")) or "", "shapes": shapes, "notes": notes, "bg": None})
    kind = kind_of(pkg.mimetype)
    return {"format": ("fodp" if pkg.flat else "odp") if kind == "odp" else ("fodg" if pkg.flat else "odg"),
            "width": emu_w, "height": emu_h, "slides": slides, "default_sz": round(18.0 / pt_w, 5),
            "notices": ["OpenDocument pages re-drawn from their frames: text, tables and pictures are placed as in "
                        "the original; shapes, theme backgrounds and effects are approximated or omitted."]}


def content_root(data: bytes) -> ET.Element:
    """content.xml root for packaged or flat ODF (used by the viewer's ODT/ODS converters)."""
    return Package(data).content()


def package(data: bytes) -> Package:
    return Package(data)


ImageGetter = Callable[[str], Optional[bytes]]
