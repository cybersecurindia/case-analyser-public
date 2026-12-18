"""Spreadsheet rendering: XLSX/XLSM (openpyxl), XLS (xlrd), ODS (content.xml), CSV/TSV.

Workbook model (cached by the caller per item):
  Book = {format, sheets: [Sheet]}; each Sheet keeps a cell grid source and is paged by rows on request.
Payload (kind 'sheet'):
  {format, sheets: [{name, index, state, rows, cols, dims}], sheet: index, name, rows, cols, offset, limit,
   col_widths: [px], col_hidden: [bool], frozen: {rows, cols} | null, styles: [Style], merges: [{r1,c1,r2,c2}],
   data: [{r, h?, hidden?, c: [[col, display, type, style_idx, raw?, formula?]]}], truncated_cols, notes: []}
Rows/cols are 1-based like the application. Display strings apply the cell's number format (best effort); the raw
value is included when it differs from the display.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from xml.etree import ElementTree as ET

from .numfmt import format_value

MAX_COLS = 256
DEFAULT_WIDTH_PX = 64
FULL_LOAD_MAX = 40 * 1024 * 1024   # above this XLSX is opened read-only (no merges/styles/formulas)


def col_letter(n: int) -> str:
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _px_from_chars(w: float | None) -> int:
    if not w:
        return DEFAULT_WIDTH_PX
    return max(12, min(900, int(round(w * 7 + 5))))


def _raw(v):
    if v is None:
        return None
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, (int, float, bool, str)):
        return v
    return str(v)


class _Styles:
    def __init__(self):
        self.table: list[dict] = []
        self.idx: dict[tuple, int] = {}

    def add(self, st: dict) -> int:
        if not st:
            return -1
        key = tuple(sorted(st.items()))
        if key not in self.idx:
            self.idx[key] = len(self.table)
            self.table.append(st)
        return self.idx[key]


def _argb(c) -> str | None:
    try:
        if c is None or getattr(c, "type", None) != "rgb":
            return None
        v = c.rgb
        if not isinstance(v, str) or len(v) not in (6, 8):
            return None
        v = v[-6:]
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", v):
            return None
        return "#" + v.upper()
    except Exception:  # noqa: BLE001
        return None


# =========================================================== XLSX
class XlsxBook:
    format = "xlsx"

    def __init__(self, data: bytes):
        import openpyxl
        from analyser.extract.formats.ooxml import is_strict, strict_to_transitional
        self.notes_pre: list[str] = []
        if is_strict(data):
            data = strict_to_transitional(data)
            self.notes_pre.append("ISO/IEC 29500 Strict workbook: converted to Transitional namespaces for display.")
        self.read_only = len(data) > FULL_LOAD_MAX
        self.notes: list[str] = list(self.notes_pre)
        self.wb = openpyxl.load_workbook(io.BytesIO(data), read_only=self.read_only, data_only=True)
        self.wbf = None
        try:
            self.wbf = openpyxl.load_workbook(io.BytesIO(data), read_only=self.read_only, data_only=False)
        except Exception:  # noqa: BLE001
            self.notes.append("Formulas could not be read.")
        if self.read_only:
            self.notes.append("Large workbook opened in streaming mode: merged cells, column widths and cell "
                              "styles are not shown.")
        self._cache: dict[str, list] = {}

    def sheets(self) -> list[dict]:
        out = []
        for i, ws in enumerate(self.wb.worksheets):
            try:
                rows, cols = ws.max_row or 0, ws.max_column or 0
                if rows == 1 and cols == 1 and ws.cell(1, 1).value is None:
                    rows = cols = 0
            except Exception:  # noqa: BLE001
                rows = cols = 0
            out.append({"name": ws.title, "index": i, "state": getattr(ws, "sheet_state", "visible") or "visible",
                        "rows": rows, "cols": cols,
                        "dims": (f"A1:{col_letter(cols)}{rows}" if rows and cols else "")})
        charts = sum(len(getattr(ws, "_charts", []) or []) for ws in self.wb.worksheets) if not self.read_only else 0
        if charts:
            self.notes.append(f"{charts} chart(s) present — charts are not drawn in the rendered view.")
        return out

    def page(self, index: int, offset: int, limit: int) -> dict:
        ws = self.wb.worksheets[index]
        wsf = self.wbf.worksheets[index] if self.wbf is not None else None
        info = self.sheets()[index]
        nrows, ncols = info["rows"], min(info["cols"], MAX_COLS)
        styles = _Styles()
        r1, r2 = offset + 1, min(nrows, offset + limit)
        data = []
        if r2 >= r1 and ncols:
            frows = None
            if wsf is not None:
                frows = {}
                for row in wsf.iter_rows(min_row=r1, max_row=r2, max_col=ncols):
                    for cell in row:
                        v = getattr(cell, "value", None)
                        if isinstance(v, str) and v.startswith("="):
                            frows[(cell.row, cell.column)] = v
                        elif v is not None and type(v).__name__ in ("ArrayFormula", "DataTableFormula"):
                            frows[(cell.row, cell.column)] = str(getattr(v, "text", v))
            for row in ws.iter_rows(min_row=r1, max_row=r2, max_col=ncols):
                cells = []
                rnum = None
                for cell in row:
                    if not hasattr(cell, "column") or cell.column is None:
                        continue
                    rnum = cell.row
                    v = cell.value
                    f = frows.get((cell.row, cell.column)) if frows else None
                    st = {} if self.read_only else self._style(cell)
                    if v is None and not st and not f:
                        continue
                    fmt = getattr(cell, "number_format", None)
                    disp, t = format_value(v, fmt)
                    if v is None and f:
                        disp, t = f, "f"   # formula never calculated by an application: no cached value to show
                    s = styles.add(st)
                    ent = [cell.column, disp, t, s]
                    raw = _raw(v)
                    if f or (raw is not None and str(raw) != disp):
                        ent.append(raw)
                    if f:
                        ent.append(f)
                    cells.append(ent)
                if rnum is None:
                    continue
                rd = {"r": rnum, "c": cells}
                if not self.read_only:
                    dim = ws.row_dimensions.get(rnum) if hasattr(ws.row_dimensions, "get") else None
                    if dim is not None:
                        if dim.hidden:
                            rd["hidden"] = True
                        if dim.height:
                            rd["h"] = round(dim.height * 4 / 3)
                data.append(rd)
        widths, hidden = [], []
        for c in range(1, ncols + 1):
            if self.read_only:
                widths.append(DEFAULT_WIDTH_PX)
                hidden.append(False)
                continue
            d = ws.column_dimensions.get(col_letter(c)) if hasattr(ws.column_dimensions, "get") else None
            widths.append(_px_from_chars(d.width if d is not None and d.customWidth else None) if d is not None
                          else DEFAULT_WIDTH_PX)
            hidden.append(bool(d.hidden) if d is not None else False)
        # column dimension groups (min..max) apply to a range
        if not self.read_only:
            for d in ws.column_dimensions.values():
                lo, hi = (d.min or 0), (d.max or 0)
                if lo and hi and hi > lo:
                    for c in range(lo, min(hi, ncols) + 1):
                        if d.customWidth and d.width:
                            widths[c - 1] = _px_from_chars(d.width)
                        if d.hidden:
                            hidden[c - 1] = True
        merges = []
        if not self.read_only:
            for m in ws.merged_cells.ranges:
                if m.max_row >= r1 and m.min_row <= r2:
                    merges.append({"r1": m.min_row, "c1": m.min_col, "r2": m.max_row, "c2": m.max_col})
        frozen = None
        fp = None if self.read_only else ws.freeze_panes
        if fp:
            m = re.match(r"([A-Z]+)(\d+)", fp)
            if m:
                c = 0
                for ch in m.group(1):
                    c = c * 26 + ord(ch) - 64
                frozen = {"rows": int(m.group(2)) - 1, "cols": c - 1}
        return {"rows": nrows, "cols": ncols, "col_widths": widths, "col_hidden": hidden, "frozen": frozen,
                "styles": styles.table, "merges": merges, "data": data,
                "truncated_cols": max(0, info["cols"] - ncols),
                "gridlines": bool(getattr(getattr(ws, "sheet_view", None), "showGridLines", True)
                                  if not self.read_only else True)}

    @staticmethod
    def _style(cell) -> dict:
        st: dict = {}
        try:
            f = cell.font
            if f is not None:
                if f.b:
                    st["b"] = 1
                if f.i:
                    st["i"] = 1
                if f.u:
                    st["u"] = 1
                if f.strike:
                    st["x"] = 1
                col = _argb(f.color)
                if col and col not in ("#000000",):
                    st["fc"] = col
                if f.sz and abs(float(f.sz) - 11) > 0.5:
                    st["sz"] = float(f.sz)
            fill = cell.fill
            if fill is not None and getattr(fill, "fill_type", None) == "solid":
                col = _argb(fill.fgColor)
                if col and col != "#FFFFFF":
                    st["bg"] = col
            al = cell.alignment
            if al is not None:
                if al.horizontal in ("left", "center", "right", "justify", "centerContinuous"):
                    st["ha"] = "center" if al.horizontal == "centerContinuous" else al.horizontal
                if al.vertical in ("top", "center"):
                    st["va"] = al.vertical
                if al.wrap_text:
                    st["w"] = 1
            b = cell.border
            if b is not None:
                bd = "".join(k for k, side in (("t", b.top), ("r", b.right), ("b", b.bottom), ("l", b.left))
                             if side is not None and side.style)
                if bd:
                    st["bd"] = bd
        except Exception:  # noqa: BLE001
            pass
        return st


# =========================================================== XLS
class XlsBook:
    format = "xls"

    def __init__(self, data: bytes):
        import xlrd
        self.notes: list[str] = []
        try:
            self.bk = xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=False)
            self.fmt_ok = True
        except Exception:  # noqa: BLE001
            self.bk = xlrd.open_workbook(file_contents=data, on_demand=False)
            self.fmt_ok = False
            self.notes.append("Cell formatting could not be read; values only.")
        self.formulas: dict = {}
        try:
            import olefile
            from analyser.extract.formats.biff import workbook_formulas
            ole = olefile.OleFileIO(io.BytesIO(data))
            try:
                self.formulas = workbook_formulas(ole)[0]
            finally:
                ole.close()
        except Exception:  # noqa: BLE001
            self.formulas = {}
        if self.formulas:
            self.notes.append("Legacy XLS: formulas decoded by the built-in BIFF parser (cached values shown in the "
                              "grid; select a cell to see its formula).")
        else:
            self.notes.append("Legacy XLS: cached values shown.")

    def sheets(self) -> list[dict]:
        out = []
        for i in range(self.bk.nsheets):
            sh = self.bk.sheet_by_index(i)
            vis = getattr(sh, "visibility", 0)
            out.append({"name": sh.name, "index": i, "state": {0: "visible", 1: "hidden", 2: "veryHidden"}.get(vis,
                        "visible"), "rows": sh.nrows, "cols": sh.ncols,
                        "dims": f"A1:{col_letter(sh.ncols)}{sh.nrows}" if sh.nrows and sh.ncols else ""})
        return out

    def page(self, index: int, offset: int, limit: int) -> dict:
        import xlrd
        sh = self.bk.sheet_by_index(index)
        ncols = min(sh.ncols, MAX_COLS)
        styles = _Styles()
        data = []
        for r in range(offset, min(sh.nrows, offset + limit)):
            cells = []
            for c in range(ncols):
                cell = sh.cell(r, c)
                st, fmt = {}, None
                if self.fmt_ok:
                    try:
                        xf = self.bk.xf_list[cell.xf_index]
                        fmt = self.bk.format_map[xf.format_key].format_str
                        font = self.bk.font_list[xf.font_index]
                        if font.bold:
                            st["b"] = 1
                        if font.italic:
                            st["i"] = 1
                        if font.underline_type:
                            st["u"] = 1
                        rgb = self.bk.colour_map.get(font.colour_index)
                        if rgb and rgb != (0, 0, 0):
                            st["fc"] = "#%02X%02X%02X" % rgb
                        if xf.background.fill_pattern == 1:
                            rgb = self.bk.colour_map.get(xf.background.pattern_colour_index)
                            if rgb and rgb != (255, 255, 255):
                                st["bg"] = "#%02X%02X%02X" % rgb
                        ha = {1: "left", 2: "center", 3: "right", 5: "justify"}.get(xf.alignment.hor_align)
                        if ha:
                            st["ha"] = ha
                    except Exception:  # noqa: BLE001
                        pass
                ct = cell.ctype
                if ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) and not st:
                    continue
                v = cell.value
                if ct == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, self.bk.datemode)
                    except Exception:  # noqa: BLE001
                        pass
                elif ct == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif ct == xlrd.XL_CELL_ERROR:
                    v = xlrd.error_text_from_code.get(v, "#ERR")
                elif ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    v = None
                disp, t = format_value(v, fmt)
                ent = [c + 1, disp, t, styles.add(st)]
                raw = _raw(v)
                f = self.formulas.get(index, {}).get((r, c))
                if f or (raw is not None and str(raw) != disp):
                    ent.append(raw)
                if f:
                    ent.append(f)
                cells.append(ent)
            rd: dict = {"r": r + 1, "c": cells}
            ri = sh.rowinfo_map.get(r) if self.fmt_ok else None
            if ri is not None:
                if ri.hidden:
                    rd["hidden"] = True
                if ri.height and not ri.has_default_height:
                    rd["h"] = round(ri.height / 20 * 4 / 3)
            data.append(rd)
        widths, hidden = [], []
        for c in range(ncols):
            ci = sh.colinfo_map.get(c) if self.fmt_ok else None
            widths.append(max(12, min(900, int(ci.width / 256 * 7 + 5))) if ci is not None else DEFAULT_WIDTH_PX)
            hidden.append(bool(ci.hidden) if ci is not None else False)
        merges = []
        for (rlo, rhi, clo, chi) in (sh.merged_cells if self.fmt_ok else []):
            if rhi > offset and rlo < offset + limit:
                merges.append({"r1": rlo + 1, "c1": clo + 1, "r2": rhi, "c2": chi})
        frozen = None
        if self.fmt_ok and getattr(sh, "panes_are_frozen", 0):
            frozen = {"rows": sh.horz_split_pos or 0, "cols": sh.vert_split_pos or 0}
        return {"rows": sh.nrows, "cols": ncols, "col_widths": widths, "col_hidden": hidden, "frozen": frozen,
                "styles": styles.table, "merges": merges, "data": data,
                "truncated_cols": max(0, sh.ncols - ncols), "gridlines": True}


# =========================================================== ODS
_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
}


def _q(ns: str, tag: str) -> str:
    return "{%s}%s" % (_NS[ns], tag)


def _odf_text(el) -> str:
    parts = []
    for p in el.iter():
        if p.tag == _q("text", "p") and parts:
            parts.append("\n")
        if p.tag == _q("text", "s"):
            parts.append(" " * int(p.get(_q("text", "c"), "1")))
        elif p.tag == _q("text", "tab"):
            parts.append("\t")
        elif p.tag == _q("text", "line-break"):
            parts.append("\n")
        if p.text and p.tag != _q("table", "table-cell"):
            parts.append(p.text)
        if p.tail and p is not el and p.tag != _q("text", "p"):
            parts.append(p.tail)
    return "".join(parts).strip("\n")


class OdsBook:
    format = "ods"
    MAX_CELLS = 2_000_000

    def __init__(self, data: bytes):
        self.notes: list[str] = []
        from analyser.extract.formats.odf import content_root
        root = content_root(data)
        styles = {}
        auto = root.find(_q("office", "automatic-styles"))
        for s in (auto if auto is not None else []):
            name = s.get(_q("style", "name"))
            st = {}
            tp = s.find(_q("style", "text-properties"))
            if tp is not None:
                if tp.get(_q("fo", "font-weight")) == "bold":
                    st["b"] = 1
                if tp.get(_q("fo", "font-style")) == "italic":
                    st["i"] = 1
                c = tp.get(_q("fo", "color"))
                if c and re.fullmatch(r"#[0-9a-fA-F]{6}", c) and c.lower() != "#000000":
                    st["fc"] = c.upper()
            cp = s.find(_q("style", "table-cell-properties"))
            if cp is not None:
                c = cp.get(_q("fo", "background-color"))
                if c and re.fullmatch(r"#[0-9a-fA-F]{6}", c) and c.lower() != "#ffffff":
                    st["bg"] = c.upper()
            cw = s.find(_q("style", "table-column-properties"))
            if cw is not None and cw.get(_q("style", "column-width")):
                st["_w"] = cw.get(_q("style", "column-width"))
            styles[name] = st
        self._styles = styles
        self._sheets = []
        body = root.find(_q("office", "body"))
        sp = body.find(_q("office", "spreadsheet")) if body is not None else None
        cells_seen = 0
        for t in (sp.findall(_q("table", "table")) if sp is not None else []):
            rows = []
            for row in t.iter(_q("table", "table-row")):
                rep = int(row.get(_q("table", "number-rows-repeated"), "1"))
                cells = []
                for cell in row:
                    if cell.tag not in (_q("table", "table-cell"), _q("table", "covered-table-cell")):
                        continue
                    crep = int(cell.get(_q("table", "number-columns-repeated"), "1"))
                    cells.append((cell, min(crep, MAX_COLS)))
                if not any(_odf_text(c) or c.get(_q("office", "value-type")) for c, _ in cells):
                    rows.extend([None] * min(rep, 1 if rep > 1000 else rep))
                    continue
                for _ in range(min(rep, 1000)):
                    rows.append(cells)
                cells_seen += sum(n for _, n in cells) * min(rep, 1000)
                if cells_seen > self.MAX_CELLS:
                    self.notes.append("Very large sheet truncated.")
                    break
            while rows and rows[-1] is None:
                rows.pop()
            widths = []
            for col in t.iter(_q("table", "table-column")):
                rep = min(int(col.get(_q("table", "number-columns-repeated"), "1")), MAX_COLS)
                w = self._styles.get(col.get(_q("table", "style-name")), {}).get("_w")
                widths.extend([self._len_px(w)] * rep)
            self._sheets.append((t.get(_q("table", "name")) or f"Sheet{len(self._sheets) + 1}", rows, widths))

    @staticmethod
    def _len_px(w: str | None) -> int:
        if not w:
            return DEFAULT_WIDTH_PX
        m = re.match(r"([\d.]+)(cm|mm|in|pt|px)", w)
        if not m:
            return DEFAULT_WIDTH_PX
        v, u = float(m.group(1)), m.group(2)
        px = v * {"cm": 37.8, "mm": 3.78, "in": 96, "pt": 4 / 3, "px": 1}[u]
        return max(12, min(900, int(px)))

    def _ncols(self, rows) -> int:
        n = 0
        for cells in rows:
            if not cells:
                continue
            c = 0
            last = 0
            for cell, rep in cells:
                c += rep
                if _odf_text(cell) or cell.get(_q("office", "value-type")):
                    last = c
            n = max(n, last)
        return min(n, MAX_COLS)

    def sheets(self) -> list[dict]:
        out = []
        for i, (name, rows, _) in enumerate(self._sheets):
            nc = self._ncols(rows)
            out.append({"name": name, "index": i, "state": "visible", "rows": len(rows), "cols": nc,
                        "dims": f"A1:{col_letter(nc)}{len(rows)}" if rows and nc else ""})
        return out

    def page(self, index: int, offset: int, limit: int) -> dict:
        name, rows, widths = self._sheets[index]
        ncols = self._ncols(rows)
        styles = _Styles()
        data, merges = [], []
        for ri in range(offset, min(len(rows), offset + limit)):
            cells = rows[ri]
            out = []
            c = 0
            for cell, rep in cells or []:
                for _ in range(rep):
                    c += 1
                    if c > ncols:
                        break
                    if cell.tag == _q("table", "covered-table-cell"):
                        continue
                    vt = cell.get(_q("office", "value-type"))
                    txt = _odf_text(cell)
                    st = {k: v for k, v in self._styles.get(cell.get(_q("table", "style-name")), {}).items()
                          if not k.startswith("_")}
                    if not vt and not txt:
                        continue
                    raw = None
                    t = "s"
                    if vt in ("float", "percentage", "currency"):
                        t, raw = "n", cell.get(_q("office", "value"))
                        try:
                            raw = float(raw)
                            raw = int(raw) if raw.is_integer() else raw
                        except (TypeError, ValueError):
                            pass
                    elif vt == "date":
                        t, raw = "d", cell.get(_q("office", "date-value"))
                    elif vt == "boolean":
                        t, raw = "b", cell.get(_q("office", "boolean-value"))
                    ent = [c, txt, t, styles.add(st)]
                    if raw is not None and str(raw) != txt:
                        ent.append(raw)
                    f = cell.get(_q("table", "formula"))
                    if f:
                        if len(ent) == 4:
                            ent.append(raw)
                        ent.append(f)
                    out.append(ent)
                    cs = int(cell.get(_q("table", "number-columns-spanned"), "1"))
                    rs = int(cell.get(_q("table", "number-rows-spanned"), "1"))
                    if cs > 1 or rs > 1:
                        merges.append({"r1": ri + 1, "c1": c, "r2": ri + rs, "c2": c + cs - 1})
            data.append({"r": ri + 1, "c": out})
        w = (widths + [DEFAULT_WIDTH_PX] * ncols)[:ncols]
        return {"rows": len(rows), "cols": ncols, "col_widths": w, "col_hidden": [False] * ncols, "frozen": None,
                "styles": styles.table, "merges": merges, "data": data, "truncated_cols": 0, "gridlines": True}


# =========================================================== CSV / TSV
def decode_text(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace"), "utf-8 (BOM)"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace"), "utf-16"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "windows-1252"


class CsvBook:
    format = "csv"
    MAX_ROWS = 1_000_000

    def __init__(self, data: bytes, ext: str):
        self.notes: list[str] = []
        text, enc = decode_text(data)
        delim = "\t" if ext in ("tsv", "tab") else None
        if delim is None:
            try:
                delim = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|").delimiter
            except csv.Error:
                delim = ","
        self.delim, self.encoding = delim, enc
        self.rows: list[list[str]] = []
        for i, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delim)):
            if i >= self.MAX_ROWS:
                self.notes.append(f"Only the first {self.MAX_ROWS:,} rows are shown.")
                break
            self.rows.append(row)
        self.ncols = min(MAX_COLS, max((len(r) for r in self.rows), default=0))
        name = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}.get(delim, repr(delim))
        self.notes.append(f"Delimited text ({name}-separated, {enc}). Values are shown as text; no types inferred "
                          "by the application.")

    def sheets(self) -> list[dict]:
        return [{"name": "Data", "index": 0, "state": "visible", "rows": len(self.rows), "cols": self.ncols,
                 "dims": f"A1:{col_letter(self.ncols)}{len(self.rows)}" if self.rows and self.ncols else ""}]

    def page(self, index: int, offset: int, limit: int) -> dict:
        data = []
        num = re.compile(r"^-?[\d,]*\.?\d+(e[+-]?\d+)?$", re.I)
        for ri in range(offset, min(len(self.rows), offset + limit)):
            row = self.rows[ri][: self.ncols]
            data.append({"r": ri + 1, "c": [[ci + 1, v, "n" if num.match(v.strip() or "x") else "s", -1]
                                            for ci, v in enumerate(row) if v != ""]})
        widths = []
        for ci in range(self.ncols):
            mx = max((len(r[ci]) for r in self.rows[:500] if ci < len(r)), default=4)
            widths.append(max(48, min(360, mx * 7 + 14)))
        return {"rows": len(self.rows), "cols": self.ncols, "col_widths": widths, "col_hidden": [False] * self.ncols,
                "frozen": None, "styles": [], "merges": [], "data": data, "truncated_cols": 0, "gridlines": True}


def open_book(data: bytes, ext: str):
    ext = (ext or "").lower()
    if ext in ("csv", "tsv", "tab"):
        return CsvBook(data, ext)
    if ext in ("xls", "xlt") or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return XlsBook(data)
    if ext in ("ods", "ots"):
        return OdsBook(data)
    return XlsxBook(data)


def render(book, sheet: int, offset: int, limit: int) -> dict:
    sheets = book.sheets()
    if not sheets:
        return {"kind": "sheet", "format": book.format, "sheets": [], "sheet": 0, "notes": book.notes,
                "data": [], "rows": 0, "cols": 0}
    sheet = max(0, min(sheet, len(sheets) - 1))
    pg = book.page(sheet, offset, limit)
    return {"kind": "sheet", "format": book.format, "sheets": sheets, "sheet": sheet, "sheet_name": sheets[sheet]["name"],
            "offset": offset, "limit": limit, "notes": list(dict.fromkeys(book.notes)), **pg}
