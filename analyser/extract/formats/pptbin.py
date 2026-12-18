"""Legacy PowerPoint 97-2003 binary presentations ([MS-PPT]), own record parser over olefile.

  Current User -> UserEditAtom chain -> PersistDirectory (persist id -> stream offset)
  DocumentContainer -> DocumentAtom (slide size), SlideListWithText (slides / notes, text atoms per slide)
  SlideContainer -> PPDrawing (OfficeArt shapes: client anchor, text box, picture BLIP ref) -> positioned shapes
  NotesContainer -> notes text
Falls back to a flat scan of text atoms (grouped per slide container) when the persist structures are damaged.
"""
from __future__ import annotations

import base64
import struct
from typing import Optional

from .common import ole_meta, result

T_DOCUMENT, T_DOCATOM, T_SLIDE, T_SLIDEATOM, T_NOTES, T_SLWT, T_SPA = 0x03E8, 0x03E9, 0x03EE, 0x03EF, 0x03F0, 0x0FF0, 0x03F3
T_PPDRAWING, T_DRAWGROUP, T_TXHEADER, T_TXCHARS, T_TXBYTES, T_OUTLINEREF = 0x040C, 0x040B, 0x0F9F, 0x0FA0, 0x0FA8, 0x0F9E
T_USEREDIT, T_PERSISTDIR, T_SSINFO = 0x0FF5, 0x1772, 0x03F9
T_SPCONT, T_SPGR, T_FSP, T_FOPT, T_ANCHOR, T_CHILDANCHOR, T_CLIENTDATA, T_TEXTBOX = \
    0xF004, 0xF003, 0xF00A, 0xF00B, 0xF010, 0xF00F, 0xF011, 0xF00D
T_PLACEHOLDER, T_BSTORE, T_FBSE, T_DGG = 0x0BC3, 0xF001, 0xF007, 0xF000
EMU_PER_MU = 914400 / 576


def _hdr(d: bytes, p: int):
    vi, rt, ln = struct.unpack_from("<HHI", d, p)
    return vi & 0xF, vi >> 4, rt, ln


def children(d: bytes, start: int, end: int):
    p = start
    end = min(end, len(d))
    while p + 8 <= end:
        ver, inst, rt, ln = _hdr(d, p)
        body = p + 8
        nxt = body + ln
        if nxt > end:
            nxt = end
        yield ver, inst, rt, body, nxt
        p = nxt


def walk(d: bytes, start: int, end: int, depth: int = 0):
    for ver, inst, rt, body, nxt in children(d, start, end):
        yield ver, inst, rt, body, nxt, depth
        if ver == 0xF and depth < 32:
            yield from walk(d, body, nxt, depth + 1)


def _text_atom(d: bytes, rt: int, body: int, nxt: int) -> Optional[str]:
    if rt == T_TXCHARS:
        return d[body:nxt].decode("utf-16-le", "replace")
    if rt == T_TXBYTES:
        return d[body:nxt].decode("cp1252", "replace")
    if rt == 0x0FBA:   # CString (used by some writers for text inside textboxes)
        return None
    return None


def _clean(t: str) -> str:
    return t.replace("\r", "\n").replace("\x0b", "\n").replace("\x00", "").strip()


class Ppt:
    def __init__(self, ole):
        self.d = ole.openstream("PowerPoint Document").read()
        self.pictures = ole.openstream("Pictures").read() if ole.exists("Pictures") else b""
        self.persist: dict[int, int] = {}
        self.doc_off: Optional[int] = None
        self.width_mu, self.height_mu = 5760, 4320
        self.blips: list[Optional[tuple[str, bytes]]] = []
        self.flat = False
        cu = ole.openstream("Current User").read() if ole.exists("Current User") else b""
        try:
            self._persist(cu)
        except Exception:  # noqa: BLE001
            self.persist = {}
        if self.doc_off is None:
            self._find_document()

    # -------------------------------------------------------------- persist
    def _persist(self, cu: bytes):
        d = self.d
        off = struct.unpack_from("<I", cu, 16)[0] if len(cu) >= 20 else None
        edits = []
        seen = set()
        while off is not None and off not in seen and off + 8 <= len(d):
            seen.add(off)
            ver, inst, rt, ln = _hdr(d, off)
            if rt != T_USEREDIT:
                break
            b = off + 8
            last_edit, pdir, doc_ref = struct.unpack_from("<III", d, b + 8)
            edits.append((pdir, doc_ref))
            off = last_edit if last_edit else None
        doc_ref = edits[0][1] if edits else None
        for pdir, _ in reversed(edits):   # oldest first, newer overrides
            if pdir + 8 > len(d):
                continue
            ver, inst, rt, ln = _hdr(d, pdir)
            if rt != T_PERSISTDIR:
                continue
            p, end = pdir + 8, pdir + 8 + ln
            while p + 4 <= end:
                v = struct.unpack_from("<I", d, p)[0]
                pid, cnt = v & 0xFFFFF, v >> 20
                p += 4
                for k in range(cnt):
                    if p + 4 > end:
                        break
                    self.persist[pid + k] = struct.unpack_from("<I", d, p)[0]
                    p += 4
        if doc_ref is not None and doc_ref in self.persist:
            o = self.persist[doc_ref]
            if o + 8 <= len(d) and _hdr(d, o)[2] == T_DOCUMENT:
                self.doc_off = o

    def _find_document(self):
        for ver, inst, rt, body, nxt in children(self.d, 0, len(self.d)):
            if rt == T_DOCUMENT:
                self.doc_off = body - 8
        self.flat = True

    def _container_at(self, pid: int, want: int) -> Optional[tuple[int, int]]:
        o = self.persist.get(pid)
        if o is None or o + 8 > len(self.d):
            return None
        ver, inst, rt, ln = _hdr(self.d, o)
        if rt != want:
            return None
        return o + 8, min(len(self.d), o + 8 + ln)

    # -------------------------------------------------------------- pictures
    def _load_blips(self, body: int, end: int):
        d = self.d
        for ver, inst, rt, b, n, depth in walk(d, body, end):
            if rt == T_FBSE:
                img = None
                try:
                    size, cref, fodelay = struct.unpack_from("<III", d, b + 20)
                    cb_name = d[b + 33]
                    emb = b + 36 + cb_name
                    if n - emb > 8:
                        img = self._blip(d, emb)
                    elif self.pictures and fodelay != 0xFFFFFFFF:
                        img = self._blip(self.pictures, fodelay)
                except (struct.error, IndexError):
                    img = None
                self.blips.append(img)

    @staticmethod
    def _blip(buf: bytes, o: int) -> Optional[tuple[str, bytes]]:
        if o + 8 > len(buf):
            return None
        ver, inst, rt, ln = _hdr(buf, o)
        body = buf[o + 8:o + 8 + ln]
        if rt in (0xF01D, 0xF02A):   # JPEG
            skip = 17 if inst in (0x46A, 0x6E2) else 33
            return "image/jpeg", body[skip:]
        if rt == 0xF01E:
            return "image/png", body[17 if inst == 0x6E0 else 33:]
        if rt == 0xF01F:
            return "image/bmp", body[17 if inst == 0x7A8 else 33:]
        return None

    # -------------------------------------------------------------- slides
    def slides(self, max_slides: int = 2000) -> list[dict]:
        d = self.d
        out: list[dict] = []
        if self.doc_off is None:
            return out
        vi, inst, rt, ln = _hdr(d, self.doc_off)
        body, end = self.doc_off + 8, min(len(d), self.doc_off + 8 + ln)
        slide_lists: dict[int, list[dict]] = {0: [], 2: []}
        for ver, inst, rt, b, n in children(d, body, end):
            if rt == T_DOCATOM and n - b >= 8:
                self.width_mu, self.height_mu = struct.unpack_from("<ii", d, b)
            elif rt == T_SLWT and inst in (0, 2):
                cur = None
                for v2, i2, r2, b2, n2 in children(d, b, n):
                    if r2 == T_SPA and n2 - b2 >= 16:
                        pid, flags, ctexts, sid = struct.unpack_from("<IIiI", d, b2)
                        cur = {"pid": pid, "sid": sid, "texts": [], "types": []}
                        slide_lists[inst].append(cur)
                    elif cur is not None and r2 == T_TXHEADER and n2 - b2 >= 4:
                        cur["types"].append(struct.unpack_from("<I", d, b2)[0])
                    elif cur is not None and r2 in (T_TXCHARS, T_TXBYTES):
                        cur["texts"].append(_text_atom(d, r2, b2, n2) or "")
            elif rt == T_DRAWGROUP:
                self._load_blips(b, n)
        notes_by = {}
        for nt in slide_lists[2]:
            notes_by[nt["sid"]] = nt
            notes_by.setdefault(nt["pid"], nt)
        if self.flat or not slide_lists[0]:
            return self._flat_slides()
        for idx, sl in enumerate(slide_lists[0][:max_slides], 1):
            slide = {"index": idx, "title": "", "hidden": False, "layout": "", "shapes": [], "notes": "", "bg": None,
                     "texts": []}
            types = sl["types"]
            for k, t in enumerate(sl["texts"]):
                tt = types[k] if k < len(types) else 1
                if tt in (0, 6) and not slide["title"]:
                    slide["title"] = _clean(t)
            rng = self._container_at(sl["pid"], T_SLIDE)
            notes_ref = None
            used_outline = set()
            if rng:
                for ver, inst, rt, b, n in children(d, *rng):
                    if rt == T_SLIDEATOM and n - b >= 20:
                        notes_ref = struct.unpack_from("<I", d, b + 16)[0]
                    elif rt == T_SSINFO and n - b >= 16:
                        flags = struct.unpack_from("<H", d, b + 14)[0]
                        slide["hidden"] = bool(flags & 0x0004)
                    elif rt == T_PPDRAWING:
                        self._shapes(b, n, slide, sl, used_outline)
            # SLWT texts that are not referenced from a shape (older writers): add as flowing text
            for k, t in enumerate(sl["texts"]):
                if k in used_outline or not _clean(t):
                    continue
                tt = types[k] if k < len(types) else 1
                slide["texts"].append(_clean(t))
                slide["shapes"].append(_text_shape(t, tt, None, self.width_mu, self.height_mu,
                                                   len(slide["shapes"])))
            if notes_ref:
                nt = notes_by.get(notes_ref)
                ntext = []
                if nt:
                    ntext.extend(_clean(t) for t in nt["texts"] if _clean(t))
                    nr = self._container_at(nt["pid"], T_NOTES)
                    if nr:
                        for ver, inst, rt, b, n, depth in walk(d, *nr):
                            t = _text_atom(d, rt, b, n)
                            if t and _clean(t) and _clean(t) not in ntext:
                                ntext.append(_clean(t))
                slide["notes"] = "\n".join(ntext)
            out.append(slide)
        return out

    def _shapes(self, body: int, end: int, slide: dict, sl: dict, used_outline: set):
        d = self.d
        for ver, inst, rt, b, n, depth in walk(d, body, end):
            if rt != T_SPCONT:
                continue
            anchor = None
            text = None
            ttype = 4
            pic = None
            placeholder = None
            for v2, i2, r2, b2, n2 in children(d, b, n):
                if r2 == T_ANCHOR:
                    if n2 - b2 >= 16:
                        top, left, right, bottom = struct.unpack_from("<iiii", d, b2)
                    elif n2 - b2 >= 8:
                        top, left, right, bottom = struct.unpack_from("<hhhh", d, b2)
                    else:
                        continue
                    anchor = (left, top, right, bottom)
                elif r2 == T_FOPT:
                    nprops = i2
                    for k in range(nprops):
                        p = b2 + k * 6
                        if p + 6 > n2:
                            break
                        opid, val = struct.unpack_from("<HI", d, p)
                        if (opid & 0x3FFF) == 0x0104 and opid & 0x4000:   # pib (BLIP index, 1-based)
                            pic = val
                elif r2 == T_CLIENTDATA:
                    for v3, i3, r3, b3, n3 in children(d, b2, n2):
                        if r3 == T_PLACEHOLDER and n3 - b3 >= 5:
                            placeholder = d[b3 + 4]
                elif r2 == T_TEXTBOX:
                    parts = []
                    for v3, i3, r3, b3, n3 in children(d, b2, n2):
                        if r3 == T_TXHEADER and n3 - b3 >= 4:
                            ttype = struct.unpack_from("<I", d, b3)[0]
                        elif r3 in (T_TXCHARS, T_TXBYTES):
                            parts.append(_text_atom(d, r3, b3, n3) or "")
                        elif r3 == T_OUTLINEREF and n3 - b3 >= 4:
                            k = struct.unpack_from("<I", d, b3)[0]
                            if 0 <= k < len(sl["texts"]):
                                parts.append(sl["texts"][k])
                                used_outline.add(k)
                                if k < len(sl["types"]):
                                    ttype = sl["types"][k]
                    text = "".join(parts)
            if text is not None and _clean(text):
                slide["texts"].append(_clean(text))
                if ttype in (0, 6) and not slide["title"]:
                    slide["title"] = _clean(text)
                slide["shapes"].append(_text_shape(text, ttype, anchor, self.width_mu, self.height_mu,
                                                   len(slide["shapes"])))
            elif pic and anchor and 0 < pic <= len(self.blips) and self.blips[pic - 1]:
                ct, data = self.blips[pic - 1]
                if len(data) <= 8 * 1024 * 1024:
                    slide["shapes"].append({"type": "picture", **_frac(anchor, self.width_mu, self.height_mu),
                                            "src": f"data:{ct};base64,{base64.b64encode(data).decode()}"})

    def _flat_slides(self) -> list[dict]:
        """Damaged/unusual files: every SlideContainer in stream order with all its text atoms."""
        d = self.d
        out = []
        for ver, inst, rt, b, n, depth in walk(d, 0, len(d)):
            if rt == T_SLIDE:
                texts = []
                for v2, i2, r2, b2, n2, dp in walk(d, b, n):
                    t = _text_atom(d, r2, b2, n2)
                    if t and _clean(t):
                        texts.append(_clean(t))
                s = {"index": len(out) + 1, "title": texts[0] if texts else "", "hidden": False, "layout": "",
                     "shapes": [], "notes": "", "bg": None, "texts": texts}
                for k, t in enumerate(texts):
                    s["shapes"].append(_text_shape(t, 0 if k == 0 else 1, None, self.width_mu, self.height_mu, k))
                out.append(s)
        if not out:   # no slide containers at all: one pseudo slide with every text atom
            texts = [_clean(t) for ver, inst, rt, b, n, dp in walk(d, 0, len(d))
                     for t in [_text_atom(d, rt, b, n)] if t and _clean(t)]
            if texts:
                out.append({"index": 1, "title": "", "hidden": False, "layout": "", "notes": "", "bg": None,
                            "texts": texts, "shapes": [_text_shape("\n".join(texts), 1, None, self.width_mu,
                                                                   self.height_mu, 1)]})
        return out


def _frac(anchor, w, h) -> dict:
    left, top, right, bottom = anchor
    w = w or 5760
    h = h or 4320
    return {"x": round(max(0, left) / w, 4), "y": round(max(0, top) / h, 4),
            "w": round(max(0.01, (right - left) / w), 4), "h": round(max(0.01, (bottom - top) / h), 4)}


def _text_shape(text: str, ttype: int, anchor, w_mu: int, h_mu: int, order: int) -> dict:
    title = ttype in (0, 6)
    pt = 32 if title else (12 if ttype == 2 else 20)
    width_pt = (w_mu or 5760) / 8.0
    sz = round(pt / width_pt, 5)
    if anchor:
        geo = _frac(anchor, w_mu, h_mu)
    else:   # no anchor (outline text of old files): stack below the title
        geo = {"x": 0.06, "y": 0.05 if title else min(0.9, 0.25 + 0.12 * max(0, order - 1)), "w": 0.88,
               "h": 0.15 if title else 0.6}
    paras = []
    for line in text.replace("\x0b", "\n").replace("\r", "\n").split("\n"):
        level = 0
        while line.startswith("\t"):
            level += 1
            line = line[1:]
        runs = [{"t": line, "sz": sz}]
        if title:
            runs[0]["b"] = True
        paras.append({"level": level, "align": "center" if ttype == 6 else None,
                      "bullet": ttype in (1, 5, 7, 8) and bool(line.strip()), "runs": runs})
    return {"type": "text", **geo, "paras": paras}


def parse(ole) -> tuple[list[dict], int, int]:
    p = Ppt(ole)
    slides = p.slides()
    return slides, int(p.width_mu * EMU_PER_MU), int(p.height_mu * EMU_PER_MU)


def extract_ppt(ole, opts) -> dict:
    meta, created = ole_meta(ole)
    slides, _w, _h = parse(ole)
    parts = []
    for s in slides:
        parts.append(f"--- Slide {s['index']} ---")
        parts.extend(s["texts"])
        if s["notes"]:
            parts.append("[Notes]\n" + s["notes"])
    meta["slides"] = len(slides)
    hidden = sum(1 for s in slides if s["hidden"])
    if hidden:
        meta["hidden_slides"] = hidden
    text = "\n".join(parts)
    return result(text[: getattr(opts, "max_text_chars", 5_000_000)], "full",
                  "PowerPoint binary presentation: slide text, titles and speaker notes extracted.", meta,
                  doc_time=created)


def render_ppt(ole) -> dict:
    slides, w, h = parse(ole)
    for s in slides:
        s.pop("texts", None)
    notices = ["Slides re-drawn from the binary PowerPoint records: text boxes and pictures are placed as in the "
               "original; fonts, colours, master graphics and charts are approximated or omitted."]
    if any(s["hidden"] for s in slides):
        notices.append(f"{sum(1 for s in slides if s['hidden'])} hidden slide(s) — marked “Hidden”.")
    return {"format": "ppt", "width": w, "height": h, "slides": slides, "notices": notices,
            "default_sz": round(18.0 * 12700 / max(1, w), 5)}
