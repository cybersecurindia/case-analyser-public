"""App data renderer of the data export: parsed records (artifacts) as CSV + XLSX + offline HTML.

Layout under ``out_dir`` (docs/validation/data-export.md, "App data"):
  Chats/<App>/_conversations.csv|.xlsx         one row per conversation of that app
  Chats/<App>/<Conversation>/messages.csv|.xlsx|.html (+ messages_page0002.html ... per 5,000 messages)
  Chats/<App>/<Conversation>/attachments/<item id>_<name>   natives written by the engine's copy_native callback
  Chats/index.html
  Calls/  Contacts/  Locations/ (+ locations.kml)  Web history/  Financial transactions/  Accounts and devices/
        <section>.csv|.xlsx|.html
  Other artifacts/<record type>/<record type>.csv|.xlsx|.html
  App data.html                                  index of every HTML page written
Recovered database records (db.recovered_record / sqlite.recovered_record) are NOT rendered here: see
deleted_db.deleted_db_records.

Attachment rule (agreed with the engine, DX-1): the renderer decides the destination
``<conversation folder>/attachments/<item id>_<safe name>`` and calls ``copy_native(item_id, dest_abs_path)``; the
engine writes the native there (same reading / hashing / timestamp code as every other exported file) and returns
a dict (``{"status": "exported"|"manifest_only"|"skipped"|"failed", "reason"?, "sha256"?}``) or None (= exported
when the file exists afterwards). It may raise; the failure is recorded on the message and the export goes on. The
HTML links ``attachments/<file>`` relative to the conversation folder, so the folder can be moved or burned to disc.
Without ``copy_native`` attachments are listed by name only.
"""
from __future__ import annotations

import json
import os
import time
from xml.sax.saxutils import escape as xml_escape

from analyser.api.util import chunks, qmarks

from . import htmlpages as H
from .common import (RECOVERED_DB_TYPES, Clock, CsvOut, Marks, Names, RenderError, XlsxOut, deleted_label,
                     file_record, load_data, query_where, safe_name, text_of)

FORMATS = ("csv", "xlsx", "html", "kml")
DEFAULT_FORMATS = ("csv", "xlsx", "html")
BATCH = 500
MAX_DATA_COLS = 40
SAMPLE = 2000

# section key, folder / file label, artifact types ('x.*' = prefix), preferred data keys (column order)
SECTIONS = [
    ("chats", "Chats", ["chat.message"], []),
    ("calls", "Calls", ["phone.call", "call.*", "call"],
     ["number", "phone", "name", "contact", "direction", "type", "call_type", "status", "duration", "duration_s",
      "app", "account", "sim"]),
    ("contacts", "Contacts", ["contact", "contact.*", "phone.contact"],
     ["name", "display_name", "phone", "phones", "number", "numbers", "email", "emails", "organization", "app",
      "account"]),
    ("locations", "Locations", ["location.*", "media.gps", "phone.location"],
     ["lat", "latitude", "lon", "lng", "longitude", "accuracy", "altitude", "address", "name", "place", "source",
      "app"]),
    ("web", "Web history", ["web.*", "browser.*"],
     ["url", "title", "query", "visit_count", "browser", "app", "profile", "referrer"]),
    ("finance", "Financial transactions", ["finance.*", "payment.*"],
     ["amount", "currency", "direction", "type", "counterparty", "payee", "payer", "account", "reference", "status",
      "narration", "app"]),
    ("accounts", "Accounts and devices", ["account.*", "phone.account", "phone.device", "device.*"],
     ["app", "service", "username", "user", "email", "phone_number", "account", "name", "make", "model", "imei",
      "imsi", "serial", "os"]),
]
SECTION_LABEL = {k: label for k, label, _, _ in SECTIONS} | {"other": "Other artifacts"}
NOTE_DERIVED = ("Derived listing of parsed records; the original data is not modified. Every row is traceable to its "
                "record ID, source item, virtual path, SHA-256 and locator. Direction 'out' / 'in' is as recorded by "
                "the source or derived conservatively (see the Conversations view documentation); deleted / "
                "recovered markers are as recorded by the parser or extraction tool.")


def _section_of(typ: str) -> str:
    for key, _, types, _ in SECTIONS:
        for t in types:
            if (t.endswith(".*") and typ.startswith(t[:-1])) or typ == t:
                return key
    return "other"


def _con(case):
    return getattr(case, "db", case)


def _case_info(con) -> dict:
    try:
        return {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    except Exception:  # noqa: BLE001
        return {}


class _Ctx:
    def __init__(self, case, out_dir, formats, tz, copy_native, generated_at, actor, page_size, progress, cancel):
        self.con = _con(case)
        self.out_dir = os.path.abspath(out_dir)
        fm = [str(f).lower() for f in (formats or DEFAULT_FORMATS)]
        bad = [f for f in fm if f not in FORMATS]
        if bad:
            raise RenderError(f"Unknown app data format(s): {', '.join(bad)}")
        self.formats = set(fm)
        self.clock = Clock(tz)
        self.copy_native = copy_native
        self.gen = float(time.time() if generated_at is None else generated_at)
        self.actor = actor
        self.page_size = int(page_size or H.PAGE_SIZE)
        self.progress = progress
        self.cancel = cancel
        self.files: list[dict] = []
        self.rows: dict[str, int] = {}
        self.warnings: list[str] = []
        self.att = {"linked": 0, "exported": 0, "not_exported": 0, "unresolved": 0}
        self.done = 0
        self.marks = Marks(self.con)
        self.ci = _case_info(self.con)
        self.html_index: list[tuple[str, list]] = []
        self._ev = {r[0]: r[1] for r in self.con.execute("SELECT id, label FROM evidence")}
        self._items: dict[int, tuple] = {}
        self.has_links = bool(self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='phone_links'").fetchone())

    def tick(self, n=1):
        self.done += n
        if self.cancel is not None and self.cancel():
            raise _Cancelled()
        if self.progress and self.done % 1000 < n:
            self.progress(self.done)

    def items(self, ids) -> dict[int, tuple]:
        want = [i for i in set(ids) if i is not None and i not in self._items]
        for part in chunks(sorted(want)):
            for r in self.con.execute(f"SELECT id, vpath, sha256, evidence_id, name, parent_id FROM items "
                                      f"WHERE id IN ({qmarks(len(part))})", part):
                self._items[r[0]] = tuple(r)
        return {i: self._items.get(i) for i in ids}

    def record(self, path, kind, section, rows=None, **extra):
        self.files.append(file_record(self.out_dir, path, kind, section, rows, **extra))

    def source_rows(self, title: str, extra: list | None = None) -> list[tuple[str, object]]:
        from analyser.core.case import TOOL_NAME, TOOL_VERSION
        from datetime import datetime, timezone
        rows = [("Export", title), ("Case", self.ci.get("name")), ("Case number", self.ci.get("case_number")),
                ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
                ("Generated at (UTC)", datetime.fromtimestamp(self.gen, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
                ("Generated by", self.actor or "(not recorded)"),
                ("Time zone of date cells", f"{self.clock.label}. Excel stores no time zone: date-time cells show "
                                            f"the wall-clock time in {self.clock.label}; the column headers repeat "
                                            "the zone. The 'Time (UTC)' column gives the same instant in UTC.")]
        rows += list(extra or [])
        rows.append(("Derived data", NOTE_DERIVED))
        return [(k, v) for k, v in rows if v not in (None, "")]

    def html_meta(self, extra: list[tuple[str, str, bool]]) -> list[tuple[str, str, bool]]:
        from analyser.core.case import TOOL_NAME, TOOL_VERSION
        return [("Case", self.ci.get("name") or "", False), ("Case number", self.ci.get("case_number") or "", False),
                *extra, ("Times shown in", self.clock.label + " (hover a time for UTC)", False),
                ("Produced with", f"{TOOL_NAME} {TOOL_VERSION} on {Clock.utc(self.gen)}", False)]


class _Cancelled(Exception):
    pass


# ============================================================================== public
def app_data(case, query: dict | None, out_dir: str, formats=DEFAULT_FORMATS, tz: str | None = "Asia/Kolkata", *,
             copy_native=None, generated_at: float | None = None, actor: str | None = None,
             sections: list[str] | None = None, page_size: int = H.PAGE_SIZE, progress=None, cancel=None) -> dict:
    """Render the parsed records selected by ``query`` (see common.query_where) under ``out_dir``.

    formats: subset of csv, xlsx, html, kml (kml = locations as Google Earth placemarks; also written with html).
    sections: subset of chats, calls, contacts, locations, web, finance, accounts, other (default all).
    copy_native(item_id, dest_abs_path): see the module docstring. progress(n_records) / cancel() -> bool optional.
    Returns {files: [{path (relative to out_dir, '/'), kind, section, rows, bytes, sha256}], rows: {section: n},
    conversations, attachments: {linked, exported, not_exported, unresolved}, warnings, zone, cancelled}."""
    ctx = _Ctx(case, out_dir, formats, tz, copy_native, generated_at, actor, page_size, progress, cancel)
    want = set(sections or [*(k for k, *_ in SECTIONS), "other"])
    unknown = want - set(SECTION_LABEL)
    if unknown:
        raise RenderError(f"Unknown app data section(s): {', '.join(sorted(unknown))}")
    where, params, record_level = query_where(ctx.con, query)
    rec = ", ".join(f"'{t}'" for t in RECOVERED_DB_TYPES)
    by_type: dict[str, int] = {}
    for t, n in ctx.con.execute(f"SELECT a.type, COUNT(*) FROM artifacts a WHERE ({where}) AND a.type NOT IN ({rec}) "
                                f"GROUP BY a.type ORDER BY a.type", params):
        by_type[t] = n
    groups: dict[str, list[str]] = {}
    for t in sorted(by_type):
        groups.setdefault(_section_of(t), []).append(t)
    os.makedirs(ctx.out_dir, exist_ok=True)
    cancelled = False
    convs = 0
    try:
        if "chats" in want and groups.get("chats"):
            convs = _chats(ctx, where, params, record_level)
        for key, label, _, pref in SECTIONS[1:]:
            if key in want and groups.get(key):
                _table_section(ctx, key, label, groups[key], pref, where, params,
                               os.path.join(ctx.out_dir, label), safe_name(label))
        if "other" in want and groups.get("other"):
            links = []
            for t in groups["other"]:
                folder = os.path.join(ctx.out_dir, "Other artifacts", safe_name(t))
                _table_section(ctx, "other", t, [t], [], where, params, folder, safe_name(t), index=links)
            ctx.html_index.append(("Other artifacts", links))
    except _Cancelled:
        cancelled = True
    if "html" in ctx.formats and ctx.html_index and not cancelled:
        p = os.path.join(ctx.out_dir, "App data.html")
        H.write_index(p, "App data", ctx.html_meta([]), ctx.html_index)
        ctx.record(p, "html", "index")
    return {"files": ctx.files, "rows": ctx.rows, "conversations": convs, "attachments": ctx.att,
            "warnings": ctx.warnings, "zone": ctx.clock.label, "cancelled": cancelled}


# ============================================================================== chats
def _chats(ctx: _Ctx, where: str, params: list, record_level: bool) -> int:
    from ... import conversations as CV
    con = ctx.con
    keys = {(r[0], r[1]) for r in con.execute(
        f"SELECT DISTINCT a.item_id, {CV.CHAT_EXPR} FROM artifacts a WHERE a.type = 'chat.message' AND ({where})",
        params)}
    idx = CV.conversation_index(con)
    convs = [idx[k] for k in keys if k in idx]
    missing = len(keys) - len(convs)
    if missing:
        ctx.warnings.append(f"{missing} conversation(s) skipped: source item not found")

    def app_of(c):
        return str(c.get("app") or (c.get("platform") or "other").title())
    convs.sort(key=lambda c: (app_of(c).lower(), str(c["display_name"]).lower(), c["item_id"], c["chat"]))
    chats_dir = os.path.join(ctx.out_dir, "Chats")
    app_names, folder_names = Names(), {}
    by_app: dict[str, list] = {}
    for c in convs:
        a = app_of(c)
        if a not in folder_names:
            folder_names[a] = (app_names.take(safe_name(a, 60)), Names())
        by_app.setdefault(a, []).append(c)
    index_links = []
    total_msgs = 0
    for a, cl in by_app.items():
        afolder, cnames = folder_names[a]
        adir = os.path.join(chats_dir, afolder)
        os.makedirs(adir, exist_ok=True)
        summary = []
        for c in cl:
            cfolder = cnames.take(safe_name(c["display_name"], 80))
            cdir = os.path.join(adir, cfolder)
            n, pages = _conversation(ctx, c, cdir, where, params, record_level, f"{a} \u2014 {c['display_name']}")
            total_msgs += n
            summary.append((c, cfolder, n))
            if pages:
                index_links.append((f"{a} \u2014 {c['display_name']}", f"{afolder}/{cfolder}/{pages[0]}",
                                    f"{n:,} messages, {c['platform']}"))
        _conv_index(ctx, a, adir, summary)
    ctx.rows["chats"] = total_msgs
    if "html" in ctx.formats and index_links:
        p = os.path.join(chats_dir, "index.html")
        H.write_index(p, "Chats", ctx.html_meta([]), [("Conversations", index_links)])
        ctx.record(p, "html", "chats")
        ctx.html_index.append(("Chats", [(lab, "Chats/" + href, d) for lab, href, d in index_links]))
    return len(convs)


def _conv_index(ctx: _Ctx, app: str, adir: str, summary):
    head = ["Conversation", "Folder", "Platform", "Custodian", "Participants", "Messages exported",
            "Messages in conversation", f"First message ({ctx.clock.label})", f"Last message ({ctx.clock.label})",
            "Owner (device account)", "Owner basis", "Source item ID", "Source path (virtual)", "Source SHA-256"]
    items = ctx.items([c["item_id"] for c, _, _ in summary])

    def vals(c, folder, n, xl=False):
        it = items.get(c["item_id"]) or (None, c.get("vpath"), None)
        first = c["first"] if xl else ctx.clock.local(c["first"])
        last = c["last"] if xl else ctx.clock.local(c["last"])
        return [c["display_name"], folder, c["platform"], c.get("custodian"), "; ".join(c["participants"]), n,
                c["message_count"], first, last, c.get("owner"), c.get("owner_basis"), c["item_id"], it[1], it[2]]
    if "csv" in ctx.formats:
        p = os.path.join(adir, "_conversations.csv")
        w = CsvOut(p, head)
        for c, folder, n in summary:
            w.row(vals(c, folder, n))
        w.close()
        ctx.record(p, "csv", "chats", w.rows)
    if "xlsx" in ctx.formats:
        p = os.path.join(adir, "_conversations.xlsx")
        x = XlsxOut(p, ctx.clock)
        types = ["text", "text", "short", "text", "long", "int", "int", "date", "date", "text", "short", "int", "path",
                 "hash"]
        labels = [h if t != "date" else h.rsplit(" (", 1)[0] for h, t in zip(head, types)]
        sh = x.sheet("Conversations", [(f"c{i}", lab, t) for i, (lab, t) in enumerate(zip(labels, types))])
        for c, folder, n in summary:
            sh.append(vals(c, folder, n, xl=True))
        x.save(ctx.source_rows(f"Conversations \u2014 {app}"), ctx.gen)
        ctx.record(p, "xlsx", "chats", sh.rows)


MSG_HEAD = ["#", "Time ({zone})", "Time (UTC)", "Direction", "Sender", "Recipient(s)", "Message", "Attachments",
            "Attachment files (relative path)", "Deleted / recovered", "Tags", "Key evidence (rank)", "Record ID",
            "Locator in source", "Source item ID"]
MSG_XL_TYPES = ["int", "date", "text", "short", "text", "text", "long", "text", "path", "text", "text", "int", "int",
                "text", "int"]


def _recipients(d: dict) -> str:
    for k in ("recipients", "recipient", "to"):
        v = d.get(k)
        if v:
            if isinstance(v, list):
                return "; ".join(text_of(x.get("name") or x.get("identifier") or x) if isinstance(x, dict)
                                 else text_of(x) for x in v)
            return text_of(v)
    return ""


def _conversation(ctx: _Ctx, c: dict, cdir: str, where, params, record_level: bool, title: str):
    from ... import conversations as CV
    con = ctx.con
    ids = CV.conversation_ids(con, c)
    if record_level:
        sel = {r[0] for r in con.execute(
            f"SELECT a.id FROM artifacts a WHERE a.item_id = ? AND a.type = 'chat.message' AND {CV.CHAT_EXPR} = ? "
            f"AND ({where})", (c["item_id"], c["chat"], *params))}
        ids = [i for i in ids if i in sel]
    os.makedirs(cdir, exist_ok=True)
    src = ctx.items([c["item_id"]]).get(c["item_id"]) or (c["item_id"], c.get("vpath"), None, None, None, None)
    head = [h.replace("{zone}", ctx.clock.label) for h in MSG_HEAD]
    csvw = CsvOut(os.path.join(cdir, "messages.csv"), head) if "csv" in ctx.formats else None
    xl = sh = None
    if "xlsx" in ctx.formats:
        xl = XlsxOut(os.path.join(cdir, "messages.xlsx"), ctx.clock)
        labels = [h if t != "date" else "Time" for h, t in zip(head, MSG_XL_TYPES)]
        sh = xl.sheet("Messages", [(f"m{i}", lab, t) for i, (lab, t) in enumerate(zip(labels, MSG_XL_TYPES))])
    pager = None
    if "html" in ctx.formats:
        meta = ctx.html_meta([
            ("App", f"{c.get('app') or c['platform']}", False),
            ("Participants", "; ".join(c["participants"]), False),
            ("Device owner / exporting account", f"{c['owner']} (basis: {c['owner_basis']})" if c.get("owner")
             else "not determined (messages shown as received unless the source records the direction)", False),
            ("Custodian", c.get("custodian") or "", False),
            ("Source", f"item {c['item_id']} \u2014 {src[1] or ''}", True),
            ("Source SHA-256", src[2] or "", True),
            ("Messages", f"{len(ids):,}" + ("" if len(ids) == c["message_count"] else
                                             f" of {c['message_count']:,} (export filter)"), False)])
        pager = H.Pager(cdir, "messages", title, meta, len(ids), ctx.page_size)
    att_done: dict[int, dict] = {}
    names = Names()
    seq = 0
    for part in chunks(ids, BATCH):
        rows = {r[0]: r for r in con.execute(
            f"SELECT id, ts, data, locator FROM artifacts WHERE id IN ({qmarks(len(part))})", part)}
        tags, ke = ctx.marks.of(part)
        links: dict[int, list] = {}
        if ctx.has_links:
            for aid, iid, nm, basis in con.execute(
                    f"SELECT artifact_id, item_id, name, basis FROM phone_links WHERE artifact_id IN "
                    f"({qmarks(len(part))}) ORDER BY artifact_id, item_id", part):
                links.setdefault(aid, []).append((iid, nm, f"phone_link:{basis}"))
        for aid in part:
            r = rows.get(aid)
            if r is None:
                continue
            seq += 1
            d = load_data(r[2])
            direction = CV.direction(d, c)
            atts = _attachments(ctx, d, src, links.get(aid, []), cdir, att_done, names)
            status = deleted_label(d)
            text = d.get("text") if isinstance(d.get("text"), str) else text_of(d.get("text"))
            sender = text_of(d.get("sender"))
            rcpt = _recipients(d)
            att_names = "; ".join(a["name"] for a in atts)
            att_rel = "; ".join(a["rel"] for a in atts if a.get("rel"))
            if csvw:
                csvw.row([seq, ctx.clock.local(r[1]), Clock.utc(r[1]), direction, sender, rcpt, text, att_names,
                          att_rel, status, tags.get(aid), ke.get(aid), aid, r[3], c["item_id"]])
            if sh is not None:
                sh.append([seq, r[1], Clock.utc(r[1]), direction, sender, rcpt, text, att_names, att_rel, status,
                           tags.get(aid), ke.get(aid), aid, r[3], c["item_id"]])
            if pager:
                pager.add(H.bubble({"seq": seq, "direction": direction, "sender": sender, "recipients": rcpt,
                                    "text": text, "local": ctx.clock.local(r[1]), "utc": Clock.utc(r[1]),
                                    "status": status, "tags": tags.get(aid), "ke_rank": ke.get(aid), "aid": aid,
                                    "attachments": atts}))
        ctx.tick(len(part))
    if csvw:
        csvw.close()
        ctx.record(csvw.path, "csv", "chats", csvw.rows, conversation=c["display_name"], source_item_id=c["item_id"])
    if xl:
        trunc = xl.save(ctx.source_rows(title, [("Conversation", c["display_name"]),
                                                ("Source", f"item {c['item_id']} {src[1] or ''}"),
                                                ("Source SHA-256", src[2])]), ctx.gen)
        ctx.record(xl.path, "xlsx", "chats", sh.rows, conversation=c["display_name"], source_item_id=c["item_id"])
        if trunc:
            ctx.warnings.append(f"Chat '{c['display_name']}': more rows than Excel allows; the XLSX is truncated, "
                                "the CSV and HTML are complete")
    pages = []
    if pager:
        for p in pager.close():
            ctx.record(p, "html", "chats", None, conversation=c["display_name"], source_item_id=c["item_id"])
            pages.append(os.path.basename(p))
    for a in att_done.values():
        if a.get("rel") and a.get("exported"):
            ctx.record(os.path.join(cdir, a["rel"]), "attachment", "chats", None, item_id=a["item_id"],
                       conversation=c["display_name"])
    return seq, pages


def _att_names(d: dict) -> list[str]:
    from ... import conversations as CV
    out = list(CV.attachments_of(d))
    for ref in d.get("attachment_refs") or []:
        if isinstance(ref, dict):
            fn = ref.get("filename") or ref.get("local_path")
            if fn and fn not in out:
                out.append(str(fn))
    seen, res = set(), []
    for n in out:
        if n not in seen:
            seen.add(n)
            res.append(n)
    return res


def _resolve_path(ctx: _Ctx, src: tuple, name: str) -> tuple[int | None, str | None]:
    """Attachment name / path -> (item id, basis) by exact virtual path: the path (and its shorter tails) resolved
    against the folder of the source database / chat file and each of its parent folders. Deterministic: the longest
    path tail wins, then the closest folder. Only the indexed exact-vpath lookup is used (no fuzzy name matching
    across the evidence)."""
    cache = ctx.__dict__.setdefault("_path_cache", {})
    key = (src[0], name)
    if key in cache:
        return cache[key]
    vpath = src[1] or ""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or not vpath:
        cache[key] = (None, None)
        return cache[key]
    dirs = []
    d = vpath.rsplit("/", 1)[0] if "/" in vpath else ""
    while d:
        dirs.append(d)
        if "/" not in d or d.endswith(":"):
            break
        d = d.rsplit("/", 1)[0]
    cands = []
    for k in range(len(parts)):
        tail = "/".join(parts[k:])
        for di, dd in enumerate(dirs):
            if k == len(parts) - 1 and di > 0:
                continue      # a bare file name only next to the source (sibling), never in a parent folder
            cands.append((k, di, f"{dd}/{tail}"))
    found = {}
    for part in chunks([c[2] for c in cands]):
        for iid, vp in ctx.con.execute(f"SELECT id, vpath FROM items WHERE vpath IN ({qmarks(len(part))}) "
                                       f"AND COALESCE(is_dir, 0) = 0", part):
            found[vp] = iid
    for k, di, vp in cands:
        if vp in found:
            cache[key] = (found[vp], "sibling" if k == len(parts) - 1 else "relative_path")
            return cache[key]
    cache[key] = (None, None)
    return cache[key]


def _attachments(ctx: _Ctx, d: dict, src: tuple, linked: list, cdir: str, done: dict, names: Names) -> list[dict]:
    out = []
    used_items = set()
    for iid, nm, basis in linked:
        out.append(_att_export(ctx, iid, nm, basis, cdir, done, names))
        used_items.add(iid)
    linked_names = {str(nm).lower() for _, nm, _ in linked if nm}
    for n in _att_names(d):
        base = n.replace("\\", "/").rsplit("/", 1)[-1]
        if base.lower() in linked_names or n.lower() in linked_names:
            continue
        iid, basis = _resolve_path(ctx, src, n)
        if iid is None or iid in used_items:
            if iid is None:
                ctx.att["unresolved"] += 1
                out.append({"name": base or n, "rel": None, "status": "file not found in the case"})
            continue
        used_items.add(iid)
        out.append(_att_export(ctx, iid, base or n, basis, cdir, done, names))
    return out


def _att_export(ctx: _Ctx, iid: int, name, basis: str, cdir: str, done: dict, names: Names) -> dict:
    ctx.att["linked"] += 1
    if iid in done:
        a = dict(done[iid])
        a["name"] = name or a["name"]
        return a
    it = ctx.items([iid]).get(iid)
    nm = str(name or (it[4] if it else None) or f"item{iid}")
    a = {"name": nm, "item_id": iid, "basis": basis, "rel": None, "status": "not exported", "exported": False}
    if ctx.copy_native is None:
        a["status"] = "natives not included in this export"
        ctx.att["not_exported"] += 1
    else:
        fname = names.take(safe_name(f"{iid}_{(it[4] if it and it[4] else nm).replace('/', '_')}", 120))
        rel = f"attachments/{fname}"
        dest = os.path.join(cdir, "attachments", fname)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            res = ctx.copy_native(iid, dest)
        except Exception as e:  # noqa: BLE001 - recorded on the message, the export goes on
            res = {"status": "failed", "reason": f"{type(e).__name__}: {e}"}
        st = (res or {}).get("status") if isinstance(res, dict) else None
        if (st in (None, "exported", "ok", "verified")) and os.path.isfile(dest):
            a.update(rel=rel, status="exported", exported=True)
            ctx.att["exported"] += 1
        else:
            reason = (res or {}).get("reason") if isinstance(res, dict) else None
            a["status"] = f"{st or 'not exported'}" + (f": {reason}" if reason else "")
            ctx.att["not_exported"] += 1
    done[iid] = a
    return a


# ============================================================================== record tables
FIXED_HEAD = [("aid", "Record ID", "int"), ("type", "Record type", "short"), ("time", "Time", "date"),
              ("utc", "Time (UTC)", "text"), ("title", "Summary", "long")]
TAIL_HEAD = [("status", "Deleted / recovered", "text"), ("tags", "Tags", "text"), ("ke", "Key evidence (rank)", "int"),
             ("more", "Other fields (JSON)", "long"), ("src", "Source item ID", "int"),
             ("vpath", "Source path (virtual)", "path"), ("sha", "Source SHA-256", "hash"),
             ("ev", "Evidence", "text"), ("loc", "Locator in source", "text")]


def _keys(con, where, params, types, pref) -> tuple[list[str], bool]:
    seen, keys = set(), []
    more = False
    tq = f"a.type IN ({qmarks(len(types))})"
    found = []
    for (raw,) in con.execute(f"SELECT a.data FROM artifacts a WHERE ({where}) AND {tq} ORDER BY a.id LIMIT {SAMPLE}",
                              (*params, *types)):
        for k in load_data(raw).keys():
            if k not in seen:
                seen.add(k)
                found.append(k)
    ordered = [k for k in pref if k in seen] + [k for k in found if k not in pref]
    for k in ordered:
        if len(keys) < MAX_DATA_COLS:
            keys.append(k)
        else:
            more = True
    return keys, more


def _lat_lon(d: dict):
    def num(*ks):
        for k in ks:
            v = d.get(k)
            try:
                if v not in (None, "") and not isinstance(v, bool):
                    return float(v)
            except (TypeError, ValueError):
                continue
        return None
    lat, lon = num("lat", "latitude"), num("lon", "lng", "longitude")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return lat, lon


def _table_section(ctx: _Ctx, key: str, label: str, types: list[str], pref: list[str], where, params, folder: str,
                   stem: str, index: list | None = None):
    con = ctx.con
    tq = f"a.type IN ({qmarks(len(types))})"
    total = con.execute(f"SELECT COUNT(*) FROM artifacts a WHERE ({where}) AND {tq}", (*params, *types)).fetchone()[0]
    if not total:
        return
    keys, more = _keys(con, where, params, types, pref)
    kset = set(keys)
    os.makedirs(folder, exist_ok=True)
    head = [x[1] if x[0] != "time" else f"Time ({ctx.clock.label})" for x in FIXED_HEAD] + keys + \
           [x[1] for x in TAIL_HEAD if x[0] != "more" or more]
    tail = [x for x in TAIL_HEAD if x[0] != "more" or more]
    csvw = CsvOut(os.path.join(folder, f"{stem}.csv"), head) if "csv" in ctx.formats else None
    xl = sh = None
    if "xlsx" in ctx.formats:
        xl = XlsxOut(os.path.join(folder, f"{stem}.xlsx"), ctx.clock)
        sh = xl.sheet(label, [*FIXED_HEAD, *((f"d:{k}", k, "text") for k in keys), *tail])
    pager = None
    if "html" in ctx.formats:
        meta = ctx.html_meta([("Record types", ", ".join(types), False), ("Records", f"{total:,}", False)])
        pager = H.Pager(folder, stem, label if key != "other" else f"Other artifacts \u2014 {label}", meta, total,
                        ctx.page_size, wide=True, table_head=H.table_head(head))
    kml = None
    if key == "locations" and ({"kml", "html"} & ctx.formats):
        kml_path = os.path.join(folder, f"{stem}.kml")
        kml = open(kml_path, "w", encoding="utf-8", newline="\n")
        kml.write('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
                  f"<name>{xml_escape(label)}</name><description>{xml_escape(NOTE_DERIVED)}</description>\n")
        kml_n = 0
    last = -1
    n = 0
    while True:
        batch = con.execute(f"SELECT a.id, a.type, a.ts, a.title, a.data, a.locator, a.item_id FROM artifacts a "
                            f"WHERE ({where}) AND {tq} AND a.id > ? ORDER BY a.id LIMIT {BATCH}",
                            (*params, *types, last)).fetchall()
        if not batch:
            break
        last = batch[-1][0]
        ids = [r[0] for r in batch]
        tags, ke = ctx.marks.of(ids)
        items = ctx.items([r[6] for r in batch])
        for aid, typ, ts, title, raw, loc, iid in batch:
            d = load_data(raw)
            it = items.get(iid) or (iid, None, None, None, None, None)
            status = deleted_label(d, typ)
            extra = {k: v for k, v in d.items() if k not in kset}
            tvals = {"status": status, "tags": tags.get(aid), "ke": ke.get(aid),
                     "more": json.dumps(extra, ensure_ascii=False, sort_keys=True, default=str) if more and extra
                     else None, "src": iid, "vpath": it[1], "sha": it[2], "ev": ctx._ev.get(it[3]), "loc": loc}
            dvals = [text_of(d.get(k)) if isinstance(d.get(k), (dict, list)) else d.get(k) for k in keys]
            if csvw:
                csvw.row([aid, typ, ctx.clock.local(ts), Clock.utc(ts), title, *dvals, *(tvals[x[0]] for x in tail)])
            if sh is not None:
                sh.append([aid, typ, ts, Clock.utc(ts), title, *dvals, *(tvals[x[0]] for x in tail)])
            if pager:
                pager.add(H.table_row([aid, typ, ctx.clock.local(ts), Clock.utc(ts), title, *dvals,
                                       *(tvals[x[0]] for x in tail)], deleted=bool(status)))
            if kml is not None:
                ll = _lat_lon(d)
                if ll:
                    when = Clock.utc(ts)
                    stamp = (f"<TimeStamp><when>{when[:10]}T{when[11:19]}Z</when></TimeStamp>" if when else "")
                    desc = f"Record {aid} ({typ}); source item {iid} {it[1] or ''}; {ctx.clock.local(ts)}"
                    kml.write(f"<Placemark><name>{xml_escape(text_of(title) or typ)}</name>{stamp}"
                              f"<description>{xml_escape(desc)}</description><Point><coordinates>"
                              f"{ll[1]:.7f},{ll[0]:.7f}</coordinates></Point></Placemark>\n")
                    kml_n += 1
            n += 1
        ctx.tick(len(batch))
    ctx.rows[key if key != "other" else f"other:{label}"] = n
    sec = key
    if csvw:
        csvw.close()
        ctx.record(csvw.path, "csv", sec, csvw.rows, types=types)
    if xl:
        if xl.save(ctx.source_rows(label, [("Record types", ", ".join(types))]), ctx.gen):
            ctx.warnings.append(f"{label}: more rows than Excel allows; the XLSX is truncated, the CSV is complete")
        ctx.record(xl.path, "xlsx", sec, sh.rows, types=types)
    if pager:
        pages = pager.close()
        for p in pages:
            ctx.record(p, "html", sec, None, types=types)
        rel = os.path.relpath(pages[0], ctx.out_dir).replace(os.sep, "/")
        if index is not None:
            index.append((label, rel, f"{n:,} records"))
        else:
            ctx.html_index.append((label, [(label, rel, f"{n:,} records")]))
    if kml is not None:
        kml.write("</Document></kml>\n")
        kml.close()
        ctx.record(kml_path, "kml", sec, kml_n, types=types)
