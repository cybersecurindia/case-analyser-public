"""File provenance ("Connections", like Magnet AXIOM): how a file came to be where it is and what happened to it.

  GET  /api/cases/{c}/connections/item/{item_id}        ?depth=1|2&limit=&min_confidence=low|medium|high
  GET  /api/cases/{c}/connections/artifact/{artifact_id} same parameters; the root is one record (LNK, download ...)
  GET  /api/cases/{c}/connections/identifier            ?value=<phone | e-mail | identifier>&limit=
  GET  /api/cases/{c}/provenance/status                 index state (built, stale, counts, rules)
  POST /api/cases/{c}/provenance/rebuild                ?wait=1 -> rebuild the match-key index (job 'provenance_index')

Response of the graph endpoints: {root, nodes, edges, story, story_text, truncated, index, rules, notes}
  node  {id, kind: item|artifact|url|volume|device|identifier|person|entity, ref_id, label, sub, ts, evidence, ...}
  edge  {source, target, kind (relation: downloaded, opened, copy ...), rule, confidence: high|medium|low, detail, ts}
  story [{ts, text, rule, confidence, node}] - dated steps in time order, then undated ones

Matching rules (every edge names exactly one rule; nodes are never merged, so a weak match can never silently turn
two files into one):
  sha256 / sha1 / md5        identical hash (Amcache SHA-1, chat media SHA-256, cloud MD5)            high
  full_path                  same path (drive letter ignored, ASCII case-insensitive) on the SAME evidence  high
                             (medium when more than one file of that evidence has the path, e.g. 2 volumes)
  mft_reference              same MFT entry + sequence number on the same evidence (USN journal)      high/medium
  parent_folder              ShellBag path = the folder holding the file (same evidence)               medium
  name_size                  same file name (case-insensitive) and byte size                           medium
  name_only                  same file name only (RecentDocs, chat attachment names)                   low
  url                        identical URL (download, Zone.Identifier HostUrl/ReferrerUrl, history)    high
  zone_identifier            the file's own Zone.Identifier alternate data stream                      high
  container                  the file is an attachment of / inside that item (item tree)               high
  recorded_field             a value recorded inside the same record (the URL of a download record)    high
  usb_serial / volume_guid   same device serial / volume GUID in two registry records                  high
  volume_label               LNK volume label = Windows Portable Devices name of a USB device          medium
  drive_letter               LNK drive letter = a drive letter once assigned to a USB device           low
Only links of confidence "high" are expanded further (depth 2), so a chain never continues through a weak match from
file to file; the one exception is the recorded facts of a shortcut / download record linked by a medium rule (its
volume -> USB device, its URL), each shown with its own rule.

Index: conn_keys holds the normalised keys recorded in artifacts (and in Zone.Identifier streams), built at ingest
finalise (incremental by artifact id; full rebuild when records were removed or the key version changed). When the
index is missing or behind, the missing records are scanned live (bounded) and the response says so.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks

router = APIRouter()

KEY_VERSION = "1"
DEFAULT_LIMIT = 120
MAX_LIMIT = 400
PER_TYPE = 12                 # artifacts of one type per matched key family
PER_COPIES = 25
LIVE_SCAN_CAP = 250_000       # artifacts scanned live when the index is missing / behind
STORY_MAX = 60

CONF_ORDER = {"high": 3, "medium": 2, "low": 1}
RULES = {
    "sha256": ("Identical SHA-256", "high"),
    "sha1": ("Identical SHA-1 (e.g. Amcache)", "high"),
    "md5": ("Identical MD5 (e.g. cloud metadata)", "high"),
    "media_hash": ("Chat media SHA-256 = file SHA-256", "high"),
    "full_path": ("Same full path on the same evidence (drive letter ignored, case-insensitive)", "high"),
    "mft_reference": ("Same MFT entry and sequence number on the same evidence", "high"),
    "parent_folder": ("Folder path recorded by a ShellBag = folder holding the file (same evidence)", "medium"),
    "name_size": ("Same file name (case-insensitive) and size in bytes", "medium"),
    "name_only": ("Same file name only (no size or hash recorded)", "low"),
    "url": ("Identical URL", "high"),
    "zone_identifier": ("The file's own Zone.Identifier alternate data stream", "high"),
    "container": ("Item tree: attachment of / stored inside that item", "high"),
    "recorded_field": ("Value recorded in the same record", "high"),
    "usb_serial": ("Same USB device serial number", "high"),
    "volume_guid": ("Same volume GUID", "high"),
    "volume_label": ("LNK volume label = Windows Portable Devices name of a USB device", "medium"),
    "drive_letter": ("LNK drive letter = a drive letter once assigned to this USB device (letters are reused)", "low"),
}
NOTE = ("Connections are matches of values recorded in the evidence (each link names its matching rule and "
        "confidence). A link is an investigative lead: medium and low confidence links (name / size / drive letter) "
        "can join different files that happen to share those values and must be verified.")

# artifact type -> (relation, phrase) used for edges and the story
REL = {
    "web.download": "downloaded", "win.lnk": "opened", "win.jumplist": "opened", "win.mru": "recent",
    "win.shellbag": "folder_browsed", "win.prefetch": "executed", "win.amcache": "inventoried", "win.bam": "executed",
    "win.userassist": "executed", "win.srum.app": "resource_usage", "win.recycle": "deleted", "win.usn": "journal",
    "fs.logfile": "journal", "chat.message": "chat_attachment", "web.visit": "visited", "drive.metadata": "cloud",
    "win.usb": "device", "win.mounted_device": "device", "win.mountpoint": "device", "phone.email": "attachment",
}
INDEXED_TYPES = ("web.download", "web.visit", "win.lnk", "win.jumplist", "win.mru", "win.shellbag", "win.prefetch",
                 "win.amcache", "win.bam", "win.userassist", "win.srum.app", "win.recycle", "win.usn", "chat.message",
                 "drive.metadata", "win.usb", "win.mounted_device", "win.mountpoint", "phone.email")
_ART_FILTER = (f"a.type IN ({','.join(repr(t) for t in INDEXED_TYPES if t != 'chat.message')}) OR "
               "(a.type = 'chat.message' AND (a.data LIKE '%attachment%' OR a.data LIKE '%media_sha256%' "
               "OR a.data LIKE '%local_path%'))")


# record types whose own recorded facts (URL, volume -> USB device) are shown even when the record is linked to the
# file by a medium-confidence rule; each further edge still carries its own rule and confidence
_DECORATE = ("win.lnk", "win.jumplist", "web.download")


class _Bad(Exception):
    pass


# ============================================================================ normalisation
_DRIVE = re.compile(r"^([a-z]):(?=/|$)")
_VOLPREFIX = re.compile(r"^/(?:\?\?/|\?/)?(?:volume\{[0-9a-f-]+\}|device/harddiskvolume\d+|"
                        r"device/harddiskvolumeshadowcopy\d+)(?=/|$)")


def norm_path(p) -> tuple[str | None, str | None]:
    """('/users/x/a.txt', drive letter or None) from a Windows / URL / volume-prefixed path; (None, None) if the
    value is not a local file path (UNC share, URL other than file://, bare name)."""
    if not isinstance(p, str) or not p.strip():
        return None, None
    s = p.strip().replace("\\", "/")
    low = s.lower()
    if low.startswith("file:///"):
        s = s[8:]
    elif low.startswith("file://"):
        return None, None
    elif re.match(r"^[a-z][a-z0-9+.-]*://", low):
        return None, None
    s = s.lower()
    for pre in ("//?/", "/??/", "//./"):
        if s.startswith(pre):
            s = s[len(pre):]
            if not re.match(r"^[a-z]:", s):
                s = "/" + s
            break
    if s.startswith("//"):
        return None, None                          # UNC share
    # ShellBag style "My Computer/C:/Users" or "Desktop/..." -> from the drive letter on
    m = re.search(r"(?:^|/)([a-z]:)(?:/|$)", s)
    drive = None
    if m:
        drive = m.group(1)[0].upper()
        s = s[m.end(1):]
    else:
        m2 = _VOLPREFIX.match("/" + s.lstrip("/"))
        if m2:
            s = ("/" + s.lstrip("/"))[m2.end():]
        elif not s.startswith("/"):
            return None, None                      # relative / bare name: not a path
    s = "/" + "/".join(x for x in s.split("/") if x and x != ".")
    if s == "/":
        return None, drive
    return s, drive


def basename(p) -> str | None:
    if not isinstance(p, str) or not p.strip():
        return None
    b = re.split(r"[\\/]", p.strip().rstrip("\\/"))[-1]
    return b.lower() if b and b not in (".", "..") else None


def _int(v) -> int | None:
    try:
        n = int(v)
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def norm_url(u) -> str | None:
    if not isinstance(u, str):
        return None
    u = u.strip()
    if not re.match(r"^(https?|ftp)://", u, re.I):
        return None
    m = re.match(r"^([a-z]+://[^/]+)(.*)$", u, re.I)
    return (m.group(1).lower() + m.group(2)) if m else u


def b64_to_hex(v) -> str | None:
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        raw = base64.b64decode(v.strip() + "=" * (-len(v.strip()) % 4), validate=False)
    except (binascii.Error, ValueError):
        return None
    return raw.hex() if len(raw) == 32 else None


def _hexhash(v, n: int) -> str | None:
    if isinstance(v, str) and re.fullmatch(rf"[0-9a-fA-F]{{{n}}}", v.strip()):
        return v.strip().lower()
    return None


def _as_list(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def keys_for(atype: str, d: dict) -> list[tuple[str, str]]:
    """Normalised match keys recorded in one artifact: [(key, role)]."""
    out: list[tuple[str, str]] = []
    if not isinstance(d, dict):
        return out

    def path(p, role, size=None, name_role=None):
        np_, drive = norm_path(p)
        if np_:
            out.append(("path:" + np_, role))
        bn = basename(p)
        if bn and "." in bn.strip("."):
            if _int(size):
                out.append((f"namesize:{bn}|{_int(size)}", role))
            elif name_role:
                out.append(("name:" + bn, name_role))
        if drive:
            out.append(("drive:" + drive, role))

    def url(u, role):
        nu = norm_url(u)
        if nu:
            out.append(("url:" + nu, role))

    if atype == "web.download":
        path(d.get("target_path"), "target_path", d.get("total_bytes"), "target_name")
        url(d.get("url"), "url")
        url(d.get("referrer"), "referrer")
    elif atype == "web.visit":
        url(d.get("url"), "url")
    elif atype in ("win.lnk", "win.jumplist"):
        path(d.get("local_path") or d.get("target_path"), "target_path", d.get("target_size"), "target_name")
        if d.get("volume_serial"):
            out.append(("vser:" + str(d["volume_serial"]).upper(), "volume_serial"))
        if d.get("volume_label"):
            out.append(("vlabel:" + str(d["volume_label"]).strip().lower(), "volume_label"))
    elif atype == "win.mru":
        if d.get("path"):
            path(d.get("path"), "mru_path", None, "mru_name")
        elif d.get("name"):
            bn = basename(d.get("name"))
            if bn and "." in bn.strip("."):
                out.append(("name:" + bn, "mru_name"))
    elif atype == "win.shellbag":
        np_, _ = norm_path(d.get("path"))
        if np_:
            out.append(("path:" + np_, "folder"))
    elif atype == "win.prefetch":
        path(d.get("executable_path"), "executable_path")
        if not d.get("executable_path") and d.get("executable"):
            bn = basename(d.get("executable"))
            if bn:
                out.append(("name:" + bn, "executable"))
        for f in (d.get("files") or [])[:300]:
            np_, _ = norm_path(f)
            if np_ and np_ != (norm_path(d.get("executable_path"))[0] if d.get("executable_path") else None):
                out.append(("path:" + np_, "prefetch_ref"))
    elif atype == "win.amcache":
        path(d.get("path"), "path", d.get("size"))
        h = _hexhash(d.get("sha1"), 40)
        if h:
            out.append(("sha1:" + h, "sha1"))
    elif atype in ("win.bam", "win.userassist"):
        path(d.get("path"), "path")
    elif atype == "win.srum.app":
        path(d.get("app"), "app")
    elif atype == "win.recycle":
        path(d.get("original_path"), "original_path", d.get("size"))
    elif atype == "win.usn":
        if d.get("mft_entry") is not None and d.get("mft_sequence") is not None:
            out.append((f"mft:{_int(d['mft_entry'])}-{_int(d['mft_sequence'])}", "mft"))
        bn = basename(d.get("file_name"))
        if bn and "." in bn.strip("."):
            out.append(("name:" + bn, "usn_name"))
    elif atype in ("chat.message", "phone.email"):
        names = set()
        for a in _as_list(d.get("attachment")) + _as_list(d.get("attachments")):
            if isinstance(a, dict):
                a = a.get("name") or a.get("path") or a.get("filename")
            bn = basename(a) if isinstance(a, str) else None
            if bn and "." in bn.strip(".") and bn != "(media omitted)":
                names.add(bn)
        for bn in sorted(names):
            out.append(("name:" + bn, "attachment"))
        for k in ("media_sha256", "attachment_sha256"):
            h = _hexhash(d.get(k), 64)
            if h:
                out.append(("sha256:" + h, "media_hash"))
        h = b64_to_hex(d.get("media_sha256_b64"))
        if h:
            out.append(("sha256:" + h, "media_hash"))
    elif atype == "drive.metadata":
        for k in ("md5", "md5Checksum", "md5_checksum"):
            h = _hexhash(d.get(k), 32)
            if h:
                out.append(("md5:" + h, "md5"))
        bn = basename(d.get("file") or d.get("title"))
        if bn and _int(d.get("size")):
            out.append((f"namesize:{bn}|{_int(d.get('size'))}", "cloud_file"))
    elif atype == "win.usb":
        if d.get("serial"):
            out.append(("usbser:" + str(d["serial"]).lower(), "serial"))
        for g in d.get("volume_guids") or []:
            out.append(("vguid:" + str(g).upper(), "volume_guid"))
        for L in d.get("drive_letters") or []:
            m = re.match(r"^\s*(?:\\DosDevices\\)?([A-Za-z]):?", str(L))
            if m:
                out.append(("drive:" + m.group(1).upper(), "drive_letter"))
    elif atype == "win.mounted_device":
        if d.get("kind") == "portable_device":
            if d.get("serial"):
                out.append(("usbser:" + str(d["serial"]).lower(), "serial"))
            fn = (d.get("friendly_name") or "").strip()
            if fn and not re.fullmatch(r"[A-Za-z]:\\?", fn):
                out.append(("vlabel:" + fn.lower(), "portable_name"))
        if d.get("volume_guid"):
            out.append(("vguid:" + str(d["volume_guid"]).upper(), "volume_guid"))
    elif atype == "win.mountpoint":
        if d.get("volume_guid"):
            out.append(("vguid:" + str(d["volume_guid"]).upper(), "volume_guid"))
    seen, res = set(), []
    for k, r in out:
        if (k, r) not in seen and len(k) < 1500:
            seen.add((k, r))
            res.append((k, r))
    return res


# ---------------------------------------------------------------- Zone.Identifier
def parse_zone(text: str | None) -> dict:
    """[ZoneTransfer] ZoneId / ReferrerUrl / HostUrl / LastWriterPackageFamilyName (Windows Attachment Manager)."""
    out = {}
    for line in (text or "").splitlines()[:50]:
        m = re.match(r"^\s*([A-Za-z]+)\s*=\s*(.*?)\s*$", line)
        if m and m.group(1).lower() in ("zoneid", "referrerurl", "hosturl", "lastwriterpackagefamilyname",
                                        "appzoneid"):
            out[m.group(1)] = m.group(2)
    return out


ZONES = {"0": "local computer", "1": "local intranet", "2": "trusted sites", "3": "Internet", "4": "restricted sites"}


def _zone_text(con, iid: int) -> str | None:
    try:
        r = con.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    except sqlite3.Error:
        r = None
    if r and r[0] and "zone" in r[0].lower():
        return r[0][:4000]
    return None


def _zone_text_any(case, iid: int) -> str | None:
    t = _zone_text(case.db, iid)
    if t:
        return t
    try:
        from analyser.api import content as content_mod
        row = case.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        if row is None or (row["size"] or 0) > 65536:
            return None
        src = content_mod.locate(case, row)
        if src is None:
            return None
        return content_mod.read_range(case, src, 0, min(int(src[2]), 8192)).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - unreadable stream: no zone data
        return None


def _zone_items_sql(where_extra: str = "") -> str:
    return ("SELECT i.id, i.parent_id FROM items i LEFT JOIN fs_meta f ON f.item_id = i.id WHERE "
            "(f.stream = 'Zone.Identifier' COLLATE NOCASE OR i.name LIKE '%:Zone.Identifier') " + where_extra)


# ============================================================================ index build
def _state(con) -> dict:
    try:
        return {r[0]: r[1] for r in con.execute("SELECT key, value FROM conn_state")}
    except sqlite3.Error:
        return {}


def _has_tables(con) -> bool:
    try:
        con.execute("SELECT 1 FROM conn_keys LIMIT 1")
        return True
    except sqlite3.Error:
        return False


def status(con) -> dict:
    if not _has_tables(con):
        return {"built": False, "stale": True, "reason": "index tables missing (open the case once in Case Processor)"}
    st = _state(con)
    art_max = int(st.get("art_max") or 0)
    cur_max = con.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    built = st.get("version") == KEY_VERSION
    stale, reason = False, None
    if not built:
        stale, reason = True, "not built yet" if not st else "built by an older version"
    elif cur_max > art_max:
        stale, reason = True, f"{cur_max - art_max:,} newer record id(s) not indexed"
    else:
        n = con.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (art_max,)).fetchone()[0]
        if n != int(st.get("art_n") or 0):
            stale, reason = True, "records were removed or re-processed since the index was built"
    keys = int(st.get("keys") or 0)
    return {"built": built, "stale": stale, "reason": reason, "keys": keys, "built_at": iso(float(st["built_at"]))
            if st.get("built_at") else None, "version": st.get("version"), "art_max": art_max}


def _iter_artifacts(con, min_id: int, cap: int | None = None):
    sql = (f"SELECT a.id, a.type, a.data FROM artifacts a WHERE a.id > ? AND ({_ART_FILTER}) ORDER BY a.id"
           + (f" LIMIT {int(cap)}" if cap else ""))
    for aid, atype, data in con.execute(sql, (min_id,)):
        d = jloads(data, {}) or {}
        yield aid, atype, d


def build_index(case, full: bool = False, progress=None) -> dict:
    """(Re)build conn_keys. Incremental (artifacts with id > art_max) unless full or stale beyond append."""
    con = case.db
    if not _has_tables(con):
        return {"skipped": "tables missing"}
    t0 = time.monotonic()
    st = status(con)
    state = _state(con)
    art_max = int(state.get("art_max") or 0)
    item_max = int(state.get("item_max") or 0)
    if full or not st["built"] or (st["stale"] and "removed" in (st.get("reason") or "")):
        con.execute("DELETE FROM conn_keys")
        art_max = item_max = 0
        full = True
    rows, n_art = [], 0
    for aid, atype, d in _iter_artifacts(con, art_max):
        n_art += 1
        for k, role in keys_for(atype, d):
            rows.append((k, aid, None, role))
        if len(rows) >= 20000:
            con.executemany("INSERT INTO conn_keys(key, artifact_id, item_id, role) VALUES (?,?,?,?)", rows)
            rows.clear()
            if progress:
                progress(n_art)
    # Zone.Identifier streams (item-sourced keys)
    n_zone = 0
    for zid, _parent in con.execute(_zone_items_sql("AND i.id > ? ORDER BY i.id"), (item_max,)).fetchall():
        z = parse_zone(_zone_text_any(case, zid))
        for fld, role in (("HostUrl", "zone_host"), ("ReferrerUrl", "zone_referrer")):
            nu = norm_url(z.get(fld))
            if nu:
                rows.append(("url:" + nu, None, zid, role))
        n_zone += 1
    if rows:
        con.executemany("INSERT INTO conn_keys(key, artifact_id, item_id, role) VALUES (?,?,?,?)", rows)
    new_max = con.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    new_imax = con.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
    art_n = con.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (new_max,)).fetchone()[0]
    keys = con.execute("SELECT COUNT(*) FROM conn_keys").fetchone()[0]
    now = time.time()
    con.executemany("INSERT OR REPLACE INTO conn_state(key, value) VALUES (?,?)",
                    [("version", KEY_VERSION), ("art_max", str(new_max)), ("art_n", str(art_n)),
                     ("item_max", str(new_imax)), ("keys", str(keys)), ("built_at", str(now))])
    return {"full": bool(full), "artifacts_scanned": n_art, "zone_streams": n_zone, "keys": keys,
            "seconds": round(time.monotonic() - t0, 2)}


def on_ingest_finalise(case, actor):
    if not _has_tables(case.db):
        return None
    st = status(case.db)
    if st["built"] and not st["stale"]:
        return None
    res = build_index(case)
    case.audit("provenance.index", actor, None, {**res, "key_version": KEY_VERSION, "trigger": "ingest"})
    return res


# ============================================================================ lookup
class _Keys:
    """Key lookups against conn_keys plus a live scan of artifacts the index does not cover yet."""

    def __init__(self, con):
        self.con = con
        st = status(con)
        self.status = st
        self.live: dict[str, list[tuple]] = {}
        self.live_note = None
        start = st.get("art_max", 0) if st.get("built") and "removed" not in (st.get("reason") or "") else 0
        self.use_table = bool(st.get("built")) and "removed" not in (st.get("reason") or "")
        if st.get("stale"):
            n = 0
            for aid, atype, d in _iter_artifacts(con, start, LIVE_SCAN_CAP + 1):
                n += 1
                if n > LIVE_SCAN_CAP:
                    self.live_note = (f"The match index is {st.get('reason')}; only the first {LIVE_SCAN_CAP:,} "
                                      "records were scanned. Rebuild the index for complete results.")
                    break
                for k, role in keys_for(atype, d):
                    self.live.setdefault(k, []).append((aid, None, role))
            if not self.live_note:
                self.live_note = (f"The match index is {st.get('reason')}; records were scanned live for this view "
                                  "(slower). Rebuild the index to speed this up.")
            if not self.use_table:   # Zone.Identifier streams too
                for zid, _p in con.execute(_zone_items_sql("ORDER BY i.id LIMIT 20000")).fetchall():
                    z = parse_zone(_zone_text(con, zid))
                    for fld, role in (("HostUrl", "zone_host"), ("ReferrerUrl", "zone_referrer")):
                        nu = norm_url(z.get(fld))
                        if nu:
                            self.live.setdefault("url:" + nu, []).append((None, zid, role))

    def find(self, keys: list[str], cap: int = 200) -> list[tuple[str, int | None, int | None, str]]:
        out = []
        keys = sorted(set(k for k in keys if k))
        if self.use_table:
            for part in chunks(keys, 400):
                for k in part:
                    out += [(k, a, i, r) for a, i, r in self.con.execute(
                        "SELECT artifact_id, item_id, role FROM conn_keys WHERE key = ? ORDER BY artifact_id, item_id "
                        "LIMIT ?", (k, cap))]
        for k in keys:
            out += [(k, a, i, r) for a, i, r in self.live.get(k, [])[:cap]]
        return out


# ============================================================================ graph
class _G:
    def __init__(self, limit: int, min_conf: str):
        self.limit = limit
        self.min_conf = CONF_ORDER[min_conf]
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple, dict] = {}
        self.truncated = False
        self.notes: list[str] = []

    def node(self, nid: str, fields: dict) -> bool:
        if nid in self.nodes:
            return True
        if len(self.nodes) >= self.limit:
            self.truncated = True
            return False
        self.nodes[nid] = {"id": nid, **fields}
        return True

    def edge(self, src: str, dst: str, kind: str, rule: str, detail: str | None = None, ts=None,
             confidence: str | None = None) -> bool:
        conf = confidence or RULES[rule][1]
        if CONF_ORDER[conf] < self.min_conf:
            return False
        if src == dst or src not in self.nodes or dst not in self.nodes:
            return False
        key = (src, dst, kind)
        old = self.edges.get(key)
        if old and CONF_ORDER[old["confidence"]] >= CONF_ORDER[conf]:
            return True
        self.edges[key] = {"source": src, "target": dst, "kind": kind, "rule": rule, "confidence": conf,
                           "detail": detail, "ts": iso(ts) if isinstance(ts, (int, float)) else ts}
        return True

    def link(self, nid: str, fields: dict, src: str, dst: str, kind: str, rule: str, detail=None, ts=None,
             confidence=None) -> bool:
        conf = confidence or RULES[rule][1]
        if CONF_ORDER[conf] < self.min_conf:
            return False
        if not self.node(nid, fields):
            return False
        return self.edge(src, dst, kind, rule, detail, ts, conf)


def _ev_labels(con) -> dict[int, str]:
    return {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}


def _item(con, iid: int) -> dict | None:
    r = con.execute(
        "SELECT i.id, i.name, i.category, i.size, i.sha256, i.sha1, i.md5, i.evidence_id, i.custodian_id, i.parent_id, "
        "i.vpath, i.ctime, i.mtime, i.atime, i.doc_time, i.is_dir, f.fs_path, f.deleted, f.mft_entry, f.mft_sequence, "
        "f.stream, em.subject, em.sent_at, em.from_addr, em.to_addrs FROM items i LEFT JOIN fs_meta f ON "
        "f.item_id = i.id LEFT JOIN emails em ON em.item_id = i.id WHERE i.id = ?", (iid,)).fetchone()
    if r is None:
        return None
    keys = ("id", "name", "category", "size", "sha256", "sha1", "md5", "evidence_id", "custodian_id", "parent_id",
            "vpath", "ctime", "mtime", "atime", "doc_time", "is_dir", "fs_path", "deleted", "mft_entry",
            "mft_sequence", "stream", "subject", "sent_at", "from_addr", "to_addrs")
    return dict(zip(keys, r))


def _item_fields(it: dict, evl: dict) -> dict:
    lab = (it.get("subject") or it["name"]) if it.get("subject") is not None else it["name"]
    return {"kind": "item", "ref_id": it["id"], "label": lab, "sub": it.get("category") or "Unknown",
            "ts": iso(it.get("sent_at") or it.get("ctime") or it.get("mtime")),
            "evidence_id": it["evidence_id"], "evidence": evl.get(it["evidence_id"]),
            "path": (it.get("fs_path") or _vdisplay(it.get("vpath"))), "sha256": it.get("sha256"),
            "size": it.get("size"), "deleted": bool(it.get("deleted"))}


def _vdisplay(vp: str | None) -> str | None:
    if not vp:
        return None
    return re.sub(r"^ev\d+:", "", vp).replace("!/", " \u25b8 ")


def _artifacts(con, ids: list[int]) -> dict[int, dict]:
    out = {}
    for part in chunks(sorted(set(i for i in ids if i))):
        for aid, iid, atype, ts, title, data, ev in con.execute(
                f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, i.evidence_id FROM artifacts a JOIN items i ON "
                f"i.id = a.item_id WHERE a.id IN ({qmarks(len(part))})", part):
            out[aid] = {"id": aid, "item_id": iid, "type": atype, "ts": ts, "title": title,
                        "data": jloads(data, {}) or {}, "evidence_id": ev}
    return out


def _art_fields(a: dict, evl: dict) -> dict:
    return {"kind": "artifact", "ref_id": a["id"], "label": (a.get("title") or a["type"])[:200], "sub": a["type"],
            "ts": iso(a.get("ts")), "item_id": a["item_id"], "evidence_id": a["evidence_id"],
            "evidence": evl.get(a["evidence_id"])}


def _item_keys(con, it: dict) -> list[tuple[str, str]]:
    """Keys under which artifacts may refer to this file: [(key, family)]."""
    out = []
    if it.get("fs_path") and not it.get("stream"):
        np_, _ = norm_path(it["fs_path"])
        if np_:
            out.append(("path:" + np_, "path"))
            parent = np_.rsplit("/", 1)[0]
            if parent and parent != np_:
                out.append(("path:" + parent, "folder"))
    bn = (it.get("name") or "").lower()
    if bn and not it.get("is_dir"):
        out.append(("name:" + bn, "name"))
        if it.get("size"):
            out.append((f"namesize:{bn}|{int(it['size'])}", "namesize"))
    for h, fam in (("sha1", "sha1"), ("sha256", "sha256"), ("md5", "md5")):
        if it.get(h) and (it.get("size") or 0) > 0:
            out.append((f"{fam}:{it[h].lower()}", fam))
    if it.get("mft_entry") is not None and it.get("mft_sequence") is not None:
        out.append((f"mft:{it['mft_entry']}-{it['mft_sequence']}", "mft"))
    return out


def _paths_in_evidence(con, path_key: str, ev: int) -> int:
    p = path_key[5:]
    return con.execute("SELECT COUNT(*) FROM fs_meta f JOIN items i ON i.id = f.item_id WHERE f.fs_path = ? COLLATE "
                       "NOCASE AND i.evidence_id = ? AND f.stream IS NULL", (p, ev)).fetchone()[0]


class _Builder:
    def __init__(self, case, depth: int, limit: int, min_conf: str):
        self.case = case
        self.con = case.db
        self.depth = depth
        self.g = _G(limit, min_conf)
        self.keys = _Keys(self.con)
        self.evl = _ev_labels(self.con)
        self.arts: dict[int, dict] = {}
        self.items: dict[int, dict] = {}
        self.done: set[str] = set()
        if self.keys.live_note:
            self.g.notes.append(self.keys.live_note)

    # ---------------------------------------------------------- helpers
    def item(self, iid: int) -> dict | None:
        if iid not in self.items:
            it = _item(self.con, iid)
            if it is None:
                return None
            self.items[iid] = it
        return self.items[iid]

    def art(self, aid: int) -> dict | None:
        if aid not in self.arts:
            self.arts.update(_artifacts(self.con, [aid]))
        return self.arts.get(aid)

    def add_item(self, iid: int) -> str | None:
        it = self.item(iid)
        if it is None:
            return None
        nid = f"item:{iid}"
        return nid if self.g.node(nid, _item_fields(it, self.evl)) else None

    def add_art(self, a: dict) -> str | None:
        nid = f"artifact:{a['id']}"
        return nid if self.g.node(nid, _art_fields(a, self.evl)) else None

    # ---------------------------------------------------------- expansions
    def expand_item(self, iid: int, hop: int):
        me = f"item:{iid}"
        if me in self.done or me not in self.g.nodes:
            return
        self.done.add(me)
        it = self.item(iid)
        if it is None:
            return
        nxt: list[tuple[str, int]] = []
        con = self.con
        # container (nearest non-folder ancestor): e-mail attachment / archive member
        anc = con.execute(
            "WITH RECURSIVE anc(id, lvl) AS (SELECT parent_id, 1 FROM items WHERE id = ? AND parent_id IS NOT NULL "
            " UNION ALL SELECT i.parent_id, anc.lvl + 1 FROM items i JOIN anc ON i.id = anc.id "
            " WHERE i.parent_id IS NOT NULL AND anc.lvl < 200) "
            "SELECT i.id FROM anc JOIN items i ON i.id = anc.id WHERE i.is_dir = 0 ORDER BY anc.lvl LIMIT 1",
            (iid,)).fetchone()
        if anc is not None and not it.get("stream"):
            pit = self.item(anc[0])
            if pit is not None and self.g.node(f"item:{anc[0]}", _item_fields(pit, self.evl)):
                is_mail = pit.get("subject") is not None or pit.get("sent_at") is not None
                self.g.edge(me, f"item:{anc[0]}", "attachment_of" if is_mail else "inside", "container",
                            "attachment of this e-mail" if is_mail else "stored inside this container",
                            pit.get("sent_at"))
        # Zone.Identifier stream(s) of this file
        for zid, _p in con.execute(_zone_items_sql("AND i.parent_id = ? ORDER BY i.id LIMIT 3"), (iid,)).fetchall():
            self.zone(me, zid, hop)
        # copies: identical SHA-256 anywhere in the case
        if it.get("sha256") and (it.get("size") or 0) > 0:
            rows = con.execute("SELECT id FROM items WHERE sha256 = ? AND id <> ? AND is_dir = 0 ORDER BY id LIMIT ?",
                               (it["sha256"], iid, PER_COPIES + 1)).fetchall()
            if len(rows) > PER_COPIES:
                self.g.truncated = True
            for (cid,) in rows[:PER_COPIES]:
                cit = self.item(cid)
                if cit is None:
                    continue
                if self.g.link(f"item:{cid}", _item_fields(cit, self.evl), me, f"item:{cid}", "copy", "sha256",
                               f"SHA-256 {it['sha256'][:16]}\u2026", cit.get("ctime")):
                    nxt.append((f"item:{cid}", cid))
        # same name + size but different / no hash (never expanded further)
        if it.get("size") and it.get("name") and not it.get("is_dir"):
            rows = con.execute("SELECT id FROM items WHERE name = ? COLLATE NOCASE AND size = ? AND id <> ? AND is_dir = 0 "
                               "AND (sha256 IS NULL OR ? IS NULL OR sha256 <> ?) ORDER BY id LIMIT 11",
                               (it["name"], it["size"], iid, it.get("sha256"), it.get("sha256"))).fetchall()
            for (cid,) in rows[:10]:
                cit = self.item(cid)
                if cit is not None:
                    self.g.link(f"item:{cid}", _item_fields(cit, self.evl), me, f"item:{cid}", "same_name_size",
                                "name_size", f"{it['name']} \u2022 {int(it['size']):,} bytes", cit.get("ctime"))
        # artifacts that recorded this file
        self.match_artifacts(me, it, hop, nxt)
        if hop < self.depth:
            for nid, ref in nxt:
                if nid.startswith("item:"):
                    self.expand_item(ref, hop + 1)
                else:
                    self.expand_artifact(ref, hop + 1)

    def match_artifacts(self, me: str, it: dict, hop: int, nxt: list):
        con = self.con
        ikeys = _item_keys(con, it)
        fam = dict(ikeys)
        hits = self.keys.find([k for k, _ in ikeys])
        best: dict[int, tuple] = {}         # artifact id -> (score, rule, conf, key, role)
        aids = sorted({a for _, a, _, _ in hits if a})
        self.arts.update(_artifacts(con, [a for a in aids if a not in self.arts]))
        multi_path: dict[str, int] = {}
        for key, aid, _zid, role in hits:
            if not aid or aid not in self.arts:
                continue
            a = self.arts[aid]
            f = fam.get(key)
            same_ev = a["evidence_id"] == it["evidence_id"]
            rule = conf = None
            if f == "path":
                if not same_ev:
                    continue
                if role == "folder":
                    continue
                if key not in multi_path:
                    multi_path[key] = _paths_in_evidence(con, key, it["evidence_id"])
                rule, conf = "full_path", ("high" if multi_path[key] <= 1 else "medium")
            elif f == "folder":
                if not same_ev or role != "folder":
                    continue
                rule, conf = "parent_folder", "medium"
            elif f == "namesize":
                rule, conf = "name_size", "medium"
            elif f == "name":
                if a["type"] in ("win.mru", "win.usn", "win.prefetch") and not same_ev:
                    continue
                rule, conf = "name_only", "low"
            elif f == "sha1":
                rule, conf = "sha1", "high"
            elif f == "sha256":
                rule, conf = "media_hash", "high"
            elif f == "md5":
                rule, conf = "md5", "high"
            elif f == "mft":
                if not same_ev:
                    continue
                nm = basename(a["data"].get("file_name"))
                rule, conf = "mft_reference", ("high" if nm and nm == (it.get("name") or "").lower() else "medium")
            if rule is None:
                continue
            score = CONF_ORDER[conf]
            if aid not in best or score > best[aid][0]:
                best[aid] = (score, rule, conf, key, role)
        # cap per artifact type: earliest first (the story needs the first and the last; keep both ends)
        by_type: dict[str, list[int]] = {}
        for aid in sorted(best, key=lambda x: (-(best[x][0]), self.arts[x]["ts"] is None, self.arts[x]["ts"] or 0, x)):
            by_type.setdefault(self.arts[aid]["type"], []).append(aid)
        for atype, lst in sorted(by_type.items()):
            if len(lst) > PER_TYPE:
                self.g.truncated = True
                self.g.notes.append(f"{len(lst):,} {atype} records match this file; the {PER_TYPE} strongest / "
                                    "earliest are shown.")
                lst = lst[:PER_TYPE]
            for aid in lst:
                score, rule, conf, key, role = best[aid]
                # beyond the root: weak matches are noise, and a record already linked elsewhere is only linked again
                # when this match is strong (keeps an ambiguous name + size match visible once, at the root)
                if hop > 1 and (conf == "low" or (f"artifact:{aid}" in self.g.nodes and conf != "high")):
                    continue
                a = self.arts[aid]
                rel = _relation(a, role)
                src, dst = (f"artifact:{aid}", me) if rel in ("downloaded", "cloud") else (me, f"artifact:{aid}")
                if self.g.link(f"artifact:{aid}", _art_fields(a, self.evl), src, dst, rel, rule,
                               _detail(key, role), a.get("ts"), conf) and (
                        conf == "high" or (conf == "medium" and atype in _DECORATE)):
                    nxt.append((f"artifact:{aid}", aid))

    def zone(self, me: str, zid: int, hop: int):
        zit = self.item(zid)
        if zit is None:
            return
        znid = f"item:{zid}"
        f = _item_fields(zit, self.evl)
        z = parse_zone(_zone_text_any(self.case, zid))
        f["zone"] = z
        f["sub"] = "Zone.Identifier"
        if not self.g.node(znid, f):
            return
        zone_lbl = ZONES.get(str(z.get("ZoneId", "")).strip(), z.get("ZoneId"))
        self.g.edge(me, znid, "zone_identifier", "zone_identifier",
                    f"ZoneId {z.get('ZoneId')} ({zone_lbl})" if z.get("ZoneId") else "Zone.Identifier stream")
        for fld, rel in (("HostUrl", "download_origin"), ("ReferrerUrl", "referrer")):
            nu = norm_url(z.get(fld))
            if nu:
                self.url_node(znid, nu, rel, "recorded_field", f"{fld} in Zone.Identifier", None, hop)

    def url_node(self, src: str, url: str, rel: str, rule: str, detail: str | None, ts, hop: int):
        unid = f"url:{url}"
        new = unid not in self.g.nodes
        if not self.g.link(unid, {"kind": "url", "ref_id": url, "label": url[:200], "sub": "URL"}, src, unid, rel, rule,
                           detail, ts):
            return
        if not new or hop > self.depth:
            return
        # same URL elsewhere: downloads, history visits, other Zone.Identifier streams
        hits = self.keys.find(["url:" + url], cap=40)
        aids = [a for _, a, _, _ in hits if a]
        self.arts.update(_artifacts(self.con, [a for a in aids if a not in self.arts]))
        n = {"web.visit": 0}
        for _k, aid, zid, role in hits:
            if aid and aid in self.arts:
                a = self.arts[aid]
                if a["type"] == "web.visit":
                    n["web.visit"] += 1
                    if n["web.visit"] > 5:
                        self.g.truncated = True
                        continue
                rel2 = "visited" if a["type"] == "web.visit" else ("download_origin" if role == "url" else "referrer")
                self.g.link(f"artifact:{aid}", _art_fields(a, self.evl), f"artifact:{aid}", unid, rel2, "url",
                            None, a.get("ts"))
            elif zid:
                zit = self.item(zid)
                if zit is not None and f"item:{zid}" != src:
                    zf = _item_fields(zit, self.evl)
                    zf["sub"] = "Zone.Identifier"
                    if self.g.link(f"item:{zid}", zf, f"item:{zid}", unid, "download_origin" if role == "zone_host"
                                   else "referrer", "url", None):
                        par = zit.get("parent_id")
                        pit = self.item(par) if par else None
                        if pit is not None:
                            self.g.link(f"item:{par}", _item_fields(pit, self.evl), f"item:{par}", f"item:{zid}",
                                        "zone_identifier", "zone_identifier", "alternate data stream of this file")

    def expand_artifact(self, aid: int, hop: int):
        me = f"artifact:{aid}"
        if me in self.done or me not in self.g.nodes:
            return
        self.done.add(me)
        a = self.art(aid)
        if a is None:
            return
        d = a["data"]
        t = a["type"]
        if t == "web.download":
            nu = norm_url(d.get("url"))
            if nu:
                self.url_node(me, nu, "download_origin", "recorded_field", "URL recorded in the download record",
                              a.get("ts"), hop)
            nr = norm_url(d.get("referrer"))
            if nr:
                self.url_node(me, nr, "referrer", "recorded_field", "referrer recorded in the download record",
                              a.get("ts"), hop)
        elif t in ("win.lnk", "win.jumplist"):
            self.volume(me, a, hop)
        elif t in ("win.usb", "win.mounted_device"):
            self.device_from(me, a)

    def volume(self, me: str, a: dict, hop: int):
        d = a["data"]
        ser = (d.get("volume_serial") or "").upper() or None
        lab = (d.get("volume_label") or "").strip() or None
        dtype = (d.get("drive_type") or "").lower()
        _p, drive = norm_path(d.get("local_path") or d.get("target_path"))
        if not ser and not lab:
            return
        vid = f"volume:{ser or 'label-' + (lab or '').lower()}"
        lbl = "Volume" + (f" '{lab}'" if lab else "") + (f" serial {ser}" if ser else "") + \
              (f", drive {drive}:" if drive else "") + (f" ({dtype})" if dtype else "")
        if not self.g.link(vid, {"kind": "volume", "ref_id": ser or lab, "label": lbl, "sub": dtype or "volume",
                                 "volume_serial": ser, "volume_label": lab, "drive": drive, "drive_type": dtype},
                           me, vid, "on_volume", "recorded_field", "volume recorded in the shortcut"):
            return
        removable = "removable" in dtype or (drive and drive not in ("C",))
        if not removable:
            return
        found = False
        if lab:
            for _k, aid2, _z, _r in self.keys.find(["vlabel:" + lab.lower()], cap=20):
                a2 = self.art(aid2) if aid2 else None
                if a2 is None or a2["evidence_id"] != a["evidence_id"]:
                    continue
                ser2 = (a2["data"].get("serial") or "").lower()
                if self.device_node(vid, ser2, a2, "volume_label",
                                    f"volume label '{lab}' = portable device name '{a2['data'].get('friendly_name')}'"):
                    found = True
        if drive and not found:
            for _k, aid2, _z, _r in self.keys.find(["drive:" + drive], cap=40):
                a2 = self.art(aid2) if aid2 else None
                if a2 is None or a2["type"] != "win.usb" or a2["evidence_id"] != a["evidence_id"]:
                    continue
                self.device_node(vid, (a2["data"].get("serial") or "").lower(), a2, "drive_letter",
                                 f"drive {drive}: was assigned to this device (letters are reused)")

    def device_node(self, src: str, serial: str, rec: dict, rule: str, detail: str) -> bool:
        """USB device node (one per serial) built from win.usb records of the same serial where available."""
        if not serial:
            return False
        did = f"device:{serial}"
        usb = None
        for _k, aid, _z, _r in self.keys.find(["usbser:" + serial], cap=20):
            a = self.art(aid) if aid else None
            if a and a["type"] == "win.usb":
                usb = a
                break
        dd = (usb or rec)["data"]
        name = dd.get("friendly_name") or " ".join(x for x in (dd.get("vendor"), dd.get("product")) if x) or "USB device"
        f = {"kind": "device", "ref_id": serial, "label": f"{name} (serial {dd.get('serial') or serial})",
             "sub": "USB device", "first_connected": dd.get("first_connected"), "last_connected": dd.get("last_connected"),
             "last_removal": dd.get("last_removal"), "artifact_id": (usb or rec)["id"],
             "ts": dd.get("first_connected") or dd.get("last_connected")}
        ok = self.g.link(did, f, src, did, "volume_device", rule, detail)
        if ok and usb is not None and usb["id"] != rec["id"]:
            self.g.link(f"artifact:{usb['id']}", _art_fields(usb, self.evl), did, f"artifact:{usb['id']}", "recorded_in",
                        "usb_serial", "USB device record (USBSTOR)", usb.get("ts"))
        return ok

    def device_from(self, me: str, a: dict):
        ser = (a["data"].get("serial") or "").lower()
        if ser:
            self.device_node(me, ser, a, "usb_serial", "same device serial")


def _relation(a: dict, role: str) -> str:
    t = a["type"]
    if t == "win.mru":
        return "dialog" if (a["data"].get("kind") or "").startswith("OpenSave") else "recent"
    if t == "win.prefetch" and role == "prefetch_ref":
        return "loaded_by"
    if t == "web.download" and role in ("url", "referrer"):
        return "download_origin"
    return REL.get(t, "recorded")


def _detail(key: str, role: str) -> str:
    fam, _, val = key.partition(":")
    if fam == "namesize":
        n, _, s = val.rpartition("|")
        return f"{role}: name '{n}', {int(s):,} bytes"
    if fam in ("sha1", "sha256", "md5"):
        return f"{role}: {fam.upper()} {val[:16]}\u2026"
    return f"{role}: {val}"[:300]


# ============================================================================ story
def _fmt(t) -> str:
    return iso(t) or "undated"


def _story(b: _Builder, root: str) -> list[dict]:
    """One step per edge, describing the endpoint further from the root (BFS distance over undirected edges)."""
    g = b.g
    adj: dict[str, list[str]] = {}
    for e in g.edges.values():
        adj.setdefault(e["source"], []).append(e["target"])
        adj.setdefault(e["target"], []).append(e["source"])
    dist = {root: 0}
    q = [root]
    while q:
        nq = []
        for x in q:
            for y in sorted(adj.get(x, [])):
                if y not in dist:
                    dist[y] = dist[x] + 1
                    nq.append(y)
        q = nq
    steps = []
    best: dict[str, dict] = {}        # one step per described node: its strongest edge, then the closest one
    for e in g.edges.values():
        a, z = e["source"], e["target"]
        far = z if dist.get(z, 1 << 20) >= dist.get(a, 1 << 20) else a
        near = a if far == z else z
        if far == root:
            continue
        rank = (CONF_ORDER[e["confidence"]], -dist.get(near, 1 << 20))
        if far not in best or rank > best[far][0]:
            best[far] = (rank, e)
    for far, (_rank, e) in sorted(best.items()):
        n = g.nodes.get(far)
        if n is None:
            continue
        txt, ts = _phrase(b, e, n)
        if not txt:
            continue
        steps.append({"ts": ts, "text": txt, "rule": e["rule"], "confidence": e["confidence"], "node": n["id"],
                      "relation": e["kind"]})
    seen, out = set(), []
    for s in sorted(steps, key=lambda s: (s["ts"] is None, s["ts"] or "", -CONF_ORDER[s["confidence"]], s["text"])):
        k = (s["text"], s["ts"])
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out[:STORY_MAX]


def _phrase(b: _Builder, e: dict, n: dict) -> tuple[str | None, str | None]:
    rel, conf = e["kind"], e["confidence"]
    hedge = "" if conf == "high" else (" (possible match: " + RULES[e["rule"]][0].lower() + ")")
    if n["kind"] == "artifact":
        a = b.art(n["ref_id"]) or {}
        d = a.get("data") or {}
        ts = iso(a.get("ts"))
        t = a.get("type")
        if t == "web.download":
            return (f"Downloaded from {d.get('url') or 'an unrecorded URL'}"
                    + (f" via {d.get('browser')}" if d.get("browser") else "") + " (browser download record)" + hedge), ts
        if t == "web.visit":
            return f"Page visited: {d.get('url')}" + (f" ({d.get('browser')})" if d.get("browser") else ""), ts
        if t == "win.lnk":
            vol = (f" from volume '{d.get('volume_label')}'" if d.get("volume_label") else "") + \
                  (f" ({d.get('drive_type')})" if d.get("drive_type") else "")
            return f"Opened{vol} \u2014 shortcut {d.get('lnk_name') or ''} ({d.get('ts_basis') or 'LNK time'})" + hedge, ts
        if t == "win.jumplist":
            return (f"Opened via {d.get('application') or 'an application'} (Jump List, "
                    f"{d.get('ts_basis') or 'entry time'})" + hedge), ts
        if t == "win.mru":
            k = d.get("kind") or "MRU"
            return (f"Listed in {k} (registry; time = key last written, only for the most recent entry)"
                    + hedge), ts
        if t == "win.shellbag":
            return f"Folder {d.get('path')} browsed in Explorer (ShellBag)" + hedge, ts
        if t == "win.prefetch":
            if rel == "loaded_by":
                return f"Referenced by the Prefetch file of {d.get('executable')} (file used by that program)" + hedge, ts
            return f"Executed (Prefetch {d.get('ts_basis') or 'run time'}, run count {d.get('run_count')})" + hedge, ts
        if t == "win.amcache":
            return f"Recorded by Amcache ({d.get('ts_basis') or 'key last written'})" + hedge, ts
        if t in ("win.bam", "win.userassist"):
            return f"Executed ({'BAM' if t == 'win.bam' else 'UserAssist'})" + hedge, ts
        if t == "win.srum.app":
            return "Resource usage recorded by SRUM (hourly roll-up)" + hedge, ts
        if t == "win.recycle":
            return f"Deleted to the Recycle Bin from {d.get('original_path')}" + hedge, ts
        if t == "win.usn":
            return f"File {d.get('action') or 'changed'} (USN journal: {d.get('file_name')})" + hedge, ts
        if t in ("chat.message", "phone.email"):
            who = d.get("sender") or "?"
            direction = d.get("direction")
            verb = "Sent" if direction in ("outgoing", "sent", "out") else ("Received" if direction else "Shared")
            return (f"{verb} as an attachment in {d.get('app') or 'a chat'}"
                    + (f" chat '{d.get('chat')}'" if d.get("chat") else "") + f" by {who}" + hedge), ts
        if t == "drive.metadata":
            return "Present in cloud storage (Google Drive metadata)" + hedge, ts
        if t in ("win.usb", "win.mounted_device", "win.mountpoint"):
            return None, None                      # described by the device node
        return f"{a.get('title') or t}" + hedge, ts
    if n["kind"] == "item":
        if rel == "copy":
            return (f"Identical copy (same SHA-256) on {n.get('evidence') or 'evidence'}: {n.get('path')}"
                    + (" [deleted]" if n.get("deleted") else "") + " \u2014 time = file created on that copy"), n.get("ts")
        if rel == "same_name_size":
            return f"File with the same name and size on {n.get('evidence')}: {n.get('path')}{hedge}", n.get("ts")
        if rel == "attachment_of":
            it = b.items.get(n["ref_id"]) or {}
            return (f"Attached to e-mail '{n.get('label')}'" + (f" from {it.get('from_addr')}" if it.get("from_addr") else "")
                    + " (e-mail date)"), iso(it.get("sent_at"))
        if rel == "inside":
            return f"Stored inside {n.get('label')}", None
        if rel != "zone_identifier":
            return (f"Refers to the file {n.get('path') or n.get('label')} on {n.get('evidence') or 'evidence'}"
                    + hedge), None
        if rel == "zone_identifier":
            z = n.get("zone") or {}
            if not z:
                return None, None
            return ("Marked as downloaded" + (f" from {z.get('HostUrl')}" if z.get("HostUrl") else "")
                    + (f", referrer {z.get('ReferrerUrl')}" if z.get("ReferrerUrl") else "")
                    + (f" (zone {ZONES.get(str(z.get('ZoneId')), z.get('ZoneId'))})" if z.get("ZoneId") else "")
                    + " \u2014 Zone.Identifier stream, no time recorded"), None
        return None, None
    if n["kind"] == "device":
        return (f"Volume linked to USB device {n.get('label')}; first connected {n.get('first_connected') or '?'}, "
                f"last connected {n.get('last_connected') or '?'}" + hedge), n.get("first_connected")
    if n["kind"] == "volume" and rel == "on_volume":
        return None, None
    return None, None


def story_text(steps: list[dict]) -> str:
    parts = []
    for s in steps:
        when = (s["ts"] or "").replace("T", " ").replace("Z", " UTC") if s.get("ts") else "undated"
        parts.append(f"{when}: {s['text']}")
    return " \u2192 ".join(parts)


# ============================================================================ public compute
def _params(depth, limit, min_confidence):
    if depth not in (1, 2):
        raise _Bad(f"depth must be 1 or 2 (got {depth})")
    if limit < 1:
        raise _Bad(f"limit must be >= 1 (got {limit})")
    if min_confidence not in CONF_ORDER:
        raise _Bad("min_confidence must be high, medium or low")
    return depth, min(limit, MAX_LIMIT), min_confidence


def compute_item(case, item_id: int, depth: int = 2, limit: int = DEFAULT_LIMIT, min_confidence: str = "low") -> dict:
    depth, limit, min_confidence = _params(depth, limit, min_confidence)
    b = _Builder(case, depth, limit, min_confidence)
    if b.add_item(item_id) is None:
        raise LookupError(f"Item not found: {item_id}")
    root = f"item:{item_id}"
    b.g.nodes[root]["root"] = True
    b.expand_item(item_id, 1)
    return _result(b, root)


def compute_artifact(case, artifact_id: int, depth: int = 2, limit: int = DEFAULT_LIMIT,
                     min_confidence: str = "low") -> dict:
    depth, limit, min_confidence = _params(depth, limit, min_confidence)
    b = _Builder(case, depth, limit, min_confidence)
    a = b.art(artifact_id)
    if a is None:
        raise LookupError(f"Record not found: {artifact_id}")
    root = b.add_art(a)
    b.g.nodes[root]["root"] = True
    con = b.con
    # files this record refers to
    found: list[tuple[int, str, str, str]] = []
    for key, role in keys_for(a["type"], a["data"]):
        fam, _, val = key.partition(":")
        if fam == "path" and role != "folder":
            rows = con.execute("SELECT f.item_id FROM fs_meta f JOIN items i ON i.id = f.item_id WHERE f.fs_path = ? "
                               "COLLATE NOCASE AND f.stream IS NULL AND i.evidence_id = ? ORDER BY f.item_id LIMIT 5",
                               (val, a["evidence_id"])).fetchall()
            for (iid,) in rows:
                found.append((iid, "full_path", "high" if len(rows) == 1 else "medium", role))
        elif fam == "namesize":
            n, _, s = val.rpartition("|")
            for (iid,) in con.execute("SELECT id FROM items WHERE name = ? COLLATE NOCASE AND size = ? AND is_dir = 0 "
                                      "ORDER BY id LIMIT 10", (n, int(s))):
                found.append((iid, "name_size", "medium", role))
        elif fam == "name":
            for (iid,) in con.execute("SELECT id FROM items WHERE name = ? COLLATE NOCASE AND is_dir = 0 ORDER BY id "
                                      "LIMIT 10", (val,)):
                if a["type"] in ("win.mru", "win.usn", "win.prefetch") and \
                        (b.item(iid) or {}).get("evidence_id") != a["evidence_id"]:
                    continue
                found.append((iid, "name_only", "low", role))
        elif fam in ("sha1", "sha256", "md5"):
            for (iid,) in con.execute(f"SELECT id FROM items WHERE {fam} = ? AND is_dir = 0 ORDER BY id LIMIT 10",
                                      (val,)):
                found.append((iid, "media_hash" if fam == "sha256" else fam, "high", role))
        elif fam == "mft":
            e_, _, s_ = val.partition("-")
            for (iid, nm) in con.execute("SELECT f.item_id, i.name FROM fs_meta f JOIN items i ON i.id = f.item_id "
                                         "WHERE f.mft_entry = ? AND f.mft_sequence = ? AND i.evidence_id = ? AND "
                                         "f.stream IS NULL LIMIT 5", (int(e_), int(s_), a["evidence_id"])):
                same = (nm or "").lower() == (basename(a["data"].get("file_name")) or "")
                found.append((iid, "mft_reference", "high" if same else "medium", role))
    best: dict[int, tuple] = {}
    for iid, rule, conf, role in found:
        if iid not in best or CONF_ORDER[conf] > CONF_ORDER[best[iid][1]]:
            best[iid] = (rule, conf, role)
    rel = _relation(a, "")
    for iid, (rule, conf, role) in sorted(best.items(), key=lambda kv: (-CONF_ORDER[kv[1][1]], kv[0]))[:PER_COPIES]:
        it = b.item(iid)
        if it is None:
            continue
        src, dst = (root, f"item:{iid}") if rel in ("downloaded", "cloud") else (f"item:{iid}", root)
        if b.g.link(f"item:{iid}", _item_fields(it, b.evl), src, dst, rel, rule, f"{role}", a.get("ts"), conf) \
                and conf == "high" and depth > 1:
            b.expand_item(iid, 2)
    b.expand_artifact(artifact_id, 1)
    return _result(b, root)


def _result(b: _Builder, root: str) -> dict:
    steps = _story(b, root)
    used = sorted({e["rule"] for e in b.g.edges.values()})
    notes = list(dict.fromkeys(b.g.notes))
    return {"root": root, "nodes": list(b.g.nodes.values()), "edges": list(b.g.edges.values()), "story": steps,
            "story_text": story_text(steps), "truncated": b.g.truncated,
            "index": {k: v for k, v in b.keys.status.items() if k in ("built", "stale", "reason", "keys", "built_at")},
            "rules": {r: {"label": RULES[r][0], "confidence": RULES[r][1]} for r in used},
            "notes": notes, "note": NOTE, "key_version": KEY_VERSION}


# ---------------------------------------------------------------- identifiers (persons)
def _norm_ident(v: str) -> tuple[str, str, str | None]:
    """(kind, normalised value, last-10-digit key for phones)."""
    s = (v or "").strip()
    if "@" in s and " " not in s:
        return "email", s.lower(), None
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 7 and re.fullmatch(r"[+\d\s().\-]+", s):
        return "phone", ("+" + digits if s.startswith("+") else digits), digits[-10:]
    return "identifier", s.lower(), None


def compute_identifier(con, value: str, limit: int = DEFAULT_LIMIT) -> dict:
    kind, val, last10 = _norm_ident(value)
    if not val:
        raise _Bad("value is required")
    g = _G(min(max(limit, 1), MAX_LIMIT), "low")
    evl = _ev_labels(con)
    root = f"identifier:{val}"
    g.node(root, {"kind": "identifier", "ref_id": val, "label": value.strip(), "sub": kind, "root": True})
    # entities with the same normalised value (phones: same last 10 digits = medium)
    rows = con.execute("SELECT id, type, value, display FROM entities WHERE type = ? ORDER BY id",
                       (kind,)).fetchall() if kind in ("email", "phone") else \
        con.execute("SELECT id, type, value, display FROM entities WHERE lower(value) = ? ORDER BY id LIMIT 20",
                    (val,)).fetchall()
    ents = []
    for eid, et, ev, ed in rows:
        if kind == "email" and (ev or "").lower() == val:
            ents.append((eid, et, ev, ed, "identifier_exact", "high"))
        elif kind == "phone":
            dg = re.sub(r"\D", "", ev or "")
            if dg and (dg == re.sub(r"\D", "", val)):
                ents.append((eid, et, ev, ed, "identifier_exact", "high"))
            elif last10 and len(dg) >= 10 and dg[-10:] == last10:
                ents.append((eid, et, ev, ed, "phone_last10", "medium"))
        elif kind == "identifier":
            ents.append((eid, et, ev, ed, "identifier_exact", "high"))
    rules = dict(RULES)
    rules["identifier_exact"] = ("Same identifier after normalisation (lower-case e-mail, digits of a phone number)",
                                 "high")
    rules["phone_last10"] = ("Same last 10 digits of a phone number (country code / trunk prefix ignored)", "medium")
    rules["comms_party"] = ("Sender / recipient of a recorded communication", "high")
    rules["person_profile"] = ("Identifier attached to this person profile by the examiner", "high")
    RULES_LOCAL = rules

    def link(nid, fields, src, dst, kind_, rule, detail=None, ts=None):
        conf = RULES_LOCAL[rule][1]
        if not g.node(nid, fields):
            return False
        key = (src, dst, kind_)
        if key not in g.edges:
            g.edges[key] = {"source": src, "target": dst, "kind": kind_, "rule": rule, "confidence": conf,
                            "detail": detail, "ts": iso(ts) if isinstance(ts, (int, float)) else ts}
        return True
    for eid, et, ev, ed, rule, _conf in ents[:20]:
        enid = f"entity:{eid}"
        link(enid, {"kind": "entity", "ref_id": eid, "label": ed or ev, "sub": et}, root, enid, "same_identifier", rule,
             ev)
        items = con.execute("SELECT h.item_id, h.count, i.name, i.category, i.evidence_id, i.doc_time, i.mtime FROM "
                            "entity_hits h JOIN items i ON i.id = h.item_id WHERE h.entity_id = ? ORDER BY h.count DESC, "
                            "h.item_id LIMIT 16", (eid,)).fetchall()
        if len(items) > 15:
            g.truncated = True
        for iid, cnt, nm, cat, evid, dt, mt in items[:15]:
            link(f"item:{iid}", {"kind": "item", "ref_id": iid, "label": nm, "sub": cat, "evidence_id": evid,
                                 "evidence": evl.get(evid), "ts": iso(dt or mt)},
                 f"item:{iid}", enid, "mentions", "identifier_exact", f"{cnt} occurrence(s)", dt or mt)
    # communications (comms sender / recipient): per channel and item
    cands = {val}
    if kind == "phone":
        for _eid, _et, ev, _ed, _r, _c in ents:
            cands.add(ev)
    cl = sorted(c for c in cands if c)
    qm = qmarks(len(cl))
    for iid, channel, n, first, last, nm, evid in con.execute(
            f"SELECT c.item_id, c.channel, COUNT(*), MIN(c.ts), MAX(c.ts), i.name, i.evidence_id FROM comms c JOIN items i "
            f"ON i.id = c.item_id WHERE c.sender IN ({qm}) OR c.recipient IN ({qm}) GROUP BY c.item_id, c.channel "
            f"ORDER BY COUNT(*) DESC, c.item_id LIMIT 20", (*cl, *cl)):
        link(f"item:{iid}", {"kind": "item", "ref_id": iid, "label": nm, "sub": channel, "evidence_id": evid,
                             "evidence": evl.get(evid), "ts": iso(first)}, root, f"item:{iid}", "communicated",
             "comms_party", f"{n} {channel} record(s), {iso(first) or '?'} \u2013 {iso(last) or '?'}", first)
    # person profiles holding this identifier
    try:
        for pid, pname, pk, pv in con.execute(
                "SELECT p.id, p.name, pi.kind, pi.value FROM person_identifiers pi JOIN persons p ON p.id = pi.person_id "
                "WHERE p.status = 'active' AND (lower(pi.value) = ? OR (? IS NOT NULL AND substr(pi.value, -10) = ?)) "
                "ORDER BY p.id LIMIT 10", (val, last10, last10)):
            link(f"person:{pid}", {"kind": "person", "ref_id": pid, "label": pname, "sub": "person profile"},
                 root, f"person:{pid}", "belongs_to", "person_profile", f"{pk}: {pv}")
    except sqlite3.Error:
        pass
    # contact cards / accounts recording the identifier
    term = '"' + (last10 or val).replace('"', '""') + '"'
    try:
        arts = con.execute(
            "SELECT a.id, a.item_id, a.type, a.ts, a.title, i.evidence_id FROM fts_artifacts f JOIN artifacts a ON "
            "a.id = f.rowid JOIN items i ON i.id = a.item_id WHERE fts_artifacts MATCH ? AND a.type IN ('contact', "
            "'phone.account', 'account.info', 'social.account', 'chrome.autofill.profile', 'phone.call') "
            "ORDER BY a.type, a.id LIMIT 30", (term,)).fetchall()
    except sqlite3.Error:
        arts = []
    rules["text_mention"] = ("The record's text contains the identifier (full-text match)", "medium")
    for aid, iid, at, ts, title, evid in arts:
        link(f"artifact:{aid}", {"kind": "artifact", "ref_id": aid, "label": (title or at)[:200], "sub": at,
                                 "item_id": iid, "evidence_id": evid, "evidence": evl.get(evid), "ts": iso(ts)},
             f"artifact:{aid}", root, "records_identifier", "text_mention", at, ts)
    used = sorted({e["rule"] for e in g.edges.values()})
    return {"root": root, "nodes": list(g.nodes.values()), "edges": list(g.edges.values()), "story": [],
            "story_text": "", "truncated": g.truncated, "index": None,
            "rules": {r: {"label": rules[r][0], "confidence": rules[r][1]} for r in used}, "notes": [], "note": NOTE,
            "kind": kind}


# ============================================================================ report
def report_section(b, letter: str | None = None) -> list[dict]:
    """Annex "File provenance (connections)" (include option ``connections``: list of item ids)."""
    ids = [int(x) for x in (b.inc.get("connections") or []) if str(x).lstrip("-").isdigit()][:50]
    blocks: list[dict] = [{"t": "p", "text": (
        "For each selected item: what the case records about where it came from and what happened to it (downloads, "
        "shortcuts, jump lists, registry lists, execution traces, copies with an identical hash, attachments, USB "
        "devices). " + NOTE + f" Matching rules version {KEY_VERSION}; times are shown in {b.tz_label}.")}]
    if not ids:
        blocks.append({"t": "note", "tone": "info", "text": "No items were selected for this annex."})
        return blocks
    for iid in ids:
        try:
            res = compute_item(b.case, iid, depth=2, limit=150)
        except LookupError:
            blocks.append({"t": "note", "tone": "warn", "text": f"Item {iid} is no longer in the case."})
            continue
        root = res["nodes"][0]
        b.ref(iid, f"Annex {letter}" if letter else "Annex")
        blocks.append({"t": "subhead", "text": f"Item {iid} \u2014 {root.get('label')}"})
        blocks.append({"t": "kv", "rows": [{"k": "Path", "v": str(root.get("path") or ""), "mono": True},
                                           {"k": "SHA-256", "v": str(root.get("sha256") or "\u2014"), "mono": True},
                                           {"k": "Evidence", "v": str(root.get("evidence") or "")}]})
        rows = []
        for s in res["story"]:
            node = next((n for n in res["nodes"] if n["id"] == s["node"]), {})
            if node.get("kind") == "item":
                b.ref(node.get("ref_id"), f"Annex {letter}" if letter else "Annex")
            elif node.get("kind") == "artifact" and node.get("item_id"):
                b.ref(node.get("item_id"), f"Annex {letter}" if letter else "Annex")
            rows.append([b.human(s["ts"]) if s.get("ts") else "undated", s["text"], s["rule"], s["confidence"]])
        blocks.append({"t": "table", "columns": [{"label": "When", "w": 18}, {"label": "Event", "w": 56},
                                                 {"label": "Rule", "w": 14}, {"label": "Confidence", "w": 12}],
                       "rows": rows, "empty": "Nothing in the case refers to this item."})
        for n in res["notes"]:
            blocks.append({"t": "note", "tone": "info", "text": n})
    return blocks


# ============================================================================ routes
def _bad(e):
    raise HTTPException(400, str(e))


@router.get("/cases/{c}/connections/item/{item_id}")
def item_connections(c: str, item_id: int, request: Request, depth: int = 2, limit: int = DEFAULT_LIMIT,
                     min_confidence: str = "low"):
    with state_of(request).ro(c) as case:
        try:
            return compute_item(case, item_id, depth, limit, min_confidence)
        except _Bad as e:
            _bad(e)
        except LookupError as e:
            raise HTTPException(404, str(e))


@router.get("/cases/{c}/connections/artifact/{artifact_id}")
def artifact_connections(c: str, artifact_id: int, request: Request, depth: int = 2, limit: int = DEFAULT_LIMIT,
                         min_confidence: str = "low"):
    with state_of(request).ro(c) as case:
        try:
            return compute_artifact(case, artifact_id, depth, limit, min_confidence)
        except _Bad as e:
            _bad(e)
        except LookupError as e:
            raise HTTPException(404, str(e))


@router.get("/cases/{c}/connections/identifier")
def identifier_connections(c: str, request: Request, value: str = "", limit: int = DEFAULT_LIMIT):
    if not value.strip():
        raise HTTPException(400, "value is required")
    with state_of(request).ro(c) as case:
        try:
            return compute_identifier(case.db, value, limit)
        except _Bad as e:
            _bad(e)


@router.get("/cases/{c}/provenance/status")
def provenance_status(c: str, request: Request):
    with state_of(request).ro(c) as case:
        st = status(case.db)
    return {**st, "key_version": KEY_VERSION,
            "rules": {k: {"label": v[0], "confidence": v[1]} for k, v in RULES.items()}}


def run_job(case_path: str, job_id: int, actor: str | None):
    from analyser.api import jobs as case_jobs
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "provenance_index")
        res = build_index(case, full=True, progress=lambda n: case.job_update(job_id, done=n,
                                                                              message=f"{n:,} records indexed"))
        case.audit("provenance.index", actor, None, {**res, "key_version": KEY_VERSION, "trigger": "examiner"})
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(),
                        message=f"{res.get('keys', 0):,} match keys")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


@router.post("/cases/{c}/provenance/rebuild")
def provenance_rebuild(c: str, request: Request, wait: bool = False):
    st = state_of(request)
    actor = actor_of(request)
    if wait:
        with st.rw(c) as case:
            res = build_index(case, full=True)
            case.audit("provenance.index", actor, None, {**res, "key_version": KEY_VERSION, "trigger": "examiner"})
        return {"result": res}
    with st.rw(c) as case:
        job_id = case.job_create("provenance_index", {"actor": actor})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, actor)
    return {"job_id": job_id}


_ = json
