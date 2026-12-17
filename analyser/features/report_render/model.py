"""Report model (docs/FEATURES_B1.md §8): one plain-dict document built once from the case.

HTML, PDF and DOCX renderers consume the same model, so every format contains identical content in identical
order. The model is a pure function of (case state, settings, report id, generation time): building it twice
for the same inputs gives the same result, which makes the rendered files reproducible.

Block types (``t``):
  p        {text, style: normal|muted|small|lead}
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
  finding  {anchor, heading, level 3, sig, sig_label, blocks: [...]}
"""
from __future__ import annotations

import hashlib
import io
import json
from datetime import timezone

from analyser.core.case import TOOL_NAME, TOOL_VERSION

from . import common as C

DEFAULT_TITLE = "Forensic examination report"
DEFAULT_MARKING = "CONFIDENTIAL \u2014 LAW ENFORCEMENT SENSITIVE"
FORMATS = ("html", "pdf", "docx")
INCLUDE_DEFAULTS = {"cover": True, "toc": True, "case_summary": True, "evidence": True, "methodology": True,
                    "findings": True, "linked_data": True, "excerpts": True, "thumbnails": True,
                    "search_terms": None, "hash_hits": True, "audit_summary": True, "notes": None}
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
    return {"title": title, "folders": fl, "include": inc, "formats": fm, "examiner": examiner,
            "confidentiality": marking, "timezone": tz}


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
        self.sections: list[dict] = []
        self.toc: list[dict] = []
        self.sec_no = 0
        self.app_no = 0
        self.finding_no = 0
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
                    "atime, doc_time, md5, sha1, sha256, stored, thumb_sha256, is_dir "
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

    def add_section(self, key: str, title: str, blocks: list, appendix: bool = False) -> dict:
        if appendix:
            letter = chr(ord("A") + self.app_no)
            self.app_no += 1
            heading, number = f"Appendix {letter} \u2014 {title}", letter
        else:
            self.sec_no += 1
            heading, number = f"{self.sec_no}. {title}", str(self.sec_no)
        sec = {"anchor": f"sec-{key}", "number": number, "title": title, "heading": heading, "level": 1,
               "appendix": appendix, "blocks": blocks}
        self.sections.append(sec)
        self.toc.append({"level": 1, "anchor": sec["anchor"], "text": heading})
        return sec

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
            "timezone_label": self.tz_label, "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
            "tool_line": f"{TOOL_NAME} {TOOL_VERSION}", "marking": self.settings.get("confidentiality") or "",
            "settings_sha256": settings_digest(self.settings),
            "lang": "en",
        }

    def cover(self, meta: dict) -> dict:
        rows = [
            {"k": "Case name", "v": C.s(meta["case_name"])},
            {"k": "Case number", "v": C.s(meta["case_number"])},
            {"k": "Agency / unit", "v": C.s(meta["agency"])},
        ]
        if meta.get("offence"):
            rows.append({"k": "Offence", "v": meta["offence"]})
        rows += [
            {"k": "Examiner", "v": C.s(meta["examiner"])},
            {"k": "Generated (UTC)", "v": meta["generated_utc"]},
        ]
        if meta["generated_local"]:
            rows.append({"k": "Generated (local time)", "v": meta["generated_local"]})
        rows += [
            {"k": "Times in this report", "v": "UTC unless stated otherwise"},
            {"k": "Tool", "v": meta["tool_line"]},
            {"k": "Report ID", "v": meta["report_code"], "mono": True},
        ]
        return {
            "kicker": "Digital forensic examination report",
            "title": meta["title"],
            "subtitle": meta["case_name"],
            "rows": rows,
            "statement": ("This report was generated by the examination software from the case database. Hash values "
                          "identify each original item; the SHA-256 of every output file of this report is recorded "
                          "in the case audit trail (action \u201creport.create\u201d)."),
        }

    # ------------------------------------------------------------------ 1. case summary
    def case_summary(self):
        con, info = self.con, self.info
        tot = con.execute(
            "SELECT COALESCE(SUM(is_dir=0),0), COALESCE(SUM(is_dir=0 AND is_container=0),0), "
            "COALESCE(SUM(is_container=1 AND is_dir=0),0), COALESCE(SUM(is_dir=1),0), "
            "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth=0 THEN size END),0), COALESCE(SUM(is_duplicate=1),0), "
            "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth>0 THEN 1 END),0) FROM items").fetchone()
        n_email = con.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
        n_chat = con.execute("SELECT COUNT(*) FROM artifacts WHERE type='chat.message'").fetchone()[0]
        n_art = con.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        n_ent = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        n_ocr = con.execute("SELECT COUNT(*) FROM items WHERE meta LIKE '%\"pages_ocr\"%'").fetchone()[0]
        blocks: list = []
        if info.get("description"):
            blocks.append({"t": "p", "text": info["description"], "style": "lead"})
        kv = [
            {"k": "Case name", "v": C.s(info.get("name"))},
            {"k": "Case number", "v": C.s(info.get("case_number"))},
            {"k": "Agency", "v": C.s(info.get("agency"))},
            {"k": "Unit", "v": C.s(info.get("unit"))},
        ]
        if info.get("offence"):
            kv.append({"k": "Offence", "v": info["offence"]})
        kv += [
            {"k": "Examiner", "v": C.s(self.settings.get("examiner") or info.get("examiner") or self.actor)},
            {"k": "Case created", "v": C.fmt_utc(info.get("created_at"))},
        ]
        if info.get("notes"):
            kv.append({"k": "Case notes", "v": info["notes"]})
        blocks.append({"t": "kv", "rows": kv})
        blocks.append({"t": "subhead", "text": "Case contents"})
        blocks.append({"t": "stats", "items": [
            ["Evidence sources", C.num(len(self.evidence))], ["Custodians", C.num(len(self.cust))],
            ["Items (files and embedded)", C.num(tot[0])], ["Extracted from containers", C.num(tot[6])],
            ["Containers", C.num(tot[2])], ["Folders", C.num(tot[3])],
            ["Original data size", C.human_size(tot[4])], ["Duplicate items", C.num(tot[5])],
            ["Emails", C.num(n_email)], ["Chat messages", C.num(n_chat)],
            ["Parsed records (artifacts)", C.num(n_art)], ["Extracted identifiers", C.num(n_ent)],
            ["Documents with OCR text", C.num(n_ocr)],
        ]})
        return blocks

    def findings_stats(self, groups) -> list:
        sig = {k: 0 for k in C.SIG_ORDER}
        n = links = 0
        for g in groups:
            for f in g["findings"]:
                n += 1
                sig[f.get("significance") if f.get("significance") in sig else "supporting"] += 1
                links += len(f.get("links") or [])
        total_case = self.con.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
        hh = {r[0]: r[1] for r in self.con.execute(
            "SELECT category, COUNT(DISTINCT item_id) FROM hash_hits GROUP BY category")}
        return [{"t": "subhead", "text": "Findings"}, {"t": "stats", "items": [
            ["Findings in this report", C.num(n)], ["Findings in case", C.num(total_case)],
            ["Key", C.num(sig["key"])], ["Supporting", C.num(sig["supporting"])],
            ["For review", C.num(sig["review"])], ["Folders in this report", C.num(len(groups))],
            ["Linked data rows", C.num(links)],
            ["Known-bad hash matches", C.num(hh.get("known_bad", 0))],
            ["Alert hash matches", C.num(hh.get("alert", 0))],
        ]}]

    # ------------------------------------------------------------------ 2. evidence
    def evidence_section(self):
        rows = []
        for ev in self.evidence.values():
            done = self.con.execute(
                "SELECT MAX(finished_at) FROM jobs WHERE kind='ingest' AND status='done' "
                "AND json_extract(params, '$.evidence_id')=?", (ev["id"],)).fetchone()[0]
            when = C.fmt_utc(done or ev.get("added_at"))
            status = ev.get("status") or ""
            label = f"#{ev['id']} {ev['label']}" + ("" if status in ("done", "") else f" ({status})")
            rows.append([label, C.s(self.cust.get(ev.get("custodian_id"))), C.s(ev.get("source_root")),
                         C.num(ev.get("item_count")), C.size_text(ev.get("total_bytes")),
                         C.s(ev.get("manifest_sha256")), when])
        return [
            {"t": "p", "text": "Evidence sources added to the case. The manifest SHA-256 is computed over the sorted "
                              "list of relative path, size and SHA-256 of every original file of the source and "
                              "allows the source to be re-verified independently."},
            {"t": "table", "columns": [
                {"label": "Evidence", "w": 13}, {"label": "Custodian", "w": 10},
                {"label": "Source path", "w": 18, "mono": True}, {"label": "Items", "w": 6, "align": "right"},
                {"label": "Size", "w": 11, "align": "right"}, {"label": "Manifest SHA-256", "w": 28, "mono": True,
                                                                "hash": True},
                {"label": "Processed (UTC)", "w": 14}],
             "rows": rows, "empty": "No evidence sources have been added."}]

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
        ]})
        blocks.append({"t": "subhead", "text": "Processing options per evidence source"})
        if not self.evidence:
            blocks.append({"t": "p", "text": "No evidence sources have been added.", "style": "muted"})
        for ev in self.evidence.values():
            opts = _jl(ev.get("options"), {}) or {}
            cu = self.cust.get(ev.get("custodian_id"))
            who = f" (custodian {cu})" if cu else ""
            blocks.append({"t": "p", "text": f"Evidence #{ev['id']} \u2014 {ev['label']}{who}", "style": "strong"})
            blocks.append({"t": "list", "items": self.describe_options(opts)})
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
            hl.append("Item hashes were compared with the hash sets listed in the hash-set appendix.")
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
        tl = ["All times in this report are shown in Coordinated Universal Time (UTC) unless stated otherwise.",
              "File-system times (created, modified, accessed) are as recorded by the source file system or "
              "container; document times (for example email sent, EXIF date taken, document created) come from "
              "the item\u2019s own metadata. Some sources (for example chat exports) record device-local time "
              "without a zone; such times are reproduced as recorded."]
        if self.tz_label != "UTC":
            tl.append(f"The report generation time is additionally stated in {self.tz_label}.")
        if self.tz_note:
            tl.append(self.tz_note)
        blocks.append({"t": "list", "items": tl})
        blocks.append({"t": "subhead", "text": "Derived data"})
        blocks.append({"t": "p", "text": (
            "Derived data \u2014 OCR text, entity (identifier) extraction, identity merging and near-duplicate "
            "detection \u2014 is analytical: it is produced automatically to assist the examination, is not itself "
            "original evidence, and is verified against the original items, which are identified in this report by "
            "their hash values and preserved unaltered in the case store.")})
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
        rows = [{"k": "Record type", "v": C.s(a.get("type"))}, {"k": "Record time", "v": C.fmt_utc(a.get("ts"))},
                {"k": "Summary", "v": C.s(a.get("title"))}, {"k": "Locator", "v": C.s(a.get("locator")), "mono": True}]
        data = a.get("data") or {}
        n = 0
        for k, v in data.items():
            if k in ("ts",) or v in (None, "", [], {}):
                continue
            n += 1
            if n > MAX_RECORD_FIELDS:
                rows.append({"k": "\u2026", "v": f"{len(data) - MAX_RECORD_FIELDS} further fields not shown"})
                break
            sv = v if isinstance(v, str) else C.compact_json(v)
            rows.append({"k": str(k).replace("_", " ").capitalize(), "v": sv[:4000]})
        return rows

    def excerpt_blocks(self, f: dict, ex: dict, it: dict | None) -> list:
        typ = ex.get("type")
        recorded = ex.get("sha256") or (f.get("provenance") or {}).get("excerpt_sha256")
        out: list = []
        if typ == "text":
            text = ex.get("text")
            start, end = ex.get("start"), ex.get("end")
            if text is None and it is not None and start is not None and end is not None:
                r = self.con.execute("SELECT content FROM fts_items WHERE rowid=?", (it["id"],)).fetchone()
                if r and r[0] is not None:
                    text = C.utf16_slice(r[0], int(start), int(end))
            text = text or ""
            now = C.sha256_text(text)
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
            out.append({"t": "excerpt", "text": shown, "lines": lines})
        elif typ == "chat":
            ids = [int(x) for x in (ex.get("artifact_ids") or []) if x is not None]
            arts = [a for a in (self.artifact(x) for x in ids) if a]
            chat_lines = []
            src_items = []
            for a in arts:
                d = a["data"]
                txt = d.get("text")
                txt = txt if isinstance(txt, str) else ("" if txt is None else C.compact_json(txt))
                att = d.get("attachment") or d.get("file") or d.get("photo")
                if att:
                    txt = (txt + " " if txt else "") + f"[attachment: {att}]"
                chat_lines.append({"ts": C.fmt_utc(a.get("ts") if a.get("ts") is not None else d.get("ts")),
                                   "sender": C.s(d.get("sender")), "text": txt})
                if a["item_id"] not in src_items:
                    src_items.append(a["item_id"])
            first = arts[0]["data"] if arts else {}
            title = " \u2014 ".join(x for x in (first.get("chat"), first.get("app")) if x) or "Conversation"
            hl = [{"k": "Messages", "v": f"{C.num(len(chat_lines))} (record ids {', '.join(map(str, ids)) or C.DASH})"}]
            stored = ex.get("text")
            if isinstance(stored, str):
                now = C.sha256_text(stored)
                hl.append({"k": "SHA-256 (UTF-8)", "v": now, "mono": True})
                hl.append({"k": "Verification", "v": self._verif(recorded, now)})
            elif recorded:
                hl.append({"k": "SHA-256 (recorded)", "v": recorded, "mono": True})
            out.append({"t": "chat", "title": title, "lines": chat_lines, "hash_lines": hl})
            for iid in src_items:
                self.ref(iid, f"F{self.finding_no}")
        elif typ == "hex":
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
            if now:
                hl.append({"k": "SHA-256 (bytes)", "v": now, "mono": True})
                hl.append({"k": "Verification", "v": self._verif(recorded, now)})
            elif recorded:
                hl.append({"k": "SHA-256 (recorded)", "v": recorded, "mono": True})
            note = err
            if data and len(data) > MAX_HEX_BYTES:
                note = (f"Only the first {C.num(MAX_HEX_BYTES)} bytes are reproduced; the hash covers the complete "
                        "selection.")
            out.append({"t": "hex", "rows": C.hexdump(data[:MAX_HEX_BYTES], off), "hash_lines": hl, "note": note})
        return out

    @staticmethod
    def _verif(recorded, now) -> str:
        if not recorded:
            return "No hash was recorded when the finding was created."
        if str(recorded).lower() == str(now).lower():
            return "Matches the hash recorded when the finding was created."
        return f"MISMATCH \u2014 recorded {recorded}"

    def image_block(self, it: dict) -> dict | None:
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
        cap = (f"Thumbnail of item #{it['id']} {it.get('name') or ''} \u2014 a reduced-size preview (derived data); "
               f"the original is identified by SHA-256 {it.get('sha256') or C.DASH}.")
        return {"t": "image", "jpeg": data, "w": w, "h": h, "caption": cap}

    def link_rows(self, links: list[dict]) -> list[list[str]]:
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
        for lk in links:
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
                self.ref(it["id"], f"F{self.finding_no} link")
            rows.append([kind, C.s(label), f"#{it['id']} {it['name']}" if it else C.DASH,
                         C.s(it["vpath"]) if it else C.DASH, C.s(it.get("sha256")) if it else C.DASH])
        return rows

    def finding_block(self, f: dict) -> dict:
        self.finding_no += 1
        n = self.finding_no
        prov = f.get("provenance") or {}
        sig = f.get("significance") if f.get("significance") in C.SIGNIFICANCE else "supporting"
        title = " ".join(str(f.get("title") or "").split()) or f"Finding {f.get('id')}"
        heading = f"Finding {n} \u2014 {title}"
        iid = f.get("item_id") or prov.get("item_id")
        a = self.artifact(f.get("artifact_id")) if f.get("artifact_id") is not None else None
        if iid is None and a:
            iid = a["item_id"]
        it = self.item(iid)
        if it is not None:
            self.ref(it["id"], f"F{n}")
        kind = {"item": "Item", "artifact": "Record", "entity": "Identifier", "excerpt": "Excerpt"}.get(
            f.get("target_kind"), C.s(f.get("target_kind")))
        meta = f"{kind} \u00b7 finding ID {f.get('id')}"
        if f.get("updated_at") and f.get("updated_by"):
            meta += f" \u00b7 last edited {C.fmt_utc(f['updated_at'])} by {f['updated_by']}"
        blocks: list = [{"t": "meta", "sig": sig, "sig_label": C.SIGNIFICANCE[sig][0], "text": meta}]
        if f.get("comment") and str(f["comment"]).strip():
            blocks.append({"t": "subhead", "text": "Examiner comment"})
            blocks.append({"t": "comment", "text": str(f["comment"]).strip()})
        if it is not None or prov.get("vpath") or prov.get("sha256"):
            blocks.append({"t": "subhead", "text": "Provenance"})
            blocks.append({"t": "kv", "rows": self.provenance_rows(f, prov, it)})
        if a:
            blocks.append({"t": "subhead", "text": "Record"})
            blocks.append({"t": "kv", "rows": self.record_rows(a)})
        if f.get("entity_id") is not None:
            e = self.entity(f["entity_id"])
            if e:
                n_items, n_cust = self.con.execute(
                    "SELECT COUNT(DISTINCT h.item_id), COUNT(DISTINCT i.custodian_id) FROM entity_hits h "
                    "JOIN items i ON i.id=h.item_id WHERE h.entity_id=?", (e["id"],)).fetchone()
                blocks.append({"t": "subhead", "text": "Identifier"})
                blocks.append({"t": "kv", "rows": [
                    {"k": "Type", "v": C.s(e["type"])}, {"k": "Value", "v": C.s(e["value"]), "mono": True},
                    {"k": "Displayed as", "v": C.s(e.get("display"))},
                    {"k": "Occurs in", "v": f"{C.num(n_items)} item(s), {C.num(n_cust)} custodian(s)"},
                    {"k": "Bookmarked", "v": C.fmt_utc(prov.get("captured_at") or f.get("created_at"))
                     + (f" by {f['created_by']}" if f.get("created_by") else "")}]})
        ex = f.get("excerpt")
        if self.inc["excerpts"] and isinstance(ex, dict) and ex.get("type"):
            eb = self.excerpt_blocks(f, ex, it)
            if eb:
                blocks.append({"t": "subhead", "text": "Excerpt"})
                blocks += eb
        if self.inc["thumbnails"] and it is not None:
            img = self.image_block(it)
            if img:
                blocks.append({"t": "subhead", "text": "Picture"})
                blocks.append(img)
        if self.inc["linked_data"] and f.get("links"):
            rows = self.link_rows(f["links"])
            blocks.append({"t": "subhead", "text": f"Linked data ({C.num(len(rows))})"})
            blocks.append({"t": "table", "columns": [
                {"label": "Link", "w": 12}, {"label": "Description", "w": 21}, {"label": "Item", "w": 14},
                {"label": "Virtual path", "w": 23, "mono": True},
                {"label": "SHA-256", "w": 30, "mono": True, "hash": True}], "rows": rows, "empty": ""})
        return {"t": "finding", "anchor": f"finding-{f.get('id')}", "heading": heading, "level": 3,
                "sig": sig, "sig_label": C.SIGNIFICANCE[sig][0], "blocks": blocks, "number": n}

    def findings_section(self, groups, sec_number: str):
        blocks: list = [{"t": "p", "text": (
            "Findings were bookmarked by the examiner and are grouped in folders. Each finding carries a provenance "
            "snapshot taken when it was created; hash values are those of the original items. Significance: "
            "Key \u2014 central to the matters examined; Supporting \u2014 corroborating; For review \u2014 requires "
            "further assessment.")}]
        if not any(g["findings"] for g in groups):
            blocks.append({"t": "p", "text": "No findings were selected for this report.", "style": "muted"})
            return blocks
        depth_of = {}
        parents = {r[0]: r[1] for r in self.con.execute("SELECT id, parent_id FROM finding_folders")}
        for fid in parents:
            d, p, seen = 0, parents.get(fid), set()
            while p is not None and p in parents and p not in seen:
                seen.add(p)
                d += 1
                p = parents.get(p)
            depth_of[fid] = d
        counters: list[int] = []
        total = sum(len(g["findings"]) for g in groups)
        for g in groups:
            folder = g["folder"]
            depth = depth_of.get(folder.get("id"), 0) if folder.get("id") is not None else 0
            counters = counters[:depth + 1]
            while len(counters) < depth + 1:
                counters.append(0)
            counters[depth] += 1
            number = sec_number + "." + ".".join(str(c) for c in counters)
            anchor = f"folder-{folder.get('id') if folder.get('id') is not None else 'unfiled'}"
            text = f"{number} {folder.get('name')}"
            blocks.append({"t": "heading", "level": 2, "anchor": anchor, "text": text})
            self.toc.append({"level": 2, "anchor": anchor, "text": text})
            if folder.get("description"):
                blocks.append({"t": "p", "text": str(folder["description"]), "style": "lead"})
            if not g["findings"]:
                blocks.append({"t": "p", "text": "No findings in this folder.", "style": "muted"})
            for f in g["findings"]:
                fb = self.finding_block(f)
                blocks.append(fb)
                if total <= TOC_FINDINGS_MAX:
                    self.toc.append({"level": 3, "anchor": fb["anchor"], "text": fb["heading"]})
                self.progress("collect", self.finding_no, total)
        return blocks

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
            self.ref(r[4], f"App. {letter}")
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
            {"label": "#", "w": 6, "align": "right"}, {"label": "Time (UTC)", "w": 20}, {"label": "Examiner", "w": 13},
            {"label": "Action", "w": 15, "mono": True}, {"label": "Target", "w": 8},
            {"label": "Detail", "w": 38, "mono": True}],
            "rows": [[str(r[0]), C.fmt_utc(r[1]), C.s(r[2]), r[3], C.s(r[4]), C.compact_json(r[5]) or C.DASH]
                     for r in fr],
            "empty": "No finding-related audit entries."})
        return blocks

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
            "matches) with its virtual path and SHA-256. References: F = finding number; \u201clink\u201d = linked "
            "data of that finding; App. = appendix.")},
            {"t": "table", "columns": [
                {"label": "Item", "w": 8, "align": "right"}, {"label": "Virtual path", "w": 42, "mono": True},
                {"label": "SHA-256", "w": 34, "mono": True, "hash": True}, {"label": "Referenced in", "w": 16}],
             "rows": rows, "empty": "No items are referenced in this report."}]

    # ------------------------------------------------------------------ build
    def build(self) -> dict:
        inc = self.inc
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
        if inc["case_summary"]:
            blocks = self.case_summary()
            if inc["findings"]:
                blocks += self.findings_stats(groups)
            self.add_section("summary", "Case summary", blocks)
        if inc["evidence"]:
            self.add_section("evidence", "Evidence sources", self.evidence_section())
        if inc["methodology"]:
            self.add_section("methodology", "Methodology", self.methodology())
        if inc.get("notes"):
            self.add_section("notes", "Examiner notes", [{"t": "p", "text": para.strip()} for para in
                                                         str(inc["notes"]).split("\n\n") if para.strip()])
        if inc["findings"]:
            sec = self.add_section("findings", "Findings", [])
            sec["blocks"] = self.findings_section(groups, sec["number"])
        if inc.get("search_terms") is not None:
            letter = chr(ord("A") + self.app_no)
            sec = self.add_section("search-terms", "Search term report", [], appendix=True)
            sec["blocks"] = self.str_appendix(inc["search_terms"], letter)
        if inc["hash_hits"]:
            letter = chr(ord("A") + self.app_no)
            sec = self.add_section("hash-hits", "Hash-set matches", [], appendix=True)
            sec["blocks"] = self.hash_appendix(letter)
        if inc["audit_summary"]:
            self.add_section("audit", "Audit summary", self.audit_appendix(), appendix=True)
        self.add_section("file-index", "File index", self.file_index(), appendix=True)
        return {
            "version": 1,
            "meta": meta,
            "cover": self.cover(meta) if inc["cover"] else None,
            "toc": bool(inc["toc"]),
            "toc_entries": self.toc,
            "sections": self.sections,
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
