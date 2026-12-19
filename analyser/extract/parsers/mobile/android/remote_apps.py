"""Android remote-access / screen-sharing apps (AnyDesk, TeamViewer QuickSupport / Host, AirDroid, RustDesk, Zoho
Assist, Splashtop, ApowerMirror, Vysor, ...) and the system records that show such an app was given control.

Why: "customer care" / KYC / loan-app frauds make the victim install a remote-control app on the PHONE and then
operate UPI / banking apps through it. These decoders turn what the apps and the OS leave behind into the shared
remote-access artifacts (remote.session / remote.file_transfer / remote.tool; logic in ../_remote.py).

App data (path-gated: the file must sit under the app's package folder, e.g. /data/data/<pkg>/,
/data/user/<n>/<pkg>/, /sdcard/Android/data/<pkg>/):
  AnyDesk     ad.trace / *.trace (trace log, same line format as the desktop client), connection_trace.txt,
              system.conf / user.conf (ad.* keys: ID, alias, unattended-access password hash present)
  TeamViewer  *.log in Android/data/<pkg>/files (TeamViewer's own KB names that folder) - desktop line format or a
              leading timestamp; Connections*.txt (tab list)
  RustDesk    *.log ([time offset] LEVEL [src] msg), RustDesk*.toml, peers/<id>.toml
  any app     shared_prefs/*.xml (<map>): ID / alias / server / unattended keys (secrets only as "(set)");
              SQLite databases: generic file-transfer table heuristic (inferred); other text logs: reported with
              verbatim keyword lines, no sessions inferred
System (structure-matched, no path needed):
  settings_secure.xml          enabled_accessibility_services / enabled_notification_listeners naming a remote app
  appops.xml / appops_accesses.xml   PROJECT_MEDIA (screen capture), SYSTEM_ALERT_WINDOW, BIND_ACCESSIBILITY_SERVICE,
                               REQUEST_INSTALL_PACKAGES, SMS ops ... for remote apps; PROJECT_MEDIA access times ->
                               remote.session (inferred, session_type 'view')
Installed packages / usage stats / notification history are decoded by system.py; ``derive_indicators`` (re-exported
here) turns those artifacts into remote.tool / inferred remote.session facts at case finalise.
"""
from __future__ import annotations

from .. import _remote as R
from .. import file_decoder, sqlite_decoder
from . import _abx

PLATFORM = "android"
PATH_PATTERNS = [p for p in R.PATH_PATTERNS if p["platform"] == PLATFORM]
derive_indicators = R.derive_indicators
_TEXT_EXT = (".log", ".txt", ".trace", ".conf", ".toml", ".ini", ".cfg", "")


def _gate(ctx):
    path = R.norm_path(ctx)
    if R.platform_of(path) != PLATFORM:
        return None, None, path
    app, pkg = R.app_from_path(path, PLATFORM)
    return app, pkg, path


def _read(opener, size: int, cap: int = 64 << 20) -> bytes:
    with opener() as f:
        return f.read(min(size or cap, cap))


def _result(arts: list, app_name: str, **meta):
    if not arts:
        return None
    m = {"app": app_name, "platform": PLATFORM, "records": len(arts),
         "sessions": sum(1 for a in arts if a["type"] == "remote.session"),
         "file_transfers": sum(1 for a in arts if a["type"] == "remote.file_transfer")}
    m.update({k: v for k, v in meta.items() if v is not None})
    return arts, [], m


def dispatch_app_file(data: bytes, head: bytes, app: dict, platform: str, path: str, limit: int) -> list:
    """Shared by the Android and iOS decoders: route one app-data file to the right format parser."""
    name = path.rstrip("/").rsplit("/", 1)[-1]
    low = name.lower()
    if head.startswith(b"bplist") or b"<!DOCTYPE plist" in head[:400] or b"<plist" in head[:400]:
        return R.parse_plist_prefs(data, app, platform, name, path)
    if head.lstrip()[:5] in (b"<?xml", b"<map>", b"<map ") or _abx.root_tag(head) == "map":
        try:
            root = _abx.load(data)
        except Exception:  # noqa: BLE001
            return []
        return R.parse_prefs_map(root, app, platform, name, path) if root.tag == "map" else []
    if b"\x00" in head[:4096] and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return []
    text = R.decode_text(data)
    if low == "connection_trace.txt" or (app["key"] == "anydesk" and R.AD_CONN.match(text.lstrip()[:200])):
        return R.parse_anydesk_connections(text, app, platform, name, path, limit)
    if low.endswith(".trace") or R.is_anydesk_trace(head):
        return R.parse_anydesk_trace(text, app, platform, name, path, limit)
    if app["key"] == "teamviewer" and low.startswith("connections"):
        direction = "incoming" if "incoming" in low else "outgoing"
        return R.parse_teamviewer_connections(text, app, platform, name, path, limit, direction)
    if R.is_rustdesk_log(head):
        return R.parse_rustdesk_log(text, app, platform, name, path, limit)
    if R.is_teamviewer_log(head) and app["key"] == "teamviewer":
        return R.parse_teamviewer_log(text, app, platform, name, path, limit)
    if low.endswith(".toml"):
        return R.parse_rustdesk_toml(text, app, platform, name, path, path)
    if low.endswith((".conf", ".ini", ".cfg", ".properties")):
        return R.parse_kv_config(text, app, platform, name, path)
    if any(low.endswith(e) for e in _TEXT_EXT if e) or "log" in low:
        return R.parse_generic_log(text, app, platform, name, path)
    return []


def looks_parseable(head: bytes) -> bool:
    """Text (UTF-8 / UTF-16), XML / ABX or a property list; media and other binaries are left to the generic
    extraction."""
    if not head:
        return False
    if head.startswith((b"bplist", _abx.MAGIC, b"\xff\xfe", b"\xfe\xff")):
        return True
    return b"\x00" not in head[:4096]


# ----------------------------------------------------------------------------- app data files
def _match_app_file(head: bytes, ctx) -> bool:
    app, _, _ = _gate(ctx)
    return app is not None


@file_decoder("android_remote_apps", PLATFORM, _match_app_file)
def parse_app_file(opener, size, limit, ctx):
    app, pkg, path = _gate(ctx)
    head = _read(opener, size, 65536)
    if not looks_parseable(head):
        return None
    data = head if size and size <= len(head) else _read(opener, size, 32 << 20)
    arts = dispatch_app_file(data, head, app, PLATFORM, path, limit)
    return _result(arts, f"{app['name']} (remote access)", package=pkg)


def _match_app_db(tables: set, conn, ctx) -> bool:
    app, _, _ = _gate(ctx)
    return app is not None


@sqlite_decoder("android_remote_apps_db", PLATFORM, _match_app_db)
def parse_app_db(conn, tables, limit, ctx):
    app, pkg, path = _gate(ctx)
    arts, mapped = R.parse_generic_db(conn, tables, app, PLATFORM, R.base_name(ctx), path, limit)
    if not arts:
        return None
    return _result(arts, f"{app['name']} (remote access)", package=pkg, tables_mapped=mapped)


# ----------------------------------------------------------------------------- system indicators
def _match_settings(head: bytes, ctx) -> bool:
    if _abx.root_tag(head) != "settings":
        return False
    return b"enabled_accessibility_services" in head or b"enabled_notification_listeners" in head or \
        head.startswith(_abx.MAGIC)


@file_decoder("android_remote_settings", PLATFORM, _match_settings)
def parse_settings(opener, size, limit, ctx):
    data = _read(opener, size, 16 << 20)
    root = _abx.load(data)
    arts = R.settings_indicators(root, R.base_name(ctx) or "settings_secure.xml", R.norm_path(ctx))
    return _result(arts, "Remote access indicators (Android settings)")


def _match_appops(head: bytes, ctx) -> bool:
    return _abx.root_tag(head) == "app-ops"


@file_decoder("android_remote_appops", PLATFORM, _match_appops)
def parse_appops(opener, size, limit, ctx):
    root = _abx.load(_read(opener, size, 64 << 20))
    arts = R.appops_indicators(root, R.base_name(ctx) or "appops.xml", R.norm_path(ctx), limit)
    return _result(arts, "Remote access indicators (Android app ops)")
