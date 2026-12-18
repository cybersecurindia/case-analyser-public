"""Shared helpers of the data-export renderers: artifact query -> SQL, safe file names, formula-safe UTF-8 CSV,
streamed XLSX (features/xlsx_export.py Book), time formatting, file records with SHA-256.

The renderers only READ the case database; they write under the ``out_dir`` they are given (outside the case).
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import re
import sqlite3
from datetime import datetime, timezone

from analyser.api.util import chunks, jloads, qmarks

# ----------------------------------------------------------------------------- artifact query
RECOVERED_DB_TYPES = ("db.recovered_record", "sqlite.recovered_record")
DELETED_STATES = {"deleted", "trash"}

QUERY_KEYS = ("all", "artifact_ids", "item_ids", "evidence_ids", "types", "exclude_types", "categories",
              "date_from", "date_to", "tag_ids", "key_evidence", "deleted_only")


class RenderError(ValueError):
    pass


def _ids(v, name) -> list[int]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple, set)):
        v = [v]
    try:
        return sorted({int(x) for x in v})
    except (TypeError, ValueError):
        raise RenderError(f"{name} must be a list of integers")


def _epoch(v, name):
    from ...report_render.common import to_epoch
    if v in (None, ""):
        return None
    e = to_epoch(v)
    if e is None:
        raise RenderError(f"{name}: not a date / time: {v!r}")
    return e


def has_table(con, name: str) -> bool:
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
    except sqlite3.Error:
        return False


def deleted_sql(alias: str = "a") -> str:
    """SQL condition: the record is marked deleted by its parser / extraction tool, or was recovered from deleted
    space (data.deleted true, data.deleted_state Deleted/Trash, recovered db records)."""
    return (f"(json_extract({alias}.data, '$.deleted') IN (1, 'true', 'True', 'yes') "
            f"OR lower(COALESCE(json_extract({alias}.data, '$.deleted_state'), '')) IN ('deleted', 'trash') "
            f"OR {alias}.type IN ({', '.join(repr(t) for t in RECOVERED_DB_TYPES)}))")


def query_where(con, query: dict | None, alias: str = "a") -> tuple[str, list, bool]:
    """Artifact query -> (SQL condition on ``<alias>`` (artifacts), params, record_level).

    query keys (all optional, combined with AND; ``{}`` or ``{"all": true}`` = every artifact):
      artifact_ids  [int]   these records only
      item_ids      [int]   records parsed from these source items
      evidence_ids  [int]   records whose source item belongs to these evidence sources
      types / exclude_types [str]   artifact types (exact; 'web.*' = prefix)
      categories    [str]   artifact category
      date_from / date_to   epoch or ISO-8601 (records without a time are kept only when no date filter is set)
      tag_ids       [int] | "any"   artifact tags (features/artifact_tags.py)
      key_evidence  bool    starred records only (features/key_evidence.py; kind 'artifact')
      deleted_only  bool    records marked deleted / recovered (see deleted_sql)
    record_level is True when the query selects single records (not whole sources): chats then contain only the
    matching messages."""
    q = dict(query or {})
    bad = [k for k in q if k not in QUERY_KEYS]
    if bad:
        raise RenderError(f"Unknown artifact query key(s): {', '.join(sorted(bad))}")
    w, p = [], []
    record_level = False
    a = alias
    ids = _ids(q.get("artifact_ids"), "artifact_ids") if q.get("artifact_ids") is not None else None
    if ids is not None:
        if not ids:
            return "0", [], True
        w.append(f"{a}.id IN (SELECT value FROM json_each(?))")
        p.append(json.dumps(ids))
        record_level = True
    iids = _ids(q.get("item_ids"), "item_ids") if q.get("item_ids") is not None else None
    if iids is not None:
        if not iids:
            return "0", [], False
        w.append(f"{a}.item_id IN (SELECT value FROM json_each(?))")
        p.append(json.dumps(iids))
    evs = _ids(q.get("evidence_ids"), "evidence_ids") if q.get("evidence_ids") is not None else None
    if evs is not None:
        if not evs:
            return "0", [], False
        w.append(f"{a}.item_id IN (SELECT id FROM items WHERE evidence_id IN ({qmarks(len(evs))}))")
        p += evs
    for key, neg in (("types", False), ("exclude_types", True)):
        ts = q.get(key)
        if ts:
            ts = [ts] if isinstance(ts, str) else [str(t) for t in ts]
            parts = []
            for t in ts:
                if t.endswith(".*"):
                    parts.append(f"{a}.type LIKE ? ESCAPE '\\'")
                    p.append(t[:-1].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
                else:
                    parts.append(f"{a}.type = ?")
                    p.append(t)
            cond = "(" + " OR ".join(parts) + ")"
            w.append(f"NOT {cond}" if neg else cond)
    cats = q.get("categories")
    if cats:
        cats = [cats] if isinstance(cats, str) else [str(c) for c in cats]
        w.append(f"{a}.category IN ({qmarks(len(cats))})")
        p += cats
    df, dt = _epoch(q.get("date_from"), "date_from"), _epoch(q.get("date_to"), "date_to")
    if df is not None:
        w.append(f"{a}.ts >= ?")
        p.append(df)
        record_level = True
    if dt is not None:
        w.append(f"{a}.ts <= ?")
        p.append(dt)
        record_level = True
    tags = q.get("tag_ids")
    if tags:
        if not has_table(con, "artifact_tags"):
            return "0", [], True
        if tags == "any" or tags == ["any"]:
            w.append(f"{a}.id IN (SELECT artifact_id FROM artifact_tags)")
        else:
            tl = _ids(tags, "tag_ids")
            w.append(f"{a}.id IN (SELECT artifact_id FROM artifact_tags WHERE tag_id IN ({qmarks(len(tl))}))")
            p += tl
        record_level = True
    if q.get("key_evidence"):
        if not has_table(con, "key_evidence"):
            return "0", [], True
        w.append(f"{a}.id IN (SELECT target_id FROM key_evidence WHERE kind='artifact')")
        record_level = True
    if q.get("deleted_only"):
        w.append(deleted_sql(a))
        record_level = True
    return (" AND ".join(w) if w else "1"), p, record_level


# ----------------------------------------------------------------------------- record flags
def deleted_label(d: dict, typ: str | None = None) -> str | None:
    """'Deleted' / 'Recovered (...)' marker text for a record, or None for a live record."""
    if typ in RECOVERED_DB_TYPES:
        return "Recovered deleted record (" + str(d.get("recovered") if isinstance(d.get("recovered"), str)
                                                  else d.get("source") or "free space") + ")"
    ds = str(d.get("deleted_state") or "").strip()
    dl = d.get("deleted")
    if dl in (True, 1, "true", "True", "yes") or ds.lower() in DELETED_STATES:
        by = d.get("recovered_by")
        return "Deleted" + (f" (state: {ds})" if ds else "") + (f"; recovered by the {by}" if by else "")
    return None


class Marks:
    """Artifact tags and key-evidence stars of a batch of artifact ids (empty when the features are absent)."""

    def __init__(self, con):
        self.con = con
        self.has_tags = has_table(con, "artifact_tags") and con.execute(
            "SELECT 1 FROM artifact_tags LIMIT 1").fetchone() is not None
        self.has_ke = has_table(con, "key_evidence") and con.execute(
            "SELECT 1 FROM key_evidence WHERE kind='artifact' LIMIT 1").fetchone() is not None

    def of(self, ids) -> tuple[dict[int, str], dict[int, int]]:
        tags: dict[int, list] = {}
        ke: dict[int, int] = {}
        ids = list(ids)
        if not ids:
            return {}, {}
        for part in chunks(ids):
            if self.has_tags:
                for aid, name in self.con.execute(
                        f"SELECT at.artifact_id, t.name FROM artifact_tags at JOIN tags t ON t.id = at.tag_id "
                        f"WHERE at.artifact_id IN ({qmarks(len(part))}) ORDER BY at.artifact_id, "
                        f"t.name COLLATE NOCASE", part):
                    tags.setdefault(aid, []).append(name)
            if self.has_ke:
                for tid, rank in self.con.execute(
                        f"SELECT target_id, rank FROM key_evidence WHERE kind='artifact' AND target_id IN "
                        f"({qmarks(len(part))})", part):
                    ke[tid] = rank
        return {k: ", ".join(v) for k, v in tags.items()}, ke


# ----------------------------------------------------------------------------- names
_ILLEGAL_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name, maxlen: int = 80, fallback: str = "unnamed") -> str:
    """One Windows-safe path segment: illegal characters -> '_', no trailing dots / spaces, reserved device names
    prefixed, at most ``maxlen`` characters (Unicode letters such as Devanagari are kept)."""
    s = _ILLEGAL_NAME.sub("_", str(name if name is not None else "")).strip()
    s = re.sub(r"\s+", " ", s)
    s = s[:maxlen].rstrip(" .")
    if not s or s in (".", ".."):
        s = fallback
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


class Names:
    """Unique (case-insensitive) names inside one folder, in the order asked: 'x', 'x (2)', ..."""

    def __init__(self):
        self.used: set[str] = set()

    def take(self, name: str) -> str:
        base, n, out = name, 2, name
        stem, dot, ext = base.rpartition(".") if "." in base[1:] else (base, "", "")
        if not dot:
            stem, ext = base, ""
        while out.lower() in self.used:
            out = f"{stem} ({n}){'.' + ext if ext else ''}"
            n += 1
        self.used.add(out.lower())
        return out


# ----------------------------------------------------------------------------- values / time
class Clock:
    """Time formatting in the export zone; every rendered time names its zone (UTC offset)."""

    def __init__(self, tz_name: str | None):
        from ...report_render.common import resolve_tz
        tz, label = resolve_tz(tz_name or "UTC")
        if tz is None:
            raise RenderError(f"Unknown time zone: {tz_name}")
        self.tz, self.label = tz, label

    def local(self, t) -> str:
        from ...report_render.common import fmt_in_zone, to_epoch
        e = to_epoch(t)
        if e is None:
            return ""
        try:
            return fmt_in_zone(e, self.tz, self.label)
        except (ValueError, OverflowError, OSError):
            return ""

    @staticmethod
    def utc(t) -> str:
        from ...report_render.common import to_epoch
        e = to_epoch(t)
        if e is None:
            return ""
        try:
            return datetime.fromtimestamp(e, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        except (ValueError, OverflowError, OSError):
            return ""


def text_of(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    if isinstance(v, bytes):
        return v.hex()
    return str(v)


_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def csv_safe(v) -> str:
    """Text for a CSV cell that a spreadsheet will not run as a formula: values starting with = + - @ TAB CR
    (or their full-width forms) get a leading apostrophe, except plain numbers ('-5', '+91')."""
    s = text_of(v)
    if s and s.startswith(_FORMULA_START) and not _NUMBER.match(s):
        return "'" + s
    return s


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def esc(v) -> str:
    return html.escape(text_of(v), quote=True)


# ----------------------------------------------------------------------------- writers
class CsvOut:
    """UTF-8 CSV with a byte-order mark (Excel opens Hindi / Indic text correctly), CRLF rows, every cell quoted
    when needed, formula-injection safe."""

    def __init__(self, path: str, header: list[str]):
        self.path = path
        self.f = open(path, "w", encoding="utf-8-sig", newline="")
        self.w = csv.writer(self.f, lineterminator="\r\n")
        self.w.writerow([csv_safe(h) for h in header])
        self.rows = 0

    def row(self, values):
        self.w.writerow([csv_safe(v) for v in values])
        self.rows += 1

    def close(self):
        self.f.close()


class XlsxOut:
    """One streamed workbook (write-only openpyxl through features/xlsx_export.Book): typed cells, never formulas,
    leading 'Source & integrity' sheet. Excel's row limit truncates a sheet (recorded); the CSV is complete."""

    DETERMINISTIC_MAX_ROWS = 200_000    # above this the file is saved streamed (no in-memory normalisation)

    def __init__(self, path: str, clock: Clock):
        from ...xlsx_export import Book
        self.path = path
        self.book = Book(clock.tz, clock.label)
        self.sheets = []

    def sheet(self, title: str, columns: list[tuple[str, str, str]]):
        from ...xlsx_export import col
        s = self.book.sheet(title, [col(k, label, typ) for k, label, typ in columns])
        self.sheets.append(s)
        return s

    def save(self, source_rows: list[tuple[str, object]], when: float | None):
        rows = list(source_rows)
        for s in self.sheets:
            rows.append((f"Rows: {s.title}", f"{s.rows:,}" + (" (truncated at the Excel row limit; the CSV file "
                                                              "holds every row)" if s.truncated else "")))
        self.book.write_source(rows)
        total = sum(s.rows for s in self.sheets)
        self.book.save(self.path, when if total <= self.DETERMINISTIC_MAX_ROWS else None)
        return any(s.truncated for s in self.sheets)


def file_record(out_dir: str, path: str, kind: str, section: str, rows: int | None = None, **extra) -> dict:
    rel = os.path.relpath(path, out_dir).replace(os.sep, "/")
    return {"path": rel, "kind": kind, "section": section, "rows": rows, "bytes": os.path.getsize(path),
            "sha256": sha256_file(path), **extra}


def load_data(raw) -> dict:
    d = jloads(raw, {}) if not isinstance(raw, dict) else raw
    return d if isinstance(d, dict) else {"value": d}
