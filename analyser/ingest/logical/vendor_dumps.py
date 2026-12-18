"""Vendor acquisition outputs that are ordinary ZIP / TAR / plist / XML files, recognised by their content.

Covered here (docs/research/vendor-mobile-formats.md, recommendation 1; docs/MOBILE.md):

* **Magnet ACQUIRE** "quick" images: a ZIP (or folder) with ``image_info.txt``, ``activity_log.txt``,
  ``adb-data.tar``, ``sdcard/`` and ``Agent Data/*.db``. ``image_info.txt`` is read as ``key: value`` lines (values
  as written) into the ONE ``device.info`` record; ``sdcard/...`` members get their device path
  (``/sdcard/...``); ``Agent Data/*.db`` members are marked as databases copied by the ACQUIRE agent (decoders and
  App Finder match them by structure anyway); ``adb-data.tar`` members get the ADB package / device path
  (adb_backup.annotate_adb_tar_children).
* **iOS keychain exports**: GrayKey ``keychain.plist``, Elcomsoft EIFT ``keychain.xml`` and keychain plists inside
  other iOS tars (Belkasoft). Each keychain item becomes an ``account.credential`` artifact (class, service,
  account, access group, server, label, times). Secret values are NOT stored unless the examiner enables the
  processing option ``include_secrets``: by default the artifact holds ``[masked]``, the SHA-256 and the length of
  the secret. The ``ingest.start`` audit entry records the option. The keychain file itself is not text-indexed
  (its kind is a container kind), so the secrets do not reach the full-text index either.
* Tool hints for full-file-system dumps whose container does not name the tool: GrayKey (``files_full.zip``, with
  ``keychain.plist`` / ``passwords.txt`` / ``mem.zip`` beside it), Elcomsoft EIFT (``data.tar`` / ``system.tar``
  with ``keychain.xml`` beside it). These are labelled "inferred from the output file names".
* GrayKey ``mem.zip``: flagged as a process-memory extraction (volatile data, not the file system).

Nothing here has been checked against real vendor samples (none were available): the layouts come from public vendor
blogs and community write-ups and are marked as such in docs/validation/vendor-formats.md.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import os
import plistlib
import re

from . import mobile_detect

MAX_KEYCHAIN = 256 * 1024 * 1024
MAX_ENTRIES = 200_000
_KC_NAME = re.compile(r"(^|[/\\])[^/\\]*keychain[^/\\]*\.(plist|xml)$", re.I)
KC_CLASSES = {"genp": "Generic password", "inet": "Internet password", "cert": "Certificate", "keys": "Key",
              "idnt": "Identity"}
_KC_ATTRS = {"acct": "account", "svce": "service", "agrp": "access_group", "srvr": "server", "ptcl": "protocol",
             "port": "port", "path": "path", "labl": "label", "desc": "description", "icmt": "comment",
             "cdat": "created", "mdat": "modified", "pdmn": "accessibility", "sync": "synchronizable",
             "sdmn": "security_domain", "atyp": "auth_type", "gena": "generic_attribute", "crtr": "creator",
             "type": "item_type", "class": "class",
             # spelled-out names some exporters use
             "account": "account", "service": "service", "accessgroup": "access_group", "access_group": "access_group",
             "server": "server", "label": "label", "created": "created", "modified": "modified"}
_SECRET_KEYS = ("v_data", "v_Data", "data", "password", "secret", "value", "v_pk")
SECRET_MASK = "[masked]"


# ================================================================================================ keychain
def is_keychain_name(name: str) -> bool:
    return bool(_KC_NAME.search(name or ""))


def _entries_from_obj(obj) -> list[tuple[str, dict]] | None:
    """plist object -> [(class, item dict)] when it looks like a keychain export, else None."""
    out: list[tuple[str, dict]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            cls = str(k)
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v[:50]):
                if cls.lower() in KC_CLASSES or any(_looks_item(x) for x in v[:50]):
                    out += [(cls.lower() if cls.lower() in KC_CLASSES else cls, x) for x in v]
        if not out and _looks_item(obj):
            out.append((str(obj.get("class") or "item"), obj))
    elif isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj[:50]):
        if any(_looks_item(x) for x in obj[:50]):
            out = [(str(x.get("class") or "item"), x) for x in obj]
    return out or None


def _looks_item(d: dict) -> bool:
    keys = {str(k).lower() for k in d}
    return len(keys & {"acct", "svce", "agrp", "srvr", "labl"}) >= 2 or ("agrp" in keys and "v_data" in keys)


def _xml_entries(data: bytes) -> list[tuple[str, dict]] | None:
    """Generic XML keychain export: every element whose children / attributes carry keychain attribute names."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    out: list[tuple[str, dict]] = []
    for el in root.iter():
        d: dict = {}
        for k, v in el.attrib.items():
            d[k.rsplit("}", 1)[-1]] = v
        for ch in list(el):
            if len(ch):
                continue
            d.setdefault(ch.tag.rsplit("}", 1)[-1], (ch.text or "").strip())
        if d and _looks_item(d):
            cls = el.tag.rsplit("}", 1)[-1]
            parent_cls = d.get("class") or cls
            out.append((str(parent_cls).lower() if str(parent_cls).lower() in KC_CLASSES else str(parent_cls), d))
        if len(out) >= MAX_ENTRIES:
            break
    return out or None


def parse_keychain(data: bytes) -> tuple[str, list[tuple[str, dict]]] | None:
    """(format, [(class, raw item)]) of a keychain export (plist binary / XML plist / generic XML), else None."""
    if data.startswith(b"bplist") or b"<plist" in data[:4096] or b"<!DOCTYPE plist" in data[:4096]:
        try:
            obj = plistlib.loads(data)
        except Exception:  # noqa: BLE001
            obj = None
        if obj is not None:
            ents = _entries_from_obj(obj)
            return ("plist", ents) if ents else None
    if data.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
        ents = _xml_entries(data)
        if ents:
            return "xml", ents
    return None


def _time(v) -> float | None:
    if isinstance(v, _dt.datetime):
        return mobile_detect.epoch(v)
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    if isinstance(v, str) and v.strip():
        s = v.strip().replace("Z", "+00:00")
        for cand in (s, s.replace(" ", "T", 1)):
            try:
                d = _dt.datetime.fromisoformat(cand)
                if d.tzinfo is None:
                    d = d.replace(tzinfo=_dt.timezone.utc)
                return d.timestamp()
            except ValueError:
                continue
    return None


def _txt(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, bytes):
        try:
            s = v.decode("utf-8")
            return s if s.isprintable() else v.hex()
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (_dt.datetime,)):
        return mobile_detect.iso(mobile_detect.epoch(v))
    return str(v)[:2000]


def _secret_bytes(v) -> bytes | None:
    if v is None or v == "":
        return None
    if isinstance(v, bytes):
        return v
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"[A-Za-z0-9+/=\s]{8,}", s) and len(s.replace("\n", "")) % 4 == 0:
            try:
                return base64.b64decode(s, validate=False)
            except Exception:  # noqa: BLE001
                pass
        return s.encode("utf-8")
    return str(v).encode("utf-8")


def credential_record(cls: str, raw: dict, include_secrets: bool) -> dict:
    """Normalised fields of one keychain item; the secret masked unless include_secrets."""
    d: dict = {"keychain_class": cls, "keychain_class_label": KC_CLASSES.get(cls, cls)}
    other: dict = {}
    secret = None
    for k, v in raw.items():
        lk = str(k)
        if lk in _SECRET_KEYS or lk.lower() in {s.lower() for s in _SECRET_KEYS}:
            secret = _secret_bytes(v) if secret is None else secret
            continue
        name = _KC_ATTRS.get(lk) or _KC_ATTRS.get(lk.lower())
        if name:
            if name in ("created", "modified"):
                d[name] = mobile_detect.iso(_time(v)) or _txt(v)
                d[name + "_ts"] = _time(v)
            else:
                d.setdefault(name, _txt(v))
        elif len(other) < 40:
            other[lk] = _txt(v)
    if other:
        d["other_attributes"] = other
    if secret is not None:
        d["secret_present"] = True
        d["secret_sha256"] = hashlib.sha256(secret).hexdigest()
        d["secret_length"] = len(secret)
        if include_secrets:
            try:
                s = secret.decode("utf-8")
                d["secret"] = s if s.isprintable() else secret.hex()
                d["secret_encoding"] = "utf-8" if s.isprintable() else "hex"
            except UnicodeDecodeError:
                d["secret"] = secret.hex()
                d["secret_encoding"] = "hex"
        else:
            d["secret"] = SECRET_MASK
    else:
        d["secret_present"] = False
    return {k: v for k, v in d.items() if v not in (None, "", {}, [])}


def keychain_artifacts(fmt: str, ents: list, include_secrets: bool, source: str) -> list[dict]:
    from analyser.extract.parsers import art
    out = []
    for i, (cls, raw) in enumerate(ents[:MAX_ENTRIES]):
        d = credential_record(cls, raw, include_secrets)
        d["source_format"] = source
        who = d.get("service") or d.get("server") or d.get("label") or d.get("access_group") or "item"
        title = f"Keychain {d['keychain_class_label'].lower()}: {who}"
        if d.get("account"):
            title += f" · {d['account']}"
        ts = d.pop("modified_ts", None) or d.pop("created_ts", None)
        d.pop("created_ts", None)
        d.pop("modified_ts", None)
        a = art("account.credential", ts, title, d, f"keychain:{cls}:{i}")
        a["category"] = "Data File"
        out.append(a)
    return out


def expand_keychain(src, sink, outer_name: str = ""):
    """Container expander for a keychain export: no children, ``account.credential`` artifacts."""
    with src.open() as f:
        data = f.read(MAX_KEYCHAIN + 1)
    if len(data) > MAX_KEYCHAIN:
        sink.set_status("limit", f"keychain export larger than {MAX_KEYCHAIN} bytes: not parsed")
        return
    r = parse_keychain(data)
    base = os.path.basename((outer_name or "").replace("\\", "/"))
    if r is None:
        sink.item_meta["keychain"] = {"note": "named like a keychain export but no keychain items were found"}
        return
    fmt, ents = r
    inc = bool(sink.opts.get("include_secrets"))
    low = base.lower()
    source = ("GrayKey keychain.plist (inferred from the file name)" if low == "keychain.plist" else
              "Elcomsoft EIFT keychain.xml (inferred from the file name)" if low == "keychain.xml" else
              f"keychain export ({fmt})")
    arts = keychain_artifacts(fmt, ents, inc, source)
    classes: dict[str, int] = {}
    for cls, _ in ents:
        classes[cls] = classes.get(cls, 0) + 1
    sink.item_meta["keychain"] = {
        "format": fmt, "entries": len(ents), "artifacts": len(arts), "classes": classes, "source": source,
        "secrets": ("INCLUDED in artifacts (processing option include_secrets; recorded in the ingest.start audit "
                    "entry)" if inc else "masked: only SHA-256 and length stored (enable include_secrets to store "
                    "them)"),
        "text_indexed": False}
    sink.artifacts.extend(arts)


def keychain_sniff(head: bytes, name: str, opener) -> bool:
    """True for a keychain export (name hint + content check). Cheap: only files named *keychain*.plist/.xml."""
    if not is_keychain_name(name):
        return False
    data = head
    if opener is not None:
        try:
            with opener() as f:
                data = f.read(64 * 1024 * 1024)
        except Exception:  # noqa: BLE001
            data = head
    try:
        return parse_keychain(data) is not None
    except Exception:  # noqa: BLE001
        return False


# ================================================================================================ Magnet ACQUIRE
_INFO_MAP = (
    ("make", ("manufacturer", "make", "device manufacturer")),
    ("model", ("model", "device model", "product model")),
    ("device_name", ("device name", "name")),
    ("serial", ("serial", "serial number", "serial no", "device serial")),
    ("imei", ("imei", "imei 1", "imei1")),
    ("os_version", ("android version", "ios version", "os version", "operating system version")),
    ("os", ("operating system", "os", "platform")),
    ("build", ("build", "build number", "build id")),
    ("phone_numbers", ("phone number", "msisdn")),
    ("acquisition_start", ("start time", "acquisition start", "acquisition started", "started", "start")),
    ("acquisition_end", ("end time", "acquisition end", "acquisition finished", "finished", "end")),
    ("image_type", ("image type", "acquisition type", "extraction type", "type")),
    ("tool_version", ("acquire version", "magnet acquire version", "version")),
    ("examiner", ("examiner", "examiner name")),
    ("md5", ("md5", "md5 hash", "image md5")),
    ("sha1", ("sha1", "sha-1", "sha1 hash", "image sha1")),
    ("sha256", ("sha256", "sha-256", "sha256 hash", "image sha256")),
)


def parse_image_info(text: str) -> dict:
    """``image_info.txt`` -> {'raw': {key: value as written}, mapped fields}. Layout unverified (no sample)."""
    raw: dict[str, str] = {}
    for ln in text.splitlines():
        m = re.match(r"^\s*([^:=\t]{1,60}?)\s*[:=\t]\s*(.+?)\s*$", ln)
        if m and len(raw) < 200:
            raw.setdefault(m.group(1).strip(), m.group(2)[:500])
    low = {k.lower(): v for k, v in raw.items()}
    out: dict = {"raw": raw}
    for field, keys in _INFO_MAP:
        for k in keys:
            if low.get(k):
                v = low[k]
                out[field] = [v] if field in ("imei", "phone_numbers") else v
                break
    return out


def _base(member: str) -> str:
    return member.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _acquire_root(children: list[dict]) -> tuple[str, dict] | None:
    for ch in children:
        m = (ch.get("member") or "").replace("\\", "/")
        if _base(m).lower() == "image_info.txt" and m.count("/") <= 2:
            return m[: len(m) - len("image_info.txt")], ch
    return None


_AGENT_DB = {"mmssms.db": "com.android.providers.telephony", "telephony.db": "com.android.providers.telephony",
             "contacts2.db": "com.android.providers.contacts", "calllog.db": "com.android.providers.contacts",
             "calendar.db": "com.android.providers.calendar"}


def magnet_acquire(kind: str, sink, outer_name: str) -> bool:
    """Recognise a Magnet ACQUIRE quick image among the expanded children; annotate and record the device."""
    hit = _acquire_root(sink.children)
    if hit is None:
        return False
    root, info_ch = hit
    rl = root.lower()
    names = [(c.get("member") or "").replace("\\", "/") for c in sink.children]
    lows = [n.lower() for n in names]
    has_adb = any(n == rl + "adb-data.tar" for n in lows)
    has_agent = any(n.startswith(rl + "agent data/") for n in lows)
    has_sd = any(n.startswith(rl + "sdcard/") for n in lows)
    has_log = any(n == rl + "activity_log.txt" for n in lows)
    text = (mobile_detect.child_bytes(info_ch, 1024 * 1024) or b"").decode("utf-8", "replace")
    mentions = "acquire" in text.lower() or "magnet" in text.lower()
    if not (mentions or has_adb or has_agent or (has_sd and has_log)):
        return False
    info = parse_image_info(text)
    n_sd = n_agent = 0
    for c, n, lo in zip(sink.children, names, lows):
        if lo.startswith(rl + "sdcard/"):
            cm = dict(c.get("meta") or {})
            cm["android_device_path"] = "/" + n[len(root):]
            c["meta"] = cm
            n_sd += 1
        elif lo.startswith(rl + "agent data/") and not c.get("is_dir"):
            cm = dict(c.get("meta") or {})
            cm["acquire_agent_copy"] = True
            cm["acquire_note"] = ("Database copied by the Magnet ACQUIRE agent (content-provider export); not the "
                                  "on-device file itself")
            pkg = _AGENT_DB.get(_base(lo))
            if pkg:
                cm["android_package"] = pkg
                cm["android_device_path_inferred"] = f"/data/data/{pkg}/databases/{_base(n)}"
            c["meta"] = cm
            n_agent += 1
    det = mobile_detect.detect(sink.children) or {}
    plat = det.get("platform") or ("ios" if re.search(r"\b(ios|iphone|ipad)\b", text, re.I) and not
                                    (has_adb or has_agent) else "android")
    dev = {k: v for k, v in info.items() if k in ("make", "model", "device_name", "serial", "imei", "os_version",
                                                   "os", "build", "phone_numbers")}
    for k, v in det.items():
        if k not in ("value_sources", "signals"):
            dev.setdefault(k, v)   # values the image_info.txt does not give, from the dump's own files
    dev["platform"] = plat
    dev.setdefault("os", "Android" if plat == "android" else "iOS")
    srcs = dict(det.get("value_sources") or {})
    for k in dev:
        if k in info and k not in srcs:
            srcs[k] = root + "image_info.txt"
    dev["value_sources"] = srcs
    ext = {"tool": "Magnet ACQUIRE" + (f" {info['tool_version']}" if info.get("tool_version") else ""),
           "extraction_type": info.get("image_type") or "Quick image (Magnet ACQUIRE)",
           "acquisition_start_as_written": info.get("acquisition_start"),
           "acquisition_end_as_written": info.get("acquisition_end"),
           "image_hashes_as_written": {h: info[h] for h in ("md5", "sha1", "sha256") if info.get(h)} or None,
           "extraction_source": "Magnet ACQUIRE output (recognised by image_info.txt)"}
    mobile_detect.record(sink, dev, "magnet_acquire", f"acquire:{plat}:device", extraction=ext)
    sink.item_meta["magnet_acquire"] = {"root": root or "/", "image_info": info.get("raw"),
                                        "adb_data_tar": has_adb, "agent_dbs": n_agent, "sdcard_members": n_sd,
                                        "activity_log": has_log,
                                        "note": "image_info.txt values are copied as written; layout unverified"}
    return True


# ================================================================================================ hooks
def _siblings(src) -> set[str]:
    p = getattr(src, "path", None)
    if not p:
        return set()
    try:
        return {n.lower() for n in os.listdir(os.path.dirname(os.path.abspath(p)))}
    except OSError:
        return set()


def before_detect(kind: str, src, sink, outer_name: str) -> None:
    """Called by containers._mobile_after before mobile_detect (never raises)."""
    try:
        if kind in ("zip", "tar"):
            magnet_acquire(kind, sink, outer_name)
        if kind == "tar":
            base = os.path.basename((outer_name or "").replace("\\", "/")).lower()
            from .adb_backup import annotate_adb_tar_children
            n = annotate_adb_tar_children(sink)
            if n and base == "adb-data.tar":
                sink.item_meta["adb_tar"]["source"] = "Magnet ACQUIRE adb-data.tar (ADB backup payload)"
    except Exception as e:  # noqa: BLE001
        sink.item_meta["vendor_detect_error"] = f"{type(e).__name__}: {str(e)[:200]}"


def _tool_hint(sink, tool: str) -> None:
    md = sink.item_meta.get("mobile_device")
    if not isinstance(md, dict) or md.get("tool"):
        return
    md["tool"] = tool
    for a in getattr(sink, "artifacts", None) or []:
        if a.get("type") == "device.info":
            a.get("data", {}).setdefault("tool", tool)


def after_detect(kind: str, src, sink, outer_name: str) -> None:
    """Called by containers._mobile_after after mobile_detect (never raises)."""
    try:
        base = os.path.basename((outer_name or "").replace("\\", "/")).lower()
        sib = _siblings(src)
        if kind == "zip" and base == "mem.zip" and ({"files_full.zip", "keychain.plist"} & sib or not sib):
            sink.item_meta["graykey"] = {"part": "memory",
                                         "note": "GrayKey mem.zip (inferred from the file name): process memory "
                                                 "captured from the unlocked/AFU device. Volatile data, not the "
                                                 "file system; examine with memory tools, do not treat as files "
                                                 "on the device."}
        if kind == "zip" and base.startswith("files_full") and base.endswith(".zip"):
            _tool_hint(sink, "GrayKey (inferred from the output file name files_full.zip; not recorded in the "
                             "container)")
            sink.item_meta.setdefault("graykey", {"part": "full file system"})
        if kind == "tar" and base in ("data.tar", "system.tar") and "keychain.xml" in sib:
            _tool_hint(sink, "Elcomsoft iOS Forensic Toolkit (inferred from data.tar/system.tar with keychain.xml "
                             "beside it; not recorded in the container)")
            sink.item_meta["eift"] = {"part": "user data" if base == "data.tar" else "system",
                                      "pair": sorted(n for n in ("data.tar", "system.tar") if n in sib)}
        if kind in ("zip", "tar"):
            kc = [c.get("member") for c in sink.children if is_keychain_name(c.get("member") or "")]
            if kc:
                sink.item_meta["keychain_members"] = kc[:50]
    except Exception as e:  # noqa: BLE001
        sink.item_meta["vendor_detect_error"] = f"{type(e).__name__}: {str(e)[:200]}"


__all__ = ["parse_keychain", "credential_record", "keychain_artifacts", "expand_keychain", "keychain_sniff",
           "is_keychain_name", "parse_image_info", "magnet_acquire", "before_detect", "after_detect", "SECRET_MASK"]
