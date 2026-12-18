"""Cellebrite UFDR packages (``.ufdr``: a ZIP holding ``report.xml`` + the extracted files) - container expander.

Children:
* ``report.xml`` first (analysed by analyser/extract/parsers/ufdr into the device profile and decoded records);
* every other ZIP member under its ORIGINAL DEVICE PATH taken from report.xml ``taggedFiles/file/@path`` (matched
  through the file's "Local Path" metadata item), with the recorded modify/create/access times; members the
  report does not describe (``.ufd``/``.ufdx`` descriptors, thumbnails, ...) keep their path inside the ZIP.

Stored hashes: when the report records MD5 / SHA-256 for a file, the member's bytes are hashed while they are read
and compared (child meta ``ufdr_hash_check`` = match | mismatch | not_stored; a mismatch makes the member a problem
item, status 'corrupt'). The same check is recorded per file in ``phone_files`` at ingest finalise
(analyser/features/phone.py) against the hashes the ingest computed, and summarised on the container
(meta.ufdr). The package is only read; nothing in it is changed.
"""
from __future__ import annotations

import hashlib
import zipfile

from analyser.extract.parsers.ufdr import device_member, is_report_head, iter_report
from analyser.extract.parsers.ufdr.models import parse_time

from ..containers import ChildSink, LimitReached, Source, _dt_to_epoch, expand_zip

_TIME_KEYS = {"ModifyTime": "mtime", "CreationTime": "ctime", "AccessTime": "atime",
              "Modified": "mtime", "Created": "ctime", "Accessed": "atime"}


def _norm(p: str) -> str:
    return (p or "").replace("\\", "/").lstrip("/")


def _report_name(zf: zipfile.ZipFile) -> str | None:
    names = [i.filename for i in zf.infolist() if not i.is_dir()]
    if "report.xml" in names:
        return "report.xml"
    for n in names:
        if "/" not in n.strip("/") and n.lower().endswith(".xml"):
            try:
                with zf.open(n) as r:
                    if is_report_head(r.read(8192)):
                        return n
            except Exception:  # noqa: BLE001
                continue
    return None


def read_file_table(fh) -> dict[str, dict]:
    """report.xml taggedFiles -> {local path (lower-case, '/'): info}."""
    table: dict[str, dict] = {}
    for ev in iter_report(fh, models=False, stop_after_files=True):
        if ev[0] != "file":
            continue
        fi = ev[1]
        lp = fi.get("local_path")
        if not lp:
            continue
        times = {}
        for k, v in (fi.get("times") or {}).items():
            key = _TIME_KEYS.get(k)
            if key and key not in times:
                ts, _ = parse_time(v)
                if ts is not None:
                    times[key] = ts
        table[_norm(lp).lower()] = {"path": device_member(fi), "id": fi.get("id"), "md5": fi.get("md5"),
                                     "sha256": fi.get("sha256"), "sha1": fi.get("sha1"),
                                     "deleted": fi.get("deleted"), "fs": fi.get("fs"), "times": times,
                                     "extraction": fi.get("extraction")}
    return table


class _HashingReader:
    def __init__(self, read, want: bool):
        self._read = read
        self.md5 = hashlib.md5() if want else None
        self.sha256 = hashlib.sha256() if want else None
        self.sha1 = hashlib.sha1() if want else None

    def read(self, n: int) -> bytes:
        b = self._read(n)
        if b and self.md5 is not None:
            self.md5.update(b)
            self.sha256.update(b)
            self.sha1.update(b)
        return b


def _verify(info: dict, rd: _HashingReader) -> tuple[str, dict, str | None]:
    stored = {k: info[k] for k in ("md5", "sha1", "sha256") if info.get(k)}
    if not stored or rd.md5 is None:
        return "not_stored", stored, None
    got = {"md5": rd.md5.hexdigest(), "sha1": rd.sha1.hexdigest(), "sha256": rd.sha256.hexdigest()}
    bad = [k for k, v in stored.items() if got[k] != v.lower()]
    if bad:
        return "mismatch", stored, ("Stored hash mismatch: " + ", ".join(
            f"{k.upper()} recorded {stored[k]} computed {got[k]}" for k in bad))
    return "match", stored, None


def expand_ufdr(src: Source, sink: ChildSink):
    f = src.open()
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        f.close()
        raise
    with f, zf:
        rep = _report_name(zf)
        if rep is None:   # not a report package after all: plain ZIP expansion
            sink.item_meta["ufdr"] = {"report": None, "note": "no Cellebrite report.xml found; expanded as ZIP"}
            expand_zip(Source(path=src.path, data=src.data), sink)
            return
        summary = {"report": rep, "tagged_files": 0, "members": 0, "mapped_to_device_path": 0,
                   "kept_zip_path": 0, "deleted_files": 0,
                   "hash_check": {"match": 0, "mismatch": 0, "not_stored": 0}}
        sink.item_meta["ufdr"] = summary
        try:
            with zf.open(rep) as r:
                table = read_file_table(r)
        except Exception as e:  # noqa: BLE001 - still list every member
            table = {}
            summary["file_table_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        summary["tagged_files"] = len(table)
        if sink.passwords:
            zf.setpassword(sink.passwords[0].encode("utf-8"))
        infos = [i for i in zf.infolist() if not i.is_dir()]
        infos.sort(key=lambda i: (i.filename != rep,))   # report.xml first
        for zi in infos:
            info = table.get(_norm(zi.filename).lower()) if zi.filename != rep else None
            dev = info.get("path") if info else None
            member = dev or zi.filename
            mtime = (info or {}).get("times", {}).get("mtime") or _dt_to_epoch(zi.date_time and _zdt(zi))
            if info:
                summary["mapped_to_device_path"] += 1
                if (info.get("deleted") or "").lower() == "deleted":
                    summary["deleted_files"] += 1
            elif zi.filename != rep:
                summary["kept_zip_path"] += 1
            summary["members"] += 1
            if zi.flag_bits & 1 and not sink.passwords:
                sink.add_placeholder(member, "encrypted", "encrypted ZIP member (password required)",
                                     size=zi.file_size, mtime=mtime)
                continue
            want = bool(info and (info.get("md5") or info.get("sha256") or info.get("sha1")))
            n_before = len(sink.children)
            with zf.open(zi) as fh:
                rd = _HashingReader(fh.read, want)
                sink.add_stream(member, rd.read, mtime=mtime, comp_size=zi.compress_size, declared=zi.file_size)
            ch = sink.children[-1] if len(sink.children) > n_before else None
            if ch is None:
                continue
            if info:
                meta = {"ufdr_device_path": dev, "ufdr_local_path": zi.filename, "ufdr_file_id": info.get("id"),
                        "ufdr_deleted": info.get("deleted"), "ufdr_fs": info.get("fs")}
                t = info.get("times") or {}
                ch["ctime"], ch["atime"] = t.get("ctime"), t.get("atime")
                if ch.get("status") is None:
                    check, stored, detail = _verify(info, rd)
                    summary["hash_check"][check] += 1
                    meta["ufdr_hash_check"] = check
                    if stored:
                        meta["ufdr_stored_hashes"] = stored
                    if check == "mismatch":
                        ch["content_status"] = "corrupt"
                        ch["content_detail"] = detail
                        summary.setdefault("mismatched", [])
                        if len(summary["mismatched"]) < 200:
                            summary["mismatched"].append(dev)
                ch["meta"] = {k: v for k, v in meta.items() if v not in (None, "")}
            elif zi.filename != rep:
                ch["meta"] = {"ufdr_local_path": zi.filename, "ufdr_note": "not described in report.xml"}


def _zdt(zi):
    import datetime as _dt
    try:
        return _dt.datetime(*zi.date_time)
    except (TypeError, ValueError):
        return None


__all__ = ["expand_ufdr", "read_file_table", "LimitReached"]
