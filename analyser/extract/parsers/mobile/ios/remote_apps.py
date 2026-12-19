"""iOS remote-access / screen-sharing apps (TeamViewer QuickSupport / TeamViewer, AnyDesk, RustDesk, Splashtop,
Zoho Assist, ...).

iOS does not let a third-party app take remote CONTROL of the phone; these apps share the screen through a ReplayKit
broadcast extension (view only) and transfer files inside their own sandbox. What they leave:
  Library/Preferences/<bundle id>.plist   ID / alias / server / account keys (secrets only as "(set)")
  logs / traces / configs inside the app container (AnyDesk trace format, TeamViewer log format, RustDesk log /
  TOML - the same parsers as Android, see ../_remote.py)
  SQLite databases in the container: generic file-transfer table heuristic (inferred)
App containers are UUID-named, so a file is attributed to an app by a bundle id in its path (Preferences plist
name, AppDomain-<bundle> backup folders, extraction tools that name containers by bundle id) or, for logs, by the
app's own log signature (AnyDesk trace line / TeamViewer + its log line / RustDesk log line) inside an iOS
container path.
KnowledgeC / Biome / Screen Time / applicationState records are decoded by knowledgec.py, biome.py and system.py;
``derive_indicators`` (re-exported here) turns records of these bundle ids into remote.tool facts and records of
ReplayKit / broadcast streams into screen-broadcast facts.
"""
from __future__ import annotations

from .. import _remote as R
from .. import file_decoder, sqlite_decoder
from ..android.remote_apps import _read, dispatch_app_file, looks_parseable

PLATFORM = "ios"
PATH_PATTERNS = [p for p in R.PATH_PATTERNS if p["platform"] == PLATFORM]
derive_indicators = R.derive_indicators


def _app_from_plist_name(path: str):
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if not name.lower().endswith(".plist"):
        return None, None
    bundle = name[:-6]
    return R.app_for_package(bundle, PLATFORM), bundle


def _gate(ctx, head: bytes = b""):
    path = R.norm_path(ctx)
    if R.platform_of(path) != PLATFORM:
        return None, None, path
    app, bundle = R.app_from_path(path, PLATFORM)
    if not app and "/library/preferences/" in path.lower():
        app, bundle = _app_from_plist_name(path)
    if not app and head:
        if R.is_anydesk_trace(head):
            app = R.BY_KEY["anydesk"]
        elif R.is_rustdesk_log(head):
            app = R.BY_KEY["rustdesk"]
        elif R.is_teamviewer_log(head) and b"teamviewer" in head.lower():
            app = R.BY_KEY["teamviewer"]
    return app, bundle, path


def _result(arts: list, app_name: str, **meta):
    if not arts:
        return None
    m = {"app": app_name, "platform": PLATFORM, "records": len(arts),
         "sessions": sum(1 for a in arts if a["type"] == "remote.session"),
         "file_transfers": sum(1 for a in arts if a["type"] == "remote.file_transfer")}
    m.update({k: v for k, v in meta.items() if v is not None})
    return arts, [], m


def _match_app_file(head: bytes, ctx) -> bool:
    app, _, _ = _gate(ctx, head)
    return app is not None and looks_parseable(head)


@file_decoder("ios_remote_apps", PLATFORM, _match_app_file)
def parse_app_file(opener, size, limit, ctx):
    head = _read(opener, size, 65536)
    app, bundle, path = _gate(ctx, head)
    if not app:
        return None
    data = head if size and size <= len(head) else _read(opener, size, 32 << 20)
    arts = dispatch_app_file(data, head, app, PLATFORM, path, limit)
    return _result(arts, f"{app['name']} (remote access)", bundle_id=bundle)


def _match_app_db(tables: set, conn, ctx) -> bool:
    path = R.norm_path(ctx)
    return R.platform_of(path) == PLATFORM and R.app_from_path(path, PLATFORM)[0] is not None


@sqlite_decoder("ios_remote_apps_db", PLATFORM, _match_app_db)
def parse_app_db(conn, tables, limit, ctx):
    path = R.norm_path(ctx)
    app, bundle = R.app_from_path(path, PLATFORM)
    arts, mapped = R.parse_generic_db(conn, tables, app, PLATFORM, R.base_name(ctx), path, limit)
    if not arts:
        return None
    return _result(arts, f"{app['name']} (remote access)", bundle_id=bundle, tables_mapped=mapped)
