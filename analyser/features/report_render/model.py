"""Report model (docs/FEATURES_B1.md §8): one plain-dict document built once from the case.

HTML, PDF and DOCX renderers consume the same model, so every format contains identical content in identical
order. The model is a pure function of (case state, settings, report id, generation time): building it twice
for the same inputs gives the same result, which makes the rendered files reproducible.

Block types (``t``):
  p        {text, style: normal|muted|small|lead|strong|strongc (strong, continuing a run of strong lines)}
  subhead  {text}
  heading  {level 2|3, anchor, text}                          (in TOC / outline)
  kv       {rows: [{k, v, mono}]}
  stats    {items: [[label, value]]}
  list     {items: [str]}
  table    {columns: [{label, w, mono, align, hash}], rows: [[str]], empty, total_row?}
  note     {text, tone: info|warn}
  meta     {sig, sig_label, text}                              (finding badge line)
  comment  {text}                                              (examiner narrative)
  excerpt  {text, lines: [{k, v, mono}]}                       (verbatim text block + hash lines)
  chat     {title, lines: [{ts, sender, text}], hash_lines}
  hex      {rows: [{offset, hex, ascii}], hash_lines, note}
  image    {jpeg: bytes, w, h, caption}
  finding  {anchor, heading, level 3, ref, sig, sig_label, blocks: [...]}
  rich     {style: sig|source|ident, parts: [{text, bold?, mono?, muted?, color?, href?}]}   (one mixed-format line)
  findings_list {rows: [{ref, title, line, sig, sig_label, anchor}]}   (executive summary; page refs in PDF/DOCX)
  refblock {anchor, ref, title, note, blocks: [...]}           (annex block of one finding; not a TOC heading)

Layouts (settings.layout): "readable" (default) keeps the main body short - narrative, capped excerpt, one source
line - and moves the full provenance/linked-data tables to annexes under the same reference number (F-001 ...);
"detailed" prints those tables inline with each finding. Excerpt/chat/hex blocks may carry `caption` and `more`.
"""
from __future__ import annotations

import hashlib
import io
import json
from datetime import timezone

from analyser.core.audit_chain import report_statement
from analyser.core.case import TOOL_NAME, TOOL_VERSION

from . import common as C

DEFAULT_TITLE = "Forensic examination report"
DEFAULT_MARKING = "CONFIDENTIAL \u2014 LAW ENFORCEMENT SENSITIVE"
FORMATS = ("html", "pdf", "docx")
INCLUDE_DEFAULTS = {"cover": True, "toc": True, "case_summary": True, "evidence": True, "methodology": True,
                    "findings": True, "linked_data": True, "excerpts": True, "thumbnails": True,
                    "search_terms": None, "hash_hits": True, "audit_summary": True, "notes": None,
                    "exceptions": True, "chronology": False, "qa_review": None, "diary": False,
                    "tar": False, "tags": False, "tagged_messages": False,
                    "key_evidence": False, "connections": False, "supertimeline": False, "exhibit": True,
                    "remote_access": False}
LAYOUTS = ("readable", "detailed")
MAX_SUMMARY_CHARS = 6000
BODY_EXCERPT_CHARS = 1200        # main-body cap; the full excerpt is reproduced in the provenance annex
BODY_CHAT_LINES = 12
BODY_HEX_ROWS = 8
KEY_FINDINGS_MAX = 40
MAX_EXCERPT_CHARS = 50_000
MAX_HEX_BYTES = 4096
MAX_HASH_ROWS = 5000
MAX_AUDIT_ROWS = 5000
MAX_RECORD_FIELDS = 40
TOC_FINDINGS_MAX = 200


class SettingsError(ValueError):
    pass


# ============================================================================ settings
def normalise_settings(body: dict | None) -> dict:
    """Validate/normalise a POST /reports body into the stored settings dict (raises SettingsError)."""
    body = body or {}
    if not isinstance(body, dict):
        raise SettingsError("Body must be an object")
    title = " ".join(str(body.get("title") or "").split())[:200] or DEFAULT_TITLE
    folders = body.get("folders")
    fl: list | None = None
    if folders is not None:
        if not isinstance(folders, list):
            raise SettingsError("folders must be a list of finding folder ids")
        fl = []
        for f in folders:
            if f is None:
                v = None
            else:
                try:
                    v = int(f)
                except (TypeError, ValueError):
                    raise SettingsError(f"Invalid folder id: {f!r}")
            if v not in fl:
                fl.append(v)
        fl = fl or None
    raw = body.get("include") or {}
    if not isinstance(raw, dict):
        raise SettingsError("include must be an object")
    inc = dict(INCLUDE_DEFAULTS)
    for k, v in raw.items():
        if k not in INCLUDE_DEFAULTS:
            continue
        if k == "search_terms":
            if v in (None, "", False):
                inc[k] = None
            else:
                try:
                    inc[k] = int(v)
                except (TypeError, ValueError):
                    raise SettingsError(f"Invalid keyword list id: {v!r}")
        elif k == "notes":
            inc[k] = str(v).strip() if v not in (None, "") and str(v).strip() else None
        elif k == "qa_review":
            inc[k] = None if v is None else bool(v)     # None = automatic (included when a QA review exists)
        elif k == "connections":                         # list of item ids: file provenance annex
            if isinstance(v, list):
                try:
                    inc[k] = list(dict.fromkeys(int(x) for x in v))[:50] or False
                except (TypeError, ValueError):
                    raise SettingsError(f"Invalid item id list: {v!r}")
            else:
                inc[k] = False
        elif k == "supertimeline":                       # true or a filter object (analyser/features/supertimeline.py)
            if isinstance(v, dict):
                keep = ("types", "evidence", "custodian", "date_from", "date_to", "around", "minutes", "folders",
                        "deleted", "max_rows")
                inc[k] = {kk: v[kk] for kk in keep if v.get(kk) not in (None, "", [])} or True
            else:
                inc[k] = bool(v)
        elif k in ("tags", "tagged_messages"):          # true = every tag, list of tag ids = those tags
            if isinstance(v, list):
                try:
                    inc[k] = sorted({int(x) for x in v}) or False
                except (TypeError, ValueError):
                    raise SettingsError(f"Invalid tag id list: {v!r}")
            else:
                inc[k] = bool(v)
        else:
            inc[k] = bool(v)
    formats = body.get("formats")
    if formats is None or formats == []:
        formats = list(FORMATS)
    if isinstance(formats, str):
        formats = [formats]
    if not isinstance(formats, list):
        raise SettingsError("formats must be a list")
    fm: list[str] = []
    for f in formats:
        f = str(f).strip().lower()
        if f not in FORMATS:
            raise SettingsError(f"Unsupported report format: {f}")
        if f not in fm:
            fm.append(f)
    examiner = " ".join(str(body.get("examiner") or "").split())[:120] or None
    marking = body.get("confidentiality", body.get("marking"))
    marking = DEFAULT_MARKING if marking is None else " ".join(str(marking).split())[:160]
    tz = body.get("timezone")
    tz = str(tz).strip() if tz not in (None, "") else None
    if tz and C.resolve_tz(tz)[0] is None:
        raise SettingsError(f"Unknown time zone: {tz}")
    layout = str(body.get("layout") or "readable").strip().lower()
    if layout not in LAYOUTS:
        raise SettingsError(f"Unsupported report layout: {layout}")
    st = body.get("summary_text")
    if st is not None and not isinstance(st, str):
        raise SettingsError("summary_text must be a string")
    st = (st or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:MAX_SUMMARY_CHARS] or None
    glossary = body.get("include_glossary")
    glossary = True if glossary is None else bool(glossary)
    return {"title": title, "folders": fl, "include": inc, "formats": fm, "examiner": examiner,
            "confidentiality": marking, "timezone": tz, "layout": layout, "summary_text": st,
            "include_glossary": glossary}


def validate_against_case(con, settings: dict) -> None:
    fl = settings.get("folders")
    if fl:
        have = {r[0] for r in con.execute("SELECT id FROM finding_folders")}
        bad = [f for f in fl if f is not None and f not in have]
        if bad:
            raise SettingsError(f"Finding folder not found: {', '.join(map(str, bad))}")
    lid = settings["include"].get("search_terms")
    if lid is not None and not con.execute("SELECT 1 FROM keyword_lists WHERE id=?", (lid,)).fetchone():
        raise SettingsError(f"Keyword list not found: {lid}")


def settings_digest(settings: dict) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


# ============================================================================ findings source
def _jl(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _folder_rows(con) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT id, parent_id, name, description, position FROM finding_folders ORDER BY position, id")]


def _tree_order(folders: list[dict]) -> list[dict]:
    kids: dict = {}
    ids = {f["id"] for f in folders}
    for f in folders:
        p = f["parent_id"] if f["parent_id"] in ids else None
        kids.setdefault(p, []).append(f)
    out: list[dict] = []
    seen: set = set()

    def walk(pid):
        for f in kids.get(pid, []):
            if f["id"] in seen:
                continue
            seen.add(f["id"])
            out.append(f)
            walk(f["id"])
    walk(None)
    out += [f for f in folders if f["id"] not in seen]   # cycles (defensive)
    return out


def _fallback_load(con, folder_ids):
    """Direct table read with the same shape as findings.load_report_findings()."""
    folders = _tree_order(_folder_rows(con))
    by_id = {f["id"]: f for f in folders}
    if folder_ids is None:
        order = [f["id"] for f in folders] + [None]
    else:
        order = [f for f in folder_ids if f is None or f in by_id]
    groups = []
    for fid in order:
        if fid is None:
            rows = con.execute("SELECT * FROM findings WHERE folder_id IS NULL ORDER BY position, id").fetchall()
            folder = {"id": None, "parent_id": None, "name": "Unfiled", "description": None, "position": None}
        else:
            rows = con.execute("SELECT * FROM findings WHERE folder_id=? ORDER BY position, id", (fid,)).fetchall()
            folder = dict(by_id[fid])
        fs = []
        for r in rows:
            f = dict(r)
            f["excerpt"] = _jl(f.get("excerpt"))
            f["provenance"] = _jl(f.get("provenance"), {}) or {}
            f["links"] = [dict(x) for x in con.execute(
                "SELECT id, kind, item_id, artifact_id, entity_id, label, source, included FROM finding_links "
                "WHERE finding_id=? AND included=1 ORDER BY id", (f["id"],))]
            fs.append(f)
        groups.append({"folder": folder, "findings": fs})
    return groups


def load_findings(con, folder_ids) -> list[dict]:
    fn = None
    try:
        from analyser.features import findings as fmod  # provided by the findings feature (§1)
        fn = getattr(fmod, "load_report_findings", None)
    except ImportError:
        fn = None
    groups = fn(con, folder_ids) if fn is not None else _fallback_load(con, folder_ids)
    out = []
    for g in groups or []:
        folder = dict(g.get("folder") or {})
        if not folder.get("name"):
            folder["name"] = "Unfiled" if folder.get("id") is None else f"Folder {folder.get('id')}"
        fs = []
        for f in g.get("findings") or []:
            f = dict(f)
            f["excerpt"] = _jl(f.get("excerpt"))
            f["provenance"] = _jl(f.get("provenance"), {}) or {}
            f["links"] = [dict(x) for x in (f.get("links") or []) if x.get("included", True) not in (0, False)]
            fs.append(f)
        out.append({"folder": folder, "findings": fs})
    return out


# ============================================================================ builder
class _Builder:
    def __init__(self, case, settings: dict, report_id: int, generated_at: float, actor=None, progress=None):
        self.case = case
        self.con = case.db
        self.settings = settings
        self.inc = settings["include"]
        self.report_id = report_id
        self.gen = float(generated_at)
        self.actor = actor
        self.progress = progress or (lambda *a, **k: None)
        self.info = {r[0]: r[1] for r in self.con.execute("SELECT key, value FROM case_info")}
        self.cust = {r[0]: r[1] for r in self.con.execute("SELECT id, name FROM custodians")}
        self.evidence = {r["id"]: dict(r) for r in self.con.execute("SELECT * FROM evidence ORDER BY id")}
        self.items: dict[int, dict] = {}
        self.refs: dict[int, list[str]] = {}
        self.finding_no = 0
        self.layout = settings.get("layout") or "readable"
        self.annex: dict[str, str] = {}        # annex key -> letter (see plan())
        self.body_no: dict[str, str] = {}
        self.flist: list[dict] = []            # one row per finding (executive summary list)
        self.prov_blocks: list[dict] = []      # Annex "Provenance": one refblock per finding
        self.link_blocks: list[dict] = []      # Annex "Linked data"
        self.sig_count = {k: 0 for k in C.SIG_ORDER}
        self.verif = {"ok": 0, "none": 0, "mismatch": 0}
        tzname = settings.get("timezone") or self.info.get("timezone") or "UTC"
        tz, label = C.resolve_tz(tzname)
        self.tz_note = None
        if tz is None:
            self.tz_note = f"The configured time zone '{tzname}' is not available on this system; UTC is used."
            tz, label = timezone.utc, "UTC"
        self.tz, self.tz_label = tz, label

    # ------------------------------------------------------------------ helpers
    def ref(self, iid, token: str):
        if iid is None:
            return
        lst = self.refs.setdefault(int(iid), [])
        if token not in lst:
            lst.append(token)

    def load_items(self, ids):
        need = sorted({int(i) for i in ids if i is not None and int(i) not in self.items})
        for i in range(0, len(need), 900):
            part = need[i:i + 900]
            for r in self.con.execute(
                    "SELECT id, evidence_id, parent_id, custodian_id, vpath, name, size, mime, category, ctime, mtime, "
                    "atime, doc_time, md5, sha1, sha256, stored, thumb_sha256, is_dir, meta "
                    f"FROM items WHERE id IN ({','.join('?' * len(part))})", part):
                self.items[r["id"]] = dict(r)
        return [self.items.get(int(i)) for i in ids if i is not None]

    def item(self, iid) -> dict | None:
        if iid is None:
            return None
        self.load_items([iid])
        return self.items.get(int(iid))

    def artifact(self, aid) -> dict | None:
        if aid is None:
            return None
        r = self.con.execute("SELECT id, item_id, type, category, ts, title, data, locator FROM artifacts WHERE id=?",
                             (int(aid),)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["data"] = _jl(d["data"], {}) or {}
        return d

    def entity(self, eid) -> dict | None:
        if eid is None:
            return None
        r = self.con.execute("SELECT id, type, value, display FROM entities WHERE id=?", (int(eid),)).fetchone()
        return dict(r) if r else None

    def human(self, t, date_only: bool = False) -> str:
        """Main-body date format in the report's display zone: '13 Mar 2024, 09:32 UTC'."""
        return C.fmt_human(t, self.tz, date_only)

    # time basis of device-local timestamps (analyser/core/timezones.py)
    _TIME_KEYS = ("ts_raw", "ts_local", "time_basis", "time_zone", "time_zone_source", "time_note")

    @staticmethod
    def basis_phrase(d: dict | None) -> str:
        """'' for UTC sources; otherwise how the time was derived, for the zone label beside it."""
        d = d if isinstance(d, dict) else {}
        b, z = d.get("time_basis"), d.get("time_zone")
        if b == "local_unknown":
            return "device local time, zone unknown"
        if b == "local_assumed":
            return f"converted from device local time with {z} (assumed)"
        if b == "local_detected":
            return f"converted from device local time with {z} (detected)"
        return ""

    def human_rec(self, t, d: dict | None) -> str:
        """Body date of a record in the display zone, with its basis when it was local time."""
        if t is None:
            return C.DASH
        ph = self.basis_phrase(d)
        return self.human(t) + (f" ({ph})" if ph else "")

    def utc_rec(self, t, d: dict | None) -> str:
        """Annex form: UTC + raw source value + basis."""
        d = d if isinstance(d, dict) else {}
        out = C.fmt_utc(t)
        if d.get("time_basis") in ("local_unknown", "local_assumed", "local_detected", "utc") and d.get("ts_raw"):
            out += f" [as recorded: {d['ts_raw']}; {self.basis_phrase(d) or 'UTC'}]"
        return out

    def time_rows(self, d: dict | None, raw_key: str = "ts_raw") -> list[dict]:
        """Annex rows: value as recorded, time basis, DST note."""
        d = d if isinstance(d, dict) else {}
        b = d.get("time_basis")
        if b not in ("utc", "local_unknown", "local_assumed", "local_detected"):
            return []
        from analyser.core import timezones as _tzs
        rows = []
        if d.get(raw_key):
            rows.append({"k": "Time as recorded", "v": str(d[raw_key]), "mono": True})
        rows.append({"k": "Time basis", "v": _tzs.describe(b, d.get("time_zone"))})
        if d.get("time_note"):
            rows.append({"k": "Time note", "v": str(d["time_note"])})
        return rows

    def ev_label(self, ev_id) -> str:
        ev = self.evidence.get(ev_id)
        if not ev:
            return C.s(ev_id)
        return f"#{ev['id']} {ev['label']}"

    # ------------------------------------------------------------------ meta / cover
    def meta(self) -> dict:
        info = self.info
        code = C.report_code(self.report_id)
        examiner = self.settings.get("examiner") or info.get("examiner") or self.actor or None
        local = None
        if self.tz_label != "UTC":
            local = C.fmt_in_zone(self.gen, self.tz, self.tz_label)
        agency = " \u2014 ".join(x for x in (info.get("agency"), info.get("unit")) if x and x.strip()) or None
        return {
            "report_id": self.report_id, "report_code": code, "title": self.settings["title"],
            "case_name": info.get("name") or "Case", "case_number": info.get("case_number") or None,
            "agency": agency, "offence": info.get("offence") or None, "examiner": examiner,
            "generated_at": self.gen, "generated_utc": C.fmt_utc(self.gen), "generated_local": local,
            "generated_human": self.human(self.gen),
            "timezone_label": self.tz_label, "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
            "tool_line": f"{TOOL_NAME} {TOOL_VERSION}", "marking": self.settings.get("confidentiality") or "",
            "settings_sha256": settings_digest(self.settings), "layout": self.layout,
            "lang": "en",
        }

    def cover(self, meta: dict) -> dict:
        fields = []
        for k, v in (("Case number", meta["case_number"]), ("Agency / unit", meta["agency"]),
                     ("Offence", meta.get("offence")), ("Examiner", meta["examiner"]),
                     ("Date of report", meta["generated_human"]), ("Report reference", meta["report_code"])):
            if v:
                fields.append({"k": k, "v": str(v)})
        return {
            "kicker": "Digital forensic examination report",
            "title": meta["title"],
            "subtitle": meta["case_name"],
            "fields": fields,
            "statement": (f"Produced with {meta['tool_line']} from the case database on {meta['generated_utc']}. "
                          "Hash values identify each original item; the SHA-256 of every output file of this "
                          "report is recorded in the case audit trail (action \u201creport.create\u201d)."),
        }

    # ------------------------------------------------------------------ totals
    def totals(self) -> dict:
        con = self.con
        tot = con.execute(
            "SELECT COALESCE(SUM(is_dir=0),0), COALESCE(SUM(is_dir=0 AND is_container=0),0), "
            "COALESCE(SUM(is_container=1 AND is_dir=0),0), COALESCE(SUM(is_dir=1),0), "
            "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth=0 THEN size END),0), COALESCE(SUM(is_duplicate=1),0), "
            "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth>0 THEN 1 END),0) FROM items").fetchone()
        hh = {r[0]: r[1] for r in con.execute(
            "SELECT category, COUNT(DISTINCT item_id) FROM hash_hits GROUP BY category")}
        return {
            "items": tot[0], "containers": tot[2], "folders": tot[3], "bytes": tot[4], "duplicates": tot[5],
            "extracted": tot[6],
            "emails": con.execute("SELECT COUNT(*) FROM emails").fetchone()[0],
            "chats": con.execute("SELECT COUNT(*) FROM artifacts WHERE type='chat.message'").fetchone()[0],
            "artifacts": con.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0],
            "entities": con.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
            "ocr_docs": con.execute("SELECT COUNT(*) FROM items WHERE meta LIKE '%\"pages_ocr\"%'").fetchone()[0],
            "findings_case": con.execute("SELECT COUNT(*) FROM findings").fetchone()[0],
            "known_bad": hh.get("known_bad", 0), "alert": hh.get("alert", 0),
        }

    # ------------------------------------------------------------------ executive summary (front matter)
    def executive_summary(self, tot: dict) -> list:
        info = self.info
        blocks: list = []
        if self.settings.get("summary_text"):
            for para in str(self.settings["summary_text"]).split("\n\n"):
                if para.strip():
                    blocks.append({"t": "p", "text": para.strip(), "style": "lead"})
        elif info.get("description"):
            blocks.append({"t": "p", "text": info["description"], "style": "lead"})
        n_ev = len(self.evidence)
        custs = sorted({self.cust.get(ev.get("custodian_id")) for ev in self.evidence.values()} - {None})
        case = info.get("name") or "the case"
        if info.get("case_number"):
            case += f" (case number {info['case_number']})"
        what = f"This report concerns {case}. "
        if n_ev:
            what += (f"{C.plural(n_ev, 'evidence source')} {'was' if n_ev == 1 else 'were'} examined"
                     + (f", attributed to {C.plural(len(custs), 'custodian')} ({', '.join(custs[:6])}"
                        + (" and others" if len(custs) > 6 else "") + ")" if custs else "")
                     + f", containing {C.num(tot['items'])} files and embedded items ({C.human_size(tot['bytes'])})")
            extra = [x for x in ((f"{C.num(tot['emails'])} emails" if tot["emails"] else None),
                                 (f"{C.num(tot['chats'])} chat messages" if tot["chats"] else None)) if x]
            what += (", including " + " and ".join(extra) if extra else "") + ". "
        else:
            what += "No evidence sources have been added to the case. "
        fs = self.flist
        if self.inc["findings"]:
            what += (f"The examiner recorded {C.plural(len(fs), 'finding')} in this report"
                     + (f", of which {C.num(self.sig_count['key'])} "
                        f"{'is' if self.sig_count['key'] == 1 else 'are'} marked Key." if fs else "."))
        blocks.append({"t": "subhead", "text": "What was examined"})
        blocks.append({"t": "p", "text": what.strip()})
        stats = [["Evidence sources", C.num(n_ev)], ["Items examined", C.num(tot["items"])]]
        if self.inc["findings"]:
            stats += [["Findings in this report", C.num(len(fs))], ["Key findings", C.num(self.sig_count["key"])]]
        else:
            stats += [["Emails", C.num(tot["emails"])], ["Chat messages", C.num(tot["chats"])]]
        blocks.append({"t": "stats", "items": stats})
        if self.inc["findings"]:
            blocks.append({"t": "subhead", "text": "Findings by significance"})
            meaning = {"key": "Central to the matters examined", "supporting": "Corroborates other findings",
                       "review": "Requires further assessment"}
            blocks.append({"t": "table", "columns": [
                {"label": "Significance", "w": 22}, {"label": "Meaning", "w": 58},
                {"label": "Findings", "w": 20, "align": "right"}],
                "rows": [[C.SIGNIFICANCE[k][0], meaning[k], C.num(self.sig_count[k])] for k in C.SIG_ORDER],
                "empty": ""})
            if tot["known_bad"] or tot["alert"]:
                letter = self.annex.get("hash-hits")
                blocks.append({"t": "p", "text": (
                    f"Hash-set screening: {C.plural(tot['known_bad'], 'item')} matched a known-bad hash set and "
                    f"{C.plural(tot['alert'], 'item')} matched an alert set"
                    + (f" (Annex {letter})." if letter else "."))})
            keys = [x for x in fs if x["sig"] == "key"]
            blocks.append({"t": "subhead", "text": "Key findings"})
            if not keys:
                blocks.append({"t": "p", "style": "muted", "text": (
                    "No finding in this report is marked Key." if fs else "No findings were selected for this report.")})
            else:
                blocks.append({"t": "findings_list", "rows": keys[:KEY_FINDINGS_MAX]})
                if len(keys) > KEY_FINDINGS_MAX:
                    blocks.append({"t": "p", "style": "small", "text": (
                        f"The first {KEY_FINDINGS_MAX} of {C.num(len(keys))} key findings are listed; all appear in "
                        "the Findings section.")})
        blocks.append({"t": "subhead", "text": "How to read this report"})
        how = ("The main body is written to be read from start to finish. Each finding has a reference number "
               "(for example F-001)")
        if self.layout == "readable" and "provenance" in self.annex:
            how += ("; the annexes give the complete technical record under the same number \u2014 file "
                    "fingerprints (hash values), locations and timestamps \u2014 so that every statement can be "
                    "checked independently")
        how += f". Times in the main body are shown in {self.zone_phrase()}."
        if "glossary" in self.annex:
            how += f" Technical terms are explained in Annex {self.annex['glossary']}."
        blocks.append({"t": "p", "text": how})
        return blocks

    def zone_phrase(self) -> str:
        if self.tz_label == "UTC":
            return "Coordinated Universal Time (UTC)"
        return f"the time zone {self.tz_label}, with the offset from UTC stated beside each time"

    # ------------------------------------------------------------------ 1. scope and method (plain language)
    def scope_section(self, tot: dict) -> list:
        from analyser.ingest.options import DEFAULTS
        ax = self.annex
        evs = list(self.evidence.values())
        blocks: list = [{"t": "subhead", "text": "What was examined"}]
        if not evs:
            blocks.append({"t": "p", "text": "No evidence sources have been added to the case.", "style": "muted"})
        else:
            items = []
            for ev in evs[:12]:
                cu = self.cust.get(ev.get("custodian_id"))
                done = self.ev_done(ev)
                items.append(f"{ev['label']}" + (f" \u2014 custodian {cu}" if cu else "")
                             + f": {C.plural(ev.get('item_count') or 0, 'item')}, "
                             + f"{C.human_size(ev.get('total_bytes') or 0)}"
                             + (f", processed {self.human(done, date_only=True)}" if done else ""))
            if len(evs) > 12:
                items.append(f"\u2026 and {C.plural(len(evs) - 12, 'further source')}"
                             + (f", listed in Annex {ax['evidence']}" if "evidence" in ax else ""))
            blocks.append({"t": "list", "items": items})
        opts = []
        for ev in evs:
            o = dict(DEFAULTS)
            o.update({k: v for k, v in (_jl(ev.get("options"), {}) or {}).items() if v is not None})
            opts.append(o)
        how = ("The examination software read every file without changing it, calculated digital fingerprints "
               "(hash values) that identify each file uniquely, and indexed the contents so that they could be "
               "searched and reviewed. ")
        if opts and all(o.get("expand_archives") for o in opts):
            how += ("Archives, mailboxes and similar containers were opened and each file inside was examined "
                    "individually. ")
        elif any(o.get("expand_archives") for o in opts):
            how += "Archives and mailboxes were opened for some sources and recorded unopened for others. "
        elif opts:
            how += "Archives and mailboxes were recorded as single files and were not opened. "
        if tot["ocr_docs"]:
            how += (f"Text in {C.plural(tot['ocr_docs'], 'scanned document')} was made searchable by optical "
                    "character recognition (OCR). ")
        if "processing" in ax:
            how += f"The exact settings are recorded in Annex {ax['processing']}."
        blocks += [{"t": "subhead", "text": "How the evidence was processed"}, {"t": "p", "text": how.strip()}]
        if self.inc["findings"]:
            who = self.settings.get("examiner") or self.info.get("examiner") or self.actor
            sel = ("The findings in this report were selected (\u201cbookmarked\u201d) by the examiner"
                   + (f", {who}," if who else "") + " during the review of the evidence. Each finding is marked "
                   "Key (central to the matters examined), Supporting (corroborating) or For review (requires "
                   "further assessment). The narrative under each finding is the examiner\u2019s own.")
            blocks += [{"t": "subhead", "text": "How the findings were selected"}, {"t": "p", "text": sel}]
            if self.layout == "readable" and "provenance" in ax:
                ver = ("Each finding names its source file and a shortened SHA-256 fingerprint. Annex "
                       f"{ax['provenance']} gives, under the same reference number, the complete fingerprints (MD5, "
                       "SHA-1 and SHA-256), the file\u2019s location within the evidence and its timestamps, so that "
                       "another examiner can locate the same file and confirm that it is unchanged.")
            else:
                ver = ("Each finding is accompanied by its provenance: the complete fingerprints (MD5, SHA-1 and "
                       "SHA-256), the file\u2019s location within the evidence and its timestamps, so that another "
                       "examiner can locate the same file and confirm that it is unchanged.")
            v = self.verif
            n = v["ok"] + v["mismatch"]
            if n:
                ver += (f" {C.plural(n, 'quoted excerpt')} {'was' if n == 1 else 'were'} re-checked against the hash "
                        "recorded when the finding was created: "
                        + ("all matched." if not v["mismatch"] else
                           f"{C.num(v['mismatch'])} did NOT match (marked in the finding concerned)."))
            blocks += [{"t": "subhead", "text": "How the findings can be verified"}, {"t": "p", "text": ver}]
        tm = (f"Times in the main body are shown in {self.zone_phrase()}, in the form "
              f"\u201c{self.human(self.gen)}\u201d. The annexes give times in UTC in the form YYYY-MM-DD HH:MM:SS. "
              "Times are those recorded by the source device or file; a device clock that was set incorrectly "
              "produces incorrect times.")
        if self.tz_note:
            tm += " " + self.tz_note
        blocks += [{"t": "subhead", "text": "Dates and times"}, {"t": "p", "text": tm}]
        blocks += [{"t": "subhead", "text": "Limitations"}, {"t": "p", "text": (
            "Automatically derived data \u2014 text recognised in scanned pages, extracted identifiers such as "
            "telephone numbers and account numbers, and suggested links between items \u2014 assists the "
            "examination but is not itself original evidence. Any reliance on it should be confirmed against the "
            "original items, which are identified by their hash values. "
            "Pictures are shown as reduced-size previews.")}]
        return blocks

    def ev_done(self, ev: dict):
        done = self.con.execute(
            "SELECT MAX(finished_at) FROM jobs WHERE kind='ingest' AND status='done' "
            "AND json_extract(params, '$.evidence_id')=?", (ev["id"],)).fetchone()[0]
        return done or ev.get("added_at")

    def evidence_extra(self, ev: dict) -> list:
        """Disk-image acquisition details + verification statement, and 'new items only' accounting."""
        out: list = []
        try:
            from analyser.features.images import evidence_image_info
            info = evidence_image_info(self.con, ev["id"])
        except Exception:  # noqa: BLE001
            info = None
        if info:
            acq = info.get("acquisition") or {}
            rows = [{"k": "Evidence type", "v": f"Forensic disk image ({C.s((info.get('format') or '').upper())})"},
                    {"k": "Image file", "v": C.s(info.get("image_path")), "mono": True}]
            if len(info.get("segments") or []) > 1:
                rows.append({"k": "Segments", "v": C.num(len(info["segments"]))})
            rows.append({"k": "Media size", "v": C.size_text(info.get("media_size"))})
            for k, label in (("case_number", "Acquisition case number"), ("evidence_number", "Evidence number"),
                             ("examiner", "Acquired by"), ("acquisition_date", "Acquisition date"),
                             ("acquiry_software", "Acquisition software"), ("software", "Acquisition software"),
                             ("media_type", "Media type"), ("notes", "Acquisition notes")):
                v = acq.get(k)
                if v not in (None, "") and not isinstance(v, (dict, list)):
                    rows.append({"k": label, "v": str(v)})
            for algo, h in (info.get("stored_hashes") or {}).items():
                rows.append({"k": f"Acquisition {algo.upper()}", "v": h, "mono": True})
            if info.get("profile"):
                rows.append({"k": "Processing profile", "v": str(info["profile"])})
            rows.append({"k": "Verification", "v": C.s(info.get("verification_statement"))})
            if info.get("verified_at"):
                rows.append({"k": "Verified (UTC)", "v": C.fmt_utc(info.get("verified_at"))})
            out.append({"t": "kv", "rows": rows})
        try:
            r = self.con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM evidence_already_present "
                                 "WHERE evidence_id=?", (ev["id"],)).fetchone()
        except Exception:  # noqa: BLE001
            r = (0, 0)
        if r and r[0]:
            out.append({"t": "p", "text": (
                f"Processed as \u201cnew items only\u201d: {C.num(r[0])} file(s) ({C.size_text(r[1])}) found in this "
                "source were already present in the case with the same SHA-256 and were recorded but not added "
                "again. Files found = items added + already present."), "style": "muted"})
        return out

    # ------------------------------------------------------------------ annex: evidence sources
    def evidence_section(self, tot: dict):
        info = self.info
        blocks: list = [
            {"t": "p", "text": "Evidence sources added to the case. The manifest SHA-256 is computed over the sorted "
                              "list of relative path, size and SHA-256 of every original file of the source and "
                              "allows the source to be re-verified independently."}]
        if not self.evidence:
            blocks.append({"t": "p", "text": "No evidence sources have been added.", "style": "muted"})
        for ev in self.evidence.values():
            status = ev.get("status") or ""
            label = f"Evidence #{ev['id']} \u2014 {ev['label']}" + ("" if status in ("done", "") else f" ({status})")
            blocks.append({"t": "p", "text": label, "style": "strong"})
            blocks.append({"t": "kv", "rows": [
                {"k": "Custodian", "v": C.s(self.cust.get(ev.get("custodian_id")))},
                {"k": "Source path", "v": C.s(ev.get("source_root")), "mono": True},
                {"k": "Items", "v": C.num(ev.get("item_count"))},
                {"k": "Size", "v": C.size_text(ev.get("total_bytes"))},
                {"k": "Manifest SHA-256", "v": C.s(ev.get("manifest_sha256")), "mono": True},
                {"k": "Processed (UTC)", "v": C.fmt_utc(self.ev_done(ev))}]})
            blocks += self.evidence_extra(ev)
        if self.evidence and "exhibit" in self.annex:
            blocks.append({"t": "p", "style": "muted", "text": (
                "Device identity, image segments and hashes, volume layout and the processing summary of each "
                f"evidence source: Annex {self.annex['exhibit']} \u2014 Technical details of exhibits.")})
        if self.inc["case_summary"]:
            kv = [{"k": "Case name", "v": C.s(info.get("name"))}, {"k": "Case number", "v": C.s(info.get("case_number"))},
                  {"k": "Agency", "v": C.s(info.get("agency"))}, {"k": "Unit", "v": C.s(info.get("unit"))}]
            if info.get("offence"):
                kv.append({"k": "Offence", "v": info["offence"]})
            kv += [{"k": "Examiner", "v": C.s(self.settings.get("examiner") or info.get("examiner") or self.actor)},
                   {"k": "Case created (UTC)", "v": C.fmt_utc(info.get("created_at"))}]
            if info.get("notes"):
                kv.append({"k": "Case notes", "v": info["notes"]})
            blocks += [{"t": "subhead", "text": "Case record"}, {"t": "kv", "rows": kv}]
            blocks += [{"t": "subhead", "text": "Case contents"}, {"t": "kv", "rows": [
                {"k": k, "v": v} for k, v in (
                    ("Evidence sources", C.num(len(self.evidence))), ("Custodians", C.num(len(self.cust))),
                    ("Items (files and embedded)", C.num(tot["items"])),
                    ("Extracted from containers", C.num(tot["extracted"])), ("Containers", C.num(tot["containers"])),
                    ("Folders", C.num(tot["folders"])), ("Original data size", C.human_size(tot["bytes"])),
                    ("Duplicate items", C.num(tot["duplicates"])), ("Emails", C.num(tot["emails"])),
                    ("Chat messages", C.num(tot["chats"])), ("Parsed records (artifacts)", C.num(tot["artifacts"])),
                    ("Extracted identifiers", C.num(tot["entities"])),
                    ("Documents with OCR text", C.num(tot["ocr_docs"])),
                    ("Findings in case", C.num(tot["findings_case"])),
                    ("Known-bad hash matches", C.num(tot["known_bad"])),
                    ("Alert hash matches", C.num(tot["alert"])))]}]
        return blocks

    # ------------------------------------------------------------------ 3. methodology
    def describe_options(self, raw: dict) -> list[str]:
        from analyser.ingest.options import DEFAULTS
        o = dict(DEFAULTS)
        o.update({k: v for k, v in (raw or {}).items() if v is not None})
        out = []
        if o.get("expand_archives"):
            out.append("Archives, mail stores and other containers were expanded recursively (limits: nesting depth "
                       f"{C.num(o.get('max_depth'))}; {C.num(o.get('max_members'))} members per container; "
                       f"{C.human_size(o.get('max_expand_bytes'))} expanded data per top-level file; compression "
                       f"ratio {float(o.get('max_ratio') or 0):g}:1). Items exceeding a limit are marked "
                       "\u201climit\u201d.")
        else:
            out.append("Containers (archives, mail stores) were not expanded; only the container files were recorded.")
        npw = o.get("passwords")
        npw = npw if isinstance(npw, int) else len(npw or [])
        if npw:
            out.append(f"{npw} password(s) were supplied for encrypted containers (the passwords are not reproduced "
                       "in this report).")
        out.append("External archive tools (7-Zip, UnRAR, readpst and similar) were used where available for formats "
                   "without built-in support." if o.get("use_external_tools")
                   else "Only built-in container support was used (external archive tools disabled).")
        out.append("A native copy of every file was preserved in the case\u2019s content-addressed store, keyed by "
                   "SHA-256." if o.get("store_natives")
                   else "Native copies were not stored (index-only processing); content is read from the original "
                        "source when required.")
        out.append("Identifiers (email addresses, phone numbers, URLs, domains, IP addresses, IBANs, payment card "
                   "numbers and crypto-currency addresses) were extracted automatically from the indexed text."
                   if o.get("extract_entities") else "Automatic identifier extraction was disabled.")
        out.append("Thumbnails (reduced-size previews) were generated for pictures; they are derived data used for "
                   "display only." if o.get("thumbnails") else "No thumbnails were generated.")
        if o.get("ocr"):
            out.append("OCR was enabled for scanned PDF pages and multi-page or bi-level TIFF scans (engine setting: "
                       f"{o.get('ocr_engine') or 'auto'}; languages: {o.get('ocr_langs') or 'eng+hin'}; at most "
                       f"{C.num(o.get('ocr_max_pages'))} pages per document; {C.num(o.get('ocr_timeout'))} s per "
                       "page)." + (" Pictures resembling screenshots or scans were also OCR\u2019d."
                                    if o.get("ocr_images") else ""))
        else:
            out.append("OCR was disabled.")
        if raw and raw.get("notes"):
            out.append(f"Processing notes: {raw['notes']}")
        return out

    def ocr_usage(self) -> list[str]:
        out = []
        rows = self.con.execute(
            "SELECT json_extract(meta, '$.ocr.engine'), json_extract(meta, '$.ocr.engine_version'), "
            "json_extract(meta, '$.ocr.langs'), COUNT(*), "
            "COALESCE(SUM(json_extract(meta, '$.ocr.pages_ocr')), 0), AVG(json_extract(meta, '$.ocr.avg_confidence')) "
            "FROM items WHERE meta LIKE '%\"pages_ocr\"%' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3").fetchall()
        for eng, ver, langs, ndoc, npages, conf in rows:
            lv = _jl(langs, langs)
            if isinstance(lv, list):
                lv = "+".join(str(x) for x in lv)
            name = " ".join(str(x) for x in (eng, ver) if x) or "unknown engine"
            line = (f"OCR engine {name} (languages: {lv or 'n/a'}) produced text for {C.num(ndoc)} document(s), "
                    f"{C.num(npages)} page(s)")
            if conf is not None:
                line += f"; mean word confidence {float(conf):.1f}"
            out.append(line + ".")
        if not out:
            out.append("No OCR text was produced in this case.")
        return out

    def methodology(self):
        info = self.info
        blocks: list = [{"t": "p", "text": (
            f"The evidence was processed and examined with {TOOL_NAME}. This section records how the data shown in "
            "this report was obtained, so that the results can be reproduced and verified.")}]
        blocks.append({"t": "subhead", "text": "Software"})
        blocks.append({"t": "kv", "rows": [
            {"k": "Report generated with", "v": f"{TOOL_NAME} {TOOL_VERSION}"},
            {"k": "Case created with", "v": f"{info.get('tool') or TOOL_NAME} {info.get('tool_version') or C.DASH}"},
            {"k": "Case schema version", "v": C.s(info.get("schema_version"))},
            {"k": "Report settings SHA-256", "v": settings_digest(self.settings), "mono": True},
            {"k": "Audit log integrity", "v": report_statement(self.con, self.gen)["text"]},
        ]})
        blocks.append({"t": "subhead", "text": "Processing options per evidence source"})
        if not self.evidence:
            blocks.append({"t": "p", "text": "No evidence sources have been added.", "style": "muted"})
        grouped: list[tuple[list[str], list[str]]] = []      # sources with identical settings are listed once
        for ev in self.evidence.values():
            opts = _jl(ev.get("options"), {}) or {}
            cu = self.cust.get(ev.get("custodian_id"))
            who = f" (custodian {cu})" if cu else ""
            name = f"Evidence #{ev['id']} \u2014 {ev['label']}{who}"
            desc = self.describe_options(opts)
            for names, d in grouped:
                if d == desc:
                    names.append(name)
                    break
            else:
                grouped.append(([name], desc))
        for names, desc in grouped:
            for i, name in enumerate(names):
                blocks.append({"t": "p", "text": name, "style": "strong" if i == 0 else "strongc"})
            blocks.append({"t": "list", "items": desc})
        blocks.append({"t": "subhead", "text": "Optical character recognition (OCR)"})
        blocks.append({"t": "list", "items": self.ocr_usage()})
        blocks.append({"t": "subhead", "text": "Hash algorithms and integrity"})
        hl = ["MD5, SHA-1 and SHA-256 values were computed at processing time over the complete logical content of "
              "every file, including files extracted from containers and email attachments.",
              "SHA-256 is the primary identifier used in this report; MD5 and SHA-1 are given for compatibility with "
              "other tools and hash sets.",
              "Items with identical SHA-256 are flagged as duplicates; no item is removed or altered.",
              "Excerpt hashes are SHA-256 values over the exact UTF-8 text (or the exact bytes) of the excerpt; they "
              "were re-computed and compared when this report was generated."]
        if self.con.execute("SELECT 1 FROM hash_hits LIMIT 1").fetchone():
            hl.append("Item hashes were compared with the hash sets listed in the hash-set annex.")
        vr = self.con.execute("SELECT finished_at, result FROM jobs WHERE kind='verify' AND status='done' "
                              "ORDER BY finished_at DESC, id DESC LIMIT 1").fetchone()
        if vr and vr[0] and vr[0] <= self.gen:
            res = _jl(vr[1], {}) or {}
            failed = res.get("failed")
            nf = len(failed) if isinstance(failed, list) else (failed or 0)
            hl.append(f"The case store was last verified on {C.fmt_utc(vr[0])}: {C.num(res.get('checked'))} stored "
                      f"objects checked, {C.num(res.get('ok'))} correct, {C.num(nf)} failed.")
        blocks.append({"t": "list", "items": hl})
        blocks.append({"t": "subhead", "text": "Time"})
        tl = ["Times in the annexes are shown in Coordinated Universal Time (UTC)." if self.tz_label == "UTC" else
              f"Times in the annexes are shown in Coordinated Universal Time (UTC); the main body uses {self.tz_label}.",
              "File-system times (created, modified, accessed) are as recorded by the source file system or "
              "container; document times (for example email sent, EXIF date taken, document created) come from "
              "the item\u2019s own metadata. Some sources (for example chat exports, or EXIF dates without an "
              "offset) record device-local time without a zone. Each such time is labelled with its basis: "
              "\u201cdevice local time, zone unknown\u201d (the clock reading is shown as if it were UTC), or converted "
              "to UTC with the time zone assumed by the examiner or detected in the evidence (Windows registry, "
              "EXIF offset, phone settings). The annexes give the value exactly as recorded beside the UTC time. "
              "An ambiguous local time at a daylight-saving change is read as the earlier occurrence, and this is "
              "noted beside it."]
        if self.tz_label != "UTC":
            tl.append(f"The report was generated on {C.fmt_in_zone(self.gen, self.tz, self.tz_label)}.")
        if self.tz_note:
            tl.append(self.tz_note)
        blocks.append({"t": "list", "items": tl})
        blocks.append({"t": "subhead", "text": "Derived data"})
        blocks.append({"t": "p", "text": (
            "Derived data \u2014 OCR text, entity (identifier) extraction, identity merging and near-duplicate "
            "detection \u2014 is analytical: it is produced automatically to assist the examination, is not itself "
            "original evidence. It should be confirmed against the original items before it is relied on; the "
            "original items are identified in this report by their hash values and preserved unaltered in the "
            "case store.")})
        blocks.append({"t": "subhead", "text": "Presentation"})
        blocks.append({"t": "list", "items": [
            "Excerpts are reproduced verbatim. In the PDF edition, characters that the embedded fonts cannot "
            "display (for example emoji) are shown as their Unicode code point, e.g. [U+2705]; the HTML and DOCX "
            "editions show them as recorded.",
            "Thumbnails are reduced-size previews generated from the original pictures; they are derived data."]})
        return blocks

    # ------------------------------------------------------------------ findings
    def provenance_rows(self, f: dict, prov: dict, it: dict | None) -> list[dict]:
        it = it or {}

        def pv(key, alt=None):
            v = prov.get(key)
            if v in (None, ""):
                v = it.get(alt or key)
            return v

        rows = []
        iid = prov.get("item_id") or f.get("item_id") or it.get("id")
        name = pv("name")
        if iid is not None or name:
            rows.append({"k": "Item", "v": f"#{iid} {name or ''}".strip() if iid is not None else C.s(name)})
        rows.append({"k": "Virtual path", "v": C.s(pv("vpath")), "mono": True})
        rows.append({"k": "Size", "v": C.size_text(pv("size"))})
        cat, mime = pv("category"), pv("mime")
        rows.append({"k": "Type", "v": " \u2014 ".join(x for x in (cat, mime) if x) or C.DASH})
        for k, lab in (("md5", "MD5"), ("sha1", "SHA-1"), ("sha256", "SHA-256")):
            rows.append({"k": lab, "v": C.s(pv(k)), "mono": True})
        times = prov.get("times") if isinstance(prov.get("times"), dict) else {}
        for k, lab in (("ctime", "Created"), ("mtime", "Modified"), ("atime", "Accessed"),
                       ("doc_time", "Document date"), ("sent_at", "Sent")):
            v = times.get(k) if k in times else (prov.get(k) if prov.get(k) is not None else it.get(k))
            if k == "sent_at" and v in (None, ""):
                continue
            rows.append({"k": lab, "v": C.fmt_utc(v)})
            if k == "doc_time" and v not in (None, ""):
                rows += self.time_rows(_jl(it.get("meta"), {}) if it.get("meta") else {}, "doc_time_raw")
        ev = prov.get("evidence") if isinstance(prov.get("evidence"), dict) else None
        if ev:
            ev_txt = f"#{ev.get('id')} {ev.get('label') or ''}".strip()
        elif it.get("evidence_id") is not None:
            ev_txt = self.ev_label(it.get("evidence_id"))
        else:
            ev_txt = C.DASH
        rows.append({"k": "Evidence", "v": ev_txt})
        cust = prov.get("custodian")
        if isinstance(cust, dict):
            cust = cust.get("name")
        if not cust and it.get("custodian_id") is not None:
            cust = self.cust.get(it["custodian_id"])
        rows.append({"k": "Custodian", "v": C.s(cust)})
        loc = prov.get("locator")
        art = prov.get("artifact") if isinstance(prov.get("artifact"), dict) else None
        if not loc and art:
            loc = art.get("locator")
        if loc:
            rows.append({"k": "Locator", "v": C.s(loc if isinstance(loc, str) else C.compact_json(loc)),
                         "mono": True})
        captured = prov.get("captured_at") or f.get("created_at")
        by = f.get("created_by")
        tv = prov.get("tool_version")
        cap = C.fmt_utc(captured) + (f" by {by}" if by else "") + (f" ({TOOL_NAME} {tv})" if tv else "")
        rows.append({"k": "Bookmarked", "v": cap})
        return rows

    def record_rows(self, a: dict) -> list[dict]:
        data = a.get("data") or {}
        rows = [{"k": "Record type", "v": C.s(a.get("type"))}, {"k": "Record time", "v": C.fmt_utc(a.get("ts"))},
                *self.time_rows(data),
                {"k": "Summary", "v": C.s(a.get("title"))}, {"k": "Locator", "v": C.s(a.get("locator")), "mono": True}]
        n = 0
        for k, v in data.items():
            if k in ("ts",) or k in self._TIME_KEYS or v in (None, "", [], {}):
                continue
            n += 1
            if n > MAX_RECORD_FIELDS:
                rows.append({"k": "\u2026", "v": f"{len(data) - MAX_RECORD_FIELDS} further fields not shown"})
                break
            sv = v if isinstance(v, str) else C.compact_json(v)
            rows.append({"k": str(k).replace("_", " ").capitalize(), "v": sv[:4000]})
        return rows

    def excerpt_parts(self, f: dict, ex: dict, it: dict | None, ref: str) -> dict | None:
        """{'full': [blocks], 'body': [blocks], 'annex': [blocks]} for an excerpt.
        full  - everything inline (detailed layout);
        body  - capped, human dates, no hash lines (readable main body);
        annex - hash lines and, when the body was capped, the complete excerpt (provenance annex)."""
        typ = ex.get("type")
        recorded = ex.get("sha256") or (f.get("provenance") or {}).get("excerpt_sha256")
        where = f"Annex {self.annex.get('provenance', 'A')}, ref {ref}"
        in_body = {"k": "Excerpt text", "v": "Reproduced in full in the main body."}

        def status(now):
            st = "none" if not recorded else ("ok" if str(recorded).lower() == str(now).lower() else "mismatch")
            self.verif[st] += 1
            return st

        def caption(st, what="Verbatim excerpt"):
            return what + {"ok": " \u00b7 integrity check passed", "none": "", "mismatch": ""}[st]

        def warn(st):
            if st != "mismatch":
                return []
            return [{"t": "note", "tone": "warn", "text": (
                "Integrity check FAILED: this excerpt no longer matches the hash recorded when the finding was "
                f"created. Details: {where}.")}]

        if typ == "text":
            text = ex.get("text")
            start, end = ex.get("start"), ex.get("end")
            if text is None and it is not None and start is not None and end is not None:
                r = self.con.execute("SELECT content FROM fts_items WHERE rowid=?", (it["id"],)).fetchone()
                if r and r[0] is not None:
                    text = C.utf16_slice(r[0], int(start), int(end))
            text = text or ""
            now = C.sha256_text(text)
            st = status(now)
            lines = [{"k": "Location", "v": (f"characters {C.num(start)}\u2013{C.num(end)} (UTF-16 offsets) of the "
                                             "item\u2019s indexed text") if start is not None else C.DASH},
                     {"k": "Length", "v": f"{C.num(len(text))} characters"},
                     {"k": "SHA-256 (UTF-8)", "v": now, "mono": True},
                     {"k": "Verification", "v": self._verif(recorded, now)}]
            shown = text
            if len(text) > MAX_EXCERPT_CHARS:
                shown = text[:MAX_EXCERPT_CHARS]
                lines.append({"k": "Note", "v": f"Only the first {C.num(MAX_EXCERPT_CHARS)} characters are reproduced; "
                                                "the hash covers the complete excerpt."})
            full = [{"t": "excerpt", "text": shown, "lines": lines}]
            if len(shown) > BODY_EXCERPT_CHARS:
                body = [{"t": "excerpt", "text": shown[:BODY_EXCERPT_CHARS], "lines": [], "caption": caption(st),
                         "more": (f"The excerpt continues: the first {C.num(BODY_EXCERPT_CHARS)} of "
                                  f"{C.num(len(text))} characters are shown here. Full text: {where}.")}]
                annex = full
            else:
                body = [{"t": "excerpt", "text": shown, "lines": [], "caption": caption(st)}]
                annex = [{"t": "kv", "rows": lines + [in_body]}]
            return {"full": full, "body": body + warn(st), "annex": annex}
        if typ == "chat":
            ids = [int(x) for x in (ex.get("artifact_ids") or []) if x is not None]
            arts = [a for a in (self.artifact(x) for x in ids) if a]
            human, tech = [], []
            src_items = []
            for a in arts:
                d = a["data"]
                txt = d.get("text")
                txt = txt if isinstance(txt, str) else ("" if txt is None else C.compact_json(txt))
                att = d.get("attachment") or d.get("file") or d.get("photo")
                if att:
                    txt = (txt + " " if txt else "") + f"[attachment: {att}]"
                ts = a.get("ts") if a.get("ts") is not None else d.get("ts")
                human.append({"ts": self.human_rec(ts, d), "sender": C.s(d.get("sender")), "text": txt})
                tech.append({"ts": self.utc_rec(ts, d), "sender": C.s(d.get("sender")), "text": txt})
                if a["item_id"] not in src_items:
                    src_items.append(a["item_id"])
            first = arts[0]["data"] if arts else {}
            title = " \u2014 ".join(x for x in (first.get("chat"), first.get("app")) if x) or "Conversation"
            hl = [{"k": "Messages", "v": f"{C.num(len(tech))} (record ids {', '.join(map(str, ids)) or C.DASH})"}]
            stored = ex.get("text")
            st = "none"
            if isinstance(stored, str):
                now = C.sha256_text(stored)
                st = status(now)
                hl.append({"k": "SHA-256 (UTF-8)", "v": now, "mono": True})
                hl.append({"k": "Verification", "v": self._verif(recorded, now)})
            elif recorded:
                hl.append({"k": "SHA-256 (recorded)", "v": recorded, "mono": True})
            for iid in src_items:
                self.ref(iid, ref)
            full = [{"t": "chat", "title": title, "lines": tech, "hash_lines": hl}]
            cap = caption(st, "Messages reproduced verbatim")
            if len(human) > BODY_CHAT_LINES:
                body = [{"t": "chat", "title": title, "lines": human[:BODY_CHAT_LINES], "hash_lines": [],
                         "caption": cap,
                         "more": (f"{C.plural(len(human) - BODY_CHAT_LINES, 'further message')} not shown here. "
                                  f"Full conversation excerpt: {where}.")}]
                annex = full
            else:
                body = [{"t": "chat", "title": title, "lines": human, "hash_lines": [], "caption": cap}]
                annex = [{"t": "kv", "rows": hl + [dict(in_body, k="Messages text")]}]
            return {"full": full, "body": body + warn(st), "annex": annex}
        if typ == "hex":
            off = int(ex.get("offset") or 0)
            ln = max(0, int(ex.get("length") or 0))
            data = b""
            err = None
            if it is not None and ln:
                try:
                    from analyser.api import content as content_mod
                    row = self.con.execute("SELECT * FROM items WHERE id=?", (it["id"],)).fetchone()
                    src = content_mod.locate(self.case, row) if row else None
                    if src is None:
                        err = "The native content is not available in the case store or at the original source."
                    else:
                        data = content_mod.read_range(self.case, src, off, off + ln)
                except Exception as e:  # noqa: BLE001
                    err = f"Content could not be read: {type(e).__name__}"
            now = hashlib.sha256(data).hexdigest() if data else None
            hl = [{"k": "Byte range", "v": f"offset {C.num(off)} (0x{off:x}), {C.num(ln)} bytes"}]
            st = "none"
            if now:
                st = status(now)
                hl.append({"k": "SHA-256 (bytes)", "v": now, "mono": True})
                hl.append({"k": "Verification", "v": self._verif(recorded, now)})
            elif recorded:
                hl.append({"k": "SHA-256 (recorded)", "v": recorded, "mono": True})
            note = err
            if data and len(data) > MAX_HEX_BYTES:
                note = (f"Only the first {C.num(MAX_HEX_BYTES)} bytes are reproduced; the hash covers the complete "
                        "selection.")
            rows = C.hexdump(data[:MAX_HEX_BYTES], off)
            full = [{"t": "hex", "rows": rows, "hash_lines": hl, "note": note}]
            cap = caption(st, f"Bytes {C.num(off)}\u2013{C.num(off + ln)} of the file, shown in hexadecimal")
            if len(rows) > BODY_HEX_ROWS:
                body = [{"t": "hex", "rows": rows[:BODY_HEX_ROWS], "hash_lines": [], "note": None, "caption": cap,
                         "more": (f"The first {C.num(BODY_HEX_ROWS * 16)} of {C.num(ln)} bytes are shown here. "
                                  f"Full selection: {where}.")}]
                annex = full
            else:
                body = [{"t": "hex", "rows": rows, "hash_lines": [], "note": err, "caption": cap}]
                annex = [{"t": "kv", "rows": hl + [dict(in_body, k="Bytes")]}]
            return {"full": full, "body": body + warn(st), "annex": annex}
        return None

    @staticmethod
    def _verif(recorded, now) -> str:
        if not recorded:
            return "No hash was recorded when the finding was created."
        if str(recorded).lower() == str(now).lower():
            return "Matches the hash recorded when the finding was created."
        return f"MISMATCH \u2014 recorded {recorded}"

    def image_block(self, it: dict, short: bool) -> dict | None:
        th = it.get("thumb_sha256")
        if not th:
            return None
        try:
            if not self.case.cas.has(th):
                return None
            data = self.case.cas.read(th)
            from PIL import Image
            with Image.open(io.BytesIO(data)) as im:
                w, h = im.size
                if im.format != "JPEG":
                    buf = io.BytesIO()
                    im.convert("RGB").save(buf, "JPEG", quality=90)
                    data = buf.getvalue()
        except Exception:  # noqa: BLE001 - unreadable thumbnail: omit
            return None
        if short:
            cap = f"Reduced-size preview of {it.get('name') or 'item #' + str(it['id'])}."
        else:
            cap = (f"Thumbnail of item #{it['id']} {it.get('name') or ''} \u2014 a reduced-size preview (derived "
                   f"data); the original is identified by SHA-256 {it.get('sha256') or C.DASH}.")
        return {"t": "image", "jpeg": data, "w": w, "h": h, "caption": cap}

    def link_rows(self, links: list[dict], ref: str) -> tuple[list[list[str]], str]:
        """(table rows, one-line summary) for the included links of a finding."""
        order = {k: i for i, k in enumerate(C.LINK_KINDS)}
        links = sorted(links, key=lambda x: (x.get("source") == "examiner", order.get(x.get("kind"), 99),
                                             x.get("id") or 0))
        art_cache = {}
        for lk in links:
            if lk.get("artifact_id") is not None and lk.get("item_id") is None:
                a = self.artifact(lk["artifact_id"])
                art_cache[lk["artifact_id"]] = a
        self.load_items([lk.get("item_id") for lk in links] +
                        [a["item_id"] for a in art_cache.values() if a])
        rows = []
        counts: dict[str, int] = {}
        for lk in links:
            counts[lk.get("kind")] = counts.get(lk.get("kind"), 0) + 1
            kind = C.LINK_LABELS.get(lk.get("kind"), C.s(lk.get("kind")))
            if lk.get("source") == "examiner":
                kind += " (examiner)"
            iid = lk.get("item_id")
            label = lk.get("label")
            if iid is None and lk.get("artifact_id") is not None:
                a = art_cache.get(lk["artifact_id"])
                if a:
                    iid = a["item_id"]
                    label = label or a.get("title")
            if label in (None, "") and lk.get("entity_id") is not None:
                e = self.entity(lk["entity_id"])
                if e:
                    label = f"{e['type']}: {e.get('display') or e['value']}"
            it = self.items.get(int(iid)) if iid is not None else None
            if it is not None:
                self.ref(it["id"], f"{ref} link")
            rows.append([kind, C.s(label), f"#{it['id']} {it['name']}" if it else C.DASH,
                         C.s(it["vpath"]) if it else C.DASH, C.s(it.get("sha256")) if it else C.DASH])
        parts = []
        for k in sorted(counts, key=lambda k: (-counts[k], order.get(k, 99))):
            one, many = C.LINK_NOUNS.get(k, (str(k), str(k)))
            parts.append(f"{C.num(counts[k])} {one if counts[k] == 1 else many}")
        summary = f"{C.plural(len(rows), 'linked record')}: {', '.join(parts)}"
        return rows, summary

    LINK_COLS_FULL = [{"label": "Link", "w": 12}, {"label": "Description", "w": 21}, {"label": "Item", "w": 14},
                      {"label": "Virtual path", "w": 23, "mono": True},
                      {"label": "SHA-256", "w": 30, "mono": True, "hash": True}]
    LINK_COLS_ANNEX = [{"label": "Link", "w": 14}, {"label": "Description", "w": 31}, {"label": "Item", "w": 22},
                       {"label": "SHA-256", "w": 33, "mono": True, "hash": True}]

    def finding_block(self, f: dict) -> dict:
        self.finding_no += 1
        n = self.finding_no
        ref = C.finding_ref(n)
        readable = self.layout == "readable"
        ax = self.annex
        prov = f.get("provenance") or {}
        sig = f.get("significance") if f.get("significance") in C.SIGNIFICANCE else "supporting"
        self.sig_count[sig] += 1
        title = " ".join(str(f.get("title") or "").split()) or f"Finding {f.get('id')}"
        heading = f"{ref} \u2014 {title}"
        fid = f.get("id")
        iid = f.get("item_id") or prov.get("item_id")
        a = self.artifact(f.get("artifact_id")) if f.get("artifact_id") is not None else None
        if iid is None and a:
            iid = a["item_id"]
        it = self.item(iid)
        if it is not None:
            self.ref(it["id"], ref)
        kind = {"item": "Item", "artifact": "Record", "entity": "Identifier", "excerpt": "Excerpt"}.get(
            f.get("target_kind"), C.s(f.get("target_kind")))
        ex0 = f.get("excerpt") if isinstance(f.get("excerpt"), dict) else {}
        word = {"chat": "Conversation excerpt", "text": "Text excerpt", "hex": "Data excerpt"}.get(ex0.get("type"))
        if not word:
            word = {"artifact": "Record", "entity": "Identifier"}.get(f.get("target_kind")) \
                or (it or {}).get("category") or prov.get("category") or kind
        comment = str(f.get("comment") or "").strip()
        body: list = [{"t": "rich", "style": "sig", "parts": [
            {"text": C.SIGNIFICANCE[sig][0], "bold": True, "color": C.SIGNIFICANCE[sig][1]},
            {"text": f" \u00b7 {word}", "muted": True}]}]
        if comment:
            body.append({"t": "comment", "text": comment})
        # ---- technical record (provenance annex / inline in the detailed layout)
        tech: list = []
        frows = [{"k": "Finding", "v": f"{ref} (finding ID {fid}) \u2014 {kind}, significance {C.SIGNIFICANCE[sig][0]}"}]
        if f.get("updated_at") and f.get("updated_by"):
            frows.append({"k": "Last edited", "v": f"{C.fmt_utc(f['updated_at'])} by {f['updated_by']}"})
        has_prov = it is not None or bool(prov.get("vpath")) or bool(prov.get("sha256"))
        if has_prov:
            tech.append({"t": "kv", "rows": frows + self.provenance_rows(f, prov, it)})
        else:
            frows.append({"k": "Bookmarked", "v": C.fmt_utc(prov.get("captured_at") or f.get("created_at"))
                          + (f" by {f['created_by']}" if f.get("created_by") else "")})
            tech.append({"t": "kv", "rows": frows})
        if a:
            tech += [{"t": "subhead", "text": "Record"}, {"t": "kv", "rows": self.record_rows(a)}]
            if readable and not (isinstance(f.get("excerpt"), dict) and f["excerpt"].get("type")):
                label = str(a.get("type") or "record").replace(".", " ").replace("_", " ").capitalize()
                when = f" \u00b7 {self.human_rec(a.get('ts'), a.get('data'))}" if a.get("ts") is not None else ""
                if a.get("title"):
                    body.append({"t": "excerpt", "text": str(a["title"]), "lines": [],
                                 "caption": f"{label}{when}"})
        ent_line = None
        if f.get("entity_id") is not None:
            e = self.entity(f["entity_id"])
            if e:
                n_items, n_cust = self.con.execute(
                    "SELECT COUNT(DISTINCT h.item_id), COUNT(DISTINCT i.custodian_id) FROM entity_hits h "
                    "JOIN items i ON i.id=h.item_id WHERE h.entity_id=?", (e["id"],)).fetchone()
                occurs = f"{C.plural(n_items, 'item')}, {C.plural(n_cust, 'custodian')}"
                tech += [{"t": "subhead", "text": "Identifier"}, {"t": "kv", "rows": [
                    {"k": "Type", "v": C.s(e["type"])}, {"k": "Value", "v": C.s(e["value"]), "mono": True},
                    {"k": "Displayed as", "v": C.s(e.get("display"))}, {"k": "Occurs in", "v": occurs}]}]
                ent_line = (f"identifier of type {e['type']}, found in {C.plural(n_items, 'item')} of "
                            f"{C.plural(n_cust, 'custodian')}")
                if readable:
                    body.append({"t": "rich", "style": "ident", "parts": [
                        {"text": f"{str(e['type']).upper() if len(str(e['type'])) <= 4 else str(e['type']).capitalize()}"
                                 ": ", "muted": True},
                        {"text": C.s(e.get("display") or e["value"]), "bold": True}]})
        ex = f.get("excerpt")
        if self.inc["excerpts"] and isinstance(ex, dict) and ex.get("type"):
            parts = self.excerpt_parts(f, ex, it, ref)
            if parts:
                tech.append({"t": "subhead", "text": "Excerpt"})
                tech += parts["annex"] if readable else parts["full"]
                if readable:
                    body += parts["body"]
        if self.inc["thumbnails"] and it is not None:
            img = self.image_block(it, short=readable)
            if img:
                if readable:
                    body.append(img)
                    tech += [{"t": "subhead", "text": "Picture"}, {"t": "p", "style": "small", "text": (
                        "The picture in the main body is a reduced-size preview generated by the examination "
                        "software (derived data); the original picture is identified by the SHA-256 above.")}]
                else:
                    tech += [{"t": "subhead", "text": "Picture"}, img]
        link_rows, link_summary = ([], "")
        if self.inc["linked_data"] and f.get("links"):
            link_rows, link_summary = self.link_rows(f["links"], ref)
        if readable:
            href = f"prov-{fid}" if "provenance" in ax else None
            parts = [{"text": "Source: ", "bold": True}]
            if has_prov:
                name = prov.get("name") or (it or {}).get("name") or C.DASH
                cust = prov.get("custodian")
                if isinstance(cust, dict):
                    cust = cust.get("name")
                if not cust and it and it.get("custodian_id") is not None:
                    cust = self.cust.get(it["custodian_id"])
                ev = prov.get("evidence") if isinstance(prov.get("evidence"), dict) else None
                evl = (ev or {}).get("label") or (self.evidence.get((it or {}).get("evidence_id")) or {}).get("label")
                parts.append({"text": str(name)})
                origin = ", ".join(str(x) for x in (cust, evl) if x)
                if origin:
                    parts.append({"text": f" \u2014 {origin}"})
                sha = prov.get("sha256") or (it or {}).get("sha256")
                if sha:
                    parts += [{"text": " \u2014 SHA-256 "}, {"text": C.short_hash(sha), "mono": True}]
            else:
                parts.append({"text": ent_line or "no source file is attached to this finding"})
            if href:
                parts += [{"text": " \u2014 "}, {"text": f"Annex {ax['provenance']}, ref {ref}", "href": href}]
            body.append({"t": "rich", "style": "source", "parts": parts})
            if link_rows:
                parts = [{"text": link_summary}]
                if "links" in ax:
                    parts += [{"text": " \u2014 listed in "},
                              {"text": f"Annex {ax['links']}, ref {ref}", "href": f"links-{fid}"}]
                body.append({"t": "rich", "style": "source", "parts": parts})
                self.link_blocks.append({"t": "refblock", "anchor": f"links-{fid}", "ref": ref, "title": title,
                                         "note": link_summary, "blocks": [
                                             {"t": "table", "columns": self.LINK_COLS_ANNEX, "empty": "",
                                              "rows": [[r[0], r[1], r[2], r[4]] for r in link_rows]}]})
            self.prov_blocks.append({"t": "refblock", "anchor": f"prov-{fid}", "ref": ref, "title": title,
                                     "note": None, "blocks": tech})
        else:
            if has_prov or len(tech) > 1:
                body.append({"t": "subhead", "text": "Provenance"})
            body += tech
            if link_rows:
                body.append({"t": "subhead", "text": f"Linked data ({C.num(len(link_rows))})"})
                body.append({"t": "table", "columns": self.LINK_COLS_FULL, "rows": link_rows, "empty": ""})
        self.flist.append({"ref": ref, "title": title, "line": C.first_sentence(comment), "sig": sig,
                           "sig_label": C.SIGNIFICANCE[sig][0], "anchor": f"finding-{fid}"})
        return {"t": "finding", "anchor": f"finding-{fid}", "heading": heading, "level": 3, "ref": ref,
                "sig": sig, "sig_label": C.SIGNIFICANCE[sig][0], "blocks": body, "number": n}

    def findings_section(self, groups):
        blocks: list = []
        if not any(g["findings"] for g in groups):
            blocks.append({"t": "p", "text": "No findings were selected for this report.", "style": "muted"})
            return blocks
        blocks.append({"t": "p", "text": (
            "The findings are grouped in the examiner\u2019s folders. Each is marked Key, Supporting or For review "
            "and is followed by the examiner\u2019s narrative"
            + (" and one line naming its source." if self.layout == "readable"
               else " and its provenance; hash values are those of the original items."))})
        folders = {r[0]: (r[1], r[2]) for r in self.con.execute("SELECT id, parent_id, name FROM finding_folders")}
        total = sum(len(g["findings"]) for g in groups)
        for g in groups:
            folder = g["folder"]
            names = [str(folder.get("name"))]
            p, seen = folders.get(folder.get("id"), (None, None))[0], set()
            while p is not None and p in folders and p not in seen:
                seen.add(p)
                names.insert(0, str(folders[p][1]))
                p = folders[p][0]
            anchor = f"folder-{folder.get('id') if folder.get('id') is not None else 'unfiled'}"
            blocks.append({"t": "heading", "level": 2, "anchor": anchor, "text": " \u203a ".join(names)})
            if folder.get("description"):
                blocks.append({"t": "p", "text": str(folder["description"]), "style": "lead"})
            if not g["findings"]:
                blocks.append({"t": "p", "text": "No findings in this folder.", "style": "muted"})
            for f in g["findings"]:
                blocks.append(self.finding_block(f))
                self.progress("collect", self.finding_no, total)
        return blocks

    def provenance_annex(self) -> list:
        return [{"t": "p", "text": (
            "The complete technical record of each finding, under the reference number used in the main body: "
            "location within the evidence, size, MD5, SHA-1 and SHA-256 of the original item, timestamps, and "
            "the hash and verification result of each excerpt. Times are UTC (YYYY-MM-DD HH:MM:SS).")}] \
            + (self.prov_blocks or [{"t": "p", "text": "No findings were selected for this report.",
                                     "style": "muted"}])

    def links_annex(self) -> list:
        fi = self.annex.get("file-index")
        return [{"t": "p", "text": (
            "Records linked to each finding (only links the examiner kept included). Each linked item is identified "
            "by its item number and SHA-256"
            + (f"; its full path is given in Annex {fi} under the same item number." if fi else "."))}] \
            + (self.link_blocks or [{"t": "p", "text": "No linked data is recorded for the findings in this report.",
                                     "style": "muted"}])

    def glossary(self) -> list:
        terms = [
            ("Audit trail", "The case\u2019s own log of every action taken by examiners and by the software, with date, "
                            "time and user. It shows who did what, and when."),
            ("Container", "A file that holds other files \u2014 for example a ZIP archive or a mailbox. The files "
                          "inside are examined individually."),
            ("Custodian", "The person to whom an evidence source is attributed, for example the user of a seized "
                          "laptop or telephone."),
            ("Duplicate", "A file whose content is identical to another file in the case (same SHA-256), whatever "
                          "its name or location."),
            ("Evidence source", "One body of data added to the case, such as a forensic image of a disk, a telephone "
                                "extraction or a folder of files."),
            ("Excerpt", "A passage, group of messages or range of bytes quoted from an item. Its own hash is "
                        "recorded so that any later change to the quotation would be detected."),
            ("Hash (digital fingerprint)", "A short code calculated from the complete content of a file. The same "
                                           "content always gives the same code, and changing even one character "
                                           "gives a different one, so a matching hash shows that a file is "
                                           "unchanged."),
            ("Hash set", "A list of hashes of already-known files, used to recognise them automatically \u2014 "
                         "either known unlawful or suspicious files, or known harmless system files."),
            ("Identifier", "A value such as a telephone number, email address, bank account number or web address "
                           "that the software recognised in the text of an item."),
            ("Linked data", "Other items connected to a finding, for example the rest of a conversation, the email "
                            "an attachment came from, or other files containing the same account number."),
            ("Locator", "The exact place inside a file where a record or excerpt was found, for example a line "
                        "number or character position."),
            ("Manifest", "A list of every file in an evidence source with its size and hash. The hash of the "
                         "manifest itself identifies the whole source."),
            ("MD5, SHA-1, SHA-256", "Three standard methods of calculating a hash. SHA-256 is the strongest and is "
                                    "the main identifier in this report; MD5 and SHA-1 are given so that results "
                                    "can be compared with other forensic tools."),
            ("Metadata", "Information about a file rather than its content: its name, size, dates, author, the "
                         "device that created it, and similar."),
            ("OCR", "Optical character recognition: software that reads the text in a scanned page or picture so "
                    "that it can be searched. The result can contain reading errors and is always checked against "
                    "the original image."),
            ("Provenance", "The record of where an item came from: the evidence source, its location within that "
                           "source, its hashes and its dates."),
            ("Thumbnail", "A small preview of a picture generated by the software. It is for display only; the "
                          "original picture is preserved unaltered."),
            ("Timestamp", "A date and time recorded by a device or stored in a file, such as when a file was "
                          "created or modified, or when a message was sent."),
            ("UTC", "Coordinated Universal Time, the international reference time. Indian Standard Time, for "
                    "example, is UTC+05:30."),
            ("Virtual path", "The location of an item as shown by the examination software, starting from the "
                             "evidence source and passing through any containers, for example "
                             "ev1:/Mail/inbox.mbox!/message.eml."),
        ]
        return [{"t": "p", "text": "Plain-language explanations of the technical terms used in this report."},
                {"t": "kv", "style": "defs", "rows": [{"k": k, "v": v} for k, v in terms]}]

    # ------------------------------------------------------------------ appendices
    def str_appendix(self, list_id: int, letter: str):
        kl = self.con.execute("SELECT id, name, created_at, last_run FROM keyword_lists WHERE id=?",
                              (list_id,)).fetchone()
        terms, totals = None, {}
        try:
            from analyser.features import str_report  # §6 search term report
            res = str_report.compute(self.con, list_id=list_id)
            if isinstance(res, dict):
                for key in ("terms", "rows", "items"):
                    if isinstance(res.get(key), list):
                        terms = res[key]
                        break
                totals = res.get("totals") if isinstance(res.get("totals"), dict) else {}
        except (ImportError, AttributeError):
            terms = None
        if terms is None:
            terms, totals = _str_fallback(self.con, list_id)

        def dist(v, key):
            if not v:
                return C.DASH
            if isinstance(v, dict):
                v = [{key: k, "items": n} for k, n in v.items()]
            parts = []
            for x in v:
                if isinstance(x, dict):
                    parts.append(f"{x.get(key) or x.get('name') or C.DASH} {C.num(x.get('items'))}")
            return "; ".join(parts) or C.DASH

        rows = [[C.s(t.get("term")) + (f" ({t['error']})" if t.get("error") else ""), C.num(t.get("items")), C.num(t.get("hits")), C.num(t.get("unique_items")),
                 C.num(t.get("items_with_family")), dist(t.get("by_custodian"), "name"),
                 dist(t.get("by_category"), "category")] for t in terms]
        any_items = totals.get("items_any", totals.get("items"))
        blocks = [{"t": "kv", "rows": [
            {"k": "Keyword list", "v": f"#{kl['id']} {kl['name']}" if kl else C.s(list_id)},
            {"k": "Terms", "v": C.num(len(terms))},
            {"k": "Last run", "v": C.fmt_utc(kl["last_run"]) if kl else C.DASH},
            {"k": "Items hit by any term", "v": C.num(any_items)},
            {"k": "Including family members", "v": C.num(totals.get("with_family"))}]},
            {"t": "p", "style": "small", "text": (
                "Items: items with at least one hit. Hits: total occurrences. Unique: items hit by no other term of "
                "the list. With family: hit items plus the members of their families (email with attachments, "
                "document with embedded objects).")},
            {"t": "table", "columns": [
                {"label": "Term", "w": 20, "mono": True}, {"label": "Items", "w": 8, "align": "right"},
                {"label": "Hits", "w": 8, "align": "right"}, {"label": "Unique", "w": 8, "align": "right"},
                {"label": "With family", "w": 9, "align": "right"}, {"label": "By custodian", "w": 23},
                {"label": "By category", "w": 24}], "rows": rows, "empty": "The keyword list contains no terms."}]
        return blocks

    def hash_appendix(self, letter: str):
        con = self.con
        sets = con.execute("SELECT set_uid, set_name, category, COUNT(DISTINCT item_id) FROM hash_hits "
                           "GROUP BY set_uid, set_name, category").fetchall()
        corder = {k: i for i, k in enumerate(C.HASH_CATEGORY_ORDER)}
        sets = sorted(sets, key=lambda r: (corder.get(r[2], 9), r[1] or "", r[0]))
        blocks: list = [{"t": "p", "text": (
            "Items whose MD5, SHA-1 or SHA-256 matched an entry of a hash set. Known-good matches (for example NSRL) "
            "are summarised by count only.")}]
        blocks.append({"t": "table", "columns": [
            {"label": "Hash set", "w": 46}, {"label": "Category", "w": 20}, {"label": "Matched items", "w": 16,
                                                                             "align": "right"}],
            "rows": [[C.s(r[1]), C.HASH_CATEGORY_LABELS.get(r[2], C.s(r[2])), C.num(r[3])] for r in sets],
            "empty": "No hash-set matches are recorded in this case."})
        total = con.execute("SELECT COUNT(*) FROM hash_hits WHERE category<>'known_good'").fetchone()[0]
        if not total:
            return blocks
        rows = con.execute(
            "SELECT h.set_name, h.category, h.matched_on, h.label, i.id, i.name, i.sha256 FROM hash_hits h "
            "JOIN items i ON i.id=h.item_id WHERE h.category<>'known_good' "
            "ORDER BY CASE h.category WHEN 'known_bad' THEN 0 WHEN 'alert' THEN 1 ELSE 2 END, h.set_name, h.set_uid, "
            "i.id LIMIT ?", (MAX_HASH_ROWS,)).fetchall()
        out = []
        for r in rows:
            self.ref(r[4], f"Annex {letter}")
            setn = r[0] + (f" ({r[3]})" if r[3] else "")
            out.append([setn, C.HASH_CATEGORY_LABELS.get(r[1], C.s(r[1])), f"#{r[4]} {r[5]}",
                        C.s((r[2] or "").upper().replace("SHA", "SHA-")), C.s(r[6])])
        blocks.append({"t": "subhead", "text": "Matched items"})
        if total > len(rows):
            blocks.append({"t": "note", "tone": "info", "text": f"The first {C.num(len(rows))} of {C.num(total)} "
                                                                  "matches are listed."})
        blocks.append({"t": "table", "columns": [
            {"label": "Hash set", "w": 20}, {"label": "Category", "w": 11}, {"label": "Item", "w": 25},
            {"label": "Matched on", "w": 10}, {"label": "Item SHA-256", "w": 34, "mono": True, "hash": True}],
            "rows": out, "empty": ""})
        return blocks

    def audit_appendix(self):
        con = self.con
        rows = con.execute("SELECT action, COUNT(*), MIN(at), MAX(at) FROM audit WHERE at<=? GROUP BY action "
                           "ORDER BY action", (self.gen,)).fetchall()
        blocks: list = [{"t": "p", "text": (
            "Summary of the case audit trail (chain of custody) up to the time this report was generated, followed "
            "by every audit entry that concerns findings.")}]
        blocks.append({"t": "table", "columns": [
            {"label": "Action", "w": 34, "mono": True}, {"label": "Events", "w": 12, "align": "right"},
            {"label": "First (UTC)", "w": 27}, {"label": "Last (UTC)", "w": 27}],
            "rows": [[r[0], C.num(r[1]), C.fmt_utc(r[2]), C.fmt_utc(r[3])] for r in rows],
            "empty": "The audit trail is empty."})
        fr = con.execute("SELECT id, at, actor, action, target, detail FROM audit WHERE at<=? AND action LIKE "
                         "'finding%' ORDER BY at, id LIMIT ?", (self.gen, MAX_AUDIT_ROWS + 1)).fetchall()
        blocks.append({"t": "subhead", "text": "Finding-related audit entries"})
        if len(fr) > MAX_AUDIT_ROWS:
            fr = fr[:MAX_AUDIT_ROWS]
            blocks.append({"t": "note", "tone": "info", "text": f"The first {C.num(MAX_AUDIT_ROWS)} entries are "
                                                                  "listed; the complete trail is in the case."})
        blocks.append({"t": "table", "columns": [
            {"label": "#", "w": 6, "align": "right"}, {"label": "Time (UTC)", "w": 17}, {"label": "Examiner", "w": 12},
            {"label": "Action", "w": 19, "mono": True}, {"label": "Target", "w": 11},
            {"label": "Detail", "w": 35, "mono": True}],
            "rows": [[str(r[0]), C.fmt_utc(r[1]), C.s(r[2]), r[3], C.s(r[4]), C.compact_json(r[5]) or C.DASH]
                     for r in fr],
            "empty": "No finding-related audit entries."})
        return blocks

    def exceptions_annex(self):
        """Annex "Exceptions and reconciliation" (analyser/features/exceptions.py): readable layout = summary and
        reconciliation, the full list is the separate processing exception report; detailed = full list inline."""
        from analyser.features import exceptions as X
        data = X.compute(self.case)
        readable = self.layout == "readable"
        return X.summary_blocks(data, full_list=not readable, list_cap=X.ANNEX_MAX_ROWS, compact=readable)

    def chronology_annex(self):
        """Annex "Fact chronology" (analyser/features/chronology.py; include option ``chronology``)."""
        from analyser.features.chronology import report_section
        return report_section(self.con, self.settings)

    def qa_review_annex(self):
        """Annex "Peer review (quality assurance)" (analyser/features/qa_review.py; include option ``qa_review``:
        None = automatic, included when the case has a QA review)."""
        from analyser.features.qa_review import report_section
        return report_section(self.con, self.settings)

    def diary_annex(self):
        """Annex "Examination record (case diary)" (analyser/features/diary.py; include option ``diary``)."""
        from analyser.features.diary import report_section
        return report_section(self.con, self.settings)

    def _qa_auto(self) -> bool:
        v = self.inc.get("qa_review")
        if v is not None:
            return bool(v)
        from analyser.features.qa_review import has_reviews
        return has_reviews(self.con)

    def tar_annex(self):
        """Annex "Technology-assisted review" (analyser/features/tar.py; include option ``tar``; optional
        settings['tar_project_ids'] limits the projects)."""
        from analyser.features.tar import report_section as tar_section
        return tar_section(self.con, self.settings)

    def tags_annex(self):
        """Annex "Tag summary" (analyser/features/tag_stats.py; include option ``tags``: true = every tag, list of
        tag ids = those tags)."""
        from analyser.features.tag_stats import report_section as tag_section
        return tag_section(self.con, self.settings)

    def tagged_messages_annex(self):
        """Annex "Tagged messages and records" (analyser/features/artifact_tags.py; include option
        ``tagged_messages``: true = every tag, list of tag ids = those tags)."""
        from analyser.features.artifact_tags import report_section as tagged_section
        return tagged_section(self, self.annex.get("tagged-messages"))

    def key_evidence_annex(self):
        """Annex "Key evidence" (analyser/features/key_evidence.py; include option ``key_evidence``)."""
        from analyser.features.key_evidence import report_section as ke_section
        return ke_section(self, self.annex.get("key-evidence"))

    def connections_annex(self):
        """Annex "File provenance (connections)" (analyser/features/connections_provenance.py; include option
        ``connections``: list of item ids)."""
        from analyser.features.connections_provenance import report_section as conn_section
        return conn_section(self, self.annex.get("connections"))

    def supertimeline_annex(self):
        """Annex "Super timeline" (analyser/features/supertimeline.py; include option ``supertimeline``: true or a
        filter object)."""
        from analyser.features.supertimeline import report_section as st_section
        return st_section(self, self.annex.get("supertimeline"))

    def remote_access_annex(self):
        """Annex "Remote access and file transfers" (analyser/features/remote_access.py; include option
        ``remote_access``)."""
        from analyser.features.remote_access import report_section as ra_section
        return ra_section(self, self.annex.get("remote-access"))

    def exhibit_annex(self):
        """Annex "Technical details of exhibits" (analyser/features/exhibit.py; include option ``exhibit``, on by
        default): device identity, image, volume layout and processing summary per evidence source."""
        from analyser.features.exhibit import report_section as exhibit_section
        return exhibit_section(self.case, self.settings)

    def file_index(self):
        ids = sorted(self.refs)
        self.load_items(ids)
        rows = []
        for iid in ids:
            it = self.items.get(iid)
            if not it:
                continue
            rows.append([str(iid), C.s(it["vpath"]), C.s(it.get("sha256")), ", ".join(self.refs[iid])])
        return [{"t": "p", "text": (
            "Every item referenced in this report (finding targets, linked data, conversation sources and hash-set "
            "matches) with its virtual path and SHA-256. Referenced in: F-nnn = that finding; \u201clink\u201d = "
            "linked data of that finding; Annex = the annex named.")},
            {"t": "table", "columns": [
                {"label": "Item", "w": 8, "align": "right"}, {"label": "Virtual path", "w": 42, "mono": True},
                {"label": "SHA-256", "w": 34, "mono": True, "hash": True}, {"label": "Referenced in", "w": 16}],
             "rows": rows, "empty": "No items are referenced in this report."}]

    # ------------------------------------------------------------------ build
    BODY_TITLES = {"scope": "Scope and method", "notes": "Examiner notes", "findings": "Findings"}
    ANNEX_TITLES = {"provenance": "Provenance", "links": "Linked data",
                    "evidence": "Evidence sources and manifest hashes", "processing": "Processing settings",
                    "search-terms": "Search term report", "hash-hits": "Hash-set matches",
                    "audit": "Audit summary", "file-index": "File index", "glossary": "Glossary",
                    "exceptions": "Exceptions and reconciliation", "chronology": "Fact chronology",
                    "qa-review": "Peer review (quality assurance)", "diary": "Examination record (case diary)",
                    "tar": "Technology-assisted review", "tags": "Tag summary",
                    "tagged-messages": "Tagged messages and records", "key-evidence": "Key evidence",
                    "connections": "File provenance (connections)", "supertimeline": "Super timeline",
                    "exhibit": "Technical details of exhibits",
                    "remote-access": "Remote access and file transfers"}

    def plan(self):
        """Decide which sections exist (and their numbers / annex letters) before any content is built, so the
        main body can refer to annexes."""
        inc = self.inc
        readable = self.layout == "readable"
        body = [k for k, on in (("scope", inc["methodology"]), ("notes", bool(inc.get("notes"))),
                                ("findings", inc["findings"])) if on]
        annex = [k for k, on in (
            ("provenance", inc["findings"] and readable),
            ("links", inc["findings"] and inc["linked_data"] and readable),
            ("evidence", inc["evidence"]), ("processing", inc["methodology"]),
            ("search-terms", inc.get("search_terms") is not None), ("hash-hits", inc["hash_hits"]),
            ("audit", inc["audit_summary"]), ("file-index", True),
            ("glossary", bool(self.settings.get("include_glossary", True))),
            ("exceptions", bool(inc.get("exceptions", True))),
            ("chronology", bool(inc.get("chronology"))),
            ("qa-review", self._qa_auto()), ("diary", bool(inc.get("diary"))),
            ("tar", bool(inc.get("tar"))), ("tags", bool(inc.get("tags"))),
            ("tagged-messages", bool(inc.get("tagged_messages"))),
            ("key-evidence", bool(inc.get("key_evidence"))),
            ("connections", bool(inc.get("connections"))),
            ("supertimeline", bool(inc.get("supertimeline"))),
            ("remote-access", bool(inc.get("remote_access"))),
            # settings stored before the option existed have no "exhibit" key: those reports stay as they were
            ("exhibit", bool(inc.get("exhibit", False)))) if on]
        self.body_no = {k: str(i + 1) for i, k in enumerate(body)}
        self.annex = {k: chr(ord("A") + i) for i, k in enumerate(annex)}
        return body, annex

    def build(self) -> dict:
        inc = self.inc
        body_keys, annex_keys = self.plan()
        meta = self.meta()
        self.progress("collect", 0, 0)
        groups = load_findings(self.con, self.settings.get("folders")) if inc["findings"] else []
        # drop empty folders unless a later folder in the list is one of their descendants with findings
        if groups:
            parents = {r[0]: r[1] for r in self.con.execute("SELECT id, parent_id FROM finding_folders")}

            def ancestors(fid):
                out, seen = set(), set()
                p = parents.get(fid)
                while p is not None and p not in seen:
                    seen.add(p)
                    out.add(p)
                    p = parents.get(p)
                return out
            keep_anc: set = set()
            for g in groups:
                if g["findings"] and g["folder"].get("id") is not None:
                    keep_anc |= ancestors(g["folder"]["id"])
            groups = [g for g in groups if g["findings"] or (g["folder"].get("id") in keep_anc)]
        tot = self.totals()
        content: dict[str, list] = {}
        if inc["findings"]:
            content["findings"] = self.findings_section(groups)        # first: fills references and annex blocks
        if "scope" in self.body_no:
            content["scope"] = self.scope_section(tot)
        if "notes" in self.body_no:
            content["notes"] = [{"t": "p", "text": para.strip()} for para in str(inc["notes"]).split("\n\n")
                                if para.strip()]
        builders = {
            "provenance": self.provenance_annex, "links": self.links_annex,
            "evidence": lambda: self.evidence_section(tot), "processing": self.methodology,
            "search-terms": lambda: self.str_appendix(inc["search_terms"], self.annex["search-terms"]),
            "hash-hits": lambda: self.hash_appendix(self.annex["hash-hits"]),
            "audit": self.audit_appendix, "file-index": self.file_index, "glossary": self.glossary,
            "exceptions": self.exceptions_annex,
            "chronology": self.chronology_annex,
            "qa-review": self.qa_review_annex, "diary": self.diary_annex,
            "tar": self.tar_annex, "tags": self.tags_annex,
            "tagged-messages": self.tagged_messages_annex, "key-evidence": self.key_evidence_annex,
            "connections": self.connections_annex, "supertimeline": self.supertimeline_annex,
            "exhibit": self.exhibit_annex, "remote-access": self.remote_access_annex}
        for k in annex_keys:
            if k != "file-index":
                content[k] = builders[k]()
        content["file-index"] = self.file_index()                      # last: needs every reference
        sections: list[dict] = []
        if inc["case_summary"]:
            sections.append({"anchor": "sec-summary", "number": None, "title": "Executive summary",
                             "heading": "Executive summary", "level": 1, "appendix": False, "front": True,
                             "blocks": self.executive_summary(tot)})
        for k in body_keys:
            t = self.BODY_TITLES[k]
            sections.append({"anchor": f"sec-{k}", "number": self.body_no[k], "title": t,
                             "heading": f"{self.body_no[k]}. {t}", "level": 1, "appendix": False, "front": False,
                             "blocks": content[k]})
        for k in annex_keys:
            t = self.ANNEX_TITLES[k]
            sections.append({"anchor": f"sec-{k}", "number": self.annex[k], "title": t,
                             "heading": f"Annex {self.annex[k]} \u2014 {t}", "level": 1, "appendix": True,
                             "front": False, "blocks": content[k]})
        toc = []
        n_find = len(self.flist)
        for level, anchor, text in iter_headings({"sections": sections}):
            if level < 3 or n_find <= TOC_FINDINGS_MAX:
                toc.append({"level": level, "anchor": anchor, "text": text})
        return {
            "version": 2,
            "layout": self.layout,
            "meta": meta,
            "cover": self.cover(meta) if inc["cover"] else None,
            "toc": bool(inc["toc"]),
            "toc_entries": toc,
            "sections": sections,
        }


def _str_fallback(con, list_id: int):
    """Search term report computed from keyword_hits (used when the STR feature module is unavailable)."""
    kws = con.execute("SELECT id, term FROM keywords WHERE list_id=? ORDER BY id", (list_id,)).fetchall()
    hits: dict[int, dict[int, int]] = {}
    for kid, iid, cnt in con.execute(
            "SELECT h.keyword_id, h.item_id, h.count FROM keyword_hits h JOIN keywords k ON k.id=h.keyword_id "
            "WHERE k.list_id=?", (list_id,)):
        hits.setdefault(kid, {})[iid] = cnt
    all_items = sorted({i for d in hits.values() for i in d})
    info: dict[int, tuple] = {}
    fam_members: dict[int, set] = {}
    for i in range(0, len(all_items), 900):
        part = all_items[i:i + 900]
        q = ",".join("?" * len(part))
        for r in con.execute(f"SELECT i.id, i.family_id, i.category, c.name FROM items i LEFT JOIN custodians c "
                             f"ON c.id=i.custodian_id WHERE i.id IN ({q})", part):
            info[r[0]] = (r[1], r[2], r[3])
    fams = sorted({v[0] for v in info.values() if v[0] is not None})
    for i in range(0, len(fams), 900):
        part = fams[i:i + 900]
        for fid, iid in con.execute(f"SELECT family_id, id FROM items WHERE family_id IN ({','.join('?' * len(part))})",
                                    part):
            fam_members.setdefault(fid, set()).add(iid)

    def with_family(ids):
        out = set(ids)
        for x in ids:
            fid = info.get(x, (None,))[0]
            if fid is not None:
                out |= fam_members.get(fid, set())
        return out
    count_by_item: dict[int, int] = {}
    for d in hits.values():
        for iid in d:
            count_by_item[iid] = count_by_item.get(iid, 0) + 1
    terms = []
    for kid, term in kws:
        d = hits.get(kid, {})
        ids = set(d)
        cust: dict = {}
        cat: dict = {}
        for iid in ids:
            _, c_, cu = info.get(iid, (None, None, None))
            cust[cu or "(none)"] = cust.get(cu or "(none)", 0) + 1
            cat[c_ or "Unknown"] = cat.get(c_ or "Unknown", 0) + 1
        terms.append({"term": term, "items": len(ids), "hits": sum(d.values()),
                      "unique_items": sum(1 for i in ids if count_by_item.get(i) == 1),
                      "items_with_family": len(with_family(ids)),
                      "by_custodian": [{"name": k, "items": v} for k, v in sorted(cust.items(), key=lambda x: (-x[1], x[0]))],
                      "by_category": [{"category": k, "items": v} for k, v in sorted(cat.items(), key=lambda x: (-x[1], x[0]))]})
    return terms, {"items_any": len(all_items), "with_family": len(with_family(set(all_items)))}


def build_model(case, settings: dict, report_id: int, generated_at: float, actor: str | None = None,
                progress=None) -> dict:
    """Build the report model. `case` is an open analyser.core.case.Case (reads only)."""
    return _Builder(case, settings, report_id, generated_at, actor, progress).build()


def iter_headings(model: dict):
    """(level, anchor, text) of every heading in document order (sections, folders, findings)."""
    for sec in model["sections"]:
        yield 1, sec["anchor"], sec["heading"]
        for b in sec["blocks"]:
            if b["t"] == "heading":
                yield b["level"], b["anchor"], b["text"]
            elif b["t"] == "finding":
                yield b["level"], b["anchor"], b["heading"]
