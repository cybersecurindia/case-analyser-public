"""Targeted module ``remote_access``: remote-control tools and the files moved through them.

Selected for content analysis (everything else is listed with its file-system metadata only):
  * the remote tools' own logs / configuration / databases (patterns below, plus every ``PATH_PATTERNS`` declared by
    the remote-access parser modules: analyser/extract/parsers/remote/*, parsers/windows/remote_access.py,
    parsers/mobile/android|ios/remote_apps.py - imported when present);
  * correlation sources used by analyser/features/remote_access.py to tie a transfer to files on disk and to
    execution: registry hives, event logs (Security, System, Application, TerminalServices / RemoteDesktopServices,
    WinRM, PowerShell, Task Scheduler), $UsnJrnl:$J, $LogFile, LNK + Jump Lists, Prefetch, SRUM, Amcache, RDP bitmap
    cache, PowerShell history, scheduled tasks;
  * on phones: the remote apps' data folders, package / usage databases, SMS and payment-app databases (fraud
    indicators: a session followed by a bank SMS or a UPI transaction is shown as a lead).
$MFT content is not parsed separately: the file-system walk records every entry's MFT metadata anyway.
"""
from __future__ import annotations

import importlib
import pkgutil

from . import PathPattern, TargetModule

VERSION = "1.0.0"

W, M, L, A, I, ANY = "windows", "macos", "linux", "android", "ios", "any"

# (platform, glob, description)
_OWN: list[tuple[str, str, str]] = [
    # ---------------------------------------------------------------- Windows: remote tools
    (W, "ProgramData/AnyDesk/**", "AnyDesk service logs / config (ad_svc.trace, connection_trace.txt, service.conf)"),
    (W, "Users/*/AppData/Roaming/AnyDesk/**", "AnyDesk user logs, file-transfer trace, chat, user.conf"),
    (W, "Windows/SysWOW64/config/systemprofile/AppData/Roaming/AnyDesk/**", "AnyDesk (SYSTEM profile)"),
    (W, "Windows/System32/config/systemprofile/AppData/Roaming/AnyDesk/**", "AnyDesk (SYSTEM profile)"),
    (W, "Program Files*/AnyDesk*/**", "AnyDesk installation"),
    (W, "Program Files*/TeamViewer/**", "TeamViewer logs (Connections_incoming.txt, *_Logfile.log)"),
    (W, "Users/*/AppData/Roaming/TeamViewer/**", "TeamViewer user logs (Connections.txt, TeamViewer*_Logfile.log)"),
    (W, "Users/*/AppData/Local/TeamViewer/**", "TeamViewer user data"),
    (W, "ProgramData/TeamViewer/**", "TeamViewer service data"),
    (W, "Program Files*/UltraViewer/**", "UltraViewer logs (ConnectionLog.Log) and config"),
    (W, "Users/*/AppData/Roaming/UltraViewer/**", "UltraViewer user data"),
    (W, "Users/*/AppData/Roaming/RustDesk/**", "RustDesk logs / config"),
    (W, "Windows/ServiceProfiles/LocalService/AppData/Roaming/RustDesk/**", "RustDesk service logs / config"),
    (W, "Program Files*/RustDesk/**", "RustDesk installation"),
    (W, "Users/*/AppData/Roaming/HopToDesk/**", "HopToDesk logs / config"),
    (W, "Users/*/AppData/Roaming/AirDroid*/**", "AirDroid desktop client"),
    (W, "Users/*/AppData/Local/AirDroid*/**", "AirDroid desktop client"),
    (W, "Program Files*/AirDroid*/**", "AirDroid desktop client"),
    (W, "ProgramData/Splashtop/**", "Splashtop service data"),
    (W, "Program Files*/Splashtop/**", "Splashtop logs (SPLog.txt)"),
    (W, "Program Files*/ScreenConnect Client*/**", "ConnectWise ScreenConnect client"),
    (W, "ProgramData/ScreenConnect Client*/**", "ConnectWise ScreenConnect client data"),
    (W, "Users/*/AppData/Local/Apps/2.0/**/ScreenConnect*", "ScreenConnect ClickOnce client"),
    (W, "ProgramData/AnyViewer/**", "AnyViewer logs"),
    (W, "Program Files*/AnyViewer/**", "AnyViewer installation / logs"),
    (W, "ProgramData/AMMYY/**", "Ammyy Admin logs"),
    (W, "ProgramData/AeroAdmin/**", "AeroAdmin logs"),
    (W, "Users/*/AppData/Roaming/AeroAdmin/**", "AeroAdmin user data"),
    (W, "ProgramData/SupremoRemoteDesktop/**", "Supremo logs"),
    (W, "Program Files*/Supremo*/**", "Supremo installation"),
    (W, "Windows/SysWOW64/rserver30/**", "Radmin server logs"),
    (W, "Windows/System32/rserver30/**", "Radmin server logs"),
    (W, "ProgramData/RealVNC-Service/**", "RealVNC server logs"),
    (W, "Users/*/AppData/Local/RealVNC/**", "RealVNC viewer data"),
    (W, "Program Files*/uvnc bvba/**", "UltraVNC (mslogon.log, ultravnc.ini)"),
    (W, "Program Files*/TightVNC/**", "TightVNC"),
    (W, "Users/*/AppData/Local/Google/Chrome Remote Desktop/**", "Chrome Remote Desktop host"),
    (W, "ProgramData/Google/Chrome Remote Desktop/**", "Chrome Remote Desktop host"),
    (W, "ProgramData/Zoho*/**", "Zoho Assist"),
    (W, "Users/*/AppData/Local/ZohoMeeting/**", "Zoho Assist"),
    (W, "ProgramData/LogMeIn/**", "LogMeIn logs"),
    (W, "ProgramData/RemotePC*/**", "RemotePC"),
    (W, "Users/*/AppData/Local/Packages/MicrosoftCorporationII.QuickAssist_*/**", "Quick Assist"),
    (W, "Program Files*/Mesh Agent/**", "MeshCentral agent"),
    # ---------------------------------------------------------------- distinctive log names anywhere (copied logs)
    (ANY, "ad.trace", "AnyDesk trace (any location)"),
    (ANY, "ad_svc.trace", "AnyDesk service trace (any location)"),
    (ANY, "connection_trace.txt", "AnyDesk connection trace (any location)"),
    (ANY, "file_transfer_trace.txt", "AnyDesk file-transfer trace (any location)"),
    (ANY, "Connections_incoming.txt", "TeamViewer incoming connections (any location)"),
    (ANY, "TeamViewer*_Logfile*.log", "TeamViewer log (any location)"),
    (ANY, "ConnectionLog.Log", "UltraViewer connection log (any location)"),
    (ANY, "rustdesk*.log", "RustDesk log (any location)"),
    # ---------------------------------------------------------------- Windows: RDP + correlation sources
    (W, "Users/*/AppData/Local/Microsoft/Terminal Server Client/**", "RDP bitmap cache"),
    (ANY, "*.rdp", "RDP connection files (Default.rdp ...)"),
    (W, "Windows/System32/config/SYSTEM", "SYSTEM hive (services, USB, time zone)"),
    (W, "Windows/System32/config/SOFTWARE", "SOFTWARE hive (installed programs, firewall rules)"),
    (W, "Windows/System32/config/SAM", "SAM hive (accounts)"),
    (W, "Windows/System32/config/SECURITY", "SECURITY hive"),
    (W, "Windows/System32/config/*.LOG*", "registry transaction logs"),
    (W, "Users/*/NTUSER.DAT", "user hive (Terminal Server Client MRU, UserAssist, RecentDocs)"),
    (W, "Users/*/NTUSER.DAT.LOG*", "user hive transaction logs"),
    (W, "Users/*/AppData/Local/Microsoft/Windows/UsrClass.dat", "UsrClass.dat (ShellBags)"),
    (W, "Users/*/AppData/Local/Microsoft/Windows/UsrClass.dat.LOG*", "UsrClass.dat transaction logs"),
    (W, "Windows/AppCompat/Programs/Amcache.hve", "Amcache (program execution / installation)"),
    (W, "Windows/AppCompat/Programs/Amcache.hve.LOG*", "Amcache transaction logs"),
    (W, "Windows/System32/winevt/Logs/Security.evtx", "Security log (4624 type 10, 4778/4779 ...)"),
    (W, "Windows/System32/winevt/Logs/System.evtx", "System log (service installs 7045 ...)"),
    (W, "Windows/System32/winevt/Logs/Application.evtx", "Application log (AnyDesk / TeamViewer events)"),
    (W, "Windows/System32/winevt/Logs/*TerminalServices*.evtx", "TerminalServices logs (RDP 21/24/25, 1149)"),
    (W, "Windows/System32/winevt/Logs/*RemoteDesktopServices*.evtx", "RemoteDesktopServices (RdpCoreTS) logs"),
    (W, "Windows/System32/winevt/Logs/*WinRM*.evtx", "WinRM log"),
    (W, "Windows/System32/winevt/Logs/*PowerShell*.evtx", "PowerShell logs"),
    (W, "Windows/System32/winevt/Logs/*TaskScheduler*.evtx", "Task Scheduler log"),
    (W, "Windows/System32/winevt/Logs/*Firewall*.evtx", "Windows Firewall log (rules added for remote tools)"),
    (W, "Windows/System32/winevt/Logs/*Bits-Client*.evtx", "BITS client log (downloads)"),
    (W, "Windows/System32/winevt/Logs/*Shell-Core*.evtx", "Shell-Core log (Run keys executed)"),
    (W, "$Extend/$UsnJrnl:$J", "USN change journal (file created / renamed after a transfer)"),
    (W, "$LogFile", "NTFS $LogFile"),
    (W, "Windows/Prefetch/*.pf", "Prefetch (program execution, rdpclip.exe ...)"),
    (W, "*.lnk", "LNK shortcut files (files opened after a transfer)"),
    (W, "Users/*/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*", "Jump Lists"),
    (W, "Users/*/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*", "Jump Lists"),
    (W, "Windows/System32/sru/**", "SRUM (network use per application)"),
    (W, "Users/*/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt",
     "PowerShell console history"),
    (W, "Windows/System32/Tasks/**", "scheduled tasks"),
    (W, "Windows/Tasks/**", "legacy scheduled tasks"),
    (W, "Windows/System32/drivers/etc/hosts", "hosts file"),
    (W, "Windows/System32/LogFiles/Firewall/*", "firewall text log"),
    (W, "Users/*/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/**", "user startup folder"),
    (W, "ProgramData/Microsoft/Windows/Start Menu/Programs/Startup/**", "all-users startup folder"),
    (W, "Windows/inf/setupapi.dev.log", "device installation log"),
    # ---------------------------------------------------------------- macOS
    (M, "Users/*/.anydesk/**", "AnyDesk (macOS) trace / config"),
    (M, "Users/*/Library/Application Support/AnyDesk/**", "AnyDesk (macOS)"),
    (M, "Library/Application Support/AnyDesk/**", "AnyDesk (macOS, system)"),
    (M, "Users/*/Library/Logs/TeamViewer/**", "TeamViewer (macOS) logs"),
    (M, "Library/Logs/TeamViewer/**", "TeamViewer (macOS) logs"),
    (M, "Library/Application Support/TeamViewer/**", "TeamViewer (macOS) data"),
    (M, "Users/*/Library/Preferences/com.teamviewer*", "TeamViewer preferences"),
    (M, "Library/Preferences/com.teamviewer*", "TeamViewer preferences"),
    (M, "Users/*/Library/Logs/RustDesk/**", "RustDesk (macOS) logs"),
    (M, "Users/*/Library/Preferences/com.carriez.RustDesk/**", "RustDesk (macOS) config"),
    (M, "Users/*/Library/Containers/com.apple.ScreenSharing/**", "macOS Screen Sharing"),
    (M, "Users/*/Library/Preferences/com.apple.ScreenSharing*", "macOS Screen Sharing preferences"),
    (M, "Library/Preferences/com.apple.RemoteManagement*", "Apple Remote Desktop / Remote Management"),
    (M, "Library/Preferences/com.apple.RemoteDesktop*", "Apple Remote Desktop"),
    (M, "private/var/log/system.log*", "macOS system log"),
    (M, "private/var/log/install.log*", "macOS install log"),
    (M, "Users/*/Library/Application Support/com.apple.sharedfilelist/**", "recent items"),
    (M, "Users/*/Library/Preferences/com.apple.LaunchServices.QuarantineEventsV2*", "quarantine events"),
    (M, "Users/*/Library/Application Support/Knowledge/knowledgeC.db*", "app usage (KnowledgeC)"),
    (M, "private/var/db/CoreDuet/Knowledge/knowledgeC.db*", "app usage (KnowledgeC)"),
    # ---------------------------------------------------------------- Linux
    (L, "home/*/.anydesk/**", "AnyDesk (Linux) trace / config"),
    (L, "root/.anydesk/**", "AnyDesk (Linux, root)"),
    (L, "etc/anydesk/**", "AnyDesk (Linux) service config"),
    (L, "var/log/anydesk*", "AnyDesk (Linux) service trace"),
    (L, "var/log/teamviewer*/**", "TeamViewer (Linux) logs"),
    (L, "home/*/.local/share/teamviewer*/**", "TeamViewer (Linux) user logs"),
    (L, "opt/teamviewer/logfiles/**", "TeamViewer (Linux) logs"),
    (L, "home/*/.config/rustdesk/**", "RustDesk (Linux) config"),
    (L, "home/*/.local/share/logs/RustDesk/**", "RustDesk (Linux) logs"),
    (L, "home/*/.vnc/**", "VNC"),
    (L, "var/log/auth.log*", "authentication log (ssh / xrdp logins)"),
    (L, "var/log/secure*", "authentication log"),
    (L, "var/log/xrdp*", "xrdp logs"),
    (L, "var/log/wtmp", "login records"),
    (L, "var/log/btmp", "failed login records"),
    (L, "var/log/lastlog", "last logins"),
    (L, "var/log/journal/**", "systemd journal"),
    (L, "home/*/.bash_history", "shell history"),
    (L, "root/.bash_history", "shell history"),
    (L, "home/*/.zsh_history", "shell history"),
    # ---------------------------------------------------------------- Android (FFS / logical / backups)
    (A, "data/data/com.anydesk.*/**", "AnyDesk (Android) app data"),
    (A, "data/data/com.teamviewer.*/**", "TeamViewer / QuickSupport (Android) app data"),
    (A, "data/data/com.carriez.flutter_hbb/**", "RustDesk (Android) app data"),
    (A, "data/data/com.sand.airdroid*/**", "AirDroid (Android) app data"),
    (A, "data/data/com.sand.airmirror/**", "AirMirror (Android) app data"),
    (A, "data/data/com.sand.remotesupport*/**", "AirDroid Remote Support"),
    (A, "data/data/com.splashtop.*/**", "Splashtop (Android)"),
    (A, "data/data/com.google.chromeremotedesktop/**", "Chrome Remote Desktop (Android)"),
    (A, "data/data/com.microsoft.rdc.*/**", "Microsoft Remote Desktop (Android)"),
    (A, "data/data/com.realvnc.*/**", "RealVNC (Android)"),
    (A, "data/data/com.zoho.assist*/**", "Zoho Assist (Android)"),
    (A, "data/data/com.hoptodesk*/**", "HopToDesk (Android)"),
    (A, "data/data/com.aeroadmin*/**", "AeroAdmin (Android)"),
    (A, "data/data/com.anyviewer*/**", "AnyViewer (Android)"),
    (A, "data/data/com.ultraviewer*/**", "UltraViewer (Android)"),
    (A, "data/user/0/com.anydesk.*/**", "AnyDesk (Android) app data"),
    (A, "data/user/0/com.teamviewer.*/**", "TeamViewer (Android) app data"),
    (A, "data/user/0/com.carriez.flutter_hbb/**", "RustDesk (Android) app data"),
    (A, "data/user/0/com.sand.airdroid*/**", "AirDroid (Android) app data"),
    (A, "data/user_de/0/com.anydesk.*/**", "AnyDesk (Android) device-protected data"),
    (A, "data/media/0/Android/data/com.anydesk.*/**", "AnyDesk (Android) external data"),
    (A, "data/media/0/Android/data/com.teamviewer.*/**", "TeamViewer (Android) external data"),
    (A, "data/media/0/Android/data/com.sand.airdroid*/**", "AirDroid (Android) external data"),
    (A, "media/0/Android/data/com.anydesk.*/**", "AnyDesk (Android) external data"),
    (A, "media/0/Android/data/com.teamviewer.*/**", "TeamViewer (Android) external data"),
    (A, "sdcard/Android/data/com.anydesk.*/**", "AnyDesk (Android) external data"),
    (A, "sdcard/Android/data/com.teamviewer.*/**", "TeamViewer (Android) external data"),
    (A, "data/media/0/AirDroid/**", "AirDroid received files folder"),
    (A, "media/0/AirDroid/**", "AirDroid received files folder"),
    (A, "sdcard/AirDroid/**", "AirDroid received files folder"),
    (A, "data/media/0/AnyDesk/**", "AnyDesk received files folder"),
    (A, "data/media/0/TeamViewer/**", "TeamViewer received files folder"),
    (A, "data/system/packages.xml", "installed packages (install times, permissions)"),
    (A, "data/system/packages.list", "installed packages"),
    (A, "data/system/usagestats/**", "app usage statistics"),
    (A, "data/system_ce/0/usagestats/**", "app usage statistics"),
    (A, "data/system/notification_log.db*", "notification log"),
    (A, "data/system_ce/0/accounts_ce.db*", "accounts"),
    (A, "data/data/com.android.providers.telephony/databases/mmssms.db*", "SMS / MMS (bank alerts)"),
    (A, "data/user_de/0/com.android.providers.telephony/databases/mmssms.db*", "SMS / MMS (bank alerts)"),
    (A, "data/data/com.google.android.apps.messaging/databases/bugle_db*", "Google Messages (bank alerts)"),
    (A, "data/data/com.samsung.android.messaging/databases/**", "Samsung Messages"),
    (A, "data/data/com.android.providers.contacts/databases/calllog.db*", "call log"),
    (A, "data/data/com.android.providers.contacts/databases/contacts2.db*", "contacts / call log"),
    (A, "data/data/com.phonepe.app/databases/**", "PhonePe transactions"),
    (A, "data/data/net.one97.paytm/databases/**", "Paytm transactions"),
    (A, "data/data/com.google.android.apps.nbu.paisa.user/**", "Google Pay India"),
    (A, "data/data/in.org.npci.upiapp/**", "BHIM UPI"),
    (A, "data/data/in.amazon.mShop.android.shopping/databases/**", "Amazon Pay"),
    (A, "data/data/com.mobikwik_new/**", "MobiKwik"),
    (A, "data/data/com.freecharge.android/**", "Freecharge"),
    (A, "data/data/com.sbi.lotusintouch/**", "SBI YONO"),
    (A, "data/data/com.csam.icici.bank.imobile/**", "ICICI iMobile"),
    (A, "data/data/com.snapwork.hdfc/**", "HDFC Bank"),
    (A, "data/data/com.axis.mobile/**", "Axis Mobile"),
    # Android backups (ADB / Huawei / logical) use app/<package>/ and apps/<package>/ roots
    (A, "apps/com.anydesk.*/**", "AnyDesk (Android backup)"),
    (A, "apps/com.teamviewer.*/**", "TeamViewer (Android backup)"),
    (A, "apps/com.sand.airdroid*/**", "AirDroid (Android backup)"),
    (A, "apps/com.carriez.flutter_hbb/**", "RustDesk (Android backup)"),
    (A, "apps/com.android.providers.telephony/**", "SMS (Android backup)"),
    # ---------------------------------------------------------------- iOS (FFS paths + iTunes domain paths)
    (I, "AppDomain-com.anydesk.*/**", "AnyDesk (iOS backup domain)"),
    (I, "AppDomain-com.teamviewer.*/**", "TeamViewer (iOS backup domain)"),
    (I, "AppDomain-com.sand.airdroid*/**", "AirDroid (iOS backup domain)"),
    (I, "AppDomain-com.carriez.*/**", "RustDesk (iOS backup domain)"),
    (I, "AppDomain-com.splashtop.*/**", "Splashtop (iOS backup domain)"),
    (I, "AppDomainGroup-group.com.anydesk*/**", "AnyDesk app group"),
    (I, "AppDomainGroup-group.com.teamviewer*/**", "TeamViewer app group"),
    (I, "AppDomain-com.phonepe.*/**", "PhonePe (iOS)"),
    (I, "AppDomain-net.one97.paytm/**", "Paytm (iOS)"),
    (I, "AppDomain-com.google.paisa/**", "Google Pay India (iOS)"),
    (I, "HomeDomain/Library/SMS/sms.db*", "SMS / iMessage (bank alerts)"),
    (I, "private/var/mobile/Library/SMS/sms.db*", "SMS / iMessage (bank alerts)"),
    (I, "Library/SMS/sms.db*", "SMS / iMessage"),
    (I, "private/var/mobile/Library/CallHistoryDB/**", "call history"),
    (I, "HomeDomain/Library/CallHistoryDB/**", "call history"),
    (I, "private/var/mobile/Library/CoreDuet/Knowledge/knowledgeC.db*", "app usage (KnowledgeC)"),
    (I, "private/var/mobile/Library/FrontBoard/applicationState.db*", "app container map (bundle id -> container)"),
    (I, "private/var/installd/Library/Logs/MobileInstallation/**", "app install log"),
    (I, "private/var/mobile/Containers/Data/Application/*/.com.apple.mobile_container_manager.metadata.plist",
     "app container identity (bundle id)"),
]

# parser modules that may declare PATH_PATTERNS (owned by the parser agents; optional)
_PARSER_PACKAGES = ["analyser.extract.parsers.remote"]
_PARSER_MODULES = ["analyser.extract.parsers.windows.remote_access",
                   "analyser.extract.parsers.mobile.android.remote_apps",
                   "analyser.extract.parsers.mobile.ios.remote_apps"]


def _fn(pp: PathPattern | None) -> PathPattern | None:
    """Parser modules written with fnmatch semantics ('*' crosses '/'): a glob without '**' that starts with '*/' or
    ends with '/*' is read as '**/...' / '.../**' so files deeper in the folder are selected too."""
    if pp is None or "**" in pp.glob:
        return pp
    g = pp.glob
    if g.startswith("*/"):
        g = "**/" + g[2:]
    if g.endswith("/*"):
        g = g[:-2] + "/**"
    return PathPattern(g, pp.platform, pp.description, pp.source) if g != pp.glob else pp


def _coerce(p, source: str) -> PathPattern | None:
    return _fn(_coerce1(p, source))


def _coerce1(p, source: str) -> PathPattern | None:
    """Accepts 'glob', (platform, glob[, desc]), (glob, platform[, desc]), {'platform', 'pattern'|'glob', ...}."""
    try:
        if isinstance(p, PathPattern):
            return p
        if isinstance(p, str):
            return PathPattern(p, ANY, "", source) if p.strip() else None
        if isinstance(p, dict):
            g = p.get("pattern") or p.get("glob") or p.get("path")
            if not g:
                return None
            return PathPattern(str(g), str(p.get("platform") or ANY).lower(), str(p.get("description") or p.get("what") or p.get("app") or ""), source)
        if isinstance(p, (tuple, list)) and len(p) >= 2:
            a, b = str(p[0]), str(p[1])
            desc = str(p[2]) if len(p) > 2 else ""
            plats = {"windows", "macos", "linux", "android", "ios", "any", "*", "all"}
            if a.lower() in plats:
                plat, g = a.lower(), b
            elif b.lower() in plats:
                plat, g = b.lower(), a
            else:
                plat, g = ANY, a
            return PathPattern(g, ANY if plat in ("*", "all") else plat, desc, source)
    except Exception:  # noqa: BLE001
        return None
    return None


def parser_patterns() -> tuple[list[PathPattern], list[str]]:
    """PATH_PATTERNS declared by the remote-access parser modules (missing modules are skipped)."""
    names: list[str] = []
    for pkg in _PARSER_PACKAGES:
        try:
            p = importlib.import_module(pkg)
            names += [f"{pkg}.{m.name}" for m in pkgutil.iter_modules(p.__path__)]
            names.append(pkg)
        except ImportError:
            continue
    names += _PARSER_MODULES
    out: list[PathPattern] = []
    used: list[str] = []
    for n in names:
        try:
            m = importlib.import_module(n)
        except Exception:  # noqa: BLE001 - optional parser module (not written yet / broken): never blocks ingest
            continue
        pats = getattr(m, "PATH_PATTERNS", None)
        if not pats:
            continue
        k = 0
        for p in pats:
            pp = _coerce(p, n.rsplit(".", 1)[-1])
            if pp is not None:
                out.append(pp)
                k += 1
        if k:
            used.append(n)
    return out, used


def _build() -> TargetModule:
    own = [PathPattern(g, plat, d, "remote_access module") for plat, g, d in _OWN]
    extra, used = parser_patterns()
    seen, pats = set(), []
    for p in own + extra:
        key = (p.glob.lower(), p.platform)
        if key not in seen:
            seen.add(key)
            pats.append(p)
    return TargetModule(
        id="remote_access", short="Remote access", version=VERSION,
        label="Remote access & file transfers",
        examples="AnyDesk, TeamViewer, UltraViewer, RDP, RustDesk, AirDroid, Splashtop, ScreenConnect, VNC, "
                 "Chrome Remote Desktop, Quick Assist …",
        description="Remote-control sessions and the files moved through them, with the evidence needed to "
                    "corroborate them: registry hives, event logs, USN journal, LNK / Jump Lists, Prefetch, SRUM; on "
                    "phones the remote apps' data, SMS and payment-app databases.",
        path_patterns=tuple(pats), always_hives=True,
        features=("remote_access", "windows_artifacts", "os_artifacts", "app_finder"),
        artifact_types=("remote.session", "remote.file_transfer", "remote.tool"),
        pattern_sources=tuple(used))


MODULE = _build()
