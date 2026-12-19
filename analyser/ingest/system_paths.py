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
    # --- remote-access --- (analyser/extract/parsers/remote; docs/validation/remote-access-parsers.md)
    (r"/appdata/roaming/anydesk/|/programdata/anydesk/|/systemprofile/appdata/roaming/anydesk/|/\.anydesk/|"
     r"/application support/anydesk/|^/etc/anydesk/|^/var/log/anydesk\.trace$", "AnyDesk traces / conf / thumbnails"),
    (r"/teamviewer/[^/]*\.(log|txt)$|/appdata/roaming/teamviewer/|/logs/teamviewer/|^/opt/teamviewer/logfiles/|"
     r"^/var/log/teamviewer", "TeamViewer logs / connection lists (Windows / macOS / Linux)"),
    (r"/ultraviewer/[^/]*\.(log|txt|ini|xml)$", "UltraViewer logs / connection history"),
    (r"/rustdesk/(log|config)/|/logs/rustdesk/|/\.config/rustdesk/|/hoptodesk/(log|config)/|/logs/hoptodesk/|"
     r"/\.config/hoptodesk/", "RustDesk / HopToDesk logs and config"),
    (r"/splashtop/.*(log|\.txt)", "Splashtop logs (SPLog, FTCLog)"),
    (r"/screenconnect[^/]*/.*\.(log|txt|config|db)$|/connectwise control[^/]*/.*\.(log|txt|config)$",
     "ScreenConnect client logs / config"),
    (r"/(anyviewer|ammyy|aeroadmin|supremo[^/]*|zohomeeting|zoho assist|logmein[^/]*|airdroid[^/]*)/.*"
     r"\.(log|txt|ini|conf|xml|html?)$", "AnyViewer / Ammyy / AeroAdmin / Supremo / Zoho Assist / LogMeIn / AirDroid"),
    (r"/rserver3\d*/radm_log\.htm$|/radmin[^/]*/.*\.(log|txt)$", "Radmin logs"),
    (r"/realvnc[^/]*/.*\.(log|bak)|/tightvnc/.*\.log|/ultravnc/.*\.(log|ini|txt)$|(^|/)ultravnc\.ini$|"
     r"/\.vnc/|(^|/)vncserver[^/]*\.log", "VNC server / viewer logs and config"),
    (r"/chrome remote desktop/|/chrome-remote-desktop|org\.chromium\.chromoting", "Chrome Remote Desktop host"),
    (r"/microsoftcorporationii\.quickassist_[^/]+/", "Microsoft Quick Assist package"),
    (r"(^|/)[^/]+\.rdp$|/terminal server client/", "RDP connection files / client cache"),
    (r"/windows/prefetch/(rdpclip|mstsc)\.exe-[0-9a-f]{8}\.pf$", "RDP client / clipboard execution"),
    # --- end remote-access ---
    # --- document-artifacts --- (analyser/extract/parsers/documents; docs/validation/document-artifacts.md)
    (r"/microsoft\.microsoftstickynotes_[^/]+/localstate/plum\.sqlite(-wal|-shm)?$|(^|/)stickynotes\.snt$",
     "Microsoft Sticky Notes"),
    (r"/microsoft\.windowsnotepad_[^/]+/localstate/(tabstate|windowstate)/", "Windows 11 Notepad tab state"),
    (r"/notepad\+\+/(session\.xml|config\.xml|backup/|sessions/)", "Notepad++ session / unsaved backups"),
    (r"/microsoft/office/unsavedfiles/|/microsoft/office/[^/]+/officefilecache/|\.(asd|wbk|xar)$|(^|/)~\$[^/]+$",
     "Office unsaved / AutoRecover / upload cache / owner files"),
    (r"(^|/)registrymodifications\.xcu$", "LibreOffice / OpenOffice recent documents"),
    (r"/group\.com\.apple\.notes/notestore\.sqlite(-wal|-shm)?$", "Apple Notes (macOS)"),
    (r"/google/drivefs/[^/]+/(metadata_sqlite_db|mirror_metadata_sqlite(\.db)?)(-wal|-shm)?$",
     "Google Drive for desktop metadata"),
    (r"/indexeddb/https_docs\.google\.com_\d+\.indexeddb\.leveldb/", "Google Docs offline (browser IndexedDB)"),
    # --- end document-artifacts ---
    # --- media-artifacts --- (analyser/extract/parsers/media_artifacts, parsers/browser_cache)
    (r"/microsoft/windows/explorer/(thumbcache|iconcache)_[^/]+\.db$", "Windows thumbnail cache"),
    (r"(^|/)(thumbs|ehthumbs|ehthumbs_vista)\.db$", "Thumbs.db thumbnail cache"),
    (r"/com\.apple\.quicklook\.thumbnailcache/(index\.sqlite|thumbnails\.data)(-wal|-shm)?$",
     "macOS Quick Look thumbnail cache"),
    (r"(^|/)(vlc-qt-interface\.ini|ml\.xspf|mpc-hc(64)?\.ini|mpc-be(64)?\.ini|potplayer(mini)?(64)?\.ini)$",
     "media-player history files"),
    (r"/(cache|cache_data|code cache/js|media cache)/(index|data_\d|f_[0-9a-f]{6}|[0-9a-f]{16}_[0s])$",
     "Chromium disk cache"),
    (r"/cache2/entries/[0-9a-f]{40}$", "Firefox cache2 entries"),
    (r"/(cache\.db(-wal|-shm)?|fscacheddata/[^/]+)$", "WebKit / CFNetwork cache"),
    # --- end media-artifacts ---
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
