"""Cellebrite UFD (``.ufd``, INI text) and UFDX (``.ufdx``, XML ``EvidenceCollection``) extraction descriptors.

A ``.ufd`` is the small text file UFED writes beside an extraction. Sections seen in UFED / UFADE files
(``UfdVer=1.2``)::

    [DeviceInfo]   IMEI1= Model= OS= Vendor= ...
    [Dumps]        <DumpKey>=<file name of the extraction, relative, Windows separators>   (FileDump=x.zip ...)
    [<DumpKey>]    Type=ZIPfolder  ZIPLogicalPath=Dump      (the ZIP folder that IS the dump, e.g. the device root)
    [General]      AcquisitionTool= Version= ExtractionType= Date= EndTime= UfdVer= Vendor= Model= ...
    [ExtractionStatus] ExtractionStatus=Success
    [SHA256]       <file name>=<hex>     ([MD5] / [SHA1] likewise when present)
    [Hash]         HMAC=...   (keyed with Cellebrite's key: recorded, cannot be recomputed)

A ``.ufdx`` lists several extractions of one device: ``<EvidenceCollection><DeviceInfo Vendor= Model= .../>
<Extractions><Extraction TransferType= Path="EXTRACTION_FFS 01\\EXTRACTION_FFS.ufd"/>...``.

Format knowledge: published descriptions of UFED output and the Apache-2.0 reader in github.com/kalink0/
crush-forensics (crush/core/ufd.py, read as a reference only; no code copied). Validated on SYNTHETIC files only.

Behaviour (the case stays self-contained, nothing is read twice):

* The descriptor item gets ``meta.ufd`` (every value as written, dumps, hash checks) - values are kept exactly as
  written (dates keep the UTC offset UFED writes; day/month order is not guessed).
* A descriptor that is an evidence file itself (a real path): every file it names is resolved beside it.
  - missing      -> a placeholder child (status 'error', "named in the UFD ... not found") and the descriptor is a
                    problem item; nothing crashes.
  - present INSIDE the descriptor's folder tree -> it is part of the same evidence folder and is expanded as its
                    own item (the ZIP then applies this UFD: see ``apply_sibling_ufd``); here it is only listed and
                    its recorded SHA-256 / MD5 / SHA-1 is re-computed and compared (mismatch -> problem item).
  - present OUTSIDE that tree (``..\\other\\x.zip``) -> it would otherwise not enter the case, so it is expanded
                    here, under ``<dump key>/...`` (UFD) or ``<extraction folder>/...`` (UFDX).
* A descriptor inside another container (siblings unavailable): metadata only.
* ``apply_sibling_ufd`` (called after a ZIP expansion): a ZIP that a ``.ufd`` beside it names gets that UFD's
  metadata, and the members of each file-system dump folder (``ZIPLogicalPath``, e.g. ``Dump/``) are re-rooted to
  their device paths (``Dump/data/data/x`` -> ``data/data/x``; original ZIP path kept in the child's meta).
"""
from __future__ import annotations

import codecs
import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from ..containers import ChildSink, LimitReached, Source
from . import mobile_detect

MAX_DESCRIPTOR = 4 * 1024 * 1024
_SECTION = re.compile(r"^\[([^\]\r\n]+)\]\s*$")
_NON_FS_DUMP = re.compile(r"key|extra|keychain|keystore|secret|report", re.I)


class UfdError(ValueError):
    pass


# ================================================================================================ parsing
def decode_text(raw: bytes) -> str:
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return raw.decode(enc, "replace")
    if len(raw) > 4 and raw[1:2] == b"\x00" and raw[3:4] == b"\x00":
        return raw.decode("utf-16-le", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


@dataclass
class Ufd:
    sections: list = field(default_factory=list)    # [(name, [(key, value), ...]), ...] in file order

    def items(self, name: str) -> list:
        low = name.lower()
        return [kv for s, e in self.sections if s.lower() == low for kv in e]

    def get(self, section: str, key: str):
        kl = key.lower()
        for k, v in self.items(section):
            if k.lower() == kl:
                return v
        return None

    def has(self, section: str) -> bool:
        return any(s.lower() == section.lower() for s, _ in self.sections)


def parse_ufd(raw: bytes) -> Ufd:
    text = decode_text(raw)
    u = Ufd()
    cur = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(";"):
            continue
        m = _SECTION.match(s)
        if m:
            cur = []
            u.sections.append((m.group(1).strip(), cur))
        elif "=" in s and cur is not None:
            k, _, v = s.partition("=")
            cur.append((k.strip(), v.strip()))
    if not u.sections:
        raise UfdError("no INI sections")
    return u


def is_ufd_head(head: bytes) -> bool:
    """INI text starting with a section header that has [Dumps] or UfdVer / an extraction [General] section."""
    try:
        text = decode_text(head[:65536])
    except Exception:  # noqa: BLE001
        return False
    s = text.lstrip("\ufeff \t\r\n")
    if not _SECTION.match(s.split("\n", 1)[0].strip()):
        return False
    low = s.lower()
    return "[dumps]" in low or "ufdver=" in low or ("[general]" in low and "extractiontype=" in low
                                                    and "acquisitiontool=" in low)


def is_ufdx_head(head: bytes) -> bool:
    try:
        text = decode_text(head[:65536])
    except Exception:  # noqa: BLE001
        return False
    return re.search(r"<EvidenceCollection\b", text) is not None and "<Extraction" in text


def parse_ufdx(raw: bytes) -> dict:
    import xml.etree.ElementTree as ET
    text = decode_text(raw)
    text = re.sub(r"^<\?xml[^>]*\?>", "", text.lstrip("\ufeff \r\n"))
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise UfdError("UFDX with a DOCTYPE / entity declarations is not read")
    root = ET.fromstring(text)

    def local(t):
        return str(t).rsplit("}", 1)[-1]
    if local(root.tag) != "EvidenceCollection":
        raise UfdError(f"root element {local(root.tag)!r} is not EvidenceCollection")
    out = {"attributes": dict(root.attrib), "device": {}, "extractions": [], "other": {}}
    for el in root:
        tag = local(el.tag)
        if tag == "DeviceInfo":
            out["device"].update(el.attrib)
            for sub in el:
                if (sub.text or "").strip():
                    out["device"][local(sub.tag)] = sub.text.strip()
        elif tag == "Extractions":
            for ex in el:
                if local(ex.tag) == "Extraction":
                    out["extractions"].append(dict(ex.attrib))
        else:
            if el.attrib or (el.text or "").strip():
                out["other"][tag] = dict(el.attrib) or (el.text or "").strip()
    return out


# ================================================================================================ summaries
def _fields(u: Ufd) -> dict:
    info: dict = {}
    for s, entries in u.sections:
        for k, v in entries:
            label = f"{s} / {k}"
            n = 2
            while label in info:
                label = f"{s} / {k} ({n})"
                n += 1
            info[label] = v
    return info


def _first(u: Ufd, *pairs):
    for sec, key in pairs:
        v = u.get(sec, key)
        if v:
            return v
    return None


def _platform(*vals) -> str | None:
    s = " ".join(str(v) for v in vals if v).lower()
    if "android" in s:
        return "android"
    if any(x in s for x in ("ios", "iphone", "ipad", "apple")):
        return "ios"
    return None


def ufd_summary(u: Ufd) -> dict:
    dev: dict = {}
    for k, v in u.items("DeviceInfo"):
        kl = k.lower().replace(" ", "")
        if not v:
            continue
        if kl.startswith("imei") or kl == "imei":
            dev.setdefault("imei", [])
            if v not in dev["imei"]:
                dev["imei"].append(v)
        elif kl in ("vendor", "manufacturer", "make"):
            dev.setdefault("make", v)
        elif kl in ("model", "devicemodel"):
            dev.setdefault("model", v)
        elif kl in ("os", "osversion", "operatingsystem"):
            dev.setdefault("os", v)
        elif kl in ("serial", "serialnumber", "sn"):
            dev.setdefault("serial", v)
        elif kl.startswith("iccid"):
            dev.setdefault("iccid", []).append(v)
        elif kl.startswith("imsi"):
            dev.setdefault("imsi", []).append(v)
        elif kl in ("msisdn", "phonenumber", "phone"):
            dev.setdefault("phone_numbers", []).append(v)
        elif kl in ("name", "devicename"):
            dev.setdefault("device_name", v)
    dev.setdefault("make", _first(u, ("General", "Vendor")))
    dev.setdefault("model", _first(u, ("General", "Model"), ("General", "FullName")))
    os_ = dev.get("os") or ""
    m = re.match(r"^\s*([A-Za-z][A-Za-z ]*?)\s+(\d[\w.\-]*)\s*$", os_)
    if m:
        dev["os"], dev["os_version"] = m.group(1), m.group(2)
    dev["platform"] = _platform(dev.get("os"), dev.get("make"), dev.get("model"))
    dev = {k: v for k, v in dev.items() if v not in (None, "", [])}
    ext = {
        "tool": _first(u, ("General", "AcquisitionTool")),
        "tool_version": _first(u, ("General", "Version")),
        "extraction_type": _first(u, ("General", "ExtractionType"), ("General", "ExtractionMethod")),
        "extraction_start": _first(u, ("General", "Date"), ("General", "StartTime")),
        "extraction_end": _first(u, ("General", "EndTime")),
        "extraction_status": _first(u, ("ExtractionStatus", "ExtractionStatus")),
        "ufd_version": _first(u, ("General", "UfdVer")),
        "tool_unit": _first(u, ("General", "Machine"), ("General", "UnitId"), ("General", "SerialNumber")),
        "extraction_guid": _first(u, ("General", "GUID")),
        "examiner": _first(u, ("Crime Case", "Examiner Name"), ("Crime Case", "Examiner"),
                           ("General", "Examiner")),
    }
    ext = {k: v for k, v in ext.items() if v not in (None, "")}
    dumps = []
    for key, ref in u.items("Dumps"):
        dumps.append({"key": key, "file": ref, "type": u.get(key, "Type"),
                      "zip_logical_path": u.get(key, "ZIPLogicalPath")})
    hashes: dict = {}
    for algo in ("SHA256", "MD5", "SHA1"):
        for k, v in u.items(algo):
            if v:
                hashes.setdefault(k, {})[algo.lower()] = v.strip().lower()
    out = {"device": dev, "extraction": ext, "dumps": dumps, "fields": _fields(u)}
    if hashes:
        out["recorded_hashes"] = hashes
    hmac = u.get("Hash", "HMAC")
    if hmac:
        out["hmac"] = {"value": hmac, "note": "keyed with Cellebrite's key - recorded, not re-computable"}
    return out


def _stored_hash(summary: dict, dump: dict) -> dict:
    h = summary.get("recorded_hashes") or {}
    base = PureWindowsPath(dump["file"]).name
    return h.get(dump["file"]) or h.get(base) or h.get(dump["key"]) or {}


# ================================================================================================ helpers
def _is_real(path: str | None, sink: ChildSink) -> bool:
    """A file of the evidence folder (not a temp file the ingest made for a container member)."""
    if not path or not os.path.isfile(path):
        return False
    try:
        tmp = os.path.realpath(sink.tmp_dir)
        p = os.path.realpath(path)
        return not (p == tmp or p.startswith(tmp.rstrip(os.sep) + os.sep))
    except (OSError, ValueError):
        return False


def resolve(base: str, ref: str) -> str | None:
    """A reference as written in a .ufd / .ufdx (relative, Windows separators) -> existing path, or None.
    Case-insensitive per component when the exact name is not there (evidence copied between file systems)."""
    if not ref:
        return None
    parts = [p for p in re.split(r"[\\/]+", ref) if p and p != "."]
    pw = PureWindowsPath(ref)
    if pw.anchor or ref.startswith("/"):
        return ref if os.path.isfile(ref) else None
    cur = base
    for i, p in enumerate(parts):
        nxt = os.path.join(cur, p)
        if not os.path.exists(nxt) and p != "..":
            try:
                hit = next((e for e in os.listdir(cur) if e.lower() == p.lower()), None)
            except OSError:
                hit = None
            if hit is None:
                return None
            nxt = os.path.join(cur, hit)
        cur = nxt
    return cur if os.path.isfile(cur) else None


def _inside(path: str, folder: str) -> bool:
    try:
        p, f = os.path.realpath(path), os.path.realpath(folder)
        return os.path.commonpath([p, f]) == f
    except (OSError, ValueError):
        return False


def _hash_file(path: str, algos) -> dict:
    hs = {a: hashlib.new(a) for a in algos}
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            for h in hs.values():
                h.update(b)
    return {a: h.hexdigest() for a, h in hs.items()}


def _verify(path: str, stored: dict) -> dict:
    if not stored:
        return {"check": "not_stored"}
    try:
        got = _hash_file(path, list(stored))
    except OSError as e:
        return {"check": "error", "detail": f"{type(e).__name__}: {e}"}
    bad = [a for a, v in stored.items() if got.get(a) != v]
    return {"check": "mismatch" if bad else "match", "stored": stored, "computed": got,
            **({"mismatched": bad} if bad else {})}


def _expand_file(path: str, sink: ChildSink, prefix: str, dump: dict | None) -> dict:
    """Expand an extraction file that lies OUTSIDE the evidence folder into ``sink`` under ``prefix``."""
    from analyser.extract import sniff
    from ..containers import expand
    with open(path, "rb") as f:
        head = f.read(65536)
    ti = sniff(head, os.path.basename(path), lambda: open(path, "rb"))
    kind = getattr(ti, "container", None)
    if not kind:
        return {"expanded": False, "detected": ti.mime,
                "note": "not a container this ingest expands (a physical image is added as disk-image evidence)"}
    n = len(sink.children)
    err = None
    try:
        expand(kind, Source(path=path), sink, os.path.basename(path))
    except LimitReached:
        raise
    except Exception as e:  # noqa: BLE001 - keep what was found, record the problem
        err = f"{type(e).__name__}: {str(e)[:300]}"
    fs_root = None
    if dump and (dump.get("type") or "").lower() == "zipfolder" and dump.get("zip_logical_path") \
            and not _NON_FS_DUMP.search(dump.get("key") or "") \
            and not _NON_FS_DUMP.search(dump.get("zip_logical_path") or ""):
        fs_root = _norm_dir(dump["zip_logical_path"])
    for ch in sink.children[n:]:
        m = ch["member"]
        meta = dict(ch.get("meta") or {})
        if fs_root and (m + "/").startswith(fs_root):
            meta.setdefault("zip_path", m)
            m = m[len(fs_root):] or m
        ch["member"] = f"{prefix}/{m}" if prefix else m
        meta["ufd_source_file"] = os.path.basename(path)
        ch["meta"] = meta
    out = {"expanded": True, "kind": kind, "members": len(sink.children) - n}
    if err:
        out["error"] = err
        sink.set_status("corrupt", f"{os.path.basename(path)}: {err}")
    return out


def _norm_dir(p: str) -> str:
    p = "/".join(x for x in re.split(r"[\\/]+", p or "") if x and x != ".")
    return p + "/" if p else ""


def _missing(sink: ChildSink, ref: str, what: str):
    name = PureWindowsPath(ref).name or ref
    sink.add_placeholder(name, "error", f"{what} not found beside the descriptor: {ref}")


# ================================================================================================ expanders
def expand_ufd(src: Source, sink: ChildSink, outer_name: str = ""):
    with src.open() as f:
        raw = f.read(MAX_DESCRIPTOR)
    if is_ufdx_head(raw):
        return _expand_ufdx(raw, src, sink)
    u = parse_ufd(raw)
    s = ufd_summary(u)
    meta = {"descriptor": "UFD", **{k: v for k, v in s.items() if k != "fields"}, "values": s["fields"]}
    sink.item_meta["ufd"] = meta
    real = _is_real(src.path, sink)
    if not real:
        meta["note"] = ("descriptor inside a container: the extraction files it names are not available here - "
                        "metadata only")
        return       # no device record: the container that holds it (CLBX, UFDR, ZIP) carries / detects its own
    base = os.path.dirname(os.path.abspath(src.path))
    results = []
    present_in_folder = False
    done: dict[str, dict] = {}
    mismatch = []
    for d in s["dumps"]:
        r = {"key": d["key"], "file": d["file"], "type": d.get("type"),
             "zip_logical_path": d.get("zip_logical_path")}
        p = resolve(base, d["file"])
        if p is None:
            r["status"] = "missing"
            if d["file"] not in [x.get("file") for x in results if x.get("status") == "missing"]:
                _missing(sink, d["file"], f"extraction file named in the UFD ([Dumps] {d['key']})")
            results.append(r)
            continue
        r["resolved"] = os.path.relpath(p, base)
        if p in done:                 # several dumps in one file (FileDump + KeyStore in the same ZIP)
            r.update({k: v for k, v in done[p].items() if k in ("status", "hash_check")})
            results.append(r)
            continue
        hc = _verify(p, _stored_hash(s, d))
        r["hash_check"] = hc
        if hc["check"] == "mismatch":
            mismatch.append(f"{d['file']}: " + ", ".join(
                f"{a.upper()} recorded {hc['stored'][a]} computed {hc['computed'][a]}" for a in hc["mismatched"]))
        if _inside(p, base):
            present_in_folder = True
            r["status"] = "in_evidence_folder"
            r["note"] = "expanded as its own item of this evidence (not read twice)"
        else:
            r["status"] = "outside_evidence_folder"
            r.update(_expand_file(p, sink, d["key"], d))
        done[p] = r
        results.append(r)
    meta["dumps"] = results
    n_missing = sum(1 for r in results if r.get("status") == "missing")
    if mismatch:
        sink.set_status("corrupt", "Stored hash mismatch: " + "; ".join(mismatch)[:800])
    elif n_missing:
        sink.set_status("error", f"{n_missing} of {len(results)} extraction file(s) named in the UFD not found: "
                        + ", ".join(r["file"] for r in results if r.get("status") == "missing")[:600])
    if not s["dumps"]:
        meta["note"] = "the UFD names no dump files ([Dumps] section missing or empty)"
    if not present_in_folder:     # otherwise the extraction ZIP beside it carries this device record
        _record(sink, s, "ufd")


def _record(sink: ChildSink, s: dict, container: str):
    dev = dict(s.get("device") or {})
    ext = dict(s.get("extraction") or {})
    if not dev and not ext:
        return
    prev = sink.item_meta.get("mobile_device") or {}
    for k, v in prev.items():          # an expanded dump already produced a record: one merged record
        if k not in ("container",):
            dev.setdefault(k, v)
    dev.setdefault("extraction_source", "Cellebrite UFED descriptor (.ufd)" if container == "ufd"
                   else "Cellebrite evidence collection (.ufdx)")
    mobile_detect.record(sink, dev, container, f"{container}:{dev.get('platform') or 'unknown'}:device", extraction=ext)


def _expand_ufdx(raw: bytes, src: Source, sink: ChildSink):
    x = parse_ufdx(raw)
    dev = x["device"]
    meta = {"descriptor": "UFDX", "attributes": x["attributes"], "device_info": dev, "extractions": []}
    if x["other"]:
        meta["other"] = x["other"]
    sink.item_meta["ufdx"] = meta
    s = {"device": {k: v for k, v in {
        "make": dev.get("Vendor"), "model": dev.get("Model"), "os": dev.get("OS") or dev.get("OSVersion"),
        "imei": [dev[k] for k in dev if k.upper().startswith("IMEI") and dev[k]] or None,
        "serial": dev.get("SerialNumber") or dev.get("Serial"),
        "platform": _platform(dev.get("OS"), dev.get("Vendor"), dev.get("Model"))}.items() if v},
        "extraction": {"evidence_id": x["attributes"].get("EvidenceID"),
                       "extraction_type": ", ".join(e.get("TransferType", "") for e in x["extractions"]
                                                    if e.get("TransferType")) or None}}
    s["extraction"] = {k: v for k, v in s["extraction"].items() if v}
    if not _is_real(src.path, sink):
        meta["note"] = "descriptor inside a container: the extractions it lists are not available here - metadata only"
        meta["device"] = s["device"]
        return
    base = os.path.dirname(os.path.abspath(src.path))
    any_present = False
    n_missing = 0
    for e in x["extractions"]:
        ref = e.get("Path", "")
        parts = PureWindowsPath(ref).parts
        folder = parts[-2] if len(parts) > 1 else (PureWindowsPath(ref).stem or "extraction")
        r = {"path": ref, "transfer_type": e.get("TransferType"), "folder": folder,
             **{k: v for k, v in e.items() if k not in ("Path", "TransferType")}}
        p = resolve(base, ref)
        if p is None:
            r["status"] = "missing"
            n_missing += 1
            _missing(sink, ref, "extraction descriptor listed in the UFDX")
        elif _inside(p, base):
            any_present = True
            r["status"] = "in_evidence_folder"
            r["note"] = "its .ufd is an item of this evidence and describes its own files"
        else:
            r["status"] = "outside_evidence_folder"
            try:
                with open(p, "rb") as fh:
                    u = parse_ufd(fh.read(MAX_DESCRIPTOR))
                us = ufd_summary(u)
                r["ufd"] = {k: v for k, v in us.items() if k != "fields"}
                ub = os.path.dirname(p)
                files = []
                seen = set()
                for d in us["dumps"]:
                    dp = resolve(ub, d["file"])
                    if dp is None:
                        n_missing += 1
                        files.append({"file": d["file"], "status": "missing"})
                        _missing(sink, d["file"], f"extraction file of {folder}")
                        continue
                    if dp in seen:
                        continue
                    seen.add(dp)
                    fr = {"file": d["file"], "hash_check": _verify(dp, _stored_hash(us, d))}
                    fr.update(_expand_file(dp, sink, folder, d))
                    files.append(fr)
                r["files"] = files
            except LimitReached:
                raise
            except Exception as ex:  # noqa: BLE001
                r["status"] = "unreadable"
                r["error"] = f"{type(ex).__name__}: {str(ex)[:200]}"
        meta["extractions"].append(r)
    if n_missing:
        sink.set_status("error", f"{n_missing} extraction file(s) listed by the UFDX not found")
    if not any_present:
        _record(sink, s, "ufdx")


# ================================================================================================ ZIP beside a UFD
def apply_sibling_ufd(src: Source, sink: ChildSink, outer_name: str = "") -> bool:
    """A ZIP (real evidence file) named by a .ufd in the same folder: record the UFD and re-root its dump folders."""
    if not _is_real(src.path, sink):
        return False
    zpath = os.path.abspath(src.path)
    folder = os.path.dirname(zpath)
    try:
        cands = [e for e in os.listdir(folder) if e.lower().endswith(".ufd")][:50]
    except OSError:
        return False
    for name in sorted(cands):
        p = os.path.join(folder, name)
        try:
            if os.path.getsize(p) > MAX_DESCRIPTOR:
                continue
            with open(p, "rb") as f:
                raw = f.read()
            if not is_ufd_head(raw):
                continue
            u = parse_ufd(raw)
        except Exception:  # noqa: BLE001
            continue
        s = ufd_summary(u)
        mine = []
        for d in s["dumps"]:
            r = resolve(folder, d["file"])
            try:
                if r and os.path.samefile(r, zpath):
                    mine.append(d)
            except OSError:
                continue
        if not mine:
            continue
        roots = []
        for d in mine:
            if (d.get("type") or "").lower() == "zipfolder" and d.get("zip_logical_path") \
                    and not _NON_FS_DUMP.search(d["key"]) and not _NON_FS_DUMP.search(d["zip_logical_path"]):
                roots.append((_norm_dir(d["zip_logical_path"]), d["key"]))
        moved = 0
        if roots:
            for ch in sink.children:
                m = ch["member"]
                for root, key in roots:
                    if root and m.startswith(root) and len(m) > len(root):
                        meta = dict(ch.get("meta") or {})
                        meta.setdefault("zip_path", m)
                        meta["ufd_dump"] = key
                        ch["meta"] = meta
                        ch["member"] = m[len(root):]
                        moved += 1
                        break
        sink.item_meta["ufd"] = {"descriptor": name, "dumps": mine, "device": s["device"],
                                 "extraction": s["extraction"], "dump_roots": [r for r, _ in roots],
                                 "members_rerooted": moved}
        sink.item_meta["ufd_extraction"] = dict(s["extraction"])
        dev = dict(s["device"])
        info = mobile_detect.detect(sink.children)
        if info:
            for k, v in dev.items():
                if k == "imei":
                    cur = info.setdefault("imei", [])
                    cur.extend(x for x in v if x not in cur)
                else:
                    info.setdefault(k, v)
        else:
            info = dev
        if info:
            info.setdefault("extraction_source", f"Cellebrite UFED extraction ({name})")
            mobile_detect.record(sink, info, "zip", f"ufd:{info.get('platform') or 'unknown'}:device",
                                 extraction=dict(s["extraction"]))
        return True
    return False


__all__ = ["expand_ufd", "parse_ufd", "parse_ufdx", "ufd_summary", "is_ufd_head", "is_ufdx_head",
           "apply_sibling_ufd", "resolve"]
