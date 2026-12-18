"""iOS known Wi-Fi networks (property lists; read with plistlib).

com.apple.wifi.plist (/private/var/preferences/SystemConfiguration/, iOS <= 13)
  "List of known networks": [{SSID_STR, BSSID, lastJoined, lastAutoJoined, addedAt / AddedAt, enabled, Hidden,
  networkUsage, CaptiveProfile{CaptiveNetwork, UserPortalURL}, SecurityMode, ...}]
com.apple.wifi.known-networks.plist (/private/var/preferences/com.apple.wifi.known-networks.plist, iOS 14+)
  {"wifi.network.ssid.<SSID>": {SSID (data), AddedAt, JoinedByUserAt, JoinedBySystemAt, UpdatedAt, AddReason,
  BundleID, Hidden, SupportedSecurityTypes, CaptiveProfile, __OSSpecific__{BSSID, networkUsage, ...},
  BSSList [{BSSID, LastAssociatedAt, Channel}]}}
-> ``phone.wifi`` (one per network; ``ts`` = last join, else added time). plistlib dates are naive UTC.

Schema reference: iLEAPP appleWifiPlist.py (MIT).
"""
from __future__ import annotations

import datetime as _dt
import plistlib

from .. import file_decoder
from ._common import mk, result

MAX_FILE = 32 * 1024 * 1024
_MARKERS = (b"List of known networks", b"wifi.network.ssid.", b"SSID_STR", b"JoinedByUserAt", b"JoinedBySystemAt")


def _t(v):
    if isinstance(v, _dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=_dt.timezone.utc)
        return v.timestamp()
    return None


def _raw(v):
    return v.isoformat() if isinstance(v, _dt.datetime) else v


def _ssid(v):
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).hex()
    return v if isinstance(v, str) else None


def _bssid(v):
    if not isinstance(v, str) or not v:
        return None
    return ":".join(o.zfill(2) for o in v.split(":")).lower()


def _match(head: bytes, ctx) -> bool:
    if not (head.startswith(b"bplist00") or head.lstrip().startswith(b"<?xml") or head.lstrip().startswith(b"<plist")):
        return False
    nm = ((ctx.name or "") + " " + (ctx.path or "")).lower()
    return "com.apple.wifi" in nm or any(m in head for m in _MARKERS)


def _scalar(d: dict) -> dict:
    """JSON-safe copy of the plain values of an entry (dates as ISO, data as hex, nested dicts kept shallow)."""
    out = {}
    for k, v in d.items():
        if isinstance(v, _dt.datetime):
            out[k] = v.isoformat()
        elif isinstance(v, (bytes, bytearray)):
            out[k] = bytes(v)[:256].hex()
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, dict):
            out[k] = _scalar(v)
        elif isinstance(v, list):
            out[k] = [_scalar(x) if isinstance(x, dict) else _raw(x) if not isinstance(x, (bytes, bytearray))
                      else bytes(x)[:64].hex() for x in v[:50]]
    return out


@file_decoder("ios.wifi", "ios", _match)
def parse(opener, size: int, limit: int, ctx):
    with opener() as f:
        buf = f.read(min(size or MAX_FILE, MAX_FILE))
    try:
        p = plistlib.loads(buf)
    except Exception:  # noqa: BLE001 - not a (complete) plist
        return None
    if not isinstance(p, dict):
        return None
    nets = []
    if isinstance(p.get("List of known networks"), list):
        for n in p["List of known networks"]:
            if not isinstance(n, dict):
                continue
            cp = n.get("CaptiveProfile") if isinstance(n.get("CaptiveProfile"), dict) else {}
            nets.append(("list", _ssid(n.get("SSID_STR")) or _ssid(n.get("SSID")), {
                "bssid": _bssid(n.get("BSSID")), "last_joined": n.get("lastJoined"),
                "last_auto_joined": n.get("lastAutoJoined"), "added_at": n.get("addedAt") or n.get("AddedAt"),
                "enabled": n.get("enabled"), "hidden": n.get("Hidden"), "network_usage": n.get("networkUsage"),
                "security": n.get("SecurityMode"), "captive_network": cp.get("CaptiveNetwork"),
                "captive_portal_url": cp.get("UserPortalURL"), "raw": _scalar(n)}))
    for k, n in p.items():
        if not (isinstance(k, str) and k.startswith("wifi.network.") and isinstance(n, dict)):
            continue
        osd = n.get("__OSSpecific__") if isinstance(n.get("__OSSpecific__"), dict) else {}
        cp = n.get("CaptiveProfile") if isinstance(n.get("CaptiveProfile"), dict) else {}
        bss = [b for b in (n.get("BSSList") or []) if isinstance(b, dict)]
        joined = [x for x in (n.get("JoinedByUserAt"), n.get("JoinedBySystemAt")) if isinstance(x, _dt.datetime)]
        nets.append(("known", _ssid(n.get("SSID")) or k.split("wifi.network.ssid.", 1)[-1], {
            "bssid": _bssid(osd.get("BSSID")) or (_bssid(bss[0].get("BSSID")) if bss else None),
            "last_joined": max(joined) if joined else None, "joined_by_user_at": n.get("JoinedByUserAt"),
            "joined_by_system_at": n.get("JoinedBySystemAt"), "added_at": n.get("AddedAt"),
            "updated_at": n.get("UpdatedAt"), "add_reason": n.get("AddReason"), "bundle_id": n.get("BundleID"),
            "hidden": n.get("Hidden"), "security": str(n.get("SupportedSecurityTypes"))
            if n.get("SupportedSecurityTypes") is not None else None, "network_usage": osd.get("networkUsage"),
            "captive_network": cp.get("CaptiveNetwork"), "captive_portal_url": cp.get("UserPortalURL"),
            "bss_list": [{"bssid": _bssid(b.get("BSSID")), "last_associated": _raw(b.get("LastAssociatedAt")),
                          "channel": b.get("Channel")} for b in bss[:50]] or None,
            "key": k, "raw": _scalar(n)}))
    arts = []
    for src, ssid, d in nets:
        if len(arts) >= limit:
            break
        when = d.get("last_joined") or d.get("added_at")
        ts = _t(when)
        data = {"ssid": ssid, **{k: (_raw(v) if isinstance(v, _dt.datetime) else v) for k, v in d.items()},
                "last_joined_ts": _t(d.get("last_joined")), "added_ts": _t(d.get("added_at")),
                "plist_format": "com.apple.wifi.known-networks" if src == "known" else "com.apple.wifi",
                "ts_raw": _raw(when) if when is not None else None, "time_basis": "utc" if ts is not None else None,
                "ts_field": "last_joined" if d.get("last_joined") else "added_at" if ts is not None else None}
        arts.append(mk("phone.wifi", ts, f"Wi-Fi network: {ssid or '(hidden)'}" + (
            f" ({d['bssid']})" if d.get("bssid") else ""), data, "Wi-Fi", f"plist;network={ssid}", slug="wifi"))
    return result(arts, [], "Known Wi-Fi networks (iOS)", networks=len(arts))
