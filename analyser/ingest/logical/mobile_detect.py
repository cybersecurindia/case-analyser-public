"""Mobile full-file-system dumps: platform detection and the ONE device-info record of a container.

Zip / tar dumps of a phone's file system (GrayKey, Elcomsoft iOS Forensic Toolkit, Magnet / UFED "FileDump" zips,
``adb``/TWRP tars, CLBX, ...) already expand as ordinary containers; this module looks at the expanded members and,
when they are a phone file system, records

* ``meta.mobile_device`` on the container item (evidence metadata: platform, OS version, model, serial / IMEI where
  the dump holds them, which member each value came from, the file-system root inside the container), and
* ONE ``device.info`` artifact (``sink.artifacts``; see "Plumbing" below) - the record the Devices page
  (analyser/features/devices.py) shows as the device card.

Signals (structure first, a path is only a hint where the file has no own signature):

  Android  ``build.prop`` (``ro.product.*`` / ``ro.build.*`` keys; /system, /system/system, /vendor, /product),
           ``data/system/packages.xml`` (text XML or Android 12+ binary ABX: package count),
           ``data/property/persistent_properties`` (time zone), ``data/data/<pkg>`` / ``data/user/0/<pkg>`` trees.
  iOS      ``System/Library/CoreServices/SystemVersion.plist`` or ``installd/.../LastBuildInfo.plist``
           (ProductName iPhone OS / iOS / iPadOS, ProductVersion, ProductBuildVersion),
           ``root/Library/Lockdown/data_ark.plist`` (-DeviceName), ``wireless/Library/Preferences/
           com.apple.commcenter*.plist`` (imei / meid / ReportedPhoneNumber / LastKnownICCID),
           ``private/var/mobile`` trees.

A device record needs a strong signal (a parsed build.prop / SystemVersion.plist naming a phone OS) together with the
user-data tree or a medium signal, or a medium signal (packages.xml, data_ark / commcenter plist) together with the
tree - so ROM / OTA zips (build.prop without /data) and Macs (SystemVersion.plist 'macOS') are not phones.

Plumbing: container expanders cannot return artifacts through the worker yet. ``ChildSink.artifacts`` collects them;
analyser/ingest/worker.py must copy ``sink.artifacts`` into ``res["an"]["artifacts"]`` (see docs/MOBILE.md).
"""
from __future__ import annotations

import plistlib
import re
import time

MAX_READ = 4 * 1024 * 1024       # marker files are small; never read more than this from one member

# (field, build.prop keys in order of preference)
_PROP_FIELDS = (
    ("make", ("ro.product.manufacturer", "ro.product.system.manufacturer", "ro.product.vendor.manufacturer",
              "ro.product.odm.manufacturer")),
    ("brand", ("ro.product.brand", "ro.product.system.brand", "ro.product.vendor.brand")),
    ("model", ("ro.product.model", "ro.product.vendor.model", "ro.product.odm.model", "ro.product.system.model")),
    ("device", ("ro.product.device", "ro.product.vendor.device", "ro.product.system.device", "ro.build.product")),
    ("product_name", ("ro.product.name", "ro.product.vendor.name", "ro.product.system.name")),
    ("os_version", ("ro.build.version.release", "ro.system.build.version.release",
                    "ro.vendor.build.version.release", "ro.build.version.release_or_codename")),
    ("sdk", ("ro.build.version.sdk", "ro.system.build.version.sdk", "ro.vendor.build.version.sdk")),
    ("build", ("ro.build.display.id", "ro.build.id", "ro.system.build.id", "ro.vendor.build.id")),
    ("build_fingerprint", ("ro.build.fingerprint", "ro.system.build.fingerprint", "ro.vendor.build.fingerprint",
                           "ro.bootimage.build.fingerprint")),
    ("security_patch", ("ro.build.version.security_patch", "ro.vendor.build.security_patch")),
    ("serial", ("ro.serialno", "ro.boot.serialno")),
    ("build_date", ("ro.build.date", "ro.system.build.date")),
    ("time_zone", ("persist.sys.timezone",)),
    ("locale", ("ro.product.locale", "persist.sys.locale")),
)
_PROP_PREF = ("system/build.prop", "system/system/build.prop", "vendor/build.prop", "product/build.prop",
              "odm/build.prop", "build.prop")
_ANDROID_TREE = re.compile(r"(^|/)data/(data|user/\d+|user_de/\d+)/[^/]+/")
_IOS_TREE = re.compile(r"(^|/)(private/)?var/mobile/")
_IMEI = re.compile(r"^\d{14,16}$")


# ------------------------------------------------------------------------------------------------ small readers
def child_bytes(ch: dict, limit: int = MAX_READ) -> bytes | None:
    """Content of a ChildSink child (inline or spilled to a temp file), at most ``limit`` bytes."""
    if ch.get("status") is not None:
        return None
    if ch.get("data") is not None:
        return bytes(ch["data"][:limit])
    if ch.get("tmp"):
        try:
            with open(ch["tmp"], "rb") as f:
                return f.read(limit)
        except OSError:
            return None
    return None


def load_plist(data: bytes | None):
    if not data:
        return None
    try:
        return plistlib.loads(data)
    except Exception:  # noqa: BLE001 - damaged / not a plist
        return None


def parse_build_prop(data: bytes) -> dict[str, str]:
    props: dict[str, str] = {}
    for raw in data.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        if k and k not in props:
            props[k] = v.strip()
    return props


def android_fields(props: dict[str, str]) -> dict:
    out: dict = {}
    for field, keys in _PROP_FIELDS:
        for k in keys:
            v = props.get(k)
            if v:
                out[field] = v
                break
    return out


def _persistent_tz(data: bytes) -> str | None:
    """persist.sys.timezone from data/property/persistent_properties (protobuf: name field 1, value field 2)."""
    i = data.find(b"persist.sys.timezone")
    if i < 0:
        return None
    j = i + len(b"persist.sys.timezone")
    if j + 2 <= len(data) and data[j] == 0x12:
        n = data[j + 1]
        v = data[j + 2:j + 2 + n]
        try:
            return v.decode("utf-8") or None
        except UnicodeDecodeError:
            return None
    return None


def count_packages(data: bytes) -> int | None:
    """Number of installed packages in packages.xml (text XML or Android 12+ ABX binary XML)."""
    if data.startswith(b"ABX\x00"):
        # ABX: tag names are interned strings; every <package> start tag repeats a back-reference, so count the
        # 'name' attribute values that look like package ids right after the interned 'package' tag is impossible
        # without a full ABX reader - count package-id shaped strings that follow the codePath attribute instead.
        return len(set(re.findall(rb"/data/app/(?:[^/\x00]+/)?([A-Za-z][\w]*(?:\.[\w]+)+)-", data))) or None
    txt = data.decode("utf-8", "replace")
    n = len(re.findall(r"<package\s[^>]*\bname=\"", txt))
    return n or None


def ios_os_fields(pl: dict) -> dict:
    out = {}
    name = pl.get("ProductName")
    if name:
        out["os"] = str(name)
    if pl.get("ProductVersion"):
        out["os_version"] = str(pl["ProductVersion"])
    if pl.get("ProductBuildVersion"):
        out["build"] = str(pl["ProductBuildVersion"])
    return out


def _is_ios_name(name: str | None) -> bool:
    n = (name or "").lower()
    return any(x in n for x in ("iphone", "ios", "ipados", "ipod", "watch os", "watchos"))


def commcenter_fields(pl: dict) -> dict:
    out: dict = {}
    imeis: list[str] = []
    for k in ("imei", "imeis", "IMEI", "kImei"):
        v = pl.get(k)
        for x in (v if isinstance(v, (list, tuple)) else [v]):
            if isinstance(x, (str, int)) and _IMEI.match(str(x).strip()) and str(x).strip() not in imeis:
                imeis.append(str(x).strip())
    if imeis:
        out["imei"] = imeis
    if pl.get("meid"):
        out["meid"] = str(pl["meid"])
    num = pl.get("ReportedPhoneNumber") or pl.get("PhoneNumber")
    if num:
        out["phone_numbers"] = [str(num)]
    icc = pl.get("LastKnownICCID") or pl.get("CDMANetworkPhoneNumberICCID")
    if icc:
        out["iccid"] = [str(icc)]
    return out


# ------------------------------------------------------------------------------------------------ detection
def _suffix_match(low: str, suffix: str) -> str | None:
    """Prefix (file-system root inside the container) when ``low`` ends with ``suffix`` at a path boundary."""
    if low == suffix:
        return ""
    if low.endswith("/" + suffix):
        return low[: -len(suffix)]
    return None


_MARKERS = (("packages", "data/system/packages.xml"),
            ("persist", "data/property/persistent_properties"),
            ("sysver", "system/library/coreservices/systemversion.plist"),
            ("lastbuild", "installd/library/mobileinstallation/lastbuildinfo.plist"),
            ("data_ark", "root/library/lockdown/data_ark.plist"),
            ("commcenter_ds", "wireless/library/preferences/com.apple.commcenter.device_specific_nobackup.plist"),
            ("commcenter", "wireless/library/preferences/com.apple.commcenter.plist"))


def is_marker(name: str) -> bool:
    low = name.lower()
    if low.endswith("build.prop"):
        return any(_suffix_match(low, suf) is not None for suf in _PROP_PREF)
    return any(_suffix_match(low, suf) is not None for _, suf in _MARKERS)


def pseudo_children(names, read, rename=None, limit: int = 64) -> list[dict]:
    """Detection input straight from a container's member list (used when the expansion stopped at a limit
    before the marker files were reached): marker files are read with ``read(name)``; a few tree members are
    listed (names only). ``rename(name)`` maps a member name to the path the children use (CLBX device paths)."""
    out: list[dict] = []
    tree = 0
    n_mark = 0
    for n in names:
        low = n.lower()
        if tree < 50 and (_ANDROID_TREE.search(low) or _IOS_TREE.search(low)):
            out.append({"member": rename(n) if rename else n, "is_dir": True})
            tree += 1
        if n_mark < limit and is_marker(n):
            try:
                data = read(n)
            except Exception:  # noqa: BLE001
                data = None
            if data is not None:
                out.append({"member": rename(n) if rename else n, "data": data[:MAX_READ], "status": None})
                n_mark += 1
    return out


def detect(children: list[dict]) -> dict | None:
    """Platform + device fields of a phone file system expanded into ``children`` (ChildSink children), or None."""
    android_tree = ios_tree = 0
    props_by_rank: dict[int, tuple[str, dict]] = {}
    found: dict[str, dict] = {}
    for ch in children:
        m = ch.get("member") or ""
        low = m.lower()
        if _ANDROID_TREE.search(low):
            android_tree += 1
        if _IOS_TREE.search(low):
            ios_tree += 1
        if ch.get("is_dir"):
            continue
        if low.endswith("build.prop"):
            for rank, suf in enumerate(_PROP_PREF):
                if _suffix_match(low, suf) is not None:
                    if rank not in props_by_rank:
                        props_by_rank[rank] = (m, ch)
                    break
            continue
        for key, suf in _MARKERS:
            if key not in found and _suffix_match(low, suf) is not None:
                found[key] = {"member": m, "ch": ch, "root": _suffix_match(low, suf)}
                break

    info: dict = {}
    sources: dict[str, str] = {}

    def put(fields: dict, member: str):
        for k, v in fields.items():
            if v in (None, "", [], {}):
                continue
            if k in ("imei", "phone_numbers", "iccid"):
                cur = info.setdefault(k, [])
                for x in v:
                    if x not in cur:
                        cur.append(x)
                sources.setdefault(k, member)
            elif k not in info:
                info[k] = v
                sources[k] = member

    # ---------------- Android
    android_strong = False
    root = None
    for rank in sorted(props_by_rank):
        member, ch = props_by_rank[rank]
        data = child_bytes(ch)
        if not data:
            continue
        f = android_fields(parse_build_prop(data))
        if f.get("os_version") or f.get("build_fingerprint") or f.get("model"):
            android_strong = True
            put(f, member)
            if root is None:
                low = member.lower()
                for suf in _PROP_PREF:
                    r = _suffix_match(low, suf)
                    if r is not None:
                        root = member[:len(r)]
                        break
    android_medium = False
    if "packages" in found:
        n = count_packages(child_bytes(found["packages"]["ch"]) or b"")
        if n:
            android_medium = True
            info["installed_packages"] = n
            sources["installed_packages"] = found["packages"]["member"]
            if root is None:
                root = found["packages"]["member"][:len(found["packages"]["root"])]
    if "persist" in found:
        tz = _persistent_tz(child_bytes(found["persist"]["ch"]) or b"")
        if tz:
            put({"time_zone": tz}, found["persist"]["member"])
    # a build.prop alone is also in ROM / OTA zips: a device dump also has its data partition
    is_android = (android_strong and (android_tree > 0 or android_medium)) or (android_medium and android_tree > 0)

    # ---------------- iOS
    ios_strong = False
    ios_medium = False
    if not is_android:
        info.clear()
        sources.clear()
        root = None
        for key in ("sysver", "lastbuild"):
            if key in found:
                pl = load_plist(child_bytes(found[key]["ch"]))
                if isinstance(pl, dict) and _is_ios_name(pl.get("ProductName")):
                    ios_strong = True
                    put(ios_os_fields(pl), found[key]["member"])
                    if root is None and key == "sysver":
                        root = found[key]["member"][:len(found[key]["root"])]
        if "data_ark" in found:
            pl = load_plist(child_bytes(found["data_ark"]["ch"]))
            if isinstance(pl, dict):
                ios_medium = True
                put({"device_name": pl.get("-DeviceName"), "time_zone": pl.get("-TimeZone"),
                     "locale": pl.get("com.apple.international-Locale")}, found["data_ark"]["member"])
        for key in ("commcenter_ds", "commcenter"):
            if key in found:
                pl = load_plist(child_bytes(found[key]["ch"]))
                if isinstance(pl, dict):
                    f = commcenter_fields(pl)
                    if f:
                        ios_medium = True
                        put(f, found[key]["member"])
        if root is None and ios_tree:
            for ch in children:
                mm = _IOS_TREE.search((ch.get("member") or "").lower())
                if mm:
                    root = (ch["member"])[:mm.start() + len(mm.group(1))]
                    break
    is_ios = not is_android and ((ios_strong and (ios_tree > 0 or ios_medium)) or (ios_medium and ios_tree > 0))
    if not (is_android or is_ios):
        return None
    if is_android:
        info.setdefault("os", "Android")
        info["platform"] = "android"
        if "make" not in info and info.get("brand"):
            info["make"] = info["brand"]
    else:
        info["platform"] = "ios"
        info.setdefault("make", "Apple")
    info["fs_root"] = root or "/"   # prefix of the device root inside the container
    info["value_sources"] = sources
    info["signals"] = {"android_tree_members": android_tree, "ios_tree_members": ios_tree}
    return info


# ------------------------------------------------------------------------------------------------ device record
_DEVICE_ORDER = ("platform", "make", "model", "device_name", "os", "os_version", "build", "serial", "imei",
                 "phone_numbers", "iccid")


def device_artifact(info: dict, container: str, locator: str, extraction: dict | None = None) -> dict:
    """ONE ``device.info`` artifact (analyser/features/devices.py reads these field names)."""
    from analyser.extract.parsers import art
    d = {k: v for k, v in info.items() if v not in (None, "", [], {})}
    for k, v in (extraction or {}).items():
        if v not in (None, "", [], {}) and k not in d:
            d[k] = v
    d["container"] = container
    ts = d.get("extraction_start") if isinstance(d.get("extraction_start"), (int, float)) else None
    bits = [x for x in (d.get("make"), d.get("model") or d.get("product_type")) if x]
    plat = {"ios": "iOS", "android": "Android"}.get(d.get("platform"), "Mobile")
    title = " ".join(str(b) for b in bits) or d.get("device_name") or f"{plat} device"
    if d.get("os_version"):
        title += f" · {d.get('os') or d.get('platform') or ''} {d['os_version']}".replace("  ", " ")
    if d.get("imei"):
        title += f" · IMEI {d['imei'][0] if isinstance(d['imei'], list) else d['imei']}"
    a = art("device.info", ts, title, d, locator)
    a["category"] = "Data File"
    return a


def record(sink, info: dict, container: str, locator: str, extraction: dict | None = None) -> None:
    """Store the device fields on the container item (meta.mobile_device) and queue the device.info artifact."""
    meta = {k: v for k, v in info.items() if v not in (None, "", [], {})}
    for k, v in (extraction or {}).items():
        if v not in (None, "", [], {}):
            meta.setdefault(k, v)
    meta["container"] = container
    sink.item_meta["mobile_device"] = meta
    arts = getattr(sink, "artifacts", None)
    if arts is None:
        try:
            sink.artifacts = arts = []
        except AttributeError:
            return
    # ONE device record per container
    arts[:] = [a for a in arts if a.get("type") != "device.info"]
    arts.append(device_artifact(info, container, locator, extraction))


# ------------------------------------------------------------------------------------------------ hook
def after_expand(kind: str, src, sink, outer_name: str) -> None:
    """Called by containers.expand() after a zip / tar expansion. Never raises."""
    try:
        if kind == "zip":
            from .ufd import apply_sibling_ufd
            apply_sibling_ufd(src, sink, outer_name)
        if "mobile_device" in sink.item_meta:
            return
        kids = sink.children
        if sink.status == "limit" and src is not None:
            kids = kids + _pseudo_from_archive(kind, src)
        info = detect(kids)
        if info is None:
            return
        ext = dict(sink.item_meta.get("ufd_extraction") or {})
        label = "ZIP" if kind == "zip" else "TAR"
        ext.setdefault("extraction_type", f"Full file system ({label} dump)")
        info.setdefault("extraction_source", ext.get("tool") or f"full file-system dump ({label}); acquisition tool "
                                             "not recorded in the container")
        record(sink, info, "zip" if kind == "zip" else "tar", f"fs:{info['platform']}:device", extraction=ext)
    except Exception as e:  # noqa: BLE001 - detection must never break an expansion
        sink.item_meta["mobile_detect_error"] = f"{type(e).__name__}: {str(e)[:200]}"


def _pseudo_from_archive(kind: str, src) -> list[dict]:
    """Marker files read directly from a ZIP / TAR whose expansion stopped at a limit."""
    try:
        if kind == "zip":
            import zipfile
            with src.open() as f, zipfile.ZipFile(f) as zf:
                names = [i.filename for i in zf.infolist() if not i.is_dir()]
                def rd(n):
                    with zf.open(n) as r:
                        return r.read(MAX_READ)
                return pseudo_children(names, rd)
        if kind == "tar":
            import tarfile
            out: list[dict] = []
            with src.open() as f, tarfile.open(fileobj=f, mode="r:*") as tf:
                for ti in tf:
                    if not ti.isfile():
                        continue
                    low = ti.name.lower()
                    if len(out) < 50 and (_ANDROID_TREE.search(low) or _IOS_TREE.search(low)):
                        out.append({"member": ti.name, "is_dir": True})
                    if is_marker(ti.name) and ti.size <= MAX_READ:
                        m = tf.extractfile(ti)
                        if m is not None:
                            out.append({"member": ti.name, "data": m.read(MAX_READ), "status": None})
            return out
    except Exception:  # noqa: BLE001
        return []
    return []


def epoch(v) -> float | None:
    """plist datetime / number -> epoch seconds (UTC)."""
    import datetime as _dt
    if v is None:
        return None
    if isinstance(v, _dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=_dt.timezone.utc)
        return v.timestamp()
    if isinstance(v, (int, float)):
        return float(v)
    return None


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    except (OverflowError, OSError, ValueError):
        return None


__all__ = ["detect", "record", "device_artifact", "after_expand", "child_bytes", "load_plist", "parse_build_prop",
           "android_fields", "commcenter_fields", "ios_os_fields", "epoch", "iso"]
