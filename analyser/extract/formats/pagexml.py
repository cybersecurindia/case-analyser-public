"""Page-description XML packages rendered as positioned pages (viewer kind 'slides'):

* XPS / OpenXPS (.xps/.oxps): FixedDocumentSequence -> FixedDocument -> FixedPage; Glyphs (OriginX/OriginY,
  FontRenderingEmSize, UnicodeString) with nested Canvas RenderTransforms -> text lines and positioned text runs;
  ImageBrush paths -> pictures.
* Visio 2013+ (.vsdx/.vsdm/.vstx/.vssx): visio/pages/pageN.xml shapes (PinX/PinY/Width/Height/LocPin, groups),
  shape text and shape data (Property section) -> positioned text boxes per page.
"""
from __future__ import annotations

import base64
import io
import posixpath
import re
import zipfile
from typing import Optional

from .common import local, result, safe_xml


def _zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(data))


def _resolve(base: str, href: str) -> str:
    href = href.split("#")[0]
    if href.startswith("/"):
        return href.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), href))


# ================================================================== XPS
def _matrix(s: Optional[str]):
    if not s:
        return (1, 0, 0, 1, 0, 0)
    try:
        v = [float(x) for x in s.replace(" ", ",").split(",") if x]
        return tuple(v[:6]) if len(v) >= 6 else (1, 0, 0, 1, 0, 0)
    except ValueError:
        return (1, 0, 0, 1, 0, 0)


def _mul(a, b):
    # apply a then b (row-vector convention as XAML: x' = x*m11 + y*m21 + ox)
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def _pt(m, x, y):
    return x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]


def xps_pages(z: zipfile.ZipFile) -> list[str]:
    names = z.namelist()
    nset = set(names)
    pages: list[str] = []
    seqs = [n for n in names if n.lower().endswith(".fdseq")]
    for sq in seqs[:1]:
        try:
            root = safe_xml(z.read(sq))
        except Exception:  # noqa: BLE001
            continue
        for dr in root.iter():
            if local(dr.tag) == "DocumentReference" and dr.get("Source"):
                fd = _resolve(sq, dr.get("Source"))
                if fd not in nset:
                    continue
                try:
                    froot = safe_xml(z.read(fd))
                except Exception:  # noqa: BLE001
                    continue
                for pc in froot.iter():
                    if local(pc.tag) == "PageContent" and pc.get("Source"):
                        p = _resolve(fd, pc.get("Source"))
                        if p in nset:
                            pages.append(p)
    if not pages:
        pages = sorted((n for n in names if n.lower().endswith(".fpage")),
                       key=lambda s: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s)])
    return pages


def _glyph_text(s: str) -> str:
    return s[2:] if s.startswith("{}") else s


def xps_page(z: zipfile.ZipFile, name: str, want_images: bool = True) -> dict:
    root = safe_xml(z.read(name))
    W = float(root.get("Width") or 816)
    Hh = float(root.get("Height") or 1056)
    runs: list[dict] = []
    pics: list[dict] = []

    def walk(el, m, depth=0):
        for ch in el:
            t = local(ch.tag)
            if t in ("Canvas.RenderTransform", "Path.RenderTransform", "Glyphs.RenderTransform"):
                continue
            mm = m
            rt = ch.get("RenderTransform")
            if rt is None:
                for sub in ch:
                    if local(sub.tag).endswith(".RenderTransform"):
                        for mt in sub:
                            if local(mt.tag) == "MatrixTransform":
                                rt = mt.get("Matrix")
            if rt and not rt.startswith("{"):
                mm = _mul(_matrix(rt), m)
            if t == "Glyphs":
                s = _glyph_text(ch.get("UnicodeString") or "")
                if s.strip():
                    x, y = float(ch.get("OriginX") or 0), float(ch.get("OriginY") or 0)
                    size = float(ch.get("FontRenderingEmSize") or 12)
                    X, Y = _pt(mm, x, y)
                    scale = (abs(mm[3]) or 1)
                    runs.append({"t": s, "x": X, "y": Y, "size": size * scale,
                                 "bold": "Bold" in (ch.get("StyleSimulations") or "")})
            elif t == "Path" and want_images:
                ib = None
                for x in ch.iter():
                    if local(x.tag) == "ImageBrush":
                        ib = x
                        break
                if ib is not None and ib.get("ImageSource") and len(pics) < 100:
                    vp = [float(v) for v in re.split(r"[ ,]+", ib.get("Viewport") or "0,0,0,0") if v][:4]
                    src = _resolve(name, ib.get("ImageSource"))
                    if len(vp) == 4 and src in z.namelist():
                        x0, y0 = _pt(mm, vp[0], vp[1])
                        x1, y1 = _pt(mm, vp[0] + vp[2], vp[1] + vp[3])
                        b = z.read(src)
                        ct = "image/jpeg" if b[:3] == b"\xff\xd8\xff" else "image/png" if b[:4] == b"\x89PNG" else None
                        if ct and len(b) < 8 * 1024 * 1024:
                            pics.append({"x": min(x0, x1), "y": min(y0, y1), "w": abs(x1 - x0), "h": abs(y1 - y0),
                                         "src": f"data:{ct};base64,{base64.b64encode(b).decode()}"})
            if depth < 64:
                walk(ch, mm, depth + 1)

    walk(root, (1, 0, 0, 1, 0, 0))
    return {"w": W, "h": Hh, "runs": runs, "pics": pics}


def _lines(runs: list[dict]) -> list[str]:
    rows: list[list[dict]] = []
    for r in sorted(runs, key=lambda r: (round(r["y"]), r["x"])):
        if rows and abs(rows[-1][0]["y"] - r["y"]) <= max(2.0, 0.3 * r["size"]):
            rows[-1].append(r)
        else:
            rows.append([r])
    out = []
    for row in rows:
        row.sort(key=lambda r: r["x"])
        line = ""
        last_end = None
        for r in row:
            if last_end is not None and r["x"] - last_end > r["size"] * 0.25 and not line.endswith(" "):
                line += " "
            line += r["t"]
            last_end = r["x"] + len(r["t"]) * r["size"] * 0.5
        out.append(line)
    return out


def extract_xps(data: bytes, opts) -> dict:
    z = _zip(data)
    pages = xps_pages(z)
    parts = []
    meta: dict = {"pages": len(pages)}
    for i, p in enumerate(pages, 1):
        try:
            pg = xps_page(z, p, want_images=False)
        except Exception:  # noqa: BLE001
            continue
        if len(pages) > 1:
            parts.append(f"--- Page {i} ---")
        parts.extend(_lines(pg["runs"]))
    try:
        from .common import strip_tags
        cp = next((n for n in z.namelist() if n.lower().endswith("core.xml") or n.endswith(".psmdcp")), None)
        if cp:
            root = safe_xml(z.read(cp))
            for el in root:
                k = local(el.tag)
                if (el.text or "").strip() and k in ("title", "creator", "subject", "created", "modified",
                                                     "lastModifiedBy", "description", "keywords"):
                    meta[{"creator": "author", "lastModifiedBy": "last_modified_by"}.get(k, k)] = el.text.strip()
    except Exception:  # noqa: BLE001
        pass
    text = "\n".join(parts)
    lvl = "full" if text.strip() else "partial"
    note = ("XPS document: page text reconstructed from positioned glyph runs." if text.strip() else
            "XPS document without Unicode glyph strings (outline fonts / images only): no text layer.")
    return result(text[: getattr(opts, "max_text_chars", 5_000_000)], lvl, note, meta)


def render_xps(data: bytes, max_pages: int = 300) -> dict:
    z = _zip(data)
    pages = xps_pages(z)
    slides = []
    W = Hh = None
    for i, p in enumerate(pages[:max_pages], 1):
        pg = xps_page(z, p)
        W, Hh = W or pg["w"], Hh or pg["h"]
        shapes = []
        for pic in pg["pics"]:
            shapes.append({"type": "picture", "x": round(pic["x"] / pg["w"], 4), "y": round(pic["y"] / pg["h"], 4),
                           "w": round(pic["w"] / pg["w"], 4), "h": round(pic["h"] / pg["h"], 4), "src": pic["src"]})
        for r in pg["runs"][:4000]:
            sz = r["size"]
            shapes.append({"type": "text", "x": round(r["x"] / pg["w"], 4),
                           "y": round(max(0, r["y"] - sz * 0.85) / pg["h"], 4),
                           "w": round(min(1.0, len(r["t"]) * sz * 0.55 / pg["w"] + 0.01), 4),
                           "h": round(sz * 1.2 / pg["h"], 4),
                           "paras": [{"level": 0, "runs": [{"t": r["t"], "sz": round(sz / pg["w"], 5),
                                                            **({"b": 1} if r["bold"] else {})}]}]})
        slides.append({"index": i, "title": "", "hidden": False, "layout": "page", "shapes": shapes, "notes": "",
                       "bg": "#FFFFFF"})
    W, Hh = W or 816, Hh or 1056
    return {"format": "xps", "width": int(W * 9525), "height": int(Hh * 9525), "slides": slides,
            "default_sz": round(12 / W, 5),
            "notices": ["XPS pages re-drawn from their glyph runs and images at their original positions; vector "
                        "graphics and fonts are approximated."]}


# ================================================================== VSDX
def _cells(shape) -> dict:
    d = {}
    for c in shape:
        if local(c.tag) == "Cell" and c.get("N"):
            try:
                d[c.get("N")] = float(c.get("V"))
            except (TypeError, ValueError):
                pass
    return d


def _shape_text(shape) -> str:
    for c in shape:
        if local(c.tag) == "Text":
            return re.sub(r"[ \t]+", " ", "".join(c.itertext())).strip()
    return ""


def _shape_data(shape) -> list[str]:
    out = []
    for sec in shape:
        if local(sec.tag) == "Section" and sec.get("N") == "Property":
            for row in sec:
                lab = val = None
                for c in row:
                    if c.get("N") == "Label":
                        lab = c.get("V")
                    elif c.get("N") == "Value":
                        val = c.get("V")
                if val:
                    out.append(f"{lab or row.get('N') or 'Data'}: {val}")
    return out


class Vsdx:
    def __init__(self, data: bytes):
        self.z = _zip(data)
        self.names = set(self.z.namelist())
        self.pages: list[tuple[str, str, float, float]] = []   # (name, path, w_in, h_in)
        pages_xml = "visio/pages/pages.xml"
        rels = "visio/pages/_rels/pages.xml.rels"
        relmap = {}
        if rels in self.names:
            for r in safe_xml(self.z.read(rels)):
                relmap[r.get("Id")] = _resolve(pages_xml, r.get("Target") or "")
        if pages_xml in self.names:
            for p in safe_xml(self.z.read(pages_xml)):
                if local(p.tag) != "Page":
                    continue
                if p.get("Background") == "1":
                    continue
                rid = None
                w, h = 8.5, 11.0
                for ch in p:
                    if local(ch.tag) == "Rel":
                        rid = next((v for k, v in ch.attrib.items() if k.endswith("}id")), None)
                    elif local(ch.tag) == "PageSheet":
                        cc = _cells(ch)
                        w, h = cc.get("PageWidth", w), cc.get("PageHeight", h)
                path = relmap.get(rid)
                if path and path in self.names:
                    self.pages.append((p.get("NameU") or p.get("Name") or path, path, w, h))
        if not self.pages:
            for n in sorted(x for x in self.names if re.fullmatch(r"visio/pages/page\d+\.xml", x)):
                self.pages.append((n.rsplit("/", 1)[-1], n, 8.5, 11.0))
        self.masters_text: dict[str, str] = {}

    def shapes(self, path: str, W: float, H: float) -> tuple[list[dict], list[str]]:
        root = safe_xml(self.z.read(path))
        out: list[dict] = []
        texts: list[str] = []

        def walk(container, ox: float, oy: float, depth=0):
            for sh in container:
                if local(sh.tag) != "Shape":
                    continue
                c = _cells(sh)
                w, h = c.get("Width", 0.0), c.get("Height", 0.0)
                px, py = c.get("PinX", 0.0), c.get("PinY", 0.0)
                lx, ly = c.get("LocPinX", w / 2), c.get("LocPinY", h / 2)
                left, bottom = ox + px - lx, oy + py - ly
                t = _shape_text(sh)
                data = _shape_data(sh)
                if t:
                    texts.append(t)
                texts.extend(data)
                if t and w and h:
                    out.append({"type": "text", "x": round(max(0, left) / W, 4),
                                "y": round(max(0, H - (bottom + h)) / H, 4),
                                "w": round(max(0.01, w / W), 4), "h": round(max(0.01, h / H), 4),
                                "line": "#555555",
                                "paras": [{"level": 0, "align": "center",
                                           "runs": [{"t": ln, "sz": round(11 / (W * 72), 5)}]}
                                          for ln in t.split("\n")]})
                elif w and h and depth == 0 and not t and len(out) < 2000:
                    out.append({"type": "shape", "x": round(max(0, left) / W, 4),
                                "y": round(max(0, H - (bottom + h)) / H, 4),
                                "w": round(max(0.005, w / W), 4), "h": round(max(0.005, h / H), 4),
                                "line": "#999999"})
                for sub in sh:
                    if local(sub.tag) == "Shapes" and depth < 32:
                        walk(sub, left, bottom, depth + 1)

        for el in root:
            if local(el.tag) == "Shapes":
                walk(el, 0.0, 0.0)
        return out, texts


def extract_vsdx(data: bytes, opts) -> dict:
    v = Vsdx(data)
    parts = []
    for i, (name, path, w, h) in enumerate(v.pages, 1):
        parts.append(f"--- Page {i}: {name} ---")
        try:
            _s, texts = v.shapes(path, w, h)
            parts.extend(texts)
        except Exception:  # noqa: BLE001
            continue
    meta: dict = {"pages": len(v.pages), "page_names": [p[0] for p in v.pages][:100]}
    try:
        from .common import strip_tags  # noqa: F401
        if "docProps/core.xml" in v.names:
            for el in safe_xml(v.z.read("docProps/core.xml")):
                k = local(el.tag)
                if (el.text or "").strip() and k in ("title", "creator", "subject", "created", "modified",
                                                     "lastModifiedBy", "description"):
                    meta[{"creator": "author", "lastModifiedBy": "last_modified_by"}.get(k, k)] = el.text.strip()
    except Exception:  # noqa: BLE001
        pass
    if any(n.endswith("vbaProject.bin") for n in v.names):
        meta["macros"] = True
        meta["contains_macros"] = True
    return result("\n".join(parts)[: getattr(opts, "max_text_chars", 5_000_000)], "full",
                  "Visio drawing: shape text and shape data of every page extracted.", meta)


def render_vsdx(data: bytes) -> dict:
    v = Vsdx(data)
    slides = []
    W0 = H0 = None
    for i, (name, path, w, h) in enumerate(v.pages, 1):
        shapes, _t = v.shapes(path, w, h)
        W0, H0 = W0 or w, H0 or h
        slides.append({"index": i, "title": name, "hidden": False, "layout": "page", "shapes": shapes, "notes": "",
                       "bg": "#FFFFFF"})
    W0, H0 = W0 or 11.0, H0 or 8.5
    return {"format": "vsdx", "width": int(W0 * 914400), "height": int(H0 * 914400), "slides": slides,
            "default_sz": round(11 / (W0 * 72), 5),
            "notices": ["Visio pages drawn as positioned shape outlines with their text; connectors, stencil "
                        "geometry, themes and colours are simplified."]}
