"""Exhibit / technical details of each evidence source (X-Ways "Technical Details Report", FSL exhibit description).

One section per evidence item, built ONLY from data the case already holds - the evidence record, the image
acquisition metadata stored at add time (E01 header, segments, stored hashes, volumes as discovered), the
verification result, mobile acquisition files and device records, our own acquisition records (audit rows, the
acquisition log JSON next to the image, the workspace register) and processing records. Two values may be read
from the evidence itself, read-only and only when the image is reachable: the boot sector / superblock of each
unencrypted volume (cluster size, file-system serial number) and the size of each segment file. Nothing is ever
written to evidence; a value that is not recorded is shown as "not recorded", never guessed. Secrets (passwords,
BitLocker recovery keys) are never reproduced: only HOW a volume was unlocked is shown.

  GET  /api/cases/{c}/exhibit[?read_image=0]                   {evidence: [exhibit, ...], ...}
  GET  /api/cases/{c}/exhibit/{evidence_id}[?read_image=0]     one exhibit
  GET  /api/cases/{c}/exhibit.{html|pdf|docx}[?evidence_id=]   standalone document (download; audited)
  POST /api/cases/{c}/exhibit/export {format, evidence_id?}   same document written to <case>/exports/ (desktop
                                                               save dialog; audited ``report.exhibit``)

An exhibit is ``{evidence_id, label, kind, kind_label, sections: [{key, title, parts: [part]}]}``; a part is
``{type: kv, title?, rows: [{k, v, mono?}], source}`` | ``{type: table, title?, columns, rows, mono?, source}`` |
``{type: note, text, tone}``. ``v`` None means "not recorded". Every kv / table part names its source.

Report hook: ``report_section(case, settings)`` (annex "Technical details of exhibits", include option
``exhibit``; analyser/features/report_render/model.py). Certificate hook: ``certificate_facts(case, ev_id)``
(analyser/features/certificate_render/section63.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import struct
import threading
import time
import uuid as _uuid

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of

router = APIRouter()

NR = "not recorded"
SOURCE_SEP = "; "
KIND_LABELS = {
    "disk_image": "Disk image",
    "array": "Multi-image array (one evidence assembled from several images)",
    "mobile_file": "Single-file mobile extraction",
    "file": "Single file",
    "mobile_backup_folder": "Mobile backup folder",
    "mobile_folder": "Folder (mobile extraction)",
    "folder": "Folder",
}
FORMAT_NAMES = {"ewf": "EWF / E01 (Expert Witness Format)", "raw": "Raw (dd)", "vmdk": "VMDK", "vhdi": "VHD / VHDX",
                "qcow": "QCOW", "array": "Array descriptor (.caarray)"}
FS_NAMES = {"ntfs": "NTFS", "fat": "FAT", "exfat": "exFAT", "ext": "ext2/3/4", "hfs": "HFS+", "apfs": "APFS",
            "f2fs": "F2FS"}
ENC_NAMES = {"bitlocker": "BitLocker", "luks": "LUKS", "veracrypt": "VeraCrypt / TrueCrypt",
             "system_encryption": "VeraCrypt / TrueCrypt system encryption"}
COMPRESSION = {0: "none", 1: "deflate (zlib)", 2: "bzip2"}
SECRET_KEYS = re.compile(r"(pass|secret|bitlocker_keys|recovery_key|keyfile|pin\b|^keys$)", re.I)
UNLOCK_NOTE = "supplied in the evidence's password / recovery-key list; the secret itself is not reproduced"
REPORT_MAX_EVIDENCE = 500


# ============================================================================================== small helpers
def _jl(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _has(con, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _val(v):
    """Recorded value or None (empty strings / zero hashes / placeholders are 'not recorded')."""
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).hex()
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (list, tuple)):
        items = [str(x) for x in v if x not in (None, "")]
        return ", ".join(items) if items else None
    if isinstance(v, dict):
        return None
    s = str(v).strip()
    return s or None


def _num(n) -> str:
    return f"{int(n):,}"


def _human(n: int) -> str:
    f = float(n)
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if f < 1024 or u == "TiB":
            return f"{f:.0f} {u}" if u == "B" else f"{f:.2f} {u}"
        f /= 1024
    return f"{f:.2f} TiB"


def size_text(n) -> str | None:
    """'44,040,192 bytes (42.00 MiB)'."""
    if n is None or n == "":
        return None
    try:
        n = int(n)
    except (TypeError, ValueError):
        return _val(n)
    return f"{n:,} bytes" + (f" ({_human(n)})" if n >= 1024 else "")


def bytes_sectors(n, ss) -> str | None:
    """'44,040,192 bytes (42.00 MiB) = 86,016 sectors of 512 bytes'."""
    t = size_text(n)
    if t is None:
        return None
    if not ss:
        return t
    n, ss = int(n), int(ss)
    q, r = divmod(n, ss)
    return f"{t} = {q:,} sectors of {ss:,} bytes" + (f" + {r:,} bytes" if r else "")


def utc(t) -> str | None:
    if t in (None, ""):
        return None
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(t)))
    except (TypeError, ValueError, OverflowError, OSError):
        return _val(t)


_ACRONYMS = {"imei": "IMEI", "imsi": "IMSI", "iccid": "ICCID", "os": "OS", "udid": "UDID", "id": "ID", "uuid": "UUID",
             "guid": "GUID", "sha1": "SHA-1", "md5": "MD5", "sha256": "SHA-256"}


def _label(key: str) -> str:
    words = str(key).replace("-", "_").split("_")
    out = [_ACRONYMS.get(w.lower(), w) for w in words if w]
    if out and out[0] == out[0].lower():
        out[0] = out[0].capitalize()
    return " ".join(out)


def _row(k: str, v, mono: bool = False) -> dict:
    return {"k": k, "v": _val(v), "mono": bool(mono)}


def _kv(rows: list[dict], source: str, title: str | None = None) -> dict:
    p = {"type": "kv", "rows": rows, "source": source}
    if title:
        p["title"] = title
    return p


def _table(columns: list[str], rows: list[list], source: str, title: str | None = None,
           mono: list[int] | None = None) -> dict:
    p = {"type": "table", "columns": columns, "rows": [[_val(c) for c in r] for r in rows], "source": source,
         "mono": mono or []}
    if title:
        p["title"] = title
    return p


def _note(text: str, tone: str = "info") -> dict:
    return {"type": "note", "text": text, "tone": tone}


def _sha256_file(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        return h.hexdigest()
    except OSError:
        return None


# ============================================================================================== secrets
def case_secrets(con) -> list[str]:
    """Every password / key string recorded in evidence options (never printed; used to scrub the output)."""
    out: set[str] = set()

    def walk(o, secret=False):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, secret or bool(SECRET_KEYS.search(str(k))))
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v, secret)
        elif secret and isinstance(o, str) and len(o.strip()) >= 3:
            out.add(o.strip())
    for (opts,) in con.execute("SELECT options FROM evidence"):
        walk(_jl(opts, {}) or {})
    return sorted(out, key=len, reverse=True)


def _scrub(o, secrets: list[str]):
    if not secrets:
        return o
    if isinstance(o, dict):
        return {k: _scrub(v, secrets) for k, v in o.items()}
    if isinstance(o, list):
        return [_scrub(v, secrets) for v in o]
    if isinstance(o, str):
        for s in secrets:
            if s in o:
                o = o.replace(s, "[secret withheld]")
    return o


def masked_options(opts: dict) -> dict:
    out = {}
    for k, v in sorted((opts or {}).items()):
        if SECRET_KEYS.search(str(k)):
            n = len(v) if isinstance(v, (list, tuple)) else (1 if v else 0)
            out[k] = f"[{n} supplied]" if n else "none"
        else:
            out[k] = v
    return out


# ============================================================================================== image reads
_FS_CACHE: dict = {}
_FS_LOCK = threading.Lock()


def parse_boot(fs_type: str | None, b: bytes) -> dict:
    """Cluster size / serial / label from the first 4 KiB of a volume (pure parsing, no I/O)."""
    out: dict = {}
    try:
        if fs_type == "ntfs" and len(b) >= 512 and b[3:11] == b"NTFS    ":
            bps = struct.unpack_from("<H", b, 11)[0]
            raw = b[13]
            spc = raw if raw <= 0x80 else 1 << (256 - raw)
            serial = struct.unpack_from("<Q", b, 72)[0]
            out = {"bytes_per_sector": bps, "cluster_size": bps * spc,
                   "total_sectors": struct.unpack_from("<Q", b, 40)[0],
                   "serial": f"{(serial >> 16) & 0xFFFF:04X}-{serial & 0xFFFF:04X} (64-bit {serial:016X})",
                   "structure": "NTFS boot sector (offset 0 of the volume)"}
        elif fs_type == "exfat" and len(b) >= 512 and b[3:11] == b"EXFAT   ":
            bps = 1 << b[108]
            serial = struct.unpack_from("<I", b, 100)[0]
            out = {"bytes_per_sector": bps, "cluster_size": bps * (1 << b[109]),
                   "serial": f"{serial >> 16:04X}-{serial & 0xFFFF:04X}",
                   "structure": "exFAT boot sector (offset 0 of the volume)"}
        elif fs_type == "fat" and len(b) >= 512:
            bps, spc = struct.unpack_from("<H", b, 11)[0], b[13]
            fat32 = struct.unpack_from("<H", b, 22)[0] == 0
            so, lo = (67, 71) if fat32 else (39, 43)
            if b[so - 1] == 0x29:            # extended boot signature: serial and label are present
                serial = struct.unpack_from("<I", b, so)[0]
                out["serial"] = f"{serial >> 16:04X}-{serial & 0xFFFF:04X}"
                lab = b[lo:lo + 11].decode("ascii", "replace").strip()
                if lab and lab != "NO NAME":
                    out["boot_label"] = lab
            out.update({"bytes_per_sector": bps, "cluster_size": bps * spc, "variant": "FAT32" if fat32 else
                        "FAT12/16", "structure": "FAT boot sector (offset 0 of the volume)"})
        elif fs_type == "ext" and len(b) >= 2048 and b[1080:1082] == b"\x53\xef":
            sb = b[1024:2048]
            out = {"cluster_size": 1024 << struct.unpack_from("<I", sb, 24)[0],
                   "serial": str(_uuid.UUID(bytes=bytes(sb[104:120]))),
                   "structure": "ext superblock (offset 1,024 of the volume)"}
            name = sb[120:136].split(b"\0")[0].decode("utf-8", "replace").strip()
            if name:
                out["boot_label"] = name
    except (struct.error, IndexError, ValueError):
        return {}
    return out


def _stat(path: str):
    try:
        st = os.stat(path)
        return st.st_size, st.st_mtime
    except OSError:
        return None


def read_fs_details(image_path: str, volumes: list[dict]) -> dict:
    """{volume id: parse_boot(...)} for unencrypted volumes at a fixed media offset, read-only from the image.
    Cached per (path, size, mtime). Empty when the image is not reachable or cannot be opened."""
    st = _stat(image_path)
    if st is None:
        return {}
    want = [v for v in volumes if isinstance(v.get("offset"), int) and v.get("fs_type") in ("ntfs", "fat", "exfat", "ext")
            and not v.get("encrypted") and v.get("scheme") != "vss" and not v.get("parent")]
    if not want:
        return {}
    key = (image_path, st, tuple((v.get("id"), v["offset"]) for v in want))
    with _FS_LOCK:
        if key in _FS_CACHE:
            return _FS_CACHE[key]
    out: dict = {}
    try:
        from analyser.ingest import image_ingest as ii
        img = ii.open_image(image_path, {})
        try:
            rd = getattr(img, "read", None)
            if callable(rd):
                for v in want:
                    try:
                        b = rd(int(v["offset"]), 4096)
                    except Exception:  # noqa: BLE001 - one unreadable boot sector is reported as not recorded
                        continue
                    if isinstance(b, (bytes, bytearray)):
                        d = parse_boot(v.get("fs_type"), bytes(b))
                        if d:
                            out[str(v.get("id"))] = d
        finally:
            c = getattr(img, "close", None)
            if callable(c):
                c()
    except Exception:  # noqa: BLE001 - image unreachable / engine missing: values stay "not recorded"
        out = {}
    with _FS_LOCK:
        if len(_FS_CACHE) > 64:
            _FS_CACHE.clear()
        _FS_CACHE[key] = out
    return out


# ============================================================================================== records
def _evidence_rows(con, evidence_ids=None) -> list[dict]:
    rows = [dict(r) for r in con.execute(
        "SELECT e.*, c.name AS custodian FROM evidence e LEFT JOIN custodians c ON c.id = e.custodian_id ORDER BY e.id")]
    if evidence_ids:
        want = {int(x) for x in evidence_ids}
        rows = [r for r in rows if r["id"] in want]
    return rows


def _image_row(con, ev_id: int) -> dict | None:
    if not _has(con, "evidence_image"):
        return None
    r = con.execute("SELECT * FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone()
    return dict(r) if r is not None else None


def _source_row(con, ev_id: int) -> dict | None:
    if not _has(con, "evidence_source"):
        return None
    r = con.execute("SELECT * FROM evidence_source WHERE evidence_id=?", (ev_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["probe"] = _jl(d.get("probe"), {}) or {}
    d["files"] = _jl(d.get("files"), []) or []
    return d


def evidence_kind(ev: dict, img: dict | None, src: dict | None) -> str:
    if img is not None:
        return "array" if (img.get("format") or "") == "array" else "disk_image"
    if src is not None:
        if src.get("kind") == "mobile_backup_folder":
            return "mobile_backup_folder"
        return "mobile_file" if src.get("mobile") else "file"
    opts = _jl(ev.get("options"), {}) or {}
    if opts.get("kind") == "file":
        return "file"
    return "mobile_folder" if opts.get("mobile_source") else "folder"


def acquisition_records(con, path: str | None, workspace: str | None = None) -> list[dict]:
    """Our own acquisition of ``path`` (analyser/acquire): audit rows ``acquire.<status>`` of this case, the
    acquisition log JSON next to the image (with its SHA-256 compared with the one recorded at acquisition) and
    the workspace register entry. Newest last."""
    if not path:
        return []
    out: list[dict] = []
    audit_log_sha: dict = {}
    try:
        for aid, at, actor, action, detail in con.execute(
                "SELECT id, at, actor, action, detail FROM audit WHERE action LIKE 'acquire.%' AND action <> "
                "'acquire.start' AND target=? ORDER BY id", (path,)):
            d = _jl(detail, {}) or {}
            for p, h in (d.get("log_sha256") or {}).items():
                audit_log_sha[os.path.basename(p)] = h
            out.append({"kind": "audit", "id": aid, "at": at, "actor": actor, "action": action, "detail": d})
    except sqlite3.OperationalError:
        pass
    folder, base = os.path.dirname(path), os.path.basename(path)
    try:
        names = sorted(n for n in os.listdir(folder) if n.startswith(base + ".") and n.endswith(".json"))
    except OSError:
        names = []
    for n in names:
        if not re.fullmatch(re.escape(base) + r"(\.\d+)?\.json", n):
            continue
        p = os.path.join(folder, n)
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or os.path.abspath(str(rec.get("image_path") or "")) != os.path.abspath(path):
            continue
        sha = _sha256_file(p)
        out.append({"kind": "log", "path": p, "sha256": sha, "recorded_sha256": audit_log_sha.get(n), "record": rec})
    if workspace:
        reg = os.path.join(workspace, "acquisitions", "register.jsonl")
        try:
            with open(reg, encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and e.get("image") and os.path.abspath(str(e["image"])) == os.path.abspath(path):
                        out.append({"kind": "register", "line": i, "path": reg, "entry": e})
        except OSError:
            pass
    return out


def _log_source(r: dict) -> str:
    s = f"acquisition log {os.path.basename(r['path'])} (SHA-256 {r['sha256']}"
    if r.get("recorded_sha256"):
        s += ", matches the hash recorded at acquisition" if r["recorded_sha256"] == r["sha256"] else \
            ", DIFFERS from the hash recorded at acquisition"
    return s + ")"


def _device_records(con, ev_id: int) -> list[dict]:
    try:
        from analyser.features.devices import DEVICE_TYPES, _device
    except Exception:  # noqa: BLE001
        return []
    try:
        rows = con.execute(
            f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, i.evidence_id, i.name, i.vpath FROM artifacts a "
            f"JOIN items i ON i.id = a.item_id WHERE i.evidence_id=? AND a.type IN ({','.join('?' * len(DEVICE_TYPES))}) "
            f"ORDER BY a.type = 'phone.device', a.id LIMIT 20", (ev_id, *DEVICE_TYPES)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_device(*r) for r in rows]


def _ingest_jobs(con, ev_id: int) -> list[dict]:
    try:
        rows = con.execute("SELECT id, status, started_at, finished_at, params, result FROM jobs WHERE kind='ingest' "
                           "AND json_extract(params, '$.evidence_id')=? ORDER BY id", (ev_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"id": r[0], "status": r[1], "started_at": r[2], "finished_at": r[3], "params": _jl(r[4], {}) or {},
             "result": _jl(r[5], {}) or {}} for r in rows]


# ============================================================================================== sections
def _identity(ev: dict, kind: str, img: dict | None, src: dict | None, acq: dict, our: list[dict]) -> dict:
    opts = _jl(ev.get("options"), {}) or {}
    ev_no, ev_no_src = None, None
    if _val(acq.get("evidence_number")):
        ev_no, ev_no_src = acq.get("evidence_number"), "E01 header"
    for r in our:
        if r["kind"] == "log" and _val((r["record"].get("metadata") or {}).get("evidence_number")):
            ev_no, ev_no_src = r["record"]["metadata"]["evidence_number"], "acquisition log"
            break
    rows = [_row("Evidence number (case)", f"#{ev['id']}"),
            _row("Label", ev.get("label")),
            _row("Custodian", ev.get("custodian")),
            _row("Kind", KIND_LABELS.get(kind, kind)),
            _row("Source path at processing", ev.get("source_root"), True),
            _row("Added by", ev.get("added_by")),
            _row("Added at", utc(ev.get("added_at"))),
            _row("Status", ev.get("status")),
            _row("Exhibit / evidence number (acquisition)", ev_no),
            _row("Description (acquisition)", acq.get("description")),
            _row("Notes", opts.get("notes") or acq.get("notes")),
            _row("Manifest SHA-256", ev.get("manifest_sha256"), True)]
    src_txt = f"case evidence record #{ev['id']}"
    if ev_no_src:
        src_txt += f"; acquisition evidence number: {ev_no_src}"
    if _val(acq.get("description")) or (_val(acq.get("notes")) and not opts.get("notes")):
        src_txt += "; description / notes: E01 header"
    return {"key": "identity", "title": "Evidence identity", "parts": [_kv(rows, src_txt)]}


def _device_section(kind: str, img: dict | None, acq: dict, our: list[dict]) -> dict | None:
    if kind not in ("disk_image", "array"):
        return None
    parts: list = []
    ss = acq.get("sector_size")
    media = (img or {}).get("media_size") or acq.get("media_size")
    if (img or {}).get("format") == "ewf" or any(_val(acq.get(k)) for k in ("model", "serial_number", "device_label")):
        rows = [_row("Make / model", acq.get("model")), _row("Serial number", acq.get("serial_number"), True),
                _row("Device label", acq.get("device_label")), _row("Media type", acq.get("media_type")),
                _row("Physical device", None if not isinstance(acq.get("media_flags"), dict) else
                     ("yes" if acq["media_flags"].get("physical") else "no")),
                _row("Write blocker recorded", None if not isinstance(acq.get("media_flags"), dict) else
                     ("FastBloc" if acq["media_flags"].get("fastbloc") else "Tableau" if acq["media_flags"].get("tableau")
                      else None)),
                _row("Capacity", bytes_sectors(media, ss)),
                _row("Sector size", f"{int(ss):,} bytes" if ss else None),
                _row("Number of sectors", _num(acq["number_of_sectors"]) if acq.get("number_of_sectors") else None),
                _row("Interface (bus)", None)]
        parts.append(_kv(rows, "E01 header (header and volume sections, read when the image was added)"
                         if img and img.get("format") == "ewf" else "image metadata recorded when the image was added"))
    for r in our:
        if r["kind"] != "log":
            continue
        rec = r["record"]
        s = rec.get("source") or {}
        o = rec.get("options") or {}
        parts.append(_kv([
            _row("Source type", s.get("source_type") or s.get("kind")),
            _row("Source path", s.get("path"), True),
            _row("Make / model", s.get("model")), _row("Serial number", s.get("serial"), True),
            _row("Interface (bus)", s.get("bus")),
            _row("Removable", None if s.get("removable") is None else ("yes" if s.get("removable") else "no")),
            _row("Capacity", bytes_sectors(rec.get("source_size"), o.get("sector_size"))),
            _row("Sector size", f"{int(o['sector_size']):,} bytes" if o.get("sector_size") else None)],
            _log_source(r), title="Drive as recorded by this tool at acquisition"))
    if not parts:
        parts.append(_kv([_row("Make / model", None), _row("Serial number", None), _row("Interface (bus)", None),
                          _row("Capacity", bytes_sectors(media, ss)),
                          _row("Sector size", f"{int(ss):,} bytes" if ss else None)],
                         f"image format {FORMAT_NAMES.get((img or {}).get('format'), (img or {}).get('format'))}: "
                         "this format records no device identity"))
    return {"key": "device", "title": "Disk / device", "parts": parts}


def _phone_section(con, ev_id: int, kind: str, src: dict | None) -> dict | None:
    devs = _device_records(con, ev_id)
    mobile = kind in ("mobile_file", "mobile_backup_folder", "mobile_folder")
    if not devs and not mobile:
        return None
    parts: list = []
    for d in devs:
        rows = [_row("Make", d.get("make")), _row("Model", d.get("model")), _row("Device name", d.get("device_name")),
                _row("Platform / OS", d.get("os") or d.get("platform")), _row("OS version", d.get("os_version")),
                _row("Build", d.get("build")), _row("Serial number", d.get("serial"), True),
                _row("IMEI", d.get("imei"), True), _row("IMSI", d.get("imsi"), True), _row("ICCID", d.get("iccid"), True),
                _row("Phone number(s)", d.get("phone_numbers")), _row("Owner / account", d.get("owner")),
                _row("Extraction type", d.get("extraction_type")), _row("Extraction tool", d.get("tool")),
                _row("Tool version", d.get("tool_version")), _row("Container format", d.get("container")),
                _row("Extraction start", d.get("extraction_start")), _row("Extraction end", d.get("extraction_end")),
                _row("Examiner (extraction)", d.get("examiner")), _row("Device time zone", d.get("time_zone")),
                _row("Encrypted backup", d.get("encrypted"))]
        parts.append(_kv(rows, f"{d.get('source')} record #{d.get('artifact_id')} (item #{d.get('item_id')}, "
                               f"{d.get('vpath')})", title=d.get("title") or "Device record"))
    pr = (src or {}).get("probe") or {}
    if pr.get("device") or pr.get("extraction"):
        dv, ex = pr.get("device") or {}, pr.get("extraction") or {}
        rows = [_row(_label(k), v, any(x in k for x in ("imei", "serial", "imsi", "iccid", "udid")))
                for k, v in sorted(dv.items()) if _val(v) is not None]
        rows += [_row("Extraction: " + _label(re.sub(r"^extraction_", "", k)).lower(), v)
                 for k, v in sorted(ex.items()) if _val(v) is not None]
        parts.append(_kv(rows, f"acquisition-file probe recorded when the evidence was added "
                               f"({pr.get('label') or (src or {}).get('container') or 'file'})",
                         title="Device and extraction as described by the acquisition file"))
    if not parts:
        parts.append(_kv([_row("Model", None), _row("OS / version", None), _row("IMEI / serial", None),
                          _row("Extraction tool / method / time", None)],
                         "no device record was decoded from this evidence"))
    return {"key": "phone", "title": "Mobile device and extraction", "parts": parts}


def _files_section(src: dict | None) -> dict | None:
    if not src:
        return None
    files = src.get("files") or []
    rows = [[f.get("rel") or os.path.basename(str(f.get("path") or "")), f.get("role"),
             size_text(f.get("size")), f.get("md5"), f.get("sha1"), f.get("sha256")] for f in files]
    when = utc(src.get("hashed_at"))
    return {"key": "acquisition_files", "title": "Acquisition files",
            "parts": [_kv([_row("Path as chosen", src.get("path"), True),
                           _row("Container (detected by content)", src.get("container")),
                           _row("Hashes recorded", when)], "evidence source record"),
                      _table(["File", "Role", "Size", "MD5", "SHA-1", "SHA-256"], rows,
                             f"acquisition files of the evidence, hashed at processing ({when or NR})",
                             mono=[0, 3, 4, 5])]}


def _image_section(img: dict, acq: dict, our: list[dict], ev_id: int) -> dict:
    from analyser.features.images import verification_statement
    from analyser.ingest.image_ingest import stored_hashes
    fmt = img.get("format")
    ss = acq.get("sector_size")
    parts: list = []
    sw = " ".join(x for x in (_val(acq.get("acquisition_software")), _val(acq.get("acquisition_software_version")))
                  if x) or None
    rows = [_row("Format", FORMAT_NAMES.get(fmt, fmt)), _row("EWF variant", acq.get("ewf_variant")),
            _row("Image file (first segment)", img.get("image_path"), True),
            _row("Media size", bytes_sectors(img.get("media_size"), ss)),
            _row("Chunk size", size_text(acq.get("chunk_size"))),
            _row("Compression", COMPRESSION.get(acq.get("compression_method"), acq.get("compression_method"))),
            _row("Acquisition case number", acq.get("case_number")),
            _row("Acquired by (examiner)", acq.get("examiner")),
            _row("Acquisition date (as recorded, time zone not recorded)", acq.get("acquisition_date")),
            _row("System date (as recorded)", acq.get("system_date")),
            _row("Acquisition software", sw), _row("Acquisition operating system", acq.get("acquisition_os"))]
    if fmt != "ewf":
        rows = [r for r in rows if r["k"] not in ("EWF variant", "Chunk size", "Compression") or r["v"]]
    parts.append(_kv(rows, "image metadata read when the image was added (E01 header)" if fmt == "ewf"
                     else "image metadata read when the image was added"))
    segs = _jl(img.get("segments"), []) or []
    logged = {}
    for r in our:
        if r["kind"] == "log":
            for s in r["record"].get("segments") or []:
                if isinstance(s, dict) and s.get("path"):
                    logged[os.path.abspath(s["path"])] = (s.get("size"), "acquisition log")
    seg_rows, stat_used = [], False
    for i, s in enumerate(segs, 1):
        size, how = logged.get(os.path.abspath(s), (None, None))
        if size is None:
            st = _stat(s)
            if st is not None:
                size, how, stat_used = st[0], "file system", True
        seg_rows.append([str(i), s, size_text(size), how])
    src = "segment list recorded when the image was added" + (
        "; sizes read from the file system at generation (segment files reachable)" if stat_used else "")
    parts.append(_table(["#", "Segment file", "Size", "Size source"], seg_rows, src, title="Segments", mono=[1]))
    stored = stored_hashes(acq)
    vres = _jl(img.get("verify_result"), {}) or {}
    comp = vres.get("computed") or {}
    per = vres.get("per_algorithm") or {}
    hrows = []
    for a in ("md5", "sha1", "sha256"):
        if not stored.get(a) and not comp.get(a):
            continue
        res = ("match" if per.get(a) else "MISMATCH") if a in per else ("not compared" if comp.get(a) else "not computed")
        hrows.append([a.upper().replace("SHA", "SHA-"), stored.get(a), comp.get(a), res])
    if not hrows:
        hrows.append(["\u2014", None, None, "no hash stored or computed"])
    parts.append(_table(["Algorithm", "Stored at acquisition", "Computed by this tool", "Result"], hrows,
                        "stored: image metadata (E01 hash / digest sections); computed: image verification job"
                        + (f" #{vres.get('job_id')}" if vres.get("job_id") else ""), title="Hashes", mono=[1, 2]))
    st = img.get("verify_status") or "not_run"
    from analyser.features.images import VERIFY_LABEL
    parts.append(_kv([_row("Verification status", f"{st} \u2014 {VERIFY_LABEL.get(st, st)}"),
                      _row("Statement", verification_statement(st, vres)),
                      _row("Verified at", utc(vres.get("finished_at"))),
                      _row("Bytes hashed", size_text(vres.get("bytes"))),
                      _row("Duration", f"{vres['seconds']} s" if vres.get("seconds") is not None else None)],
                     f"evidence image record #{ev_id} (verify_status / verify_result)"))
    err = acq.get("error_ranges") or []
    erows = [[_num(e.get("start_sector", 0)), _num(e.get("sector_count", 0)), _num(e.get("offset", 0)),
              _num(e.get("length", 0))] for e in err if isinstance(e, dict)]
    notes = []
    if acq.get("error_ranges_note"):
        notes.append(_note(str(acq["error_ranges_note"])))
    for w in acq.get("integrity_warnings") or []:
        notes.append(_note(str(w), "warn"))
    parts.append(_table(["Start sector", "Sectors", "Start byte", "Bytes"], erows,
                        "acquisition read-error list of the image (EWF error2 section)" if fmt == "ewf" else
                        "acquisition read-error list (not recorded by this image format)",
                        title="Acquisition errors (bad sectors)"))
    if not erows:
        parts[-1]["empty"] = ("No read errors are recorded in the image." if fmt == "ewf"
                              else "The image format records no read-error list.")
    parts += notes
    rerr = vres.get("read_errors") or []
    if rerr:
        parts.append(_table(["Start byte", "Bytes", "Error"],
                            [[_num(e.get("offset", 0)), _num(e.get("length", 0)), e.get("error")] for e in rerr[:200]
                             if isinstance(e, dict)], "image verification job (unreadable ranges, zero-filled)",
                            title="Read errors during verification"))
    for r in our:
        if r["kind"] == "log":
            rec = r["record"]
            ah = rec.get("acquisition_hashes") or {}
            v = rec.get("verification") or {}
            bad = rec.get("bad_sector_ranges") or []
            parts.append(_kv([
                _row("Result", rec.get("status")), _row("Started", utc(rec.get("started_at"))),
                _row("Finished", utc(rec.get("finished_at"))), _row("Tool", " ".join(
                    x for x in (_val(rec.get("tool")), _val(rec.get("tool_version"))) if x) or None),
                _row("Imaging module", rec.get("module")),
                _row("Acquisition MD5", ah.get("md5"), True), _row("Acquisition SHA-1", ah.get("sha1"), True),
                _row("Acquisition SHA-256", ah.get("sha256"), True),
                _row("Read-back verification", v.get("result")),
                _row("Bad sectors (zero-filled)", _num(rec.get("bad_sector_count") or 0)
                     + (f" in {len(bad):,} range(s)" if bad else "")),
                _row("Warnings", "; ".join(str(w) for w in rec.get("warnings") or []) or "none")],
                _log_source(r), title="Acquisition by this tool"))
        elif r["kind"] == "audit":
            d = r["detail"]
            parts.append(_kv([_row("Action", r["action"]), _row("At", utc(r["at"])), _row("By", r["actor"]),
                              _row("Hashes", "; ".join(f"{k.upper()} {v}" for k, v in (d.get("hashes") or {}).items())
                                   or None, True),
                              _row("Verification", d.get("verification")),
                              _row("Bad sectors", d.get("bad_sectors"))],
                             f"case audit row #{r['id']}", title="Acquisition recorded in the case audit trail"))
        elif r["kind"] == "register":
            e = r["entry"]
            parts.append(_kv([_row("Status", e.get("status")), _row("At", utc(e.get("at"))), _row("By", e.get("actor")),
                              _row("Entry SHA-256", e.get("entry_sha256"), True)],
                             f"workspace acquisition register, line {r['line']}",
                             title="Acquisition register entry"))
    if fmt == "array":
        mem = acq.get("members") or []
        parts.append(_table(["Slot", "Label", "Member image", "Format", "Start byte", "Size", "Stored hashes"],
                            [[str(m.get("slot")), m.get("label"), m.get("image"), m.get("format"),
                              _num(m["offset"]) if isinstance(m.get("offset"), int) else None, size_text(m.get("size")),
                              "; ".join(f"{k.upper()} {v}" for k, v in (m.get("stored_hashes") or {}).items()) or None]
                             for m in mem if isinstance(m, dict)],
                            f"array descriptor {acq.get('descriptor') or img.get('image_path')}", title="Array members",
                            mono=[2, 6]))
        ar = acq.get("array") or {}
        parts.append(_kv([_row("Array kind", acq.get("array_kind")), _row("Array name", acq.get("array_name")),
                          _row("Assembly", ar.get("type")), _row("Descriptor created", acq.get("created")),
                          _row("Descriptor created by", acq.get("created_by")), _row("Note", acq.get("note"))],
                         "array descriptor and assembly report"))
    return {"key": "image", "title": "Image", "parts": parts}


def _scalar_rows(d: dict, skip=()) -> list[dict]:
    out = []
    for k in sorted(d):
        if k in skip or SECRET_KEYS.search(str(k)):
            continue
        v = d[k]
        if isinstance(v, (str, int, float, bool)) and v not in ("",):
            out.append(_row(_label(k), "yes" if v is True else "no" if v is False else v,
                            "uuid" in k or "identifier" in k or "guid" in k))
    return out[:16]


def _volumes_section(img: dict, acq: dict, fs_details: dict, fs_read: bool) -> dict:
    vols = [v for v in (_jl(img.get("volumes"), []) or []) if isinstance(v, dict) and v.get("id") is not None]
    ss = int(acq.get("sector_size") or 512)
    ss_src = ("sector size from the image metadata" if acq.get("sector_size")
              else "sector size 512 bytes as used by the partition-table parser (the image format records none)")
    media = img.get("media_size")
    parts: list = []
    schemes = sorted({str(v.get("scheme")) for v in vols if v.get("scheme") in ("mbr", "gpt")})
    pt = {"mbr": "MBR (DOS partition table)", "gpt": "GUID partition table (GPT)"}
    if schemes:
        pt_txt = " + ".join(pt[s] for s in schemes)
    elif any(v.get("scheme") == "none" for v in vols):
        pt_txt = "none (the file system starts at sector 0)"
    else:
        pt_txt = None
    parts.append(_kv([_row("Partition table", pt_txt), _row("Volumes listed", _num(len(vols))),
                      _row("Sector size used for sector numbers", f"{ss:,} bytes")],
                     f"volume list recorded when the image was added / processed; {ss_src}"))
    trows = []
    for v in vols:
        off, size = v.get("offset"), v.get("size")
        if isinstance(off, int) and isinstance(size, int) and size > 0:
            s0, s1 = off // ss, (off + size) // ss - 1
            start, end, n = _num(s0), _num(s1), _num(size // ss)
            pos = f"{off:,} / {size:,}"
        else:
            start = end = n = None
            pos = f"\u2014 / {size:,}" if isinstance(size, int) else None
        fs = FS_NAMES.get(v.get("fs_type"), v.get("fs_type"))
        enc = ENC_NAMES.get(v.get("encrypted"), v.get("encrypted"))
        if enc:
            enc += " (unlocked)" if v.get("unlocked") else " (locked)"
        elif (v.get("info") or {}).get("possibly_encrypted"):
            enc = "possibly encrypted (heuristic)"
        else:
            enc = "none detected"
        trows.append([v.get("display") or v.get("id"), start, end, n, pos, fs, v.get("label"), enc])
    parts.append(_table(["Volume", "Start sector", "End sector", "Sectors", "Start / size (bytes)", "File system",
                         "Label", "Encryption"], trows, "volume list (partition table / volume-system parsing)",
                        title="Layout", mono=[4]))
    # unpartitioned space
    top = sorted((v for v in vols if isinstance(v.get("offset"), int) and isinstance(v.get("size"), int)
                  and v.get("scheme") in ("mbr", "gpt") and not v.get("parent")), key=lambda v: v["offset"])
    if top and isinstance(media, int) and media > 0:
        gaps, pos = [], 0
        for v in top:
            if v["offset"] > pos:
                gaps.append((pos, v["offset"] - pos))
            pos = max(pos, v["offset"] + v["size"])
        if pos < media:
            gaps.append((pos, media - pos))
        parts.append(_table(["Start sector", "End sector", "Sectors", "Start byte", "Bytes"],
                            [[_num(a // ss), _num((a + n) // ss - 1), _num(n // ss), _num(a), _num(n)] for a, n in gaps],
                            "computed from the partition list and the media size (includes partition-table, "
                            "EBR and alignment sectors)", title="Space not covered by a listed partition"))
        if not gaps:
            parts[-1]["empty"] = "Every sector of the media belongs to a listed partition."
    # per-volume details
    for v in vols:
        info = v.get("info") or {}
        fd = fs_details.get(str(v.get("id"))) or {}
        off = v.get("offset")
        rows = [_row("Volume id", v.get("id"), True), _row("Scheme", v.get("scheme")),
                _row("Partition type", " ".join(x for x in (_val(v.get("type")), f"({info['type_name']})"
                                                             if _val(info.get("type_name")) else None) if x) or None),
                _row("Partition GUID", v.get("guid"), True),
                _row("Start", f"sector {off // ss:,} (byte {off:,})" if isinstance(off, int) else None),
                _row("Size", bytes_sectors(v.get("size"), ss)),
                _row("File system", FS_NAMES.get(v.get("fs_type"), v.get("fs_type"))),
                _row("Volume label", v.get("label") or fd.get("boot_label")),
                _row("Cluster / block size", f"{fd['cluster_size']:,} bytes" if fd.get("cluster_size") else None),
                _row("File-system serial number", fd.get("serial"), True)]
        if info.get("bootable") is not None:
            rows.append(_row("Bootable flag", "yes" if info["bootable"] else "no"))
        if info.get("logical"):
            rows.append(_row("Logical partition (EBR sector)", _num(info["ebr_sector"]) if isinstance(
                info.get("ebr_sector"), int) else "yes"))
        if v.get("parent"):
            rows.append(_row("Inside", v.get("parent")))
        if "included" in v:
            rows.append(_row("Processed", "yes" if v.get("included") else "no (excluded)"))
        for k, lbl in (("items", "Items from this volume"), ("deleted", "Deleted entries"),
                       ("listed_only", "Listed only (not processed)")):
            if isinstance(v.get(k), int):
                rows.append(_row(lbl, _num(v[k])))
        if v.get("error"):
            rows.append(_row("Error", v["error"]))
        srcs = ["volume record (partition table" + (", volume label from the file system" if v.get("label") else "") + ")"]
        if fd:
            srcs.append(f"cluster size / serial: {fd.get('structure')}, read-only from the image at generation")
        elif v.get("fs_type") in ("ntfs", "fat", "exfat", "ext") and not v.get("encrypted"):
            srcs.append("cluster size / serial: not recorded (" + ("the boot sector could not be read"
                        if fs_read else "the image was not reachable or not read at generation") + ")")
        else:
            srcs.append("cluster size / serial: not parsed for this file system")
        parts.append(_kv(rows, SOURCE_SEP.join(srcs), title=v.get("display") or f"Volume {v.get('id')}"))
        enc = info.get("encryption") or {}
        if v.get("encrypted") or enc:
            how = enc.get("unlocked_with")
            if how and "clear key" not in how:
                how = f"{how} \u2014 {UNLOCK_NOTE}"
            erows = [_row("Encryption", ENC_NAMES.get(enc.get("type") or v.get("encrypted"), enc.get("type") or
                                                         v.get("encrypted"))),
                     _row("Method", enc.get("encryption_method")),
                     _row("Volume identifier", enc.get("volume_identifier"), True),
                     _row("Description", enc.get("description")),
                     _row("Key protectors", ", ".join(str(k.get("type")) for k in enc.get("key_protectors") or []
                                                      if isinstance(k, dict)) or None),
                     _row("State", "unlocked" if v.get("unlocked") else "locked (content not read)"),
                     _row("How it was unlocked", how if v.get("unlocked") else None)]
            for k in ("format", "kdf", "header_location", "header_version"):
                if _val(enc.get(k)):
                    erows.append(_row(k.replace("_", " ").capitalize(), enc[k]))
            parts.append(_kv(erows, "encryption metadata recorded at volume discovery", title=f"Encryption \u2014 "
                             f"{v.get('display') or v.get('id')}"))
        for key, title in (("volume_system", "Volume system"), ("system_encryption", "System encryption"),
                           ("possibly_encrypted", "Possible encryption (heuristic)")):
            d = info.get(key)
            if isinstance(d, dict) and d:
                rr = _scalar_rows(d, skip=("tried_secrets",))
                if key == "possibly_encrypted":
                    rr.insert(0, _row("Note", "investigative indication only (entropy / header heuristics), not proof "
                                              "of encryption"))
                parts.append(_kv(rr, f"{key.replace('_', ' ')} metadata recorded at volume discovery",
                                 title=f"{title} \u2014 {v.get('display') or v.get('id')}"))
    vss = [v for v in vols if v.get("scheme") == "vss"]
    ntfs_vss = [(v, (v.get("info") or {}).get("vss_stores")) for v in vols if v.get("fs_type") == "ntfs"
                and v.get("scheme") != "vss"]
    if vss or any(n is not None for _, n in ntfs_vss):
        parts.append(_table(["Shadow copy", "Created", "Size", "Of volume"],
                            [[v.get("display") or v.get("id"), (v.get("info") or {}).get("created_iso"),
                              size_text(v.get("size")), v.get("parent")] for v in vss],
                            "Volume Shadow Copy catalog recorded at volume discovery", title="Volume shadow copies"))
        if not vss:
            parts[-1]["empty"] = ("Shadow copy stores reported by the NTFS volume(s): "
                                  + ", ".join(f"{v.get('id')}: {n}" for v, n in ntfs_vss if n is not None))
    elif ntfs_vss:
        parts.append(_note("Volume shadow copies: not examined (shadow copies were not included when the image was "
                           "processed)."))
    return {"key": "volumes", "title": "Volume layout", "parts": parts}


def _count(con, sql: str, args=()) -> int | None:
    try:
        return int(con.execute(sql, args).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        return None


def _scope(ev: dict) -> str:
    """Full / targeted processing (analyser/ingest/targeted.py), with module versions and the upgrade history."""
    try:
        from analyser.ingest import targeted as T
        o = _jl(ev.get("options"), {}) or {}
        txt = T.scope_text(o)
        if txt:
            mods = T.module_info(T.requested(o) or [])
            vers = ", ".join(f"{m['label']} v{m['version']}" for m in mods)
            lt = T.listing_text(o) if (o.get("targeted_result") or {}).get("listing") else None
            out = f"{txt} ({vers}); other files listed with metadata only" if vers else txt
            return out + (f"; listing: {lt}" if lt else "")
        return T.history_text(o) or "Full processing"
    except Exception:  # noqa: BLE001
        return "Full processing"


def _processing(case, ev: dict, img: dict | None, exc: dict | None) -> dict:
    con = case.db
    ev_id = ev["id"]
    jobs = _ingest_jobs(con, ev_id)
    first = jobs[0] if jobs else {}
    last_done = next((j for j in reversed(jobs) if j["status"] == "done"), None)
    deleted = _count(con, "SELECT COUNT(*) FROM fs_meta f JOIN items i ON i.id=f.item_id WHERE i.evidence_id=? "
                          "AND f.deleted=1 AND i.is_dir=0", (ev_id,)) if _has(con, "fs_meta") else None
    carved = _count(con, "SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN json_valid(meta) "
                         "THEN json_extract(meta, '$.carved') IS NOT NULL ELSE 0 END", (ev_id,))
    meta_carved = _count(con, "SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN "
                              "json_valid(meta) THEN json_extract(meta, '$.metacarved') IS NOT NULL ELSE 0 END", (ev_id,))
    recovered_records = None
    try:
        from analyser.features.devices import REC
        recovered_records = _count(con, f"SELECT COALESCE(SUM({REC}), 0) FROM artifacts a JOIN items i ON "
                                        f"i.id=a.item_id WHERE i.evidence_id=?", (ev_id,))
    except Exception:  # noqa: BLE001
        pass
    e = next((x for x in (exc or {}).get("evidence") or [] if x.get("evidence_id") == ev_id), None)
    opts = masked_options(_jl(ev.get("options"), {}) or {})
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info WHERE key IN ('tool', 'tool_version')")}
    from analyser.core.version import TOOL_VERSION
    rows = [_row("Items in case", _num(ev.get("item_count") or 0)),
            _row("Source files", _num(e["source_files"]) if e else None),
            _row("Extracted from containers", _num(e["extracted_items"]) if e else None),
            _row("Folders", _num(e["folders"]) if e else None),
            _row("Deleted file entries", _num(deleted) if deleted is not None and img else None),
            _row("Carved files", _num(carved) if carved is not None and img else None),
            _row("Recovered by metadata carving", _num(meta_carved) if meta_carved is not None and img else None),
            _row("Records recovered (WAL / journal / free pages)", _num(recovered_records)
                 if recovered_records is not None else None),
            _row("Data size (source files)", size_text(ev.get("total_bytes"))),
            _row("Processing exceptions", _num(e["exceptions"]) if e else None),
            _row("Reconciliation", ("balanced" if e["balanced"] else "NOT balanced \u2014 see the exception report")
                 if e else None),
            _row("Image processing profile", (img or {}).get("profile")),
            _row("Processing scope", _scope(ev)),
            _row("Processing started", utc(first.get("started_at"))),
            _row("Processing finished", utc((last_done or {}).get("finished_at"))),
            _row("Ingest job(s)", ", ".join(f"#{j['id']} {j['status']}" for j in jobs) or None),
            _row("Case created with", " ".join(x for x in (info.get("tool"), info.get("tool_version")) if x) or None),
            _row("Tool version (this document)", TOOL_VERSION)]
    if img is None:
        rows = [r for r in rows if r["k"] not in ("Deleted file entries", "Carved files", "Image processing profile",
                                                 "Recovered by metadata carving")]
    parts = [_kv(rows, f"case evidence record #{ev_id}; ingest job records; item counts from the case database; "
                       "exceptions and reconciliation from the processing exception report computation")]
    orows = [[k, json.dumps(v, sort_keys=True, ensure_ascii=False, default=str)[:300] if isinstance(v, (dict, list))
              else ("yes" if v is True else "no" if v is False else str(v))] for k, v in opts.items()]
    parts.append(_table(["Option", "Value"], orows, f"processing options stored with evidence #{ev_id} "
                        "(passwords and keys shown as a count only)", title="Processing options"))
    if not orows:
        parts[-1]["empty"] = "No processing options are recorded (defaults)."
    return {"key": "processing", "title": "Processing summary", "parts": parts}


# ============================================================================================== build
def build_one(case, ev: dict, *, read_image: bool = True, workspace: str | None = None, exc: dict | None = None) -> dict:
    con = case.db
    img = _image_row(con, ev["id"])
    src = _source_row(con, ev["id"])
    kind = evidence_kind(ev, img, src)
    acq = (_jl((img or {}).get("acquisition"), {}) or {}) if img else {}
    our = acquisition_records(con, (img or {}).get("image_path") or ev.get("source_root"), workspace)
    sections = [_identity(ev, kind, img, src, acq, our)]
    for s in (_device_section(kind, img, acq, our), _phone_section(con, ev["id"], kind, src), _files_section(src)):
        if s:
            sections.append(s)
    if img:
        vols = _jl(img.get("volumes"), []) or []
        fsd = read_fs_details(img["image_path"], vols) if read_image else {}
        sections.append(_image_section(img, acq, our, ev["id"]))
        sections.append(_volumes_section(img, acq, fsd, read_image and _stat(img["image_path"]) is not None))
    elif kind in ("folder", "mobile_folder", "mobile_backup_folder"):
        sections.append({"key": "device", "title": "Disk / device", "parts": [_note(
            "Folder evidence: the case holds no record of the storage device the folder was copied from. Device "
            "make, model, serial number and capacity must be taken from the seizure and acquisition records.")]})
    sections.append(_processing(case, ev, img, exc))
    return {"evidence_id": ev["id"], "label": ev.get("label"), "kind": kind, "kind_label": KIND_LABELS.get(kind, kind),
            "sections": sections}


def build(case, evidence_ids=None, *, read_image: bool = True, workspace: str | None = None) -> dict:
    """Exhibits of the case (or of the given evidence ids). Pure function of the case state (and, for the boot-sector
    values and segment sizes, of the image files when they are reachable)."""
    con = case.db
    try:
        from analyser.features import exceptions as X
        exc = X.dataset(case)["summary"]
    except Exception:  # noqa: BLE001 - exception numbers then show as not recorded
        exc = None
    if workspace is None and getattr(case, "path", None):     # reports: the case normally lives in the workspace
        workspace = os.path.dirname(os.path.abspath(case.path))
    evs = _evidence_rows(con, evidence_ids)
    out = [build_one(case, ev, read_image=read_image, workspace=workspace, exc=exc) for ev in evs[:REPORT_MAX_EVIDENCE]]
    from analyser.core.version import TOOL_NAME, TOOL_VERSION
    res = {"evidence": out, "tool": f"{TOOL_NAME} {TOOL_VERSION}", "not_recorded": NR,
           "image_read": bool(read_image),
           "note": ("Built from data the case already holds. Cluster size and file-system serial numbers are read "
                    "read-only from the image when it is reachable; nothing is written to evidence. 'not recorded' "
                    "means the case holds no value - nothing is guessed. Passwords and recovery keys are never shown.")}
    return _scrub(res, case_secrets(con))


# ============================================================================================== report blocks
def _cell(v) -> str:
    return NR if v is None else str(v)


def part_blocks(p: dict) -> list:
    out: list = []
    if p.get("title"):
        out.append({"t": "p", "text": p["title"], "style": "strong"})
    if p["type"] == "kv":
        out.append({"t": "kv", "rows": [{"k": r["k"], "v": _cell(r["v"]), "mono": bool(r.get("mono")) and r["v"] is not None}
                                        for r in p["rows"]]})
    elif p["type"] == "table":
        mono = p.get("mono") or []
        weights = [2.4 if i in mono else 1.0 for i in range(len(p["columns"]))]
        tot = sum(weights) or 1.0
        out.append({"t": "table", "columns": [{"label": c, "w": max(5, round(100 * weights[i] / tot)), "mono": i in mono}
                                              for i, c in enumerate(p["columns"])],
                    "rows": [[_cell(c) for c in r] for r in p["rows"]], "empty": p.get("empty") or "None recorded."})
    elif p["type"] == "note":
        out.append({"t": "note", "text": p["text"], "tone": p.get("tone") or "info"})
        return out
    out.append({"t": "p", "text": f"Source: {p.get('source') or NR}", "style": "small"})
    return out


def exhibit_blocks(ex: dict, level: int = 2) -> list:
    blocks: list = [{"t": "heading", "level": level, "anchor": f"exhibit-{ex['evidence_id']}",
                     "text": f"Exhibit #{ex['evidence_id']} \u2014 {ex.get('label') or ''} ({ex.get('kind_label')})"}]
    for s in ex["sections"]:
        blocks.append({"t": "subhead", "text": s["title"]})
        for p in s["parts"]:
            blocks += part_blocks(p)
    return blocks


INTRO = ("Technical details of each evidence source, built from the data the case holds: the evidence record, image "
         "metadata stored when the image was added (E01 header, segments, stored hashes, volumes), the verification "
         "result, mobile acquisition files and device records, acquisition records of this tool and the processing "
         "records. Values are shown with units; sizes in bytes and sectors. 'not recorded' means the case holds no "
         "value; nothing is estimated. Each block names its source. Passwords and BitLocker recovery keys are never "
         "reproduced; only the way a volume was unlocked is stated. Cluster sizes and file-system serial numbers are "
         "read (read-only) from the boot sector of each volume when the image is reachable at generation.")


def report_section(case, settings: dict | None = None) -> list:
    """Annex blocks (report builder)."""
    data = build(case)
    blocks: list = [{"t": "p", "text": INTRO}]
    if not data["evidence"]:
        blocks.append({"t": "p", "text": "No evidence sources have been added.", "style": "muted"})
    for ex in data["evidence"]:
        blocks += exhibit_blocks(ex)
    return blocks


def document_model(case, data: dict, generated_at: float, actor: str | None = None) -> dict:
    """Standalone 'Technical details' document (one or all exhibits), rendered by report_render."""
    from analyser.core.version import TOOL_NAME, TOOL_VERSION
    info = {r[0]: r[1] for r in case.db.execute("SELECT key, value FROM case_info")}
    gen = float(generated_at)
    u = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(gen))
    code = "EXH-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    examiner = info.get("examiner") or actor or None
    one = len(data["evidence"]) == 1
    sub = (f"Exhibit #{data['evidence'][0]['evidence_id']} \u2014 {data['evidence'][0].get('label')}" if one
           else f"{len(data['evidence'])} evidence sources")
    meta = {"report_id": 0, "report_code": code, "title": "Technical details of exhibits",
            "case_name": info.get("name") or "Case", "case_number": info.get("case_number") or None,
            "agency": info.get("agency") or None, "offence": info.get("offence") or None, "examiner": examiner,
            "generated_at": gen, "generated_utc": u, "generated_local": None,
            "generated_human": time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(gen)).lstrip("0"),
            "timezone_label": "UTC", "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
            "tool_line": f"{TOOL_NAME} {TOOL_VERSION}", "marking": "CONFIDENTIAL \u2014 LAW ENFORCEMENT SENSITIVE",
            "settings_sha256": digest, "layout": "detailed", "lang": "en"}
    fields = [{"k": k, "v": str(v)} for k, v in (("Case number", meta["case_number"]), ("Examiner", examiner),
                                                  ("Date of document", meta["generated_human"]),
                                                  ("Reference", code)) if v]
    cover = {"kicker": "Technical details", "title": "Technical details of exhibits", "subtitle": sub,
             "fields": fields,
             "statement": (f"Produced with {meta['tool_line']} from the case database on {u}. Content SHA-256 "
                           f"{digest}. The SHA-256 of this file is recorded in the case audit trail (action "
                           "\u201creport.exhibit\u201d).")}
    blocks = [{"t": "p", "text": INTRO}]
    for ex in data["evidence"]:
        blocks += exhibit_blocks(ex)
    sec = {"anchor": "sec-exhibit", "number": "1", "title": "Technical details of exhibits",
           "heading": "1. Technical details of exhibits", "level": 1, "appendix": False, "front": False,
           "blocks": blocks}
    toc = [{"level": 1, "anchor": "sec-exhibit", "text": sec["heading"]}]
    toc += [{"level": 2, "anchor": f"exhibit-{ex['evidence_id']}", "text": f"Exhibit #{ex['evidence_id']} \u2014 "
             f"{ex.get('label') or ''} ({ex.get('kind_label')})"} for ex in data["evidence"]]
    return {"version": 2, "layout": "detailed", "meta": meta, "cover": cover, "toc": not one, "toc_entries": toc,
            "sections": [sec]}


# ============================================================================================== certificate
def certificate_facts(case, ev_id: int, data: dict | None = None) -> dict:
    """Device identity + hashes of one evidence for the Section 63 certificate (pre-fill only; the signer confirms
    them against the seizure and acquisition records). {identity: [[label, value, source]], hashes: [[what, algo,
    value, source]]}."""
    if data is None:
        rows = _evidence_rows(case.db, [ev_id])
        if not rows:
            return {"identity": [], "hashes": []}
        ex = build_one(case, rows[0], read_image=False)
        ex = _scrub(ex, case_secrets(case.db))
    else:
        ex = next((e for e in data["evidence"] if e["evidence_id"] == ev_id), None)
        if ex is None:
            return {"identity": [], "hashes": []}
    ident: list = []
    want = {"Make / model", "Make", "Model", "Serial number", "IMEI", "IMSI", "ICCID", "Phone number(s)",
            "Device name", "OS version", "Platform / OS", "Capacity", "Interface (bus)"}
    seen = set()
    for s in ex["sections"]:
        if s["key"] not in ("device", "phone"):
            continue
        for p in s["parts"]:
            if p["type"] != "kv":
                continue
            for r in p["rows"]:
                if r["k"] in want and r["v"] is not None and (r["k"], r["v"]) not in seen:
                    seen.add((r["k"], r["v"]))
                    ident.append([r["k"], r["v"], p["source"]])
    hashes: list = []
    for s in ex["sections"]:
        for p in s["parts"]:
            if p["type"] == "table" and s["key"] == "image" and p.get("title") == "Hashes":
                for algo, stored, _comp, _res in p["rows"]:
                    if stored:
                        hashes.append(["image (stored at acquisition)", algo, stored, p["source"].split(";")[0]])
            if p["type"] == "table" and s["key"] == "acquisition_files":
                for f, _role, _size, md5, sha1, sha256 in p["rows"]:
                    for algo, h in (("MD5", md5), ("SHA-1", sha1), ("SHA-256", sha256)):
                        if h:
                            hashes.append([f"acquisition file {f}", algo, h, p["source"]])
    return {"identity": ident, "hashes": hashes}


# ============================================================================================== API
FORMATS = {"html": "text/html; charset=utf-8", "pdf": "application/pdf",
           "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def _ids(con, evidence_id) -> list[int] | None:
    if evidence_id in (None, "", "all"):
        return None
    try:
        i = int(evidence_id)
    except (TypeError, ValueError):
        raise HTTPException(400, f"Invalid evidence id: {evidence_id!r}")
    if con.execute("SELECT 1 FROM evidence WHERE id=?", (i,)).fetchone() is None:
        raise HTTPException(404, f"Evidence not found: {i}")
    return [i]


@router.get("/cases/{c}/exhibit")
def get_exhibits(c: str, request: Request, read_image: int = 1):
    st = state_of(request)
    with st.ro(c) as case:
        return build(case, read_image=bool(read_image), workspace=st.workspace)


@router.get("/cases/{c}/exhibit/{ev_id}")
def get_exhibit(c: str, ev_id: int, request: Request, read_image: int = 1):
    st = state_of(request)
    with st.ro(c) as case:
        ids = _ids(case.db, ev_id)
        data = build(case, ids, read_image=bool(read_image), workspace=st.workspace)
    return data["evidence"][0]


def file_name(fmt: str, generated_at: float, evidence_id: int | None) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(generated_at))
    return f"technical-details-{'ev' + str(evidence_id) if evidence_id else 'all'}-{stamp}.{fmt}"


def _render(c: str, request: Request, fmt: str, evidence_id):
    fmt = str(fmt or "pdf").lower()
    if fmt not in FORMATS:
        raise HTTPException(400, f"Unsupported format: {fmt} (html, pdf, docx)")
    st = state_of(request)
    actor = actor_of(request)
    gen = time.time()
    with st.ro(c) as case:
        ids = _ids(case.db, evidence_id)
        data = build(case, ids, workspace=st.workspace)
        model = document_model(case, data, gen, actor)
        path = case.path
    from analyser.features.report_render import render
    out = render(model, fmt)
    name = file_name(fmt, gen, ids[0] if ids else None)
    return st, path, actor, name, fmt, out, ids, model["meta"]["settings_sha256"]


def _audit(st, path, actor, name, fmt, data: bytes, ids, digest, where):
    st.audit(path, "report.exhibit", actor, name, {
        "format": fmt, "file": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
        "evidence_ids": ids or "all", "content_sha256": digest, "delivered": where})


@router.get("/cases/{c}/exhibit.{fmt}")
def download_exhibit(c: str, fmt: str, request: Request, evidence_id: str | None = None):
    st, path, actor, name, fmt, data, ids, digest = _render(c, request, fmt, evidence_id)
    _audit(st, path, actor, name, fmt, data, ids, digest, "download")
    return Response(data, media_type=FORMATS[fmt], headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Content-SHA256": hashlib.sha256(data).hexdigest()})


@router.post("/cases/{c}/exhibit/export")
def export_exhibit(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    st, path, actor, name, fmt, data, ids, digest = _render(c, request, body.get("format") or "pdf",
                                                            body.get("evidence_id"))
    out_dir = os.path.join(path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    base, ext = os.path.splitext(name)
    n = 2
    while os.path.exists(os.path.join(out_dir, name)):
        name = f"{base}-{n}{ext}"
        n += 1
    f = os.path.join(out_dir, name)
    with open(f + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(f + ".tmp", f)
    _audit(st, path, actor, name, fmt, data, ids, digest, "case exports folder")
    return {"name": name, "path": f, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "url": f"/api/cases/{c}/exports/{name}", "format": fmt}
