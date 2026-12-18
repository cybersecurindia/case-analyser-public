"""Android system artifacts: accounts, installed packages, Wi-Fi networks, app usage, notification history,
Bluetooth devices.

  accounts_ce.db / accounts_de.db / accounts.db (AccountManager)   SQLite: accounts(name, type, ...), authtokens,
      extras (ce); last_password_entry_time_millis_epoch, debug_table (de)    -> phone.account, phone.event
  /data/system/packages.xml (text XML, or ABX binary XML on Android 12+) -> phone.app: name, version, code path,
      installer, first-install (it) / last-update (ut) / code-file (ft) times (hex epoch ms), uid, system flag,
      install-time permissions
  /data/system/packages.list (text: package uid debuggable data-dir seinfo gids ...) -> phone.app
  WifiConfigStore.xml (/data/misc/wifi or apex com.android.wifi; XML or ABX), WifiConfigStoreSoftAp.xml, and
      legacy wpa_supplicant.conf -> phone.wifi: SSID, BSSID, security key management, pre-shared key as stored,
      hidden, randomized MAC, creator, has-ever-connected, creation-time text (the platform writes no year)
  /data/system/usagestats/<user>/{daily,weekly,monthly,yearly}/<begin-ms> (XML before Android 9, protobuf
      IntervalStatsProto after; times are offsets from the interval begin = the file name) -> app.usage
      Android 10+ obfuscated protobuf (/data/system_ce/<user>/usagestats/...) keeps package TOKENS resolved by a
      separate 'mappings' file: decoded with the token (no package name) and a note.
  /data/system_ce/<user>/notification_history/history/<ms> (Android 11+, NotificationHistoryProto; string pool
      indices are 1-based) -> app.notification: package, channel, title, text, posted time
  bt_config.conf (/data/misc/bluedroid or /data/misc/bluetooth) -> device.bluetooth (paired / known devices,
      name, class, type, link-key present, timestamp) and the adapter (own MAC / name)
File-based decoders match structure (root element, INI sections, protobuf fields); the protobuf stores have no
magic, so for them the path (``usagestats`` / ``notification_history``) is required as a hint.
"""
from __future__ import annotations

import configparser
import re
from typing import Optional

from .. import file_decoder, sqlite_decoder
from ...socials import protobuf as pb
from . import _abx
from ._common import PLATFORM, cols, iso, mk, ms, path_has, pick, result, rows, text, to_int, unix, utc_keys

ACCOUNT_APPS = {"com.google": "Google", "com.whatsapp": "WhatsApp", "com.whatsapp.w4b": "WhatsApp Business",
                "org.telegram.messenger": "Telegram", "org.thoughtcrime.securesms": "Signal",
                "com.facebook.auth.login": "Facebook", "com.facebook.messenger": "Messenger",
                "com.instagram.android": "Instagram", "com.truecaller": "Truecaller", "com.microsoft.office": "Microsoft",
                "com.osp.app.signin": "Samsung account", "com.skype.contacts.sync": "Skype",
                "com.linkedin.android": "LinkedIn", "com.twitter.android.auth.login": "X / Twitter",
                "com.phonepe.app": "PhonePe", "net.one97.paytm": "Paytm", "com.viber.voip": "Viber"}
# android.app.usage.UsageEvents.Event constants (public API)
USAGE_EVENTS = {1: "activity resumed", 2: "activity paused", 3: "end of day", 4: "continue previous day",
                5: "configuration change", 6: "system interaction", 7: "user interaction", 8: "shortcut invocation",
                9: "chooser action", 10: "notification seen", 11: "standby bucket changed",
                12: "notification interruption", 13: "slice pinned (priv)", 14: "slice pinned", 15: "screen interactive",
                16: "screen non-interactive", 17: "keyguard shown", 18: "keyguard hidden",
                19: "foreground service start", 20: "foreground service stop", 21: "continuing foreground service",
                22: "rollover foreground service", 23: "activity stopped", 24: "activity destroyed",
                25: "flush to disk", 26: "device shutdown", 27: "device startup", 28: "user unlocked",
                29: "user stopped", 30: "locus id set", 31: "app component used"}


# ============================================================================ accounts
def _match_accounts(tables: set, conn, ctx) -> bool:
    return "accounts" in tables and {"name", "type"} <= cols(conn, "accounts") and \
        bool(tables & {"authtokens", "extras", "grants", "debug_table", "shared_accounts", "visibility"})


@sqlite_decoder("android_accounts", PLATFORM, _match_accounts)
def parse_accounts(conn, tables, limit, ctx):
    app = "Accounts (Android)"
    ac = cols(conn, "accounts")
    tok: dict = {}
    if "authtokens" in tables and {"accounts_id", "type"} <= cols(conn, "authtokens"):
        for aid, t in rows(conn, "SELECT accounts_id, type FROM authtokens ORDER BY _id"):
            tok.setdefault(aid, []).append(text(t))
    ext: dict = {}
    if "extras" in tables and {"accounts_id", "key"} <= cols(conn, "extras"):
        for aid, k in rows(conn, "SELECT accounts_id, key FROM extras ORDER BY _id"):
            ext.setdefault(aid, []).append(text(k))
    arts = []
    q = (f"SELECT _id, name, type, {pick(ac, '', 'password')}, {pick(ac, '', 'previous_name')}, "
         f"{pick(ac, '', 'last_password_entry_time_millis_epoch')} FROM accounts ORDER BY _id")
    for rid, name, typ, pw, prev, last in rows(conn, q):
        if len(arts) >= limit:
            break
        t = text(typ) or ""
        ts = ms(last)
        svc = ACCOUNT_APPS.get(t) or next((v for k, v in ACCOUNT_APPS.items() if t.startswith(k)), None)
        d = {"username": text(name), "account_type": t, "service": svc, "previous_name": text(prev),
             "password_or_token_stored": bool(pw) if "password" in ac else None,
             "authtoken_types": tok.get(rid), "extras_keys": ext.get(rid),
             "last_password_entry": iso(ts), **utc_keys(last, ts)}
        arts.append(mk("phone.account", ts, f"{text(name) or '(no name)'} · {svc or t or 'account'}", d, app,
                       f"accounts:{rid}", "accounts"))
    if "debug_table" in tables:
        dc = cols(conn, "debug_table")
        q = (f"SELECT rowid, {pick(dc, '', 'action_type')}, {pick(dc, '', 'time')}, {pick(dc, '', 'caller_uid')}, "
             f"{pick(dc, '', 'table_name')}, {pick(dc, '', 'primary_key')} FROM debug_table ORDER BY rowid")
        for rid, action, tm, uid, tname, pk in rows(conn, q):
            if len(arts) >= limit:
                break
            arts.append(mk("phone.event", None, f"Account manager: {text(action) or '?'} ({text(tm) or 'no time'})",
                           {"event": text(action), "time_text": text(tm), "time_basis": "device local time (text)",
                            "caller_uid": uid, "table": text(tname), "row": pk}, app, f"accounts:debug:{rid}",
                           "accounts"))
    return result(arts, [], app, accounts=sum(1 for a in arts if a["type"] == "phone.account"))


# ============================================================================ helpers for file decoders
def _read(opener, size: int, cap: int = 64 << 20) -> bytes:
    with opener() as f:
        return f.read(min(size or cap, cap))


def _hexms(v) -> Optional[float]:
    s = (v or "").strip()
    if not s:
        return None
    try:
        return ms(int(s, 16))
    except ValueError:
        return None


# ============================================================================ packages.xml / packages.list
def _match_packages(head: bytes, ctx) -> bool:
    return _abx.root_tag(head) == "packages"


@file_decoder("android_packages", PLATFORM, _match_packages)
def parse_packages_xml(opener, size, limit, ctx):
    root = _abx.load(_read(opener, size))
    app = "Packages (Android)"
    arts = []
    shared = {s.get("userId"): s.get("name") for s in root.iter("shared-user")}
    for p in root.iter("package"):
        if len(arts) >= limit:
            break
        name = p.get("name")
        if not name:
            continue
        it, ut, ft = _hexms(p.get("it")), _hexms(p.get("ut")), _hexms(p.get("ft"))
        flags = to_int(p.get("publicFlags")) or 0
        perms = [i.get("name") for perms in p.findall("perms") for i in perms.findall("item")
                 if i.get("granted", "true") != "false"]
        uid = p.get("userId") or p.get("sharedUserId")
        d = {"package": name, "identifier": name, "version_code": p.get("version"), "code_path": p.get("codePath"),
             "installer": p.get("installer"), "install_initiator": p.get("installInitiator"),
             "install_originator": p.get("installOriginator"), "first_install": iso(it), "last_update": iso(ut),
             "code_file_time": iso(ft), "uid": uid, "shared_user": shared.get(p.get("sharedUserId")),
             "system_app": bool(flags & 1), "public_flags_raw": p.get("publicFlags"),
             "permissions": perms[:200] or None, "install_permission_count": len(perms) or None,
             "time_basis": "utc", "ts_raw": p.get("it")}
        arts.append(mk("phone.app", it, f"{name}" + (" (system)" if flags & 1 else "") +
                       (f" · installed {iso(it)}" if it else ""), d, app, f"packages.xml:{name}", "packages"))
    return result(arts, [], app, packages=len(arts), format="ABX" if _read(opener, 4, 4) == _abx.MAGIC else "XML",
                  text="\n".join(a["data"]["package"] for a in arts))


_PKG_LIST = re.compile(r"^([A-Za-z][\w.]+) (\d+) ([01]) (/\S+) (\S+)(?: (\S+))?", re.M)


def _match_packages_list(head: bytes, ctx) -> bool:
    s = head[:2048].decode("utf-8", "replace")
    lines = [ln for ln in s.splitlines()[:5] if ln.strip()]
    return len(lines) >= 1 and all(_PKG_LIST.match(ln) for ln in lines[:-1] or lines) and \
        path_has(ctx, "packages.list")


@file_decoder("android_packages_list", PLATFORM, _match_packages_list)
def parse_packages_list(opener, size, limit, ctx):
    app = "Packages (Android)"
    arts = []
    for m in _PKG_LIST.finditer(_read(opener, size, 16 << 20).decode("utf-8", "replace")):
        if len(arts) >= limit:
            break
        name, uid, dbg, data_dir, seinfo, gids = m.groups()
        arts.append(mk("phone.app", None, name, {"package": name, "identifier": name, "uid": uid,
                                                  "debuggable": dbg == "1", "data_dir": data_dir, "seinfo": seinfo,
                                                  "gids": gids if gids and gids != "none" else None},
                       app, f"packages.list:{name}", "packages"))
    return result(arts, [], app, packages=len(arts))


# ============================================================================ Wi-Fi
def _match_wifi(head: bytes, ctx) -> bool:
    if _abx.root_tag(head) == "WifiConfigStoreData":
        return True
    s = head[:4096].decode("utf-8", "replace")
    return "network={" in s and "ssid=" in s and path_has(ctx, "wpa_supplicant")


def _named(el) -> dict:
    out = {}
    for c in el:
        n = c.get("name")
        if not n:
            continue
        if c.tag == "null":
            out[n] = None
        elif c.get("value") is not None:
            out[n] = c.get("value")
        elif c.tag.endswith("-array") or c.tag == "string-array":
            out[n] = [i.get("value") or i.text for i in c]
        else:
            out[n] = c.text
    return out


def _unq(s):
    s = text(s)
    if s and len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


@file_decoder("android_wifi", PLATFORM, _match_wifi)
def parse_wifi(opener, size, limit, ctx):
    app = "Wi-Fi (Android)"
    data = _read(opener, size, 16 << 20)
    arts = []
    if not data.startswith(_abx.MAGIC) and b"network={" in data[:8192] and b"WifiConfigStoreData" not in data[:4096]:
        return _wpa_supplicant(data, limit, app)
    root = _abx.load(data)
    for i, net in enumerate(root.iter("Network")):
        if len(arts) >= limit:
            break
        wc = net.find("WifiConfiguration")
        f = _named(wc) if wc is not None else {}
        st = net.find("NetworkStatus")
        s = _named(st) if st is not None else {}
        ip = net.find("IpConfiguration")
        ipd = _named(ip) if ip is not None else {}
        ssid = _unq(f.get("SSID"))
        km = f.get("AllowedKeyMgmt")
        sec = None
        ck = text(f.get("ConfigKey")) or ""
        m = re.search(r'"([A-Z_\-0-9]+)$', ck) or re.search(r"([A-Z_]+)$", ck)
        if m:
            sec = m.group(1)
        ctime = text(f.get("CreationTime"))
        d = {"ssid": ssid, "bssid": text(f.get("BSSID")), "config_key": ck or None, "security": sec,
             "allowed_key_mgmt_raw": km, "pre_shared_key": _unq(f.get("PreSharedKey")),
             "wep_keys": [k for k in (f.get("WEPKeys") or []) if k] if isinstance(f.get("WEPKeys"), list) else None,
             "hidden": f.get("HiddenSSID") == "true" or None, "randomized_mac": text(f.get("RandomizedMacAddress")),
             "creator": text(f.get("CreatorName")), "creator_uid": f.get("CreatorUid"),
             "last_updater": text(f.get("LastUpdateName")), "metered_override_raw": f.get("MeteredOverride"),
             "creation_time_text": ctime, "has_ever_connected": s.get("HasEverConnected"),
             "selection_status": text(s.get("SelectionStatus")), "disable_reason": text(s.get("DisableReason")),
             "ip_assignment": text(ipd.get("IpAssignment")), "proxy_settings": text(ipd.get("ProxySettings")),
             "kind": "saved network"}
        if ctime:
            d["time_note"] = "CreationTime is stored as 'time=MM-DD hh:mm:ss.mmm' (no year, device local time)"
        arts.append(mk("phone.wifi", None, f"Wi-Fi {ssid or d['bssid'] or '(hidden)'}" + (f" · {sec}" if sec else ""),
                       d, app, f"WifiConfigStore:{i}:{ssid or ''}", "wifi"))
    for i, ap in enumerate(root.iter("SoftAp")):
        f = _named(ap)
        ssid = _unq(f.get("SSID") or f.get("WifiSsid"))
        arts.append(mk("phone.wifi", None, f"Hotspot {ssid or '(unnamed)'}",
                       {"ssid": ssid, "pre_shared_key": _unq(f.get("Passphrase")), "security_raw": f.get("SecurityType"),
                        "band_raw": f.get("ApBand") or f.get("Band"), "hidden": f.get("HiddenSSID") == "true" or None,
                        "kind": "own hotspot (SoftAp) configuration"}, app, f"SoftAp:{i}", "wifi"))
    return result(arts, [], app, networks=len(arts), format="ABX" if data.startswith(_abx.MAGIC) else "XML",
                  text="\n".join(a["data"].get("ssid") or "" for a in arts))


def _wpa_supplicant(data: bytes, limit: int, app: str):
    arts = []
    for i, block in enumerate(re.findall(r"network=\{(.*?)\n\s*\}", data.decode("utf-8", "replace"), re.S)):
        if len(arts) >= limit:
            break
        kv = dict(re.findall(r"^\s*(\w+)=(.*)$", block, re.M))
        ssid = _unq(kv.get("ssid"))
        arts.append(mk("phone.wifi", None, f"Wi-Fi {ssid or '(hidden)'}",
                       {"ssid": ssid, "bssid": kv.get("bssid"), "security": kv.get("key_mgmt"),
                        "pre_shared_key": _unq(kv.get("psk")), "priority": kv.get("priority"),
                        "id_str": kv.get("id_str"), "kind": "saved network (wpa_supplicant.conf)"},
                       app, f"wpa_supplicant:{i}", "wifi"))
    return result(arts, [], app, networks=len(arts), format="wpa_supplicant.conf")


# ============================================================================ Bluetooth
_MAC = re.compile(r"^\[([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\]\s*$", re.M)


def _match_bt(head: bytes, ctx) -> bool:
    s = head[:8192].decode("utf-8", "replace")
    return ("[Adapter]" in s and ("[Info]" in s or _MAC.search(s) is not None)) or \
        (_MAC.search(s) is not None and path_has(ctx, "bt_config"))


@file_decoder("android_bluetooth", PLATFORM, _match_bt)
def parse_bt_config(opener, size, limit, ctx):
    app = "Bluetooth (Android)"
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string(_read(opener, size, 8 << 20).decode("utf-8", "replace"))
    arts = []
    if cp.has_section("Adapter"):
        a = dict(cp.items("Adapter"))
        arts.append(mk("device.bluetooth", None, f"Bluetooth adapter {a.get('Name') or ''} {a.get('Address') or ''}".strip(),
                       {"role": "own adapter", "mac": a.get("Address"), "name": a.get("Name"),
                        "scan_mode_raw": a.get("ScanMode"), "discovery_timeout": a.get("DiscoveryTimeout")},
                       app, "bt_config:adapter", "bluetooth"))
    for sec in cp.sections():
        if len(arts) >= limit:
            break
        if not re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", sec):
            continue
        k = dict(cp.items(sec))
        tsv = k.get("Timestamp")
        ts = unix(tsv)
        paired = any(x in k for x in ("LinkKey", "LE_KEY_PENC", "LE_KEY_PID", "LE_KEY_LENC"))
        dtype = {"1": "classic (BR/EDR)", "2": "low energy", "3": "dual mode"}.get(k.get("DevType") or "")
        d = {"role": "remote device", "mac": sec.lower(), "name": k.get("Name"), "alias": k.get("Aliase") or k.get("Alias"),
             "device_class_raw": k.get("DevClass"), "device_type": dtype, "device_type_raw": k.get("DevType"),
             "paired": paired, "link_key_type_raw": k.get("LinkKeyType"), "manufacturer_raw": k.get("Manufacturer"),
             "services": k.get("Service"), "timestamp_note": "bt_config 'Timestamp': last time the stack updated the "
                                                              "entry (Unix seconds)" if ts else None,
             **utc_keys(tsv, ts)}
        arts.append(mk("device.bluetooth", ts, f"Bluetooth {'paired ' if paired else ''}device "
                                                f"{k.get('Name') or sec}", d, app, f"bt_config:{sec.lower()}",
                       "bluetooth"))
    return result(arts, [], app, devices=sum(1 for a in arts if a["data"].get("role") == "remote device"))


# ============================================================================ usage stats
def _s64(v: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v


def _begin_ms(ctx) -> Optional[int]:
    n = (getattr(ctx, "name", "") or "").split("/")[-1]
    n = re.sub(r"\.(?:xml|bak)$", "", n)
    return int(n) if n.isdigit() and len(n) >= 10 else None


def _interval(ctx) -> Optional[str]:
    p = ((getattr(ctx, "path", None) or "") + "/").lower()
    for k in ("daily", "weekly", "monthly", "yearly"):
        if f"/{k}/" in p:
            return k
    return None


def _match_usage(head: bytes, ctx) -> bool:
    if _abx.root_tag(head) == "usagestats":
        return True
    name = (getattr(ctx, "name", "") or "").rsplit("/", 1)[-1]
    if not path_has(ctx, "/usagestats/") or name in ("mappings", "version", "migrated") or not head:
        return False
    # IntervalStatsProto / IntervalStatsObfuscatedProto start with one of their known field keys
    return head[0] in (0x08, 0x12, 0x18, 0x20, 0x52, 0x5a, 0x62, 0x6a, 0xa2, 0xaa, 0xb2)


@file_decoder("android_usagestats", PLATFORM, _match_usage)
def parse_usagestats(opener, size, limit, ctx):
    app = "Usage stats (Android)"
    data = _read(opener, size, 32 << 20)
    begin = _begin_ms(ctx)
    interval = _interval(ctx)
    if _abx.root_tag(data[:4096]) == "usagestats":
        return _usage_xml(_abx.load(data), begin, interval, limit, app)
    return _usage_proto(data, begin, interval, limit, app)


def _abs(rel, begin) -> tuple[Optional[float], object]:
    if rel is None:
        return None, None
    try:
        r = int(rel)
    except (TypeError, ValueError):
        return None, rel
    if begin is None:
        return None, r
    v = begin + r
    return (ms(v) if v > 0 else None), v


def _usage_art(kind, pkg, cls, typ, ts_abs, ts, app, tail, extra) -> dict:
    t = to_int(typ)
    ev = USAGE_EVENTS.get(t) if t is not None else None
    d = {"package": pkg, "class": cls, "event": ev, "event_type_raw": typ, "usage_kind": kind, **extra,
         **(utc_keys(ts_abs, ts) if ts is not None else {})}
    title = f"{pkg or '(unknown app)'}: {ev or kind}" if kind == "event" else f"{pkg or '(unknown app)'}: usage summary"
    return mk("app.usage", ts, title, d, app, tail, "usagestats")


def _usage_xml(root, begin, interval, limit, app):
    arts = []
    for el in root.iter("package"):
        if len(arts) >= limit:
            break
        ts, raw = _abs(el.get("lastTimeActive"), begin)
        arts.append(_usage_art("package summary", el.get("package"), None, el.get("lastEvent"), raw, ts, app,
                               f"xml:{begin}:pkg:{len(arts)}",
                               {"total_time_active_ms": to_int(el.get("timeActive")), "interval": interval,
                                "launch_count": to_int(el.get("appLaunchCount")), "interval_begin": iso(ms(begin))}))
    for el in root.iter("event"):
        if len(arts) >= limit:
            break
        ts, raw = _abs(el.get("time"), begin)
        arts.append(_usage_art("event", el.get("package"), el.get("class"), el.get("type"), raw, ts, app,
                               f"xml:{begin}:ev:{len(arts)}", {"interval": interval,
                                                               "shortcut_id": el.get("shortcutId"),
                                                               "notification_channel": el.get("notificationChannel")}))
    note = None if begin else "file name is not the interval begin time: times are relative offsets"
    return result(arts, [], app, format="usagestats XML", interval=interval, note=note, events=len(arts))


def _proto_str(v) -> Optional[str]:
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


def _usage_proto(data, begin, interval, limit, app):
    try:
        top = pb.as_dict(data)
    except pb.ProtoError as e:
        return [], [], {"app": app, "status_note": f"usage stats protobuf not decodable: {e}"}
    pool = []
    if 2 in top and isinstance(top[2][0], bytes):
        try:
            pool = [_proto_str(s) or "" for s in pb.as_dict(top[2][0]).get(2, [])]
        except pb.ProtoError:
            pool = []

    def from_pool(i):
        i = to_int(i)
        return pool[i - 1] if i and 0 < i <= len(pool) else None

    obfuscated = False
    arts = []
    for raw in top.get(20, []):
        if len(arts) >= limit or not isinstance(raw, bytes):
            break
        try:
            p = pb.as_dict(raw)
        except pb.ProtoError:
            continue
        v1 = p.get(1, [None])[0]
        if isinstance(v1, int):
            obfuscated = True
            pkg, token = None, v1
        else:
            pkg, token = _proto_str(v1) or from_pool(p.get(2, [None])[0]), None
        ts, rawt = _abs(_s64(p[3][0]) if 3 in p else None, begin)
        arts.append(_usage_art("package summary", pkg, None, p.get(5, [None])[0], rawt, ts, app,
                               f"pb:{begin}:pkg:{len(arts)}",
                               {"package_token": token, "total_time_active_ms": p.get(4, [None])[0],
                                "launch_count": p.get(6, [None])[0],
                                "total_time_visible_ms": p.get(11, [None])[0], "interval": interval,
                                "interval_begin": iso(ms(begin))}))
    for raw in top.get(22, []):
        if len(arts) >= limit or not isinstance(raw, bytes):
            break
        try:
            e = pb.as_dict(raw)
        except pb.ProtoError:
            continue
        if obfuscated or isinstance(e.get(1, [b""])[0], int) and 3 in e and isinstance(e[3][0], int):
            obfuscated = True
            token, ctoken = e.get(1, [None])[0], e.get(2, [None])[0]
            ts, rawt = _abs(_s64(e[3][0]) if 3 in e else None, begin)
            arts.append(_usage_art("event", None, None, e.get(5, [None])[0], rawt, ts, app, f"pb:{begin}:ev:{len(arts)}",
                                   {"package_token": token, "class_token": ctoken, "interval": interval}))
            continue
        pkg = _proto_str(e.get(1, [None])[0]) or from_pool(e.get(2, [None])[0])
        cls = _proto_str(e.get(3, [None])[0]) or from_pool(e.get(4, [None])[0])
        ts, rawt = _abs(_s64(e[5][0]) if 5 in e else None, begin)
        arts.append(_usage_art("event", pkg, cls, e.get(7, [None])[0], rawt, ts, app, f"pb:{begin}:ev:{len(arts)}",
                               {"interval": interval, "flags_raw": e.get(6, [None])[0]}))
    note = None
    if obfuscated:
        note = ("Android 10+ obfuscated usage stats: package / class names are tokens resolved by the 'mappings' "
                "file of the same usagestats folder (not resolved here)")
    elif not begin:
        note = "file name is not the interval begin time: times are relative offsets"
    return result(arts, [], app, format="usagestats protobuf" + (" (obfuscated v2)" if obfuscated else ""),
                  interval=interval, note=note, events=len(arts))


# ============================================================================ notification history
def _match_notif(head: bytes, ctx) -> bool:
    return path_has(ctx, "notification_history") and bool(head) and head[0] in (0x0a, 0x10, 0x1a)


@file_decoder("android_notifications", PLATFORM, _match_notif)
def parse_notification_history(opener, size, limit, ctx):
    app = "Notification history (Android)"
    data = _read(opener, size, 32 << 20)
    try:
        top = pb.as_dict(data)
    except pb.ProtoError as e:
        return [], [], {"app": app, "status_note": f"notification history protobuf not decodable: {e}"}
    pool = []
    if 1 in top and isinstance(top[1][0], bytes):
        try:
            pool = [_proto_str(s) or "" for s in pb.as_dict(top[1][0]).get(2, [])]
        except pb.ProtoError:
            pool = []

    def sv(n: dict, f_str: int, f_idx: int):
        s = _proto_str(n.get(f_str, [None])[0])
        if s:
            return s
        i = to_int(n.get(f_idx, [None])[0])
        return pool[i - 1] if i and 0 < i <= len(pool) else None

    arts = []
    for raw in top.get(3, []):
        if len(arts) >= limit or not isinstance(raw, bytes):
            break
        try:
            n = pb.as_dict(raw)
        except pb.ProtoError:
            continue
        posted = n.get(9, [None])[0]
        ts = ms(posted)
        pkg = sv(n, 1, 2)
        title, body = _proto_str(n.get(10, [None])[0]), _proto_str(n.get(11, [None])[0])
        d = {"package": pkg, "channel_name": sv(n, 3, 4), "channel_id": sv(n, 5, 6), "uid": n.get(7, [None])[0],
             "user_id": n.get(8, [None])[0], "notification_title": title, "text": body,
             "conversation_id": sv(n, 13, 14), **utc_keys(posted, ts)}
        arts.append(mk("app.notification", ts, f"Notification {pkg or '(unknown app)'}" + (f" · {title}" if title else ""),
                       d, app, f"notification_history:{len(arts)}", "notifications"))
    return result(arts, [], app, notifications=len(arts), major_version=top.get(2, [None])[0],
                  text="\n".join(" ".join(x for x in (a["data"].get("notification_title"), a["data"].get("text"))
                                          if x) for a in arts))
