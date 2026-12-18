# OS artifacts: Windows additions, macOS, Linux

This document covers the OS artifact parsers added to bring Case Analyser closer to AXIOM, X-Ways, EnCase and FTK.
It describes what each parser reads, how it reads it, how times are handled, and what still needs testing on real
data. All tests use synthetic inputs that the tests generate from the documented formats. No real logs or personal
data are committed.

* Code: `analyser/extract/parsers/os_dispatch.py`, which recognises and dispatches items. It is called from
  `parsers/windows/__init__.run` after the existing Windows recognisers. The other modules are:
  `parsers/windows/{shimcache,tasks,activities,defender,remote_access,wmi,usbextra,pshistory,regextra}.py`, the
  curated additions in `parsers/windows/evtx.py`, `parsers/macos/*`, `parsers/linux/*`, and the shared helpers in
  `parsers/os_common.py` (SQLite copy with WAL sidecars, a pure-Python LZ4 block decoder, and time helpers).
* Features:
  * `analyser/features/windows_artifacts.py` gains the new families and the new local-time conversions.
  * `analyser/features/os_artifacts.py` provides the `GET /api/cases/{c}/os-artifacts/summary` endpoint and converts
    package-log times using `/etc/timezone` at finalise.
* Ingest: the paths below were added to the artifact allow-list in `analyser/ingest/system_paths.py` (`# --- os-artifacts ---`).
  This means they are extracted from disk images even under the triage and user-first profiles, which only list
  system files.
* Tests: `tests/test_os_artifacts_{windows,linux,macos,ingest}.py`.

## Principles

* **Recognition by content first.** Signatures and structure decide what a file is: journal `LPKSHHRH`, tracev3
  chunk 0x1000, FSEvents `1SLD/2SLD/3SLD`, utmp record size, SQLite table sets, and the task XML namespace. Fixed
  names or paths are used only for formats without a signature: shell histories, MPLog, AnyDesk and TeamViewer logs,
  crontabs, and SSH files.
* **Nothing is lost.** If a parser does not recognise an item, or fails on it, the generic extractor runs as before.
  For SQLite artifacts the generic SQLite extraction (table list, row text, WAL and journal recovery) also runs, and
  its output is merged with the parser's.
* **Times.** Every `ts` is UTC epoch seconds. Each artifact carries a `ts_basis` that says which field the time came
  from. Times recorded in local time without a zone are kept as `*_local` strings with `local_time_fields` and
  `ts` = None. They are converted only at finalise, and only when the zone of the same evidence is known: the SYSTEM
  hive TimeZoneInformation for Windows, `/etc/timezone` for Linux. A converted value is labelled
  `time_conversion: DERIVED …` and the conversion is audited. Formats that store no time keep `ts` = None and
  explain why in their notes.
* **Assumed zones are flagged.** AnyDesk and TeamViewer connection files are read as UTC, as public DFIR research
  reports, and carry `time_basis_assumed: true`. Check them against a known event before relying on them.
* **Heuristics are labelled.** Flags such as `suspicious_pattern` (shell and PowerShell keywords), WMI
  `known_default`, launchd `third_party` and TaskCache `hidden_no_sd` are investigative aids, not findings.

## Windows

| Artifact | Source | Type | Time basis | Level |
|---|---|---|---|---|
| ShimCache / AppCompatCache | SYSTEM `ControlSet00N\Control\Session Manager\AppCompatCache` (XP `AppCompatibility`). Formats: XP, 2003/Vista/2008 x86/x64, 7/2008R2 x86/x64, 8.0, 8.1, 10/11 (0x30/0x34 header) | `win.shimcache` | File last-modified time from $SI, **not** execution. Position 0 = newest. Win7 insert flag 0x2 = executed. Win10 data flag is shown but unverified | full |
| RecentFileCache.bcf | `Windows\AppCompat\Programs` (Win7) | `win.amcache` (kind recentfilecache) | none stored | full |
| Windows Timeline | `ActivitiesCache.db`: `Activity` + `ActivityOperation` (app, display text, content URI, duration, clipboard text) | `win.activity` | StartTime (UTC) | full |
| Scheduled tasks | Task XML (`System32\Tasks`, UTF-16), legacy `.job`, SOFTWARE `Schedule\TaskCache` (Tree + Tasks: actions blob, DynamicInfo created / last run / last success). Tree entries without SD are flagged `hidden_no_sd` | `win.task` | XML RegistrationInfo/Date (local, converted at finalise) · DynamicInfo FILETIME (UTC) · .job last run (local) | full (Actions blob best effort) |
| Task EVTX | Security 4698–4702 · TaskScheduler/Operational 106/129/140/141/200/201 | `win.event` category task | record time (UTC) | full |
| Microsoft Defender | MPLog: detections, SDN hash queries (SHA-1 / SHA-256), processes seen (performance lines), exclusion / RTP changes · Detection History files (string extraction) · EVTX 1006/1015/1116/1117/1118/1119/5001/5004/5007/5010/5012/5013/1013 | `win.defender`, `win.event` | MPLog line time (UTC) · Detection History: none decoded (use the file's created time) | MPLog full · Detection History best effort |
| AnyDesk | `ad.trace` / `ad_svc.trace` (incoming request + remote ID, "Logged in from IP", auth, remote OS / version, file transfer) · `connection_trace.txt` | `win.remote_access` | trace time, **assumed UTC** (flagged) | full |
| TeamViewer | `Connections_incoming.txt` / `Connections.txt` (remote ID, name, start, end, local user, type) · `TeamViewer*_Logfile.log` (participant / incoming / punch lines) | `win.remote_access` | connections: **assumed UTC** (flagged) · log: local, converted at finalise | full |
| RDP (client) | NTUSER `Terminal Server Client\Default` MRU + `Servers\<host>` UsernameHint · `*.rdp` files · bitmap cache presence and tile count (`Cache????.bin`, `bcache*.bmc`); tiles are not rendered · EVTX RDPClient 1024/1102 | `win.remote_access`, `win.event` rdp_outgoing | key last written (MRU0) | full |
| RDP (server) | Already covered: EVTX 1149, LSM 21/22/23/24/25, 4624 type 10. Added: 4778/4779 | `win.event` rdp | record time | full |
| WMI persistence | `wbem\Repository\OBJECTS.DATA`: bindings, consumers (CommandLine, ActiveScript, …) and filter queries found by ASCII / UTF-16 string search, including unallocated pages; Microsoft defaults flagged · EVTX WMI-Activity 5860/5861 | `win.wmi`, `win.event` wmi | none (offset recorded) | **best effort** (not a CIM parser) |
| PowerShell | PSReadLine `ConsoleHost_history.txt` (one artifact per command, keyword heuristic) · EVTX 4103/4104 (already covered) | `win.powershell_history` | none per command (the file's mtime = last command) | full |
| Process creation | EVTX 4688 (image, command line, parent, user) | `win.event` process | record time | full |
| USB (additions) | `setupapi.dev.log` first-install sections (USBSTOR / VID&PID) · SOFTWARE `EMDMgmt` (device serial → volume label + volume serial) · Partition/Diagnostic 1006 `Vbr0..3` → file system + volume serial (NTFS, FAT, FAT32, exFAT) · all merged by serial in `/windows/usb` | `win.setupapi`, `win.mounted_device` (kind emdmgmt), `win.event` | setupapi: local, converted at finalise | full |
| Bluetooth | SYSTEM `BTHPORT\Parameters\Devices` (name, MAC, LastSeen / LastConnected) | `device.bluetooth` | LastConnected / LastSeen / key last written | full |
| Office MRU / Trust Records | NTUSER `Office\<ver>\<app>\{File,Place} MRU`, `User MRU\<id>\…`, `Security\Trusted Documents\TrustRecords` (macros-enabled flag) | `win.mru` kinds OfficeMRU / TrustRecords | FILETIME in the item (UTC) | full |
| Windows notifications | `wpndatabase.db`: Notification + NotificationHandler, toast `<text>` | `app.notification` | ArrivalTime (UTC) | full |

### Coverage checked (already present before this work)

The existing tests `tests/test_windows_artifacts.py` cover the following, and they still pass:

* Amcache: InventoryApplicationFile, File, InventoryApplication.
* SRUM: app usage, network usage, connectivity.
* ShellBags: NTUSER and UsrClass.
* LNK and Jump Lists: automatic and custom.
* Recycle Bin: `$I` v1 and v2, INFO2.
* USB: SYSTEM USBSTOR / USB, MountedDevices, MountPoints2, Portable Devices, EVTX Partition 1006 and
  DriverFrameworks.
* Prefetch, BAM/DAM, UserAssist, Run keys, NetworkList profiles, `$UsnJrnl:$J`, and `$LogFile`.

Gaps still open:

* SRUM energy, push-notification and timeline tables.
* Windows Search (`Windows.edb`): allow-listed, not parsed.
* Thumbcache.
* Sysmon EVTX: not curated, but indexed as text.

## macOS

| Artifact | Source | Type | Time basis | Level |
|---|---|---|---|---|
| Unified Logs: exports | `log show --style json` / `--style ndjson` / default text style (any file name) | `os.log` per entry plus curated `os.logon` / `os.event` | record timestamp with its offset → UTC | full |
| Unified Logs: native | `*.tracev3` (`/private/var/db/diagnostics/…`): header (build, hardware model, boot UUID, time-zone path), catalog (image UUIDs, subsystems), LZ4 chunksets, firehose (string arguments + time + pid + log type), simpledump (message + subsystem), statedump (title + plist), oversize | `os.log` (simpledump / statedump); firehose indexed as text | continuous time → wall clock from the header base and mach timebase (**approximate**; timesync not applied) | **partial**: firehose format strings in `uuidtext` / `dsc` are **not** resolved |
| FSEvents | `/.fseventsd/*` (gzip or the expanded `.out` child), record v1 / v2 (node id) / v3 | `fs.event` | **none stored**: order by event id; page file mtime is an upper bound | full |
| KnowledgeC / interactionC | Same Core Data schema as iOS; structure-matched decoder (`parsers/mobile/ios/knowledgec.py`) | `app.usage` etc. | as iOS | full (verified with a Mac-path test) |
| Safari History.db, Messages chat.db | Shared SQLite decoders (structure-matched) | `web.visit`, `chat.message` | as iOS | full (verified) |
| Quarantine events | `com.apple.LaunchServices.QuarantineEventsV2` (LSQuarantineEvent) | `web.download` (source quarantine) | LSQuarantineTimeStamp (Mac absolute, UTC) | full |
| TCC | `TCC.db` (system and user): service, client, auth value / reason (Big Sur+) or `allowed` (older) | `privacy.permission` | last_modified (UTC) | full |
| Notification Center | `…/com.apple.notificationcenter/db2/db`: app + record, bplist title / subtitle / body | `app.notification` | delivered_date (Mac absolute, UTC) | full |
| Launch agents / daemons | `{/System,,~}/Library/Launch{Agents,Daemons}/*.plist` (binary or XML) | `persistence.autostart` | none (file times) | full |
| Login / background items | `com.apple.loginitems.plist`, `backgrounditems.btm`, `BackgroundItems-v*.btm` (NSKeyedArchiver; name / URL / bookmark path / bundle id) | `persistence.autostart` | none | best effort |
| Recent items | `*.sfl` / `*.sfl2` / `*.sfl3` (NSKeyedArchiver; bookmark → path, volume, created date) | `user.recent_item` | none (position 0 = most recent) | full (sfl3 assumed to have the same layout; verify on real data) |
| Shell history, SSH | Shared with Linux (below) | `shell.command`, `remote.ssh` | as below | full |
| Spotlight store | `.Spotlight-V100` `store.db` | none | none | **not parsed** (proprietary, undocumented; files stay searchable as strings) |

## Linux

| Artifact | Source | Type | Time basis | Level |
|---|---|---|---|---|
| Shell histories | `.bash_history` (`#epoch` lines), `.zsh_history` (EXTENDED_HISTORY), `.zsh_sessions/*`, fish, sh / ksh / mysql / psql / python | `shell.command` | stored epoch (UTC) or none | full |
| systemd journal | `*.journal`, `*.journal~` (own reader: header, linear object walk; regular and compact layouts; XZ / LZ4 / ZSTD data objects; damaged tails read up to the first bad object) | text per entry, curated `os.logon` / `os.event` | entry realtime (µs, UTC) | full |
| auth.log / secure / syslog / messages / kern.log | RFC 3339 (converted) and RFC 3164 lines. Curated events: SSH accepted / failed / invalid user, PAM sessions, auth failures, logind sessions, sudo, su, useradd / groupadd / userdel / usermod / passwd, CRON runs, kernel USB (VID / PID / product / serial), boots | `os.logon`, `os.event` | RFC 3339: UTC · RFC 3164: **no year or zone**, kept as `time_local`, ts None | full |
| wtmp / btmp / utmp | glibc `struct utmp` (384 bytes, either byte order): logins with logout and duration matched by tty, boots, shutdowns, failed logins (btmp) | `os.logon`, `os.event` | ut_tv (UTC) | full |
| lastlog | `struct lastlog` (292 bytes, indexed by UID) | `os.logon` | ll_time (UTC) | full |
| cron | `/etc/crontab`, `/etc/cron.d/*`, `/etc/anacrontab`, `/var/spool/cron/{crontabs/,}<user>` | `persistence.task` | none | full |
| systemd units | `/etc/systemd/system/**`, `~/.config/systemd/user/**` | `persistence.autostart` | none | full |
| SSH | `known_hosts` (hashed entries kept; `known_hosts_match()` tests candidate names), `authorized_keys` (options, forced command), `~/.ssh/config`, `sshd_config` (security settings); SHA-256 fingerprints as `ssh-keygen -lf` | `remote.ssh` | none | full |
| Package history | apt `history.log`, `dpkg.log` (local, converted with `/etc/timezone` at finalise), `yum.log` (no year), `dnf.rpm.log` (with offset), dnf `history.sqlite`, yum `history-*.sqlite` | `program.install` | as noted | full |
| Time zone | `/etc/timezone` (IANA name), `/etc/localtime` (TZif POSIX footer) | `os.event` (event timezone) | none | full |
| Firefox / Chrome | Already covered by `parsers/browser.py` | — | — | full |

## Coverage against AXIOM categories (OS artifacts)

| AXIOM category / artifact | Case Analyser |
|---|---|
| Windows: AutoRun items, Installed programs, Prefetch, Amcache, ShimCache, UserAssist, BAM, SRUM, Jump Lists, LNK, ShellBags, MRU (Recent / OpenSave / LastVisited / Run / TypedPaths / WordWheel / Office), Recycle Bin, USB devices, Network profiles, Timeline, Scheduled tasks, Event logs, PowerShell, Defender, RDP, Notifications, Bluetooth | yes |
| Windows: Windows Search index, Thumbcache, Sysmon (curated) | no (gap) |
| Windows: WMI persistence | best effort |
| Remote access: AnyDesk, TeamViewer | yes (times assumed UTC, flagged) |
| macOS: Unified Logs | yes from `log show` exports; native tracev3 is partial (messages not rendered) |
| macOS: FSEvents, KnowledgeC, Quarantine Events, TCC, Notifications, Recent Items, Login Items, Launch Agents / Daemons, Safari, iMessage, bash / zsh, SSH | yes |
| macOS: Spotlight shortcuts / store, Biome on macOS, Screen Time, Wi-Fi known networks plist | Spotlight: no. Biome / Wi-Fi: shared iOS decoders, not verified on Mac |
| Linux: Bash history, Syslog / auth, Journal, wtmp / btmp / lastlog, Cron, SSH, Package managers, systemd | yes |

## Limits and what needs real-data validation

1. **tracev3** was checked only against synthetic files built from the documented layout. Validate on real
   `diagnostics` folders against `log show`. Message rendering (format strings from uuidtext / dsc) and timesync are
   not implemented. For court work, export with `log show --style ndjson` on a macOS examiner machine and add the
   export as evidence; it is parsed in full.
2. **ShimCache** Windows 10/11 "data flag" (last DWORD = 1): its meaning as "executed" is debated. It is shown, not
   interpreted. Validate the 8.0 / 8.1 package-name layouts on real hives.
3. **Defender Detection History** and **WMI OBJECTS.DATA** are string-extraction methods. Confirm results with a
   format-aware tool.
4. **AnyDesk / TeamViewer** time zones are assumed to be UTC. Validate against a session with a known time.
5. **TaskCache Actions / DynamicInfo** layouts vary between Windows builds; on unknown layouts the actions are left
   empty. Validate on Windows 10 and 11 SOFTWARE hives.
6. **systemd journal**: verify on real files (including `journal~` and FSS-sealed files) against `journalctl -o export`.
   Keyed hashes and tags are not verified.
7. **FSEvents v3** extra-field meaning; and **sfl3** item layout. Validate both on macOS 14+.
8. **Syslog RFC 3164** lines have no year. They are never placed on the timeline automatically; the examiner states
   the year and zone.
9. Pure-Python LZ4 (`os_common.lz4_block`) is slower than a C library. Large tracev3 / journal sets take
   proportionally longer.

## Reproducibility

The parsers have no options. Output depends only on the input bytes and, for finalise conversions, on the time-zone
artifact of the same evidence. No third-party code was used and no new dependencies were added: `zstandard` was
already present, and LZ4 is implemented in-tree. Format references: libyal dtformats (Unified Logs), systemd
`JOURNAL_FILE_FORMAT.md`, glibc `<bits/utmp.h>`, MS-TSCH (`.job`), and public ShimCache / FSEvents / Timeline
research. These are format facts, not code.
