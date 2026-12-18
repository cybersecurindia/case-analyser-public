"""Cellebrite UFDR / Reader report parser (report.xml of a ``.ufdr`` package or of an extracted report folder).

* :func:`is_report_head` - recognise a report.xml from its first bytes.
* :func:`zip_is_ufdr`    - recognise a ``.ufdr`` ZIP (report.xml at the root with the Cellebrite namespace).
* :func:`run`            - analyse hook: report.xml -> device profile + one artifact per decoded record (contacts,
                           calls, SMS/MMS, instant messages, e-mails, calendar, locations, web history, bookmarks,
                           searches, cookies, installed apps, Wi-Fi networks, user accounts, notes, device events,
                           any other model as ``phone.record``) and comms rows (channels call / sms / chat / email).
* :func:`device_member`  - member path of an extracted file inside the expanded UFDR container (original device
                           path), shared by the container expander (analyser/ingest/logical/ufdr.py) and the
                           link step (analyser/features/phone.py).

The parse is streaming (analyser/extract/parsers/ufdr/stream.py); file table (taggedFiles) hashes are verified and
attachments linked to the extracted files at ingest finalise (analyser/features/phone.py), against the hashes the
ingest computed itself.
"""
from __future__ import annotations

import zipfile

from .models import CATEGORY, DEVICE_OWNER, RECOVERED_NOTE, Ctx, convert, parse_time  # noqa: F401
from .stream import NS, iter_report  # noqa: F401
from ..chats import normalise_party

PARSER = "ufdr-report"
HEAD_MARK = b"pa.cellebrite.com/report"
REPORT_NAMES = ("report.xml",)

# Device Info item names (case-insensitive) -> profile keys
_DEV_KEYS = {
    "imei": "imei", "imei1": "imei", "imei2": "imei", "imei 1": "imei", "imei 2": "imei", "meid": "meid",
    "imsi": "imsi", "iccid": "iccid", "msisdn": "phone_numbers", "phone number": "phone_numbers",
    "phone number(s)": "phone_numbers", "own number": "phone_numbers", "phone numbers": "phone_numbers",
    "last used msisdn": "phone_numbers", "model": "model", "detected phone model": "model",
    "detected model": "model", "device model": "model", "vendor": "make", "detected phone vendor": "make",
    "manufacturer": "make", "detected manufacturer": "make", "os version": "os_version", "operating system": "os",
    "os": "os", "android version": "os_version", "ios version": "os_version", "serial": "serial",
    "serial number": "serial", "android id": "android_id", "device name": "device_name", "bluetooth mac": "bt_mac",
    "wifi mac": "wifi_mac", "mac address": "wifi_mac", "time zone": "time_zone", "timezone": "time_zone",
    "advertising id": "advertising_id", "build number": "build", "unique id": "udid", "udid": "udid",
    "apple id": "accounts", "google account": "accounts", "user accounts": "accounts",
}
_LIST_KEYS = {"imei", "imsi", "iccid", "phone_numbers", "accounts", "meid"}
_EXT_KEYS = {
    "deviceinfoextractionstartdatetime": "extraction_start", "deviceinfoextractionenddatetime": "extraction_end",
    "deviceinfounitidentifier": "tool_unit", "deviceinfounitversion": "tool_version",
    "deviceinfointernalversion": "tool_internal_version", "deviceinfoselectedmanufacturer": "selected_make",
    "deviceinfoselecteddevicename": "selected_model", "deviceinfoconnectiontype": "connection_type",
    "deviceinfocreationtime": "report_created", "ufed_pa_version": "analyzer_version",
    "examinername": "examiner", "examiner name": "examiner", "examiner": "examiner",
    "deviceinfoextractiontype": "extraction_type", "projectstateextractionid": "extraction_ref",
}


def is_report_head(head: bytes) -> bool:
    h = head[:65536]
    return HEAD_MARK in h and b"<project" in h


def zip_is_ufdr(names: list[str], opener, ext: str) -> bool:
    """A ZIP with report.xml at its root that carries the Cellebrite report namespace (or a .ufdr extension)."""
    if "report.xml" not in set(names):
        return False
    if ext == "ufdr":
        return True
    if opener is None:
        return False
    try:
        with opener() as f, zipfile.ZipFile(f) as zf, zf.open("report.xml") as r:
            return is_report_head(r.read(8192))
    except Exception:  # noqa: BLE001
        return False


def device_member(fi: dict) -> str | None:
    """Member path (before clean_member_path) for an extracted file: its original device path, else None."""
    p = (fi.get("path") or "").replace("\\", "/").strip()
    if not p:
        return None
    return p


def _add(profile: dict, key: str, val):
    if val in (None, "", []):
        return
    if key in _LIST_KEYS:
        vals = val if isinstance(val, list) else [v.strip() for v in str(val).replace(";", ",").split(",")]
        lst = profile.setdefault(key, [])
        for v in vals:
            if v and v not in lst:
                lst.append(v)
    else:
        profile.setdefault(key, str(val).strip())


def _device_from_meta(profile: dict, section: str, name: str, value, attrs: dict):
    if value is None:
        return
    raw = profile.setdefault("_raw", {}).setdefault(section or "(none)", {})
    if name not in raw:
        raw[name] = value
    elif isinstance(raw[name], list):
        if value not in raw[name]:
            raw[name].append(value)
    elif raw[name] != value:
        raw[name] = [raw[name], value]
    n = name.strip().lower()
    sec = (section or "").lower()
    if n in _EXT_KEYS:
        profile.setdefault("extraction", {}).setdefault(_EXT_KEYS[n], value)
    elif sec in ("device info", "deviceinfo", "") or n in _DEV_KEYS:
        k = _DEV_KEYS.get(n)
        if k:
            _add(profile, k, value)


def run(opener, name: str, size: int, ti, opts) -> dict | None:
    """Analyse hook for report.xml. Returns None when the file is not a Cellebrite report."""
    with opener() as f:
        head = f.read(65536)
    if not is_report_head(head):
        return None
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    ctx = Ctx()
    profile: dict = {}
    case_info: dict = {}
    extractions: list = []
    project: dict = {}
    arts: list = []
    comms: list = []
    over = 0
    models_seen = 0
    files = 0
    files_deleted = 0
    chats = 0
    pending_owner = True

    def emit(m: dict, chat: dict | None = None):
        nonlocal over
        a, c = convert(m, ctx, chat)
        if not a:
            return
        if len(arts) + len(a) > limit:
            over += len(a)
            return
        base = len(arts)
        arts.extend(a)
        for x in c:
            x["artifact_index"] += base
        comms.extend(c)

    with opener() as f:
        for ev in iter_report(f):
            kind = ev[0]
            if kind == "project":
                project = {k: v for k, v in ev[1].items() if not k.startswith("{")}
            elif kind == "extraction":
                extractions.append(ev[1])
            elif kind == "case":
                if ev[2] is not None:
                    case_info[ev[1]] = ev[2]
            elif kind == "meta":
                _device_from_meta(profile, ev[1], ev[2], ev[3], ev[4])
            elif kind == "file":
                files += 1
                if (ev[1].get("deleted") or "").lower() == "deleted":
                    files_deleted += 1
            elif kind in ("model", "message"):
                if pending_owner:
                    pending_owner = False
                    for p in profile.get("phone_numbers", []):
                        ctx.owner_ids.add(normalise_party(p))
                m = ev[1]
                models_seen += 1
                if kind == "model" and m.get("type") in ("DeviceInfoEntry", "SIMData"):
                    _model_device(profile, m)
                    continue
                emit(m, ev[2] if kind == "message" else None)
            elif kind == "chat":
                chats += 1
    dev = _device_artifact(project, profile, case_info, extractions, ctx, files, files_deleted, name)
    arts.insert(0, dev)
    for c in comms:
        c["artifact_index"] += 1
    counts = dict(sorted(ctx.counts.items()))
    meta = {"parser": PARSER, "ufdr": {"report_version": project.get("reportVersion"),
                                       "project_id": project.get("id"), "project_name": project.get("name"),
                                       "model_count": project.get("ModelCount"), "models_parsed": models_seen,
                                       "artifacts": counts, "deleted_records": ctx.deleted, "chats": chats,
                                       "tagged_files": files, "tagged_files_deleted": files_deleted,
                                       "device": {k: v for k, v in dev["data"].items()
                                                  if k in ("make", "model", "imei", "phone_numbers", "os",
                                                           "os_version")}}}
    if over:
        meta["ufdr"]["artifacts_not_stored"] = over
        meta["support_level"] = "partial"
        meta["support_note"] = (f"{over} decoded records beyond the per-item limit of {limit} artifacts were not "
                                "stored; raise max_artifacts and re-process to keep all of them.")
    else:
        meta["support_level"] = "full"
    return {"artifacts": arts, "comms": comms, "meta": meta, "text": _summary_text(dev["data"], counts, ctx),
            "doc_time": dev.get("ts")}


def _model_device(profile: dict, m: dict):
    f = m.get("fields") or {}
    if m.get("type") == "DeviceInfoEntry":
        n, v = f.get("EntryName"), f.get("EntryValue")
        if n and v:
            _device_from_meta(profile, "Device Info", str(n), str(v), {})
    else:   # SIMData
        n, v = f.get("Name"), f.get("Value")
        if n and v:
            _device_from_meta(profile, "Device Info", str(n), str(v), {})


def _device_artifact(project, profile, case_info, extractions, ctx, files, files_deleted, name) -> dict:
    ext = dict(profile.get("extraction") or {})
    raw = profile.get("_raw") or {}
    st, st_basis = parse_time(ext.get("extraction_start"))
    en, _ = parse_time(ext.get("extraction_end"))
    types = [e.get("type") or e.get("name") for e in extractions if e.get("type") or e.get("name")]
    d = {k: v for k, v in profile.items() if k not in ("extraction", "_raw")}
    d.update({
        "make": d.get("make") or ext.get("selected_make"), "model": d.get("model") or ext.get("selected_model"),
        "extraction_types": types, "extractions": extractions, "extraction_start": st, "extraction_end": en,
        "extraction_start_raw": ext.get("extraction_start"), "tool": "Cellebrite UFED / Physical Analyzer",
        "tool_version": ext.get("analyzer_version") or ext.get("tool_version"), "tool_unit": ext.get("tool_unit"),
        "report_version": project.get("reportVersion"), "project_name": project.get("name"),
        "project_id": project.get("id"), "examiner": ext.get("examiner") or case_info.get("Examiner Name")
        or case_info.get("ExaminerName") or case_info.get("Examiner"), "case_information": case_info,
        "extraction_details": ext, "device_info_raw": raw.get("Device Info") or raw.get("DeviceInfo"),
        "metadata_sections": {k: v for k, v in raw.items() if k not in ("Device Info", "DeviceInfo")},
        "tagged_files": files, "tagged_files_deleted": files_deleted, "owner_identifier": ctx.owner,
        "ufdr_model": "Project", "ufdr_id": project.get("id"), "source_name": name,
    })
    d = {k: v for k, v in d.items() if v not in (None, "", [], {})}
    title = " ".join(x for x in (d.get("make"), d.get("model")) if x) or project.get("name") or "Mobile device"
    if d.get("imei"):
        title += f" · IMEI {d['imei'][0]}"
    return {"type": "phone.device", "category": CATEGORY["phone.device"], "ts": st, "title": title[:300],
            "data": {**d, **({"extraction_time_basis": st_basis.get("time_basis")} if st_basis else {})},
            "locator": f"ufdr:Project;id={project.get('id')}"}


def _summary_text(dev: dict, counts: dict, ctx) -> str:
    lines = ["Cellebrite extraction report (UFDR)"]
    for k in ("make", "model", "os", "os_version", "imei", "imsi", "iccid", "phone_numbers", "serial",
              "extraction_types", "extraction_start_raw", "tool_version", "examiner", "project_name"):
        v = dev.get(k)
        if v:
            lines.append(f"{k.replace('_', ' ')}: {', '.join(map(str, v)) if isinstance(v, list) else v}")
    lines.append("")
    lines.append("Decoded records: " + ", ".join(f"{k} {n}" for k, n in counts.items()))
    if ctx.deleted:
        lines.append(f"Deleted records recovered by the extraction tool: {ctx.deleted}")
    return "\n".join(lines)


__all__ = ["run", "is_report_head", "zip_is_ufdr", "device_member", "iter_report", "parse_time", "PARSER",
           "DEVICE_OWNER", "RECOVERED_NOTE", "NS"]
