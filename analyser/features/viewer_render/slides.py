"""Presentation rendering: PPTX via python-pptx as positioned slide layouts (kind 'slides').

  {format, width, height (EMU), slides: [{index, title, hidden, layout, shapes: [Shape], notes}], notices[]}
  Shape = {type: text|picture|table|chart|shape|placeholder, x, y, w, h (fractions of slide), rot?, fill?, line?,
           paras?: [{level, align?, bullet?, runs: [{t, b?, i?, u?, sz? (fraction of slide width), c?}]}],
           src? (data URI), rows? [[text]], label?}
Font sizes are expressed as a fraction of the slide width so the UI can scale slides (cards and thumbnails) with
container units. Geometry, theme fonts, gradients, SmartArt and animations are approximated or omitted.
"""
from __future__ import annotations

import io

from .doc import _img_tag

DEFAULT_PT = 18.0
MAX_SHAPES = 400


def _rgb(colour) -> str | None:
    try:
        if colour is None or colour.type is None:
            return None
        rgb = colour.rgb
        return f"#{rgb}" if rgb is not None else None
    except Exception:  # noqa: BLE001
        return None


def _fill(shape) -> str | None:
    try:
        f = shape.fill
        if f.type == 1:  # MSO_FILL.SOLID
            return _rgb(f.fore_color)
    except Exception:  # noqa: BLE001
        pass
    return None


_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_ALGN = {"ctr": "center", "r": "right", "just": "justify", "dist": "justify", "l": "left"}


def _lvl_from(lst, lvl: int, acc: dict) -> None:
    if lst is None:
        return
    pp = lst.find(f"{_A}lvl{lvl + 1}pPr")
    if pp is None:
        return
    if "algn" not in acc and pp.get("algn"):
        acc["algn"] = _ALGN.get(pp.get("algn"))
    if "sz" not in acc:
        d = pp.find(f"{_A}defRPr")
        if d is not None and d.get("sz"):
            acc["sz"] = int(d.get("sz")) / 100.0
    if "bullet" not in acc:
        if pp.find(f"{_A}buNone") is not None:
            acc["bullet"] = False
        elif pp.find(f"{_A}buChar") is not None or pp.find(f"{_A}buAutoNum") is not None:
            acc["bullet"] = True


def _inherited(shape, slide, lvl: int) -> dict:
    """Paragraph defaults a placeholder inherits: own lstStyle -> layout placeholder -> master placeholder ->
    master text styles."""
    acc: dict = {}
    try:
        _lvl_from(shape._element.find(f".//{_P}txBody/{_A}lstStyle"), lvl, acc)
        if not getattr(shape, "is_placeholder", False):
            return acc
        pf = shape.placeholder_format
        layout = slide.slide_layout
        lp = layout.placeholders.get(idx=pf.idx)
        if lp is not None:
            _lvl_from(lp._element.find(f".//{_P}txBody/{_A}lstStyle"), lvl, acc)
        master = layout.slide_master
        pt = str(pf.type)
        kind = "title" if "TITLE" in pt and "SUB" not in pt else ("body" if any(
            k in pt for k in ("BODY", "SUBTITLE", "OBJECT")) else "other")
        for mp in master.placeholders:
            mpt = str(mp.placeholder_format.type)
            if (kind == "title" and "TITLE" in mpt) or (kind == "body" and "BODY" in mpt):
                _lvl_from(mp._element.find(f".//{_P}txBody/{_A}lstStyle"), lvl, acc)
                break
        tx = master._element.find(f"{_P}txStyles")
        if tx is not None:
            _lvl_from(tx.find(f"{_P}{kind}Style"), lvl, acc)
    except Exception:  # noqa: BLE001
        pass
    return acc


def _paras(tf, sw: int, default_pt: float, shape=None, slide=None) -> list[dict]:
    out = []
    for p in tf.paragraphs:
        inh = _inherited(shape, slide, p.level) if shape is not None and slide is not None else {}
        runs = []
        for r in p.runs:
            if not r.text:
                continue
            f = r.font
            run = {"t": r.text}
            if f.bold or (f.bold is None and p.font.bold):
                run["b"] = 1
            if f.italic or (f.italic is None and p.font.italic):
                run["i"] = 1
            if f.underline:
                run["u"] = 1
            size = f.size or p.font.size
            if size:
                run["sz"] = round(size / sw, 5)
            c = None
            try:
                c = _rgb(f.color) if f.color and f.color.type is not None else None
            except Exception:  # noqa: BLE001
                c = None
            if c:
                run["c"] = c
            runs.append(run)
        if not runs and not p.text:
            out.append({"level": p.level, "runs": []})
            continue
        if not runs:
            runs = [{"t": p.text}]
        para = {"level": p.level, "runs": runs}
        own_bu = p._p.find(f"{_A}pPr")
        bullet = inh.get("bullet")
        if own_bu is not None:
            if own_bu.find(f"{_A}buNone") is not None:
                bullet = False
            elif own_bu.find(f"{_A}buChar") is not None or own_bu.find(f"{_A}buAutoNum") is not None:
                bullet = True
        if bullet is not None:
            para["bullet"] = bullet
        if inh.get("sz"):
            para["dsz"] = round(inh["sz"] * 12700 / sw, 5)
        a = None
        if p.alignment is not None:
            a = str(p.alignment).split(".")[-1].split(" ")[0].lower()
            a = {"centre": "center", "distribute": "justify"}.get(a, a)
        else:
            a = inh.get("algn")
        if a in ("center", "right", "justify"):
            para["align"] = a
        out.append(para)
    return out


def _shape(shape, sw: int, sh: int, slide=None) -> list[dict]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    out: list[dict] = []
    try:
        x = shape.left or 0
        y = shape.top or 0
        w, h = shape.width or 0, shape.height or 0
    except Exception:  # noqa: BLE001
        x = y = w = h = 0
    base = {"x": round(x / sw, 5), "y": round(y / sh, 5), "w": round(w / sw, 5), "h": round(h / sh, 5)}
    try:
        if shape.rotation:
            base["rot"] = round(shape.rotation, 2)
    except Exception:  # noqa: BLE001
        pass
    st = shape.shape_type
    if st == MSO_SHAPE_TYPE.GROUP:
        try:
            # child coordinates are in the group's child space; map chOff/chExt onto off/ext
            xfrm = shape._element.grpSpPr.find(
                "{http://schemas.openxmlformats.org/drawingml/2006/main}xfrm")
            ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            off, ext = xfrm.find(ns + "off"), xfrm.find(ns + "ext")
            choff, chext = xfrm.find(ns + "chOff"), xfrm.find(ns + "chExt")
            ox2, oy2 = int(off.get("x")), int(off.get("y"))
            cx, cy = int(choff.get("x")), int(choff.get("y"))
            sx = int(ext.get("cx")) / max(1, int(chext.get("cx")))
            sy = int(ext.get("cy")) / max(1, int(chext.get("cy")))
        except Exception:  # noqa: BLE001
            ox2 = oy2 = cx = cy = 0
            sx = sy = 1.0
        for ch in shape.shapes:
            for item in _shape(ch, sw, sh, slide):
                # transform from child space to slide space
                item["x"] = round((ox2 + ((item["x"] * sw) - cx) * sx) / sw, 5)
                item["y"] = round((oy2 + ((item["y"] * sh) - cy) * sy) / sh, 5)
                item["w"] = round(item["w"] * sx, 5)
                item["h"] = round(item["h"] * sy, 5)
                out.append(item)
        return out
    if st == MSO_SHAPE_TYPE.PICTURE or getattr(shape, "image", None) is not None and st != MSO_SHAPE_TYPE.PLACEHOLDER:
        try:
            img = shape.image
            out.append({**base, "type": "picture", "src": _img_tag(img.content_type, img.blob),
                        "label": getattr(shape, "name", "")})
            return out
        except Exception:  # noqa: BLE001
            pass
    if getattr(shape, "has_table", False) and shape.has_table:
        rows = []
        for r in shape.table.rows:
            rows.append([c.text for c in r.cells])
        out.append({**base, "type": "table", "rows": rows, "first_row": bool(shape.table.first_row)})
        return out
    if getattr(shape, "has_chart", False) and shape.has_chart:
        title = ""
        try:
            ch = shape.chart
            if ch.has_title:
                title = ch.chart_title.text_frame.text
            series = [s.name for s in ch.plots[0].series] if len(ch.plots) else []
        except Exception:  # noqa: BLE001
            series = []
        out.append({**base, "type": "chart", "label": title, "series": series})
        return out
    if st == MSO_SHAPE_TYPE.PLACEHOLDER:
        try:
            if shape.placeholder_format.type is not None and "PICTURE" in str(shape.placeholder_format.type) and \
                    getattr(shape, "image", None) is not None:
                img = shape.image
                out.append({**base, "type": "picture", "src": _img_tag(img.content_type, img.blob)})
                return out
        except Exception:  # noqa: BLE001
            pass
    item = {**base, "type": "text" if getattr(shape, "has_text_frame", False) and shape.has_text_frame else "shape"}
    fill = _fill(shape)
    if fill:
        item["fill"] = fill
    try:
        ln = shape.line
        if ln.fill.type == 1:
            c = _rgb(ln.color)
            if c:
                item["line"] = c
    except Exception:  # noqa: BLE001
        pass
    if item["type"] == "text":
        paras = _paras(shape.text_frame, sw, DEFAULT_PT, shape, slide)
        if not any(p["runs"] for p in paras) and not fill and "line" not in item:
            return out
        item["paras"] = paras
        try:
            if shape.is_placeholder:
                pt = str(shape.placeholder_format.type)
                item["role"] = "title" if "TITLE" in pt and "SUB" not in pt else (
                    "subtitle" if "SUBTITLE" in pt else "body")
        except Exception:  # noqa: BLE001
            pass
        try:
            va = shape.text_frame.vertical_anchor
            if va is not None:
                item["valign"] = str(va).split(".")[-1].split(" ")[0].lower()
        except Exception:  # noqa: BLE001
            pass
    elif not fill and "line" not in item:
        return out
    out.append(item)
    return out


def render_pptx(data: bytes) -> dict:
    from pptx import Presentation
    from analyser.extract.formats.ooxml import normalise_pptx
    prs = Presentation(io.BytesIO(normalise_pptx(data)))
    sw, sh = prs.slide_width or 9144000, prs.slide_height or 6858000
    slides = []
    notices: list[str] = []
    charts = 0
    for i, s in enumerate(prs.slides):
        shapes: list[dict] = []
        for shp in s.shapes:
            shapes.extend(_shape(shp, sw, sh, s))
            if len(shapes) > MAX_SHAPES:
                break
        charts += sum(1 for x in shapes if x["type"] == "chart")
        title = ""
        try:
            if s.shapes.title is not None:
                title = s.shapes.title.text_frame.text
        except Exception:  # noqa: BLE001
            pass
        notes = ""
        try:
            if s.has_notes_slide:
                notes = s.notes_slide.notes_text_frame.text if s.notes_slide.notes_text_frame else ""
        except Exception:  # noqa: BLE001
            pass
        bg = None
        try:
            bf = s.background.fill
            if bf.type == 1:
                bg = _rgb(bf.fore_color)
        except Exception:  # noqa: BLE001
            pass
        hidden = s._element.get("show") == "0"
        slides.append({"index": i + 1, "title": title, "hidden": hidden, "layout": s.slide_layout.name,
                       "shapes": shapes, "notes": notes, "bg": bg})
    notices.append("Slides are re-drawn from their shapes: text, bullets, tables and pictures are placed as in the "
                   "original; theme fonts, gradients, SmartArt, animations and transitions are approximated or "
                   "omitted.")
    if charts:
        notices.append(f"{charts} chart(s) shown as placeholders.")
    if any(s["hidden"] for s in slides):
        notices.append(f"{sum(1 for s in slides if s['hidden'])} hidden slide(s) — marked “Hidden”.")
    return {"format": "pptx", "width": sw, "height": sh, "slides": slides, "notices": notices,
            "default_sz": round(DEFAULT_PT * 12700 / sw, 5)}
