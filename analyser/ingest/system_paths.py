"""Operating-system / program paths inside disk images, and the artifact allow-list (docs/IMAGES.md §Profiles).

ONE table decides how a file found in a disk image is treated:

    classify(path) -> 'artifact' | 'bulk' | 'system' | 'user'

  * 'artifact' — matches the ARTIFACT allow-list (registry hives, event logs, prefetch, LNK, jump lists, SRUM,
                 recycle-bin $I files, $UsnJrnl:$J, $LogFile, browser/app databases ...). Always processed, in every
                 profile, even when it lives under a system path.
  * 'bulk'     — huge OS memory/metafiles (pagefile, hiberfil, swapfile, NTFS metadata files). Listed only in every
                 profile (their content is for carving, a later phase).
  * 'system'   — under an OS/program path (SYSTEM table). Listed only in the triage and user_first profiles.
  * 'user'     — everything else (user documents, $Recycle.Bin content, Users\\..., home folders ...).

Paths are file-system paths inside one volume ('/Windows/System32/x.dll'); ADS are given as
'/path/file:stream'. Matching is case-insensitive (NTFS/FAT/HFS+/APFS default behaviour; on ext the few
case-variant collisions are harmless for this purpose).
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------------------------------------------
# (regex on the lower-cased path, description). A path matching any row is an OS/program path.
SYSTEM: list[tuple[str, str]] = [
    # Windows
    (r"^/windows(/|$)", "Windows directory (incl. WinSxS, System32\\DriverStore)"),
    (r"^/program files[^/]*(/|$)", "Program Files, Program Files (x86)"),
    (r"^/programdata(/|$)", "ProgramData (known artifact locations are allow-listed)"),
    (r"^/msocache(/|$)", "Office installation cache"),
    (r"^/\$windows\.~(bt|ws)(/|$)", "Windows upgrade staging"),
    (r"^/windows\.old/windows(/|$)", "previous Windows installation (OS part)"),
    (r"^/windows\.old/program files[^/]*(/|$)", "previous Windows installation (programs)"),
    (r"^/system volume information(/|$)", "System Volume Information (VSS store files, indexer)"),
    (r"^/recovery(/|$)", "Windows recovery environment"),
    (r"^/boot(/|$)", "boot files"),
    (r"^/bootmgr$", "boot manager"),
    # macOS
    (r"^/system(/|$)", "macOS /System"),
    (r"^/library(/|$)", "macOS /Library (user ~/Library is evidence)"),
    (r"^/applications/[^/]+\.app(/|$)", "macOS application bundles"),
    (r"^/private/var/(db|folders|vm)(/|$)", "macOS private/var system state"),
    # Linux / Unix
    (r"^/usr(/|$)", "Linux /usr"),
    (r"^/lib(32|64|x32)?(/|$)", "Linux /lib"),
    (r"^/s?bin(/|$)", "Linux /bin, /sbin"),
    (r"^/var/lib(/|$)", "Linux /var/lib (logs under /var/log are evidence)"),
    (r"^/var/cache(/|$)", "Linux /var/cache"),
    (r"^/opt(/|$)", "Linux /opt"),
    (r"^/(proc|sys|dev|run|snap)(/|$)", "Linux virtual / runtime trees"),
]

# Always listed only (every profile): very large OS memory files and NTFS metadata files.
BULK: list[tuple[str, str]] = [
    (r"^/(pagefile|hiberfil|swapfile)\.sys$", "page / hibernation / swap file"),
    (r"^/\$(mft|mftmirr|volume|attrdef|bitmap|boot|badclus(:\$bad)?|secure(:\$sds)?|upcase|quota|objid|reparse)$",
     "NTFS metadata file"),
    (r"^/\$extend(/|$)(?!.*\$usnjrnl:\$j$)", "NTFS $Extend metadata"),
    (r"^/private/var/vm/(sleepimage|swapfile\d*)$", "macOS sleep image / swap"),
    (r"^/swap(file|\.img)$", "Linux swap file"),
]

# Artifact allow-list: processed in every profile, overriding SYSTEM and BULK.
ARTIFACT: list[tuple[str, str]] = [
    (r"^/windows/system32/config/(regback/)?(system|software|sam|security|default|components)(\.log[12]?)?$",
     "system registry hives (+ transaction logs)"),
    (r"(^|/)ntuser\.dat(\.log[12]?)?$", "NTUSER.DAT"),
    (r"(^|/)usrclass\.dat(\.log[12]?)?$", "UsrClass.dat"),
    (r"(^|/)amcache\.hve(\.log[12]?)?$", "Amcache.hve"),
    (r"(^|/)syscache\.hve$", "Syscache.hve"),
    (r"\.evtx$", "Windows event logs"),
    (r"^/windows/prefetch/[^/]+\.pf$", "Prefetch"),
    (r"\.lnk$", "shortcut (LNK) files"),
    (r"/(automaticdestinations|customdestinations)/[^/]+$", "jump lists"),
    (r"(^|/)srudb\.dat$", "SRUM database"),
    (r"^/windows/system32/sru/", "SRUM folder"),
    (r"/\$recycle\.bin/[^/]+/\$i[^/]*$", "recycle bin $I files"),
    (r"^/\$extend/\$usnjrnl:\$j$", "USN change journal ($UsnJrnl:$J)"),
    (r"^/\$logfile$", "NTFS $LogFile (phase 3)"),
    (r"^/windows/system32/tasks/", "scheduled tasks"),
    (r"^/windows/tasks/", "legacy scheduled tasks"),
    (r"^/windows/inf/setupapi[^/]*\.log$", "setupapi device logs"),
    (r"^/windows/system32/drivers/etc/(hosts|lmhosts|networks)$", "hosts file"),
    (r"^/windows/system32/wbem/repository/", "WMI repository"),
    (r"^/windows/system32/logfiles/", "system log files (firewall, SUM ...)"),
    (r"^/programdata/microsoft/windows/start menu/programs/startup/", "all-users startup folder"),
    (r"^/programdata/microsoft/search/data/applications/windows/windows\.edb$", "Windows Search index"),
    (r"^/programdata/microsoft/windows defender/support/", "Defender logs"),
    (r"^/programdata/microsoft/windows/wer/", "Windows Error Reporting"),
    (r"(^|/)(history|places|cookies|favicons|web data|login data|top sites|shortcuts|network action predictor)"
     r"(\.sqlite)?$", "browser databases"),
    (r"\.(sqlite|sqlite3|sqlitedb|db|db3)$", "application databases (SQLite)"),
    (r"\.(plist)$", "macOS property lists"),
    (r"^/var/log/", "Unix logs"),
    (r"^/private/var/log/", "macOS logs"),
    (r"^/library/(logs|preferences)/", "macOS system logs and preferences"),
    (r"^/etc/(passwd|group|shadow|hosts|hostname|fstab|crontab)$", "Unix account / host configuration"),
    # --- os-artifacts --- (analyser/extract/parsers/windows|macos|linux; docs/validation/os-artifacts.md)
    (r"^/programdata/microsoft/windows defender/scans/history/", "Defender detection history"),
    (r"(^|/)activitiescache\.db(-wal|-shm)?$", "Windows Timeline (ActivitiesCache.db)"),
    (r"(^|/)wpndatabase\.db(-wal|-shm)?$", "Windows notifications database"),
    (r"(^|/)recentfilecache\.bcf$", "RecentFileCache.bcf (Windows 7 program execution)"),
    (r"(^|/)consolehost_history\.txt$", "PowerShell console history"),
    (r"^/program files[^/]*/teamviewer/(connections(_incoming)?\.txt|[^/]*logfile[^/]*\.log)$", "TeamViewer logs"),
    (r"^/programdata/anydesk/", "AnyDesk service logs"),
    (r"(^|/)(ad|ad_svc)\.trace$|(^|/)anydesk/connection_trace\.txt$", "AnyDesk trace / connection logs"),
    (r"(^|/)default\.rdp$|/terminal server client/cache/", "RDP client settings / bitmap cache"),
    (r"^/private/var/db/(diagnostics|uuidtext)/", "macOS unified logs (tracev3 + uuidtext)"),
    (r"(^|/)\.fseventsd/", "macOS FSEvents"),
    (r"^/private/var/db/com\.apple\.backgroundtaskmanagement/|\.btm$", "macOS login / background items"),
    (r"/com\.apple\.notificationcenter/db2?/db(-wal|-shm)?$", "macOS Notification Center database"),
    (r"(^|/)com\.apple\.launchservices\.quarantineeventsv2(-wal|-shm)?$", "macOS quarantine events"),
    (r"\.sfl[23]?$", "macOS recent items (shared file lists)"),
    (r"(^|/)\.(bash|zsh|sh|ksh|mysql|psql|python)_history$|(^|/)\.zsh_sessions/|/fish/fish_history$",
     "shell / interpreter history"),
    (r"^/etc/(cron\.(d|daily|hourly|weekly|monthly)/|anacrontab$)|^/var/spool/cron/", "cron jobs"),
    (r"^/etc/ssh/|(^|/)\.ssh/(known_hosts|authorized_keys2?|config)$", "SSH configuration / keys"),
    (r"^/etc/systemd/system/", "systemd units (persistence)"),
    (r"^/etc/(timezone|localtime)$", "system time zone"),
    (r"^/var/lib/(dnf|yum/history)/", "dnf / yum transaction history"),
    (r"^/run/log/journal/", "volatile systemd journal"),
    # --- end os-artifacts ---
]

_SYS = [re.compile(p) for p, _ in SYSTEM]
_BULK = [re.compile(p) for p, _ in BULK]
_ART = [re.compile(p) for p, _ in ARTIFACT]


def _norm(path: str) -> str:
    p = (path or "").replace("\\", "/").lower()
    if not p.startswith("/"):
        p = "/" + p
    while "//" in p:
        p = p.replace("//", "/")
    return p


def is_artifact(path: str) -> bool:
    p = _norm(path)
    return any(r.search(p) for r in _ART)


def is_bulk(path: str) -> bool:
    p = _norm(path)
    return any(r.search(p) for r in _BULK)


def is_system(path: str) -> bool:
    p = _norm(path)
    return any(r.search(p) for r in _SYS)


def classify(path: str) -> str:
    """'artifact' | 'bulk' | 'system' | 'user' for a path inside a volume."""
    p = _norm(path)
    if any(r.search(p) for r in _ART):
        return "artifact"
    if any(r.search(p) for r in _BULK):
        return "bulk"
    if any(r.search(p) for r in _SYS):
        return "system"
    return "user"


def reason(path: str) -> str | None:
    """Human description of the table row that matched (for meta.listed_reason / reports)."""
    p = _norm(path)
    for table, rx in ((ARTIFACT, _ART), (BULK, _BULK), (SYSTEM, _SYS)):
        for (_, desc), r in zip(table, rx):
            if r.search(p):
                return desc
    return None
