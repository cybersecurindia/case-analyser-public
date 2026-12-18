"""Case Analyser plugin API - version 1 (stable; documented in docs/plugins/README.md).

Plugin code imports this module and nothing else from the product::

    from analyser.plugins import api

Compatibility promise
---------------------
``API_VERSION`` is ``MAJOR.MINOR``. A plugin declares the version it was written for in plugin.json
(``"api_version": "1.0"``). It loads when the MAJOR numbers are equal and the plugin's MINOR is not newer than the
product's. Within a major version names are only ever ADDED (new helpers, new optional fields); nothing documented
here is removed or changes meaning. A breaking change bumps MAJOR and old plugins are refused with a clear message.

Plugin kinds and their entry points (functions in the plugin's entry module)
---------------------------------------------------------------------------
``parser``    ``parse(item, stream, ctx) -> Result | None``   one call per matching item (matched by plugin.json
              ``match``; optional ``match(item) -> bool`` refines it). ``stream`` is a READ-ONLY, seekable binary
              file object over the item's content - the only way to its bytes (no paths to the case store).
``enricher``  ``enrich(ctx) -> dict | None``                   once per run over the whole case; iterate
              ``ctx.items()`` / ``ctx.artifacts()``, add tags / artifacts (when permitted).
``report``    ``report(ctx) -> dict``                          returns ``section(...)``: a report section model.
``action``    ``action(ctx, item_ids) -> dict | None``         run on the examiner's selection; may return
              ``action_result(message, section=None)``.

Context (``ctx``) - the same object for every kind; methods check the declared permissions
------------------------------------------------------------------------------------------
``ctx.plugin``            {"id", "version", "sha256", "kind"}
``ctx.params``            settings: plugin.json ``settings`` defaults merged with the case's overrides
``ctx.case``              {"name", "case_number", "timezone"} (no paths)
``ctx.temp_dir``          a private scratch folder (deleted after the run) - the only place a plugin may write
``ctx.log(msg)``          a line in the plugin run log (shown on the Plugins page; capped)
``ctx.progress(done, total=None, message=None)``
``ctx.items(category=, ext=, mime=, name_like=, ids=, limit=)``   iterator of item dicts   [read_items]
``ctx.item(item_id)``     one item dict or None                                          [read_items]
``ctx.open(item_id)``     read-only seekable stream over an item's content               [read_items]
``ctx.artifacts(type=, item_id=, limit=)``   iterator of artifact dicts                  [read_artifacts]
``ctx.comms(channel=, limit=)``              iterator of communication rows              [read_artifacts]
``ctx.add_artifact(item_id, artifact(...))`` add a record to an item                     [write_artifacts]
``ctx.add_tag(item_id, tag_name, note=None)`` tag an item                                [write_tags]

Item dict: id, name, path (display path), ext, size, mime, category, md5, sha1, sha256, ctime, mtime, atime,
doc_time (epoch seconds, UTC, or None), status, evidence_id, parent_id, is_dir.

Permissions (plugin.json ``permissions``): read_items, read_artifacts, write_artifacts, write_tags. ``network`` is
always false: a plugin that asks for network access is refused at install, and socket creation is blocked in the
worker process (best effort - see the SDK documentation's "Isolation" section).
"""
from __future__ import annotations

import datetime as _dt
import math
import re
import shutil
import tempfile

API_VERSION = "1.0"
API_MAJOR, API_MINOR = 1, 0

KINDS = ("parser", "enricher", "report", "action")
PERMISSIONS = ("read_items", "read_artifacts", "write_artifacts", "write_tags")
ENTRY_POINTS = {"parser": "parse", "enricher": "enrich", "report": "report", "action": "action"}

#: limits applied when a result is validated (the host enforces them; documented for authors)
LIMITS = {
    "artifacts_per_call": 100_000, "comms_per_call": 200_000, "texts_per_call": 1_000, "tags_per_run": 200_000,
    "title_chars": 300, "locator_chars": 500, "type_chars": 64, "artifact_json_bytes": 256 * 1024,
    "text_chars": 2_000_000, "result_bytes": 64 * 1024 * 1024, "tag_chars": 100, "note_chars": 1000,
    "report_blocks": 2_000, "report_table_rows": 20_000, "log_lines": 500,
}
REPORT_BLOCKS = ("p", "subhead", "heading", "kv", "stats", "list", "table", "note")
TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+){0,5}$")


class PluginError(Exception):
    """Raised by the API for a misuse the plugin can catch (bad argument, item not found, ...)."""


class PermissionDenied(PluginError):
    """The plugin did not declare the permission this call needs (plugin.json ``permissions``)."""


# ----------------------------------------------------------------------------------------- values
def epoch(value) -> float | None:
    """Epoch seconds (UTC) from int/float seconds, a datetime (naive = UTC) or an ISO-8601 string; else None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.timestamp()
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00")
        try:
            d = _dt.datetime.fromisoformat(s)
        except ValueError:
            return None
        return epoch(d)
    return None


def _plain(v, depth: int = 0):
    """JSON-safe copy: bytes -> hex, datetime -> ISO, tuples/sets -> lists (sets sorted for determinism)."""
    if depth > 20:
        raise PluginError("value nested too deeply")
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _plain(x, depth + 1) for k, x in v.items()}
    if isinstance(v, (set, frozenset)):
        return sorted((_plain(x, depth + 1) for x in v), key=lambda x: repr(x))
    if isinstance(v, (list, tuple)):
        return [_plain(x, depth + 1) for x in v]
    raise PluginError(f"value of type {type(v).__name__} cannot be stored (use str, int, float, bool, list, dict)")


# ------------------------------------------------------------------------------------ constructors
def artifact(type: str, title: str, data: dict | None = None, ts=None, locator: str | None = None,  # noqa: A002
             category: str | None = None) -> dict:
    """One parsed record (same shape as the built-in parsers' ``analyser.extract.parsers.art``).

    type      dotted lower-case name, e.g. ``"myapp.event"``; built-in types (``"chat.message"``, ``"phone.call"``,
              ``"contact"``, ``"web.visit"`` ...) make the record appear in the matching built-in views.
    title     one-line summary (max 300 characters).
    data      dict of fields (JSON values; bytes become hex, datetimes ISO strings).
    ts        record time: epoch seconds UTC, a datetime (naive = UTC) or an ISO-8601 string.
    locator   where in the source the record came from (``"line=12"``, ``"table=msgs;rowid=4"``). Make it
              unique and STABLE per item: re-running the plugin updates records with the same locator in place.
    category  category for an unknown type (default from the type, else "Data File")."""
    from analyser.extract.parsers import art
    if not isinstance(type, str) or not TYPE_RE.match(type) or len(type) > LIMITS["type_chars"]:
        raise PluginError(f"artifact type {type!r} must be dotted lower-case (letters, digits, _), e.g. 'myapp.event'")
    a = art(type, epoch(ts), str(title or ""), _plain(dict(data or {})), str(locator) if locator is not None else None)
    if category:
        a["category"] = str(category)
    elif a["category"] == "Unknown":
        a["category"] = "Data File"
    return a


def comm(artifact_index: int, channel: str, sender: str, recipient: str, ts=None) -> dict:
    """A communication edge (who -> whom) for the Connections / Communications views, attached to the artifact at
    position ``artifact_index`` of the same result."""
    return {"channel": str(channel or "chat"), "sender": str(sender or ""), "recipient": str(recipient or ""),
            "ts": epoch(ts), "artifact_index": int(artifact_index)}


def text(value: str, locator: str | None = None, title: str | None = None) -> dict:
    """Text extracted from the item. Stored as a searchable ``plugin.text`` record of the item (full-text search
    finds it; the item's own extracted text is never replaced)."""
    return {"text": str(value or ""), "locator": locator, "title": title}


class Result:
    """What a parser (or an enricher / action, for records it creates on items) returns.

        r = api.Result()
        i = r.add_artifact(api.artifact("myapp.message", "Asha: hi", {...}, ts=..., locator="line=3"))
        r.add_comm(i, "chat", "asha", "bob", ts=...)
        r.add_text("free text found in the file")
        return r
    """

    def __init__(self):
        self.artifacts: list[dict] = []
        self.comms: list[dict] = []
        self.texts: list[dict] = []

    def add_artifact(self, a: dict) -> int:
        if not isinstance(a, dict) or "type" not in a:
            raise PluginError("add_artifact() expects api.artifact(...)")
        self.artifacts.append(a)
        return len(self.artifacts) - 1

    def add_comm(self, artifact_index: int, channel: str, sender: str, recipient: str, ts=None) -> None:
        self.comms.append(comm(artifact_index, channel, sender, recipient, ts))

    def add_comms_fanout(self, artifact_index: int, channel: str, sender: str, recipients, ts=None,
                         chat: str | None = None) -> None:
        """One edge per recipient (groups larger than 10 collapse to ``group:<chat>``, like built-in parsers)."""
        from analyser.extract.parsers import comm_fanout
        comm_fanout(self.comms, channel, sender, list(recipients or []), epoch(ts), artifact_index, chat)

    def add_text(self, value: str, locator: str | None = None, title: str | None = None) -> None:
        self.texts.append(text(value, locator, title))

    def to_dict(self) -> dict:
        return {"artifacts": self.artifacts, "comms": self.comms, "texts": self.texts}


# ------------------------------------------------------------------------------------- report model
def section(title: str, blocks: list[dict], summary: str | None = None) -> dict:
    """A report section (rendered to HTML / PDF / Word by the product's report renderer)."""
    return {"title": str(title or "Plugin section"), "summary": summary, "blocks": list(blocks or [])}


def p(text_: str, style: str = "normal") -> dict:
    return {"t": "p", "text": str(text_), "style": style if style in ("normal", "muted", "small", "lead", "strong")
            else "normal"}


def subhead(text_: str) -> dict:
    return {"t": "subhead", "text": str(text_)}


def heading(text_: str) -> dict:
    return {"t": "heading", "level": 3, "text": str(text_)}


def kv(rows) -> dict:
    """rows: list of (key, value) pairs or a dict."""
    items = rows.items() if isinstance(rows, dict) else rows
    return {"t": "kv", "rows": [{"k": str(k), "v": "" if v is None else str(v)} for k, v in items]}


def stats(items) -> dict:
    items = items.items() if isinstance(items, dict) else items
    return {"t": "stats", "items": [[str(k), "" if v is None else str(v)] for k, v in items]}


def bullet_list(items) -> dict:
    return {"t": "list", "items": [str(x) for x in items]}


def table(columns, rows, empty: str = "No rows.") -> dict:
    """columns: list of labels (or {"label", "mono", "align"} dicts); rows: list of lists (values become text)."""
    cols = []
    for c in columns:
        if isinstance(c, dict):
            cols.append({"label": str(c.get("label") or ""), "mono": bool(c.get("mono")),
                         "align": "right" if c.get("align") == "right" else None})
        else:
            cols.append({"label": str(c), "mono": False, "align": None})
    return {"t": "table", "columns": cols, "rows": [["" if v is None else str(v) for v in r] for r in rows],
            "empty": str(empty)}


def note(text_: str, tone: str = "info") -> dict:
    return {"t": "note", "text": str(text_), "tone": "warn" if tone == "warn" else "info"}


def action_result(message: str, section_: dict | None = None) -> dict:
    """What an action returns: a message for the examiner and, optionally, a section to show / export."""
    return {"message": str(message or ""), "section": section_}


# ---------------------------------------------------------------------------------------- helpers
def copy_to_temp(stream, ctx, name: str = "item.bin") -> str:
    """Copy a stream to a file in ``ctx.temp_dir`` and return its path (for libraries that need a real file, e.g.
    sqlite3). The file is deleted with the scratch folder after the run."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "item.bin"
    fd, path = tempfile.mkstemp(prefix="p_", suffix="_" + safe, dir=ctx.temp_dir)
    import os
    with os.fdopen(fd, "wb") as out:
        stream.seek(0)
        shutil.copyfileobj(stream, out, 1024 * 1024)
    return path


__all__ = ["API_VERSION", "KINDS", "PERMISSIONS", "LIMITS", "PluginError", "PermissionDenied", "Result", "artifact",
           "comm", "text", "epoch", "section", "p", "subhead", "heading", "kv", "stats", "bullet_list", "table", "note",
           "action_result", "copy_to_temp"]
