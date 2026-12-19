"""Excel (.xlsx) export of any list in the case: search results, entities, artifacts, conversations, timeline
events, findings, search-term tables, fact chronology and dashboard pivots.

  GET  /api/cases/{c}/xlsx/columns                 -> {columns: [{key, label, default}]}   (search-result columns)
  POST /api/cases/{c}/xlsx                         {kind, params?, columns?, timezone?, title?} -> {job_id}
       kind: search | entities | artifacts | conversations | timeline | findings | search_terms | chronology | pivot | tags | key_evidence | supertimeline | remote_access
  The finished file is `<case>/exports/<kind>-<stamp>-<job>.xlsx`, downloaded with GET /api/cases/{c}/exports/{name}.

Every workbook has the data sheet(s) plus a "Source & integrity" sheet: case, tool name and version, what was
exported (kind, query / filters exactly as given), the time zone of every date cell, generated at / by, row count
per sheet and the audit-chain head at generation time. The SHA-256 of the produced file is recorded in the audit
log (``export.xlsx``) and in the job result - a file cannot contain its own hash.

Formatting: bold shaded header row, frozen header, autofilter, column widths per column type, dates as real Excel
date-time cells (wall-clock time in the stated zone - Excel has no zone; the zone is in the header and on the
source sheet), hashes / paths in a monospace font. Text that Excel would read as a formula (=, +, -, @) is stored
as text. Workbooks are written in openpyxl's streaming (write-only) mode, so the full result set - not only the
page on screen - is exported with constant memory; progress is reported through the job.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core import audit_chain
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

router = APIRouter()

KINDS = ("search", "entities", "artifacts", "conversations", "timeline", "findings", "search_terms", "chronology",
         "pivot", "tags", "key_evidence", "supertimeline", "remote_access")
MAX_ROWS = 1_048_000          # Excel sheet limit is 1,048,576 rows
MAX_CELL = 32_000             # Excel cell limit is 32,767 characters
BATCH = 500
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SHEET_BAD = re.compile(r"[\[\]:*?/\\]")
HEAD_FILL = "EAF0F6"
HEAD_INK = "1B3A5C"

# ----------------------------------------------------------------------------- search-result columns
# key -> (label, type, default)
SEARCH_COLUMNS: dict[str, tuple[str, str, bool]] = {
    "id": ("Item ID", "int", True),
    "name": ("Name", "text", True),
    "path": ("Path (virtual)", "path", True),
    "evidence": ("Evidence", "text", False),
    "custodian": ("Custodian", "text", True),
    "category": ("Category", "text", True),
    "ext": ("Extension", "short", False),
    "mime": ("MIME type", "text", False),
    "size": ("Size (bytes)", "int", True),
    "status": ("Status", "short", False),
    "doc_time": ("Document date", "date", True),
    "mtime": ("Modified", "date", True),
    "ctime": ("Created", "date", False),
    "atime": ("Accessed", "date", False),
    "sent_at": ("E-mail sent", "date", False),
    "from": ("From", "text", True),
    "to": ("To", "text", True),
    "cc": ("Cc", "text", False),
    "subject": ("Subject", "text", True),
    "md5": ("MD5", "hash", True),
    "sha1": ("SHA-1", "hash", False),
    "sha256": ("SHA-256", "hash", True),
    "tags": ("Tags", "text", True),
    "coding": ("Review coding", "text", True),
    "keyword_hits": ("Keyword hits", "text", True),
    "lang": ("Language", "short", False),
    "duplicate": ("Duplicate of", "int", False),
    "family_id": ("Family ID", "int", False),
    "parent_id": ("Parent ID", "int", False),
}
WIDTHS = {"int": 12, "short": 12, "text": 30, "long": 60, "path": 60, "hash": 40, "date": 20, "num": 14}


class ExportError(ValueError):
    pass


# ============================================================================== workbook helpers
def _tz(name: str | None, con=None):
    from .report_render.common import resolve_tz
    if not name and con is not None:
        r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
        name = r[0] if r and r[0] else None
    tz, label = resolve_tz(name or "UTC")
    if tz is None:
        raise ExportError(f"Unknown time zone: {name}")
    return tz, label


def _sheet_title(title: str, used: set) -> str:
    t = _SHEET_BAD.sub("_", str(title or "Sheet")).strip("' ") or "Sheet"
    t = t[:31]
    base, n = t, 2
    while t.lower() in used:
        suf = f" ({n})"
        t = base[: 31 - len(suf)] + suf
        n += 1
    used.add(t.lower())
    return t


def clean_text(v) -> str:
    s = v if isinstance(v, str) else str(v)
    s = _ILLEGAL.sub("\ufffd", s)
    if len(s) > MAX_CELL:
        s = s[:MAX_CELL] + " … [truncated: cell limit]"
    return s


class Sheet:
    """One streamed worksheet: styled header, frozen pane, autofilter, typed cells."""

    def __init__(self, book: "Book", title: str, columns: list[dict]):
        from openpyxl.utils import get_column_letter
        self.book = book
        self.ws = book.wb.create_sheet(_sheet_title(title, book.used))
        self.title = self.ws.title
        self.columns = columns
        self.rows = 0
        self.truncated = False
        for i, c in enumerate(columns):
            self.ws.column_dimensions[get_column_letter(i + 1)].width = c.get("width") or WIDTHS.get(c.get("type"), 24)
        self.ws.freeze_panes = "A2"
        self.ws.append([self.book.head_cell(self.ws, self._label(c)) for c in columns])

    def _label(self, c: dict) -> str:
        return f"{c['label']} ({self.book.zone_label})" if c.get("type") == "date" else c["label"]

    def append(self, values: list):
        if self.rows >= MAX_ROWS:
            self.truncated = True
            return
        cells = [self.book.cell(self.ws, v, c.get("type", "text")) for v, c in zip(values, self.columns)]
        self.ws.append(cells)
        self.rows += 1
        self.book.tick()

    def close(self):
        from openpyxl.utils import get_column_letter
        if self.columns:
            self.ws.auto_filter.ref = f"A1:{get_column_letter(len(self.columns))}{self.rows + 1}"


class Book:
    """A write-only workbook with a leading 'Source & integrity' sheet filled in at the end."""

    def __init__(self, tz, zone_label: str, progress=None):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        self.wb = Workbook(write_only=True)
        self.tz, self.zone_label = tz, zone_label
        self.used: set = set()
        self.sheets: list[Sheet] = []
        self.progress = progress
        self.total_rows = 0
        self._font_head = Font(bold=True, color=HEAD_INK)
        self._fill_head = PatternFill("solid", fgColor=HEAD_FILL)
        self._font_mono = Font(name="Consolas")
        self._font_bold = Font(bold=True)
        self._wrap = Alignment(wrap_text=True, vertical="top")
        self.source = self.wb.create_sheet(_sheet_title("Source & integrity", self.used))
        self.source.column_dimensions["A"].width = 30
        self.source.column_dimensions["B"].width = 100

    def head_cell(self, ws, text):
        from openpyxl.cell import WriteOnlyCell
        c = WriteOnlyCell(ws, value=clean_text(text))
        c.font, c.fill = self._font_head, self._fill_head
        return c

    def to_dt(self, v):
        from .report_render.common import to_epoch
        e = to_epoch(v)
        if e is None:
            return None
        try:
            return datetime.fromtimestamp(e, self.tz).replace(tzinfo=None)
        except (ValueError, OverflowError, OSError):
            return None

    def cell(self, ws, v, typ: str):
        from openpyxl.cell import WriteOnlyCell
        if v is None or v == "":
            return None
        if typ == "date":
            dt = self.to_dt(v)
            if dt is None:
                return clean_text(v)
            c = WriteOnlyCell(ws, value=dt)
            c.number_format = "yyyy-mm-dd hh:mm:ss"
            return c
        if typ in ("int", "num") and isinstance(v, (int, float)) and not isinstance(v, bool):
            c = WriteOnlyCell(ws, value=v)
            c.number_format = "0" if typ == "int" else "#,##0.##"
            return c
        if isinstance(v, (list, tuple)):
            v = "; ".join(str(x) for x in v if x not in (None, ""))
        elif isinstance(v, dict):
            v = json.dumps(v, ensure_ascii=False, sort_keys=True)
        elif isinstance(v, bool):
            v = "Yes" if v else "No"
        s = clean_text(v)
        c = WriteOnlyCell(ws, value=s)
        c.data_type = "s"            # never a formula, whatever the text starts with
        if typ in ("hash", "path"):
            c.font = self._font_mono
        elif typ == "long":
            c.alignment = self._wrap
        return c

    def sheet(self, title: str, columns: list[dict]) -> Sheet:
        s = Sheet(self, title, columns)
        self.sheets.append(s)
        return s

    def tick(self):
        self.total_rows += 1
        if self.progress and self.total_rows % 250 == 0:
            self.progress(self.total_rows)

    def write_source(self, rows: list[tuple[str, object]]):
        from openpyxl.cell import WriteOnlyCell
        ws = self.source
        ws.append([self.head_cell(ws, "Field"), self.head_cell(ws, "Value")])
        for k, v in rows:
            kc = WriteOnlyCell(ws, value=clean_text(k))
            kc.font = self._font_bold
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False, sort_keys=True)
            vc = WriteOnlyCell(ws, value=clean_text("" if v is None else v))
            vc.data_type = "s"
            vc.alignment = self._wrap
            ws.append([kc, vc])

    def save(self, path: str, when: float | None = None):
        """Save; with ``when`` the document properties and zip member times are fixed to it, so the same data and
        generation time give byte-identical files (openpyxl otherwise stamps the current time)."""
        for s in self.sheets:
            s.close()
        if when is None:
            self.wb.save(path)
            return
        from datetime import datetime as _dt, timezone as _tz
        from .exceptions import _normalise_zip
        dt = _dt.fromtimestamp(int(when), _tz.utc).replace(tzinfo=None)
        self.wb.properties.created = dt
        self.wb.properties.modified = dt
        buf = io.BytesIO()
        self.wb.save(buf)
        with open(path, "wb") as f:
            f.write(_normalise_zip(buf.getvalue(), dt))


def col(key: str, label: str, typ: str = "text", width: int | None = None) -> dict:
    return {"key": key, "label": label, "type": typ, "width": width}


# ============================================================================== data sources
def _vdisplay(vpath: str | None) -> str | None:
    return vpath


def _custodians(con) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}


def _evidence(con) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}


def _search_ids(con, params: dict) -> tuple[list[int], str]:
    from analyser.api.search import QueryError, matching_ids
    from analyser.api.util import int_list
    ids: list[int] = []
    parts = []
    if params.get("item_ids") is not None:
        ids += int_list(params.get("item_ids"))
        parts.append(f"{len(ids)} selected item(s)")
    if params.get("tag_id") is not None:
        ids += [r[0] for r in con.execute("SELECT item_id FROM item_tags WHERE tag_id=?", (int(params["tag_id"]),))]
        parts.append(f"tag {params['tag_id']}")
    if isinstance(params.get("search"), dict):
        try:
            ids += matching_ids(con, params["search"])
        except QueryError as e:
            raise ExportError(str(e))
        parts.append("search")
    if not parts:
        raise ExportError("Provide search, item_ids or tag_id")
    return sorted(set(ids)), " + ".join(parts)


def search_rows(con, ids: list[int], keys: list[str]):
    """Yields one list of values per item (in id order) for the selected column keys."""
    from .review import coding_of
    cust, ev = _custodians(con), _evidence(con)
    need_tags, need_cod, need_kw = "tags" in keys, "coding" in keys, "keyword_hits" in keys
    for part in chunks(ids, BATCH):
        q = qmarks(len(part))
        rows = {r["id"]: r for r in con.execute(
            f"SELECT i.*, e.from_addr, e.from_name, e.to_addrs, e.cc_addrs, e.subject, e.sent_at FROM items i "
            f"LEFT JOIN emails e ON e.item_id = i.id WHERE i.id IN ({q})", part)}
        tags: dict[int, list] = {}
        if need_tags:
            for iid, name in con.execute(f"SELECT it.item_id, t.name FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                                         f"WHERE it.item_id IN ({q}) ORDER BY t.name", part):
                tags.setdefault(iid, []).append(name)
        coding = coding_of(con, part) if need_cod else {}
        kws: dict[int, list] = {}
        if need_kw:
            for iid, term, n in con.execute(
                    f"SELECT kh.item_id, k.term, kh.count FROM keyword_hits kh JOIN keywords k ON k.id = kh.keyword_id "
                    f"WHERE kh.item_id IN ({q}) ORDER BY k.term", part):
                kws.setdefault(iid, []).append(f"{term} ({n})")
        for iid in part:
            r = rows.get(iid)
            if r is None:
                continue
            out = []
            for k in keys:
                if k == "path":
                    v = r["vpath"]
                elif k == "custodian":
                    v = cust.get(r["custodian_id"])
                elif k == "evidence":
                    v = ev.get(r["evidence_id"])
                elif k == "from":
                    v = (f"{r['from_name']} <{r['from_addr']}>" if r["from_name"] and r["from_addr"]
                         else r["from_addr"] or r["from_name"])
                elif k == "to":
                    v = jloads(r["to_addrs"], []) or None
                elif k == "cc":
                    v = jloads(r["cc_addrs"], []) or None
                elif k == "tags":
                    v = tags.get(iid)
                elif k == "coding":
                    c = coding.get(iid) or {}
                    v = "; ".join(f"{fk}: {', '.join(x) if isinstance(x, list) else ('Yes' if x is True else x)}"
                                  for fk, x in sorted(c.items())) or None
                elif k == "keyword_hits":
                    v = kws.get(iid)
                elif k == "duplicate":
                    v = r["dup_of"] if r["is_duplicate"] else None
                else:
                    v = r[k] if k in r.keys() else None
                out.append(v)
            yield out


def build_search(book: Book, con, params: dict, columns: list[str] | None, info: dict):
    keys = [k for k in (columns or []) if k in SEARCH_COLUMNS] or [k for k, v in SEARCH_COLUMNS.items() if v[2]]
    ids, what = _search_ids(con, params)
    info["selection"] = what
    info["order"] = "Item ID ascending"
    info["expected"] = len(ids)
    sh = book.sheet("Items", [col(k, SEARCH_COLUMNS[k][0], SEARCH_COLUMNS[k][1]) for k in keys])
    for vals in search_rows(con, ids, keys):
        sh.append(vals)


def build_entities(book: Book, con, params: dict, info: dict):
    from analyser.api.util import str_list
    w, p = [], []
    types = str_list(params.get("type"))
    if types:
        w.append(f"e.type IN ({qmarks(len(types))})")
        p += types
    q = str(params.get("q") or "").strip()
    if q:
        w.append("(e.value LIKE ? OR e.display LIKE ?)")
        p += [f"%{q}%", f"%{q}%"]
    if params.get("entity_ids") is not None:
        from analyser.api.util import int_list
        ids = int_list(params.get("entity_ids"))
        w.append(f"e.id IN ({qmarks(len(ids))})" if ids else "0")
        p += ids
    wsql = " WHERE " + " AND ".join(w) if w else ""
    sh = book.sheet("Entities", [col("id", "Entity ID", "int"), col("type", "Type", "short", 16),
                                 col("value", "Value (normalised)", "text", 40), col("display", "Display", "text", 40),
                                 col("items", "Items", "int"), col("hits", "Hits", "int"),
                                 col("custodians", "Custodians", "text", 40),
                                 col("first", "First seen (item date)", "date"),
                                 col("last", "Last seen (item date)", "date")])
    rows = con.execute(
        f"SELECT e.id, e.type, e.value, e.display, COUNT(h.item_id), COALESCE(SUM(h.count),0), "
        f"MIN(COALESCE(i.doc_time, i.mtime)), MAX(COALESCE(i.doc_time, i.mtime)) FROM entities e "
        f"LEFT JOIN entity_hits h ON h.entity_id = e.id LEFT JOIN items i ON i.id = h.item_id{wsql} "
        f"GROUP BY e.id ORDER BY 5 DESC, 6 DESC, e.value", p).fetchall()
    cust: dict[int, list] = {}
    for part in chunks([r[0] for r in rows], BATCH):
        for eid, name in con.execute(
                f"SELECT DISTINCT h.entity_id, cu.name FROM entity_hits h JOIN items i ON i.id = h.item_id "
                f"JOIN custodians cu ON cu.id = i.custodian_id WHERE h.entity_id IN ({qmarks(len(part))}) "
                f"ORDER BY cu.name", part):
            cust.setdefault(eid, []).append(name)
    for r in rows:
        sh.append([r[0], r[1], r[2], r[3] or r[2], r[4], r[5], cust.get(r[0]), r[6], r[7]])
    info["filters"] = {k: v for k, v in (("type", types), ("q", q)) if v}
    if params.get("with_items"):
        ish = book.sheet("Entity occurrences", [col("eid", "Entity ID", "int"), col("type", "Type", "short", 16),
                                                col("value", "Value", "text", 36), col("iid", "Item ID", "int"),
                                                col("count", "Count", "int"), col("path", "Path (virtual)", "path"),
                                                col("sha256", "SHA-256", "hash")])
        for part in chunks([r[0] for r in rows], BATCH):
            for x in con.execute(
                    f"SELECT e.id, e.type, e.value, i.id, h.count, i.vpath, i.sha256 FROM entity_hits h "
                    f"JOIN entities e ON e.id = h.entity_id JOIN items i ON i.id = h.item_id "
                    f"WHERE e.id IN ({qmarks(len(part))}) ORDER BY e.id, i.id", part):
                ish.append(list(x))


ART_FIXED = [col("id", "Artifact ID", "int"), col("ts", "Time", "date"), col("title", "Summary", "long", 50)]
ART_TAIL = [col("item_id", "Source item ID", "int"), col("vpath", "Source path (virtual)", "path"),
            col("sha256", "Source SHA-256", "hash"), col("locator", "Locator in source", "text", 26)]
MAX_DATA_COLS = 40


def _scalar(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return v


def build_artifacts(book: Book, con, params: dict, info: dict):
    from analyser.api.search import QueryError, fts_expression
    from analyser.api.util import str_list, time_param
    w, p = [], []
    types = str_list(params.get("type"))
    if types:
        w.append(f"a.type IN ({qmarks(len(types))})")
        p += types
    cats = str_list(params.get("category"))
    if cats:
        w.append(f"a.category IN ({qmarks(len(cats))})")
        p += cats
    try:
        df = time_param(params.get("date_from"), "date_from")
        dt = time_param(params.get("date_to"), "date_to", True)
    except HTTPException as e:
        raise ExportError(str(e.detail))
    if df is not None:
        w.append("a.ts >= ?")
        p.append(df)
    if dt is not None:
        w.append("a.ts <= ?")
        p.append(dt)
    q = str(params.get("q") or "").strip()
    if q:
        try:
            expr = fts_expression(q)
        except QueryError as e:
            raise ExportError(str(e))
        if expr:
            w.append("a.id IN (SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH ?)")
            p.append(expr)
    if params.get("item_id") is not None:
        w.append("a.item_id = ?")
        p.append(int(params["item_id"]))
    if params.get("tag"):   # artifact tags: "any" | "none" | tag ids (features/artifact_tags.py)
        from .artifact_tags import tag_filter
        tw_, tp_ = tag_filter(params["tag"])
        w.append(tw_)
        p += tp_
    wsql = " WHERE " + " AND ".join(w) if w else ""
    tlist = [r[0] for r in con.execute(f"SELECT a.type, COUNT(*) FROM artifacts a{wsql} GROUP BY a.type ORDER BY a.type",
                                       p)]
    info["filters"] = {k: v for k, v in (("type", types), ("category", cats), ("q", q),
                                         ("date_from", params.get("date_from")),
                                         ("date_to", params.get("date_to")), ("tag", params.get("tag"))) if v}
    info["order"] = "One sheet per artifact type; rows by time, then artifact ID"
    from .artifact_tags import tag_names   # artifact-level tags: a last "Tags" column only when the case has any
    atags = tag_names(con)
    for t in tlist:
        tw = f"{wsql}{' AND' if wsql else ' WHERE'} a.type = ?"
        keys: list[str] = []
        seen = set()
        for (d,) in con.execute(f"SELECT a.data FROM artifacts a{tw} LIMIT 2000", (*p, t)):
            for k in (jloads(d, {}) or {}).keys():
                if k not in seen and len(keys) < MAX_DATA_COLS:
                    seen.add(k)
                    keys.append(k)
        cols = ART_FIXED + [col("d:" + k, k, "text", 22)
                            for k in keys] + ART_TAIL + ([col("tags", "Tags", "text", 22)] if atags else [])
        sh = book.sheet(t, cols)
        for r in con.execute(f"SELECT a.id, a.ts, a.title, a.data, a.item_id, i.vpath, i.sha256, a.locator "
                             f"FROM artifacts a LEFT JOIN items i ON i.id = a.item_id{tw} "
                             f"ORDER BY a.ts IS NULL, a.ts, a.id", (*p, t)):
            d = jloads(r[3], {}) or {}
            sh.append([r[0], r[1], r[2], *[_scalar(d.get(k)) for k in keys], r[4], r[5], r[6], r[7],
                       *([atags.get(r[0])] if atags else [])])


def build_conversations(book: Book, con, params: dict, info: dict):
    from analyser.api.util import str_list
    from . import conversations as CV
    convs = list(CV.conversation_index(con).values())
    keys = str_list(params.get("keys"))
    if keys:
        want = set()
        for k in keys:
            try:
                want.add(CV.parse_key(k))
            except Exception:  # noqa: BLE001
                raise ExportError(f"Invalid conversation key: {k}")
        convs = [c for c in convs if (c["item_id"], c["chat"]) in want]
    custs = set(str_list(params.get("custodian")))
    if custs:
        convs = [c for c in convs if c["custodian"] in custs]
    plats = {x.lower() for x in str_list(params.get("platform"))}
    if plats:
        convs = [c for c in convs if c["platform"] in plats]
    convs.sort(key=lambda c: (c["last"] is None, -(c["last"] or 0), c["item_id"], c["chat"]))
    info["filters"] = {k: v for k, v in (("keys", keys), ("custodian", sorted(custs)), ("platform", sorted(plats))) if v}
    if not convs:
        raise ExportError("No conversations match")
    idx = book.sheet("Conversations", [col("n", "#", "int", 6), col("sheet", "Sheet", "text", 28),
                                       col("name", "Conversation", "text", 34), col("platform", "Platform", "short", 14),
                                       col("custodian", "Custodian", "text", 18),
                                       col("participants", "Participants", "text", 40),
                                       col("messages", "Messages", "int"), col("first", "First message", "date"),
                                       col("last", "Last message", "date"),
                                       col("vpath", "Source path (virtual)", "path"),
                                       col("sha256", "Source SHA-256", "hash")])
    mcols = [col("seq", "#", "int", 7), col("ts", "Time", "date"), col("sender", "Sender", "text", 24),
             col("dir", "Direction", "short", 10), col("text", "Message", "long", 80),
             col("att", "Attachments", "text", 28), col("aid", "Artifact ID", "int"),
             col("locator", "Locator in source", "text", 18), col("tags", "Tags", "text", 22)]
    from .artifact_tags import tags_of   # artifact-level tags on single messages (features/artifact_tags.py)
    shas = {}
    for part in chunks(sorted({c["item_id"] for c in convs}), BATCH):
        shas.update({r[0]: r[1] for r in con.execute(
            f"SELECT id, sha256 FROM items WHERE id IN ({qmarks(len(part))})", part)})
    for n, c in enumerate(convs, 1):
        sh = book.sheet(f"{n} {c['display_name']}", mcols)
        idx.append([n, sh.title, c["display_name"], c["platform"], c["custodian"], c["participants"],
                    c["message_count"], c["first"], c["last"], c["vpath"], shas.get(c["item_id"])])
        ids = CV.conversation_ids(con, c)
        pos = {aid: i for i, aid in enumerate(ids)}
        for part in chunks(ids, BATCH):
            data = {r[0]: r for r in con.execute(
                f"SELECT id, ts, data, locator FROM artifacts WHERE id IN ({qmarks(len(part))})", part)}
            tg = tags_of(con, part)
            for aid in part:
                r = data.get(aid)
                if r is None:
                    continue
                d = jloads(r[2], {}) or {}
                sh.append([pos[aid] + 1, r[1], d.get("sender"), CV.direction(d, c), d.get("text") or "",
                           CV.attachments_of(d) or None, aid, r[3],
                           ", ".join(t["name"] for t in tg.get(aid, [])) or None])


def build_timeline(book: Book, con, params: dict, info: dict):
    from analyser.api.routes.analytics import _event_sources
    from analyser.api.search import QueryError
    try:
        ifw, ip, afw, ap = _event_sources(con, params.get("date_from"), params.get("date_to"),
                                          params.get("category"), params.get("q"), sane=False)
    except QueryError as e:
        raise ExportError(str(e))
    except HTTPException as e:
        raise ExportError(str(e.detail))
    union = (f"SELECT COALESCE(i.doc_time, i.mtime) AS ts, 'item' AS kind, i.id AS id, i.id AS item_id, "
             f"i.category AS category, COALESCE((SELECT subject FROM emails em WHERE em.item_id = i.id), i.name) AS title,"
             f" CASE WHEN i.doc_time IS NOT NULL THEN 'doc_time' ELSE 'mtime' END AS field FROM {ifw}")
    prm = list(ip)
    if afw:
        union += f" UNION ALL SELECT a.ts, 'artifact', a.id, a.item_id, a.category, a.title, a.type FROM {afw}"
        prm += ap
    info["filters"] = {k: params.get(k) for k in ("date_from", "date_to", "category", "q") if params.get(k)}
    info["order"] = "Time ascending, then kind and ID"
    sh = book.sheet("Timeline", [col("ts", "Time", "date"), col("kind", "Kind", "short", 10),
                                 col("field", "Time field / artifact type", "text", 22),
                                 col("category", "Category", "text", 16), col("title", "Title", "long", 60),
                                 col("id", "Item / artifact ID", "int"), col("item_id", "Item ID", "int"),
                                 col("vpath", "Path (virtual)", "path"), col("sha256", "SHA-256", "hash")])
    cur = con.execute(f"SELECT u.ts, u.kind, u.field, u.category, u.title, u.id, u.item_id, it.vpath, it.sha256 "
                      f"FROM ({union}) u LEFT JOIN items it ON it.id = u.item_id ORDER BY u.ts, u.kind, u.id", prm)
    for r in cur:
        sh.append(list(r))


def build_findings(book: Book, con, params: dict, info: dict):
    from .report_render.common import finding_ref
    from .report_render.model import _folder_rows, _tree_order
    folders = _tree_order(_folder_rows(con))
    order = {f["id"]: i for i, f in enumerate(folders)}
    byid = {f["id"]: f for f in folders}

    def _fp(fid):
        names, seen = [], set()
        while fid is not None and fid in byid and fid not in seen:
            seen.add(fid)
            names.append(byid[fid]["name"])
            fid = byid[fid]["parent_id"]
        return " / ".join(reversed(names))
    fpath = {f["id"]: _fp(f["id"]) for f in folders}
    w, p = "", []
    if params.get("folder_id") is not None:
        w, p = " WHERE f.folder_id IS ?", [params["folder_id"]]
    rows = con.execute(f"SELECT f.*, (SELECT COUNT(*) FROM finding_links l WHERE l.finding_id = f.id "
                       f"AND l.included = 1) AS links FROM findings f{w}", p).fetchall()
    rows = sorted(rows, key=lambda r: (order.get(r["folder_id"], 1 << 30), r["position"], r["id"]))
    sh = book.sheet("Findings", [
        col("ref", "Ref", "short", 8), col("folder", "Folder", "text", 24), col("title", "Title", "text", 40),
        col("sig", "Significance", "short", 12), col("comment", "Examiner comment", "long", 60),
        col("kind", "Target", "short", 10), col("iid", "Item ID", "int"), col("aid", "Artifact ID", "int"),
        col("vpath", "Path (virtual)", "path"), col("name", "File name", "text", 30),
        col("md5", "MD5", "hash"), col("sha1", "SHA-1", "hash"), col("sha256", "SHA-256", "hash"),
        col("size", "Size (bytes)", "int"), col("custodian", "Custodian", "text", 18),
        col("evidence", "Evidence", "text", 24), col("evsha", "Evidence manifest SHA-256", "hash"),
        col("doc_time", "Document date", "date"), col("sent_at", "E-mail sent", "date"),
        col("locator", "Locator", "text", 30), col("excerpt", "Excerpt", "long", 60),
        col("exsha", "Excerpt SHA-256", "hash"), col("links", "Linked items (included)", "int"),
        col("captured", "Provenance captured", "date"), col("tool", "Tool version at capture", "short", 12),
        col("created", "Created", "date"), col("created_by", "Created by", "text", 16),
        col("updated", "Updated", "date"), col("updated_by", "Updated by", "text", 16)])
    for n, r in enumerate(rows, 1):
        pv = jloads(r["provenance"], {}) or {}
        ex = jloads(r["excerpt"], {}) or {}
        times = pv.get("times") or {}
        evd = pv.get("evidence") or {}
        sh.append([finding_ref(n), fpath.get(r["folder_id"]) or "(no folder)", r["title"], r["significance"],
                   r["comment"], r["target_kind"], r["item_id"], r["artifact_id"], pv.get("vpath"), pv.get("name"),
                   pv.get("md5"), pv.get("sha1"), pv.get("sha256"), pv.get("size"), pv.get("custodian"),
                   evd.get("label"), evd.get("manifest_sha256"), times.get("doc_time"), times.get("sent_at"),
                   pv.get("locator"), ex.get("text"), pv.get("excerpt_sha256") or ex.get("sha256"), r["links"],
                   pv.get("captured_at"), pv.get("tool_version"), r["created_at"], r["created_by"], r["updated_at"],
                   r["updated_by"]])
    info["order"] = "Report order (folder outline, then position)"


def build_search_terms(book: Book, con, params: dict, info: dict):
    from . import str_report
    try:
        res = str_report.compute(con, list_id=params.get("list_id"), terms=params.get("terms"),
                                 scope=params.get("scope"))
    except (ValueError, LookupError) as e:
        raise ExportError(str(e))
    info["source"] = res.get("source")
    info["scope"] = res.get("scope_description")
    sh = book.sheet("Search terms", [col("term", "Term", "text", 30), col("items", "Items", "int"),
                                     col("hits", "Hits", "int"), col("unique", "Unique items", "int"),
                                     col("fam", "Items incl. family", "int"),
                                     col("cust", "By custodian", "text", 40), col("cat", "By category", "text", 40),
                                     col("err", "Error", "text", 30)])
    for t in res["terms"]:
        sh.append([t["display"], t["items"], t["hits"], t["unique_items"], t["items_with_family"],
                   [f"{x['name'] or '(none)'}: {x['items']}" for x in t["by_custodian"]],
                   [f"{x['category']}: {x['items']}" for x in t["by_category"]], t.get("error")])
    tot = res["totals"]
    sh.append(["Total (any term)", tot["items_any"], tot["hits"], None, tot["with_family"],
               [f"{x['name'] or '(none)'}: {x['items']}" for x in tot["by_custodian"]],
               [f"{x['category']}: {x['items']}" for x in tot["by_category"]], None])
    dsh = book.sheet("Definitions", [col("k", "Column", "text", 26), col("v", "Definition", "long", 100)])
    for k, v in str_report.DEFINITIONS:
        dsh.append([k, v])
    lid = (res.get("source") or {}).get("list_id")
    if lid:
        hs = book.sheet("Hits per item", [col("term", "Term", "text", 26), col("iid", "Item ID", "int"),
                                          col("name", "Name", "text", 30), col("count", "Hits", "int"),
                                          col("snippet", "Snippet", "long", 60), col("cust", "Custodian", "text", 18),
                                          col("vpath", "Path (virtual)", "path"), col("sha256", "SHA-256", "hash")])
        cust = _custodians(con)
        for r in con.execute("SELECT k.term, i.id, i.name, kh.count, kh.snippet, i.custodian_id, i.vpath, i.sha256 "
                             "FROM keyword_hits kh JOIN keywords k ON k.id = kh.keyword_id JOIN items i ON "
                             "i.id = kh.item_id WHERE k.list_id = ? ORDER BY k.id, i.id", (lid,)):
            hs.append([r[0], r[1], r[2], r[3], r[4], cust.get(r[5]), r[6], r[7]])


def build_chronology(book: Book, con, params: dict, info: dict):
    from . import chronology as CH
    facts = CH.query_facts(con, params)
    info["filters"] = {k: params.get(k) for k in ("person", "issue", "status", "significance") if params.get(k)}
    info["order"] = "Date ascending (undated facts last)"
    CH.xlsx_sheet(book, con, facts)


def build_pivot(book: Book, con, params: dict, info: dict):
    from . import dashboards as DB
    spec = DB.normalise_spec(params.get("spec") or params)
    res = DB.pivot(con, spec)
    info["pivot"] = spec
    DB.xlsx_sheet(book, res)


def _tag_stats():
    from . import tag_stats
    return tag_stats


def _key_evidence():
    from . import key_evidence
    return key_evidence


def _supertimeline():
    from . import supertimeline
    return supertimeline


def _remote_access():
    from . import remote_access
    return remote_access


BUILDERS = {"search": build_search, "entities": build_entities, "artifacts": build_artifacts,
            "conversations": build_conversations, "timeline": build_timeline, "findings": build_findings,
            "search_terms": build_search_terms, "chronology": build_chronology, "pivot": build_pivot,
            "tags": lambda book, con, params, info: _tag_stats().xlsx_build(book, con, params, info),
            "key_evidence": lambda book, con, params, info: _key_evidence().xlsx_build(book, con, params, info),
            "supertimeline": lambda book, con, params, info: _supertimeline().xlsx_build(book, con, params, info),
            "remote_access": lambda book, con, params, info: _remote_access().xlsx_build(book, con, params, info)}
KIND_LABEL = {"search": "Search results", "entities": "Entities", "artifacts": "Artifacts",
              "conversations": "Conversations", "timeline": "Timeline events", "findings": "Findings",
              "search_terms": "Search term report", "chronology": "Fact chronology", "pivot": "Dashboard pivot",
              "tags": "Tag summary", "key_evidence": "Key evidence", "supertimeline": "Super timeline",
              "remote_access": "Remote access and file transfers"}


# ============================================================================== generation
def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def normalise(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ExportError("Body must be an object")
    kind = str(body.get("kind") or "").strip()
    if kind not in KINDS:
        raise ExportError(f"Unsupported export kind: {kind or '(none)'} (expected one of {', '.join(KINDS)})")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ExportError("params must be an object")
    cols = body.get("columns")
    if cols is not None and (not isinstance(cols, list) or any(not isinstance(c, str) for c in cols)):
        raise ExportError("columns must be a list of column keys")
    bad = [c for c in (cols or []) if c not in SEARCH_COLUMNS]
    if bad:
        raise ExportError(f"Unknown column(s): {', '.join(bad)}")
    tz = body.get("timezone")
    title = " ".join(str(body.get("title") or "").split())[:120] or None
    return {"kind": kind, "params": params, "columns": cols, "timezone": str(tz) if tz else None, "title": title}


def write_xlsx(case: Case, spec: dict, path: str, actor: str | None = None, progress=None,
               generated_at: float | None = None) -> dict:
    """Build the workbook for spec (normalise() output) at path. Returns {rows, sheets, zone}."""
    con = case.db
    gen = time.time() if generated_at is None else generated_at
    tz, label = _tz(spec.get("timezone"), con)
    book = Book(tz, label, progress)
    info: dict = {}
    kind = spec["kind"]
    if kind == "search":
        build_search(book, con, spec["params"], spec.get("columns"), info)
    else:
        BUILDERS[kind](book, con, spec["params"], info)
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    anchor = audit_chain.anchor(con)
    rows = [
        ("Export", spec.get("title") or KIND_LABEL[kind]),
        ("Case", ci.get("name")),
        ("Case number", ci.get("case_number")),
        ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
        ("Generated at (UTC)", datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Generated by", actor or "(not recorded)"),
        ("Kind", kind),
        ("Query / filters used", json.dumps(spec["params"], ensure_ascii=False, sort_keys=True)),
    ]
    if spec.get("columns"):
        rows.append(("Columns", ", ".join(spec["columns"])))
    for k, v in info.items():
        if k == "expected":
            continue
        rows.append((k.replace("_", " ").capitalize(), v if v not in (None, "", {}, []) else "(none)"))
    rows.append(("Time zone of date cells", f"{label}. Excel stores no time zone: every date-time cell shows the "
                                            f"wall-clock time in {label}; the column headers repeat the zone. "
                                            "Source values are UTC epochs in the case database."))
    for s in book.sheets:
        rows.append((f"Rows: {s.title}", f"{s.rows:,}" + (" (truncated at the Excel row limit)" if s.truncated else "")))
    rows.append(("Rows (all sheets)", f"{sum(s.rows for s in book.sheets):,}"))
    rows.append(("Audit chain head at generation",
                 f"#{anchor.get('head_id')} {anchor.get('head_hash')} ({anchor.get('algorithm')})"
                 if anchor.get("head_hash") else anchor.get("status", "not started")))
    rows.append(("File integrity", "The SHA-256 of this workbook is recorded in the case audit log (action "
                                   "'export.xlsx') and in the export job result."))
    rows.append(("Derived data", "This workbook is a derived listing; original item data is not modified. Every "
                                 "row is traceable to its item ID, virtual path and SHA-256 where applicable."))
    book.write_source(rows)
    book.save(path, gen)
    return {"rows": sum(s.rows for s in book.sheets), "sheets": [{"name": s.title, "rows": s.rows}
                                                                  for s in book.sheets], "zone": label}


def export_file(case: Case, spec: dict, actor: str | None = None, job_id: int | None = None,
                progress=None) -> dict:
    """Write `<case>/exports/<name>.xlsx`, audit `export.xlsx` with its SHA-256; returns the result dict."""
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"{spec['kind'].replace('_', '-')}-{stamp}{f'-{job_id}' if job_id else ''}.xlsx"
    path = os.path.join(out_dir, name)
    tmp = path + ".tmp"
    try:
        res = write_xlsx(case, spec, tmp, actor, progress)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    sha = _sha_file(path)
    size = os.path.getsize(path)
    res.update(file=name, sha256=sha, bytes=size, kind=spec["kind"])
    case.audit("export.xlsx", actor=actor, target=name, detail={
        "kind": spec["kind"], "params": spec["params"], "columns": spec.get("columns"), "file": name,
        "sha256": sha, "bytes": size, "rows": res["rows"], "zone": res["zone"], "tool_version": TOOL_VERSION})
    case.db.commit()
    return res


def run_job(case_path: str, job_id: int, spec: dict, actor: str | None):
    case = Case(case_path)
    try:
        case.job_update(job_id, status="running", phase="collect", started_at=time.time(), pid=os.getpid(),
                        message=f"Exporting {KIND_LABEL[spec['kind']].lower()} to Excel")
        last = [0.0]

        def progress(n):
            now = time.monotonic()
            if now - last[0] > 0.5:
                last[0] = now
                case.job_update(job_id, phase="write", done=n, message=f"{n:,} rows written")
        res = export_file(case, spec, actor, job_id, progress)
        case.job_update(job_id, status="done", phase="done", done=res["rows"], total=res["rows"], result=res,
                        finished_at=time.time(), message=f"{res['file']} · {res['rows']:,} rows")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                            finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()


# ============================================================================== endpoints
@router.get("/cases/{c}/xlsx/columns")
def columns(c: str, request: Request):
    state_of(request).case_path(c)
    return {"columns": [{"key": k, "label": v[0], "type": v[1], "default": v[2]} for k, v in SEARCH_COLUMNS.items()],
            "kinds": [{"kind": k, "label": KIND_LABEL[k]} for k in KINDS]}


@router.post("/cases/{c}/xlsx")
def start_export(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    try:
        spec = normalise(body)
    except ExportError as e:
        raise HTTPException(400, str(e))
    with st.ro(c) as case:
        try:
            _tz(spec.get("timezone"), case.db)
            if spec["kind"] == "search":
                _search_ids(case.db, spec["params"])
        except ExportError as e:
            raise HTTPException(400, str(e))
        path = case.path
    with st.rw(path=path) as case:
        job_id = case.job_create("xlsx", {"kind": spec["kind"], "title": spec.get("title")})
    st.start_job_thread(path, job_id, run_job, path, job_id, spec, actor_of(request))
    return {"job_id": job_id}
