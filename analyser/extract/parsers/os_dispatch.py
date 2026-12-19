"""Recognition + dispatch of the OS artifacts added by the os-artifacts work (docs/validation/os-artifacts.md):
new Windows modules (Timeline, scheduled tasks, Defender, remote-access tools, WMI, setupapi, PowerShell history,
RecentFileCache), macOS (parsers/macos) and Linux (parsers/linux).

Called from parsers/windows/__init__.run (the per-item hook analyse() already has) AFTER the existing Windows
recognisers, so nothing they handle changes. ``candidate`` is a cheap name / path / type pre-filter (no I/O); ``run``
recognises by CONTENT first (journal, tracev3, FSEvents, utmp sizes, SQLite table sets, task XML namespace ...) and
uses fixed file names / paths only where the format has no signature (shell histories, MPLog, AnyDesk / TeamViewer
logs, crontabs, SSH files). Returns an analyse-result dict or None (then the generic extractor runs as before).
"""
from __future__ import annotations

import re
from typing import Optional

NAMES = {
    "activitiescache.db", "wpndatabase.db", "objects.data", "ad.trace", "ad_svc.trace", "connection_trace.txt",
    "connections_incoming.txt", "connections.txt", "recentfilecache.bcf", "tcc.db",
    "com.apple.launchservices.quarantineeventsv2", "lastlog", "known_hosts", "known_hosts2", "ssh_known_hosts",
    "authorized_keys", "authorized_keys2", "sshd_config", "ssh_config", "crontab", "anacrontab", "timezone",
    "localtime", "history.sqlite", "com.apple.loginitems.plist", "backgrounditems.btm",
    ".bash_history", ".zsh_history", ".sh_history", ".ksh_history", ".mysql_history", ".psql_history",
    ".python_history", "fish_history",
}
NAME_RX = re.compile(
    r"(^mplog.*\.(log|bak)$|^mpdetection.*\.log$|^teamviewer.*logfile.*\.log$|^setupapi.*\.log$|host_history\.txt$|"
    r"^(wtmp|btmp|utmp)x?([.-]\d+|-\d{8})?(\.\d+)?$|"
    r"^(auth|syslog|messages|secure|kern|daemon|user)(\.log)?([.-]\d+|-\d{8})?$|"
    r"\.journal~?$|\.tracev3$|\.sfl[23]?$|\.btm$|\.job$|\.rdp$|^cache\d{4}\.bin$|^bcache.*\.bmc$|^[0-9a-f]{16}$|"
    r"^history-.*\.sqlite$|^history\.log(\.\d+)?$|^dpkg\.log(\.\d+)?$|^yum\.log([.-]\d+)?$|^dnf\.rpm\.log(\.\d+)?$|"
    r"\.(ndjson|logshow)$)")
PATH_FRAGS = ("/system32/tasks/", "/windows/tasks/", "/detectionhistory/", "/.fseventsd/", "/launchagents/",
              "/launchdaemons/", "/com.apple.notificationcenter/", "/var/spool/cron/", "/etc/cron.d/",
              "/etc/systemd/system/", "/.config/systemd/user/", "/diagnostics/", "/.zsh_sessions/", "/.ssh/",
              "/terminal server client/cache/", "/backgroundtaskmanagement")
SQLITE = b"SQLite format 3\x00"
MAX_TEXT_FILE = 256 * 1024 * 1024


def _base(name: str) -> str:
    return re.split(r"[\\/]", name or "")[-1]


def _path(opts) -> str:
    return (getattr(opts, "logical_path", None) or "").replace("\\", "/")


def candidate(name: str, ti, opts) -> bool:
    low = _base(name).lower()
    if low in NAMES or NAME_RX.search(low):
        return True
    if (getattr(ti, "ext", "") or "") in ("json", "ndjson", "txt", "log"):   # log show exports (any name)
        return True
    p = _path(opts).lower()
    if any(f in p for f in PATH_FRAGS):
        return True
    from . import remote   # remote-access tool logs / configs (parsers/remote)
    if remote.candidate(_base(name), _path(opts)):
        return True
    # crypto-credentials (analyser/extract/parsers/windows/credentials.py, recovery_keys.py, macos/keychain.py)
    if low in ("login data", "local state") or low.endswith((".bek", ".vcrd", ".vpol", ".keychain", ".keychain-db")):
        return True
    if low.endswith("keychain") or "keychain-db" in low:   # login.keychain-db, System.keychain
        return True
    return any(f in p for f in CRYPTO_PATH_FRAGS)


CRYPTO_PATH_FRAGS = ("/microsoft/credentials/", "/microsoft/protect/", "/microsoft/vault/",
                     "/wlansvc/profiles/interfaces/")


def _text(opener, cap: int = MAX_TEXT_FILE) -> str:
    from .os_common import read_all, text_of
    return text_of(read_all(opener, cap))


def _user(path: str) -> Optional[str]:
    m = re.search(r"/(?:Users|home|Documents and Settings)/([^/]+)/", path, re.I)
    return m.group(1) if m else None


def run(opener, name: str, size: int, ti, opts, head: bytes) -> Optional[dict]:
    low = _base(name).lower()
    base = _base(name)
    path = _path(opts)
    plow = path.lower()
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    max_text = int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000)
    r = _crypto(opener, base, low, path, plow, size, head, limit, opts)
    if r is None:
        r = _binary(opener, base, low, path, plow, size, head, limit, max_text, opts)
    if r is None:
        r = _textual(opener, base, low, path, plow, size, ti, head, limit, opts)
    if r is None:
        return None
    m = r.setdefault("meta", {})
    m.setdefault("os_artifact", m.get("windows_artifact") or "os")
    m.setdefault("support_level", "full")
    m.setdefault("support_note", "OS artifact parsed by the OS artifact parsers (times UTC unless labelled local).")
    if r.get("text") and len(r["text"]) > max_text:
        r["text"] = r["text"][:max_text]
        m["text_truncated"] = True
    return r


def _crypto(opener, base, low, path, plow, size, head, limit, opts) -> Optional[dict]:
    """Encryption & credentials artifacts (analyser/extract/parsers/windows/{credentials,recovery_keys}.py).
    Metadata only; never decrypts (that is an audited examiner action in features/crypto_credentials.py)."""
    from .os_common import read_all
    from .windows import credentials as C
    from .windows import recovery_keys as RK
    # include_secrets is not on AnalyseOptions in the analyse path: parsers always mask (default-safe). The feature
    # layer, which has the evidence options, reveals a value only when the examiner enabled include_secrets.
    inc = bool(getattr(opts, "include_secrets", False))
    # macOS keychain (login.keychain-db, System.keychain, legacy *.keychain)
    if head[:4] == b"kych":
        from .macos import keychain
        return keychain.parse(read_all(opener, 256 * 1024 * 1024), base, limit)
    # .BEK external startup key
    if RK.is_bek(low, head) and size and size < 1024 * 1024:
        return RK.bek(read_all(opener, 1024 * 1024), base, inc)
    # DPAPI master key (locator for the decrypt action)
    if C.is_masterkey_item(path, head):
        return C.parse_masterkey_item(read_all(opener, 64 * 1024), base, path)
    # Credential Manager entry
    if C.is_credential_file(path, head):
        return C.parse_credential_file(read_all(opener, 1024 * 1024), base, path, inc)
    # Vault .vcrd / .vpol
    if C.is_vault_file(path, base):
        return C.parse_vault(read_all(opener, 1024 * 1024), base, path)
    # Wi-Fi profile XML
    if C.is_wifi_profile(path, head):
        return C.parse_wifi_profile(read_all(opener, 1024 * 1024), base, path, inc)
    # Chromium Local State (os_crypt key metadata)
    if low == "local state" and C.is_local_state(base, head):
        return C.parse_local_state(read_all(opener, 4 * 1024 * 1024), base, path)
    # Chromium Login Data (SQLite) handled in _sqlite below
    return None


def _binary(opener, base, low, path, plow, size, head, limit, max_text, opts) -> Optional[dict]:
    from .linux import journal, utmp
    from .macos import fsevents, unifiedlog
    if journal.is_journal(head):
        return journal.parse(opener, base, size, limit, max_text)
    if unifiedlog.is_tracev3(head) and (low.endswith(".tracev3") or "/diagnostics/" in plow):
        from .os_common import read_all
        return unifiedlog.parse_tracev3(read_all(opener, 1024 * 1024 * 1024), base, limit, max_text)
    if fsevents.is_fsevents(low, path, head):
        from .os_common import read_all
        return fsevents.parse(read_all(opener, 1024 * 1024 * 1024), base, limit, max_text)
    k = utmp.kind_of(low, size, head)
    if k:
        from .os_common import read_all
        data = read_all(opener, 512 * 1024 * 1024)
        return utmp.parse_lastlog(data, base, limit) if k == "lastlog" else utmp.parse_utmp(data, base, k, limit)
    if head[:len(SQLITE)] == SQLITE:
        return _sqlite(opener, base, low, path, plow, size, limit, opts)
    from .windows import remote_access, shimcache, tasks, wmi
    if remote_access.is_bitmap_cache(low, head):
        from .os_common import read_all
        return remote_access.bitmap_cache(read_all(opener, 64 * 1024 * 1024), base)
    if tasks.is_job(head, size, low):
        from .os_common import read_all
        return tasks.parse_job(read_all(opener, 1024 * 1024), base)
    if low == "recentfilecache.bcf":
        from .os_common import read_all
        return shimcache.recentfilecache(read_all(opener, 64 * 1024 * 1024), base, limit)
    if wmi.is_objects_data(low):
        return wmi.scan(opener, base, size, limit)
    from .windows import defender
    if defender.is_detection_history(path, head):
        from .os_common import read_all
        return defender.detection_history(read_all(opener, 16 * 1024 * 1024), base)
    return None


def _sqlite(opener, base, low, path, plow, size, limit, opts) -> Optional[dict]:
    if low == "login data":
        from .os_common import sqlite_conn, tables
        from .windows import credentials as C
        with sqlite_conn(opener, opts) as conn:
            if "logins" not in tables(conn):
                return None
            rows = []
            try:
                cur = conn.execute("SELECT origin_url, username_value, password_value, date_created, "
                                   "date_last_used FROM logins LIMIT ?", (limit,))
                for r in cur:
                    rows.append({"origin_url": r[0], "username_value": r[1], "password_value": r[2],
                                 "date_created": r[3], "date_last_used": r[4]})
            except Exception:  # noqa: BLE001
                return None
        return C.login_data_result(rows, base)
    if low == "activitiescache.db":
        from .windows import activities
        return activities.parse(opener, base, size, limit, opts)
    if low == "wpndatabase.db":
        from .windows import activities
        return activities.parse_wpn(opener, base, size, limit, opts)
    if low in ("tcc.db", "com.apple.launchservices.quarantineeventsv2") or \
            ("/com.apple.notificationcenter/" in plow and low == "db"):
        from .macos import dbs
        return dbs.parse(opener, base, size, limit, opts)
    if low == "history.sqlite" and "/dnf/" in plow or re.match(r"history-.*\.sqlite$", low):
        from .linux import packages
        from .os_common import sqlite_conn, tables, with_generic
        with sqlite_conn(opener, opts) as conn:
            kind = packages.is_rpm_history(tables(conn))
            if not kind:
                return None
            r = packages.rpm_history(conn, kind, base, limit)
        return with_generic(opener, size, opts, base, r)
    return None


def _textual(opener, base, low, path, plow, size, ti, head, limit, opts) -> Optional[dict]:
    from .linux import cron, packages, shell, ssh, syslog
    from .macos import plists, unifiedlog
    from .windows import defender, pshistory, remote_access, tasks, usbextra
    # Windows
    if ("/tasks/" in plow or not low.count(".")) and tasks.is_task_xml(head):
        from .os_common import read_all
        return tasks.parse_xml(read_all(opener, 8 * 1024 * 1024), base, path or None)
    if defender.is_mplog(low, head):
        return defender.mplog(_text(opener), base, limit)
    # remote-access tools (parsers/remote: AnyDesk, TeamViewer, RDP files, RustDesk, UltraViewer, Splashtop, VNC ...;
    # keeps the win.remote_access artifacts of windows/remote_access.py and adds remote.* artifacts)
    from . import remote
    if remote.candidate(base, path):
        r = remote.run_text(opener, base, low, path, head, limit, lambda cap=MAX_TEXT_FILE: _text(opener, cap))
        if r is not None or low.endswith(".rdp") or remote_access.is_teamviewer_conn(low):
            return r
    if usbextra.is_setupapi(low, head):
        return usbextra.setupapi(_text(opener), base, limit)
    if pshistory.is_ps_history(low):
        return pshistory.parse(_text(opener), base, limit, _user(path))
    # Linux / Unix (also macOS)
    if shell.shell_of(base, path):
        return shell.parse(_text(opener), base, path or None, limit,
                           "macos" if re.search(r"(^|/)(Users|private/var/root)/", path) else "linux")
    if syslog.is_syslog(low, head):
        return syslog.parse(_text(opener), base, limit)
    k = cron.kind_of(path or None, base)
    if k in ("system_crontab", "anacrontab", "user_crontab"):
        return cron.crontab(_text(opener), base, path or None, k, limit)
    if k == "systemd_unit":
        return cron.systemd_unit(_text(opener, 4 * 1024 * 1024), base, path or None)
    if k in ("timezone", "localtime"):
        from .os_common import read_all
        return cron.timezone(read_all(opener, 1024 * 1024), k, path or None)
    k = ssh.kind_of(base, path or None)
    if k:
        return ssh.parse(_text(opener, 64 * 1024 * 1024), base, path or None, k, limit)
    k = packages.kind_of(low, path or None, head)
    if k == "apt":
        return packages.apt_history(_text(opener), base, limit)
    if k == "dpkg":
        return packages.dpkg_log(_text(opener), base, limit)
    if k in ("yum_log", "dnf_rpm_log"):
        return packages.yum_log(_text(opener), base, k, limit)
    # macOS
    style = unifiedlog.is_export(low, head)
    if style:
        from .os_common import read_all
        return unifiedlog.parse_export(read_all(opener, 2 * 1024 * 1024 * 1024), base, style, limit,
                                       int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000))
    if plists.launchd_kind(path) and (head[:8] == b"bplist00" or b"<plist" in head[:512] or b"<?xml" in head[:64]):
        from .os_common import read_all
        r = plists.launchd(read_all(opener, 16 * 1024 * 1024), base, path or None)
        return _with_plist_text(r, opener)
    if low.endswith(".btm") or low in ("com.apple.loginitems.plist", "backgrounditems.btm"):
        from .os_common import read_all
        return _with_plist_text(plists.login_items(read_all(opener, 64 * 1024 * 1024), base, path or None), opener)
    if plists.is_sfl(low):
        from .os_common import read_all
        return _with_plist_text(plists.sfl(read_all(opener, 64 * 1024 * 1024), base, path or None), opener)
    return None


def _with_plist_text(r: Optional[dict], opener) -> Optional[dict]:
    """Plist results: text = the artifact titles + the plist rendered as JSON (searchable)."""
    if r is None:
        return None
    import json
    import plistlib
    from .os_common import read_all
    try:
        p = plistlib.loads(read_all(opener, 64 * 1024 * 1024))
        dump = json.dumps(p, default=lambda o: o.hex() if isinstance(o, (bytes, bytearray)) else str(o),
                          ensure_ascii=False, indent=1)[:2_000_000]
    except Exception:  # noqa: BLE001
        dump = ""
    r["text"] = "\n".join(a["title"] for a in r.get("artifacts") or []) + ("\n\n" + dump if dump else "")
    return r
