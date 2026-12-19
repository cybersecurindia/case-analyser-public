# Remote access on phones (Android / iOS) — validation notes

Code: `analyser/extract/parsers/mobile/_remote.py` (formats, catalogue, derivation),
`analyser/extract/parsers/mobile/android/remote_apps.py`, `analyser/extract/parsers/mobile/ios/remote_apps.py`
(decoders registered with the mobile decoder registry). Tests: `tests/test_remote_mobile.py` (synthetic data only).

## Why

In Indian "customer care", KYC-update and loan-app frauds the victim is talked into installing a screen-sharing or
remote-control app on the phone (AnyDesk, TeamViewer QuickSupport, AirDroid, RustDesk ...). The caller then watches
OTPs or operates UPI and banking apps through it. These decoders show which tools were present, what permissions
they had, when sessions happened and which files moved. The output uses the shared remote-access artifact types
(`remote.session`, `remote.file_transfer`, `remote.tool`) that the correlation and fraud-lead feature reads.

## What it produces

| Source | Artifact | Basis of time |
|---|---|---|
| AnyDesk `*.trace` (ad.trace) in the app's data folder | `remote.session` (incoming/outgoing, remote ID and name, "Logged in from" address, auth, remote OS/version, start/end/duration), `remote.file_transfer` (quoted file names on file lines; direction only from explicit wording), `remote.tool` (client ID, version, first/last line) | `utc`, **assumed**: public DFIR research on the desktop client reports UTC. The artifact carries `time_basis_assumed`. |
| AnyDesk `connection_trace.txt` | `remote.session` (direction, auth: User → accepted_by_user, Passwd → password, Token, REJECTED) | `utc`, assumed (as above) |
| AnyDesk `system.conf` / `user.conf` | `remote.tool` (ID, alias, unattended password **set** or not; the hash itself is never reported) | n/a |
| TeamViewer `*.log` (Android: `Android/data/<pkg>/files`, the folder TeamViewer's own KB names) | `remote.session` (AddParticipant ID and name, incoming connection, punch-received address, end), `remote.file_transfer` from `Write file` (to this device) and `Send file` (from this device), `remote.tool` (own ID, version) | `local_unknown`: device-local wall clock. The case time-zone feature re-bases it once a zone is set or detected. |
| TeamViewer `Connections*.txt` (tab list) | `remote.session` | `utc`, assumed |
| RustDesk `*.log` (`[YYYY-MM-DD hh:mm:ss.ffffff +hh:mm] LEVEL [src] msg`) | `remote.session` ("Connection opened from", login/peer ID, closed), `remote.file_transfer` (file lines with a quoted path) | `utc` when the line carries an offset, else `local_unknown` |
| RustDesk `RustDesk*.toml`, `peers/<id>.toml` | `remote.tool` (own ID, permanent password set, rendezvous/relay server; known peer with user, host and platform) | n/a (use the file timestamps) |
| Any catalogued app: `shared_prefs/*.xml`, iOS `Library/Preferences/<bundle>.plist` | `remote.tool` "preferences": ID, alias, device, server, unattended, last-connection keys. Secrets appear only as `(set)`. | n/a |
| Any catalogued app: other text logs | `remote.tool` "app_log" with up to 50 lines quoted word for word (session / connect / transfer keywords). **No session is inferred.** | `local_unknown` |
| Any catalogued app: SQLite databases | `remote.file_transfer` from a table that looks like a file list (name/path + size/time, transfer-like table name). Marked `inferred: true` with the column mapping in `inference_rule`. Direction is left `unknown`, with the raw value kept. | `utc` (epoch) |
| `settings_secure.xml` (text or ABX) | `remote.tool`: a remote app is listed in `enabled_accessibility_services`, `enabled_notification_listeners` or `enabled_input_methods`. The package that last wrote the setting is reported. | none: the file stores no time |
| `appops.xml` / `appops_accesses.xml` | `remote.tool` op summary for remote apps (PROJECT_MEDIA, SYSTEM_ALERT_WINDOW, BIND_ACCESSIBILITY_SERVICE, REQUEST_INSTALL_PACKAGES, SMS, clipboard, storage ops), with mode and last access/reject. Each PROJECT_MEDIA (screen capture) access → `remote.session` with `inferred: true` and `session_type: view`. | `utc` (epoch ms) |
| Derivation `derive_indicators(artifacts)` over phone.app / app.usage / app.notification / KnowledgeC / Biome / Screen Time artifacts | `remote.tool` (installed with first-install / last-update as recorded; first/last use and up to 100 use times; notification count). `remote.session` (inferred) when a remote app's notification text mentions a session, viewing or screen sharing. `remote.tool` "screen_broadcast_record" for streams named ReplayKit / broadcast / screen recording. | as in the source artifact |

Locators: `remote:<app key>:<file>:<line|row>`. Every artifact carries `app`, `app_key`, `platform`, `source`,
`log_path` and, for log-derived records, `raw_line`.

## How a file is attributed to an app

* **Android**: a directory segment of the logical path equals a catalogued package, or starts with the vendor
  prefix (`/data/data/<pkg>/`, `/data/user/<n>/<pkg>/`, `/Android/data/<pkg>/` ...). This gate matters because
  mobile decoders run before the Windows parsers. A desktop `ad.trace` is never claimed (see the test), so it stays
  with the Windows remote-access parser.
* **iOS**: the bundle id appears in the path (AppDomain-<bundle>, extraction tools that name containers by bundle
  id), or in the Preferences plist name. For logs in UUID-named containers the app's own log signature decides
  (an AnyDesk trace line, a RustDesk log line, or "TeamViewer" plus its log line).
* With no logical path (some single-file imports) nothing is claimed. The generic extraction and the Windows
  parsers then handle the file as before.

## Catalogue (package names from Google Play / vendor pages; iOS matched by vendor prefix)

| App | Android package(s) | Coverage | Confidence |
|---|---|---|---|
| AnyDesk | com.anydesk.anydeskandroid | trace, connection_trace, conf, prefs, DB heuristic, system indicators | Medium. The formats are documented for the desktop client. That the mobile client writes the same line format is **unverified on a real device**. |
| TeamViewer QuickSupport / Host / TeamViewer | com.teamviewer.quicksupport.market, com.teamviewer.host.market, com.teamviewer.teamviewer.market.mobile | log (desktop line format or leading timestamp), Connections*.txt, prefs | Low to medium. The log folder comes from TeamViewer's KB. The Android log wording is **unverified**. |
| AirDroid / Business / AirMirror / Cast | com.sand.airdroid, com.sand.airdroidbiz, com.sand.airmirror, com.sand.aircast | prefs, generic log, DB heuristic (inferred) | Low. No public schema. |
| RustDesk | com.carriez.flutter_hbb | log, TOML config, peers | Medium for TOML (open-source format). Low for log wording. |
| Zoho Assist, Splashtop SOS / Personal, ApowerMirror, Vysor, Chrome Remote Desktop, Microsoft Remote Desktop, RealVNC Viewer, AnyViewer, Sunlogin, ToDesk, LogMeIn Rescue | see `CATALOGUE` in `_remote.py` | prefs, generic log, DB heuristic, system indicators, derivation | Low (presence and permission facts are reliable; app-internal records are heuristic) |
| UltraViewer | none: no Android or iOS client was found | not applicable | n/a |
| scrcpy | no app: the server is pushed to `/data/local/tmp/scrcpy-server*` | path pattern only (targeted mode lists or extracts it) | n/a |
| WhatsApp / Meet screen share | no local record of screen sharing is known | not implemented (nothing invented) | n/a |

iOS: TeamViewer QuickSupport, AnyDesk, RustDesk and others are matched by bundle prefix (`com.teamviewer.`,
`com.anydesk.`, `com.carriez.` ...). The exact iOS bundle ids were not confirmed from a public source. iOS lets these
apps only **view** the screen (ReplayKit broadcast), not control it.

## Sources (formats; no code copied)

* AOSP `AppOpsManager.java` op codes and `AppOpsService` (appops.xml `pkg/uid/op/st`, `t`/`r`/`d`, legacy
  `tp/tt/...`). Format notes from ALEAPP `appops.py`, `appOpsAccesses.py` and `enabledAccessibilityServices.py`
  (MIT, Alexis Brignoni). They were read for the file layout only.
* AOSP `Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES` (colon-separated components) and `SettingsState`
  (`package` attribute = last writer; no time stored).
* AnyDesk trace / connection_trace formats: inversecos, "Forensic Analysis of AnyDesk Logs" (2021); RULER project
  AnyDesk page; Cyber Triage "DFIR next steps: suspicious AnyDesk use". All describe the desktop client.
* TeamViewer log locations: TeamViewer knowledge base, "Find your log files" (Android: `Android/data/<pkg>/files`).
  `Write file` / `Send file` / `AddParticipant` / `punch received` wording comes from desktop-client DFIR write-ups.
* RustDesk config layout (`RustDesk.toml`, `RustDesk2.toml`, `peers/<id>.toml`): the public RustDesk repository
  (format only; the project is AGPL and no code was used).
* ALEAPP has no AnyDesk, TeamViewer or AirDroid module, and no public Android schema for these apps was found.
  Their coverage is therefore marked heuristic.

## Limits / needs real-data validation

1. **Each app's own records need checking on a test device** (install, run a session, transfer a file, then
   extract). Check the AnyDesk trace wording on Android, the TeamViewer Android log lines and file name, and the
   AirDroid tables. Until then, report these artifacts as leads and quote `raw_line`.
2. Time bases: AnyDesk and TeamViewer connection lists are read as UTC (assumed, flagged). TeamViewer logs and
   generic logs are device-local (`local_unknown`). The device zone comes from `persist.sys.timezone` (detected by
   the time-zone feature / mobile_detect). Decoders see one file at a time, so they do not fill `device_tz`;
   RA-CORE / the time-zone feature applies it.
3. A PROJECT_MEDIA access shows the app captured the screen, not who watched. Accessibility and notification-listener
   entries show configuration, not activity.
4. The generic DB heuristic can misread a column. Each row carries the column mapping, so the examiner can check
   it in the database viewer.
5. Derivation needs the source artifacts (packages, usage, notifications, KnowledgeC). In targeted mode these
   files are in `PATH_PATTERNS`.

## Integration hooks (for RA-CORE / RA-TGT)

* `PATH_PATTERNS`: in both decoder modules, a list of `{glob, platform, app}` dicts (case-insensitive globs). It
  covers app folders plus settings_secure, appops, packages, usagestats, notification history,
  persistent_properties, KnowledgeC, Biome, Screen Time and applicationState.
* `derive_indicators(artifacts) -> list[artifact]`: call it at finalise with the case's phone.app / app.usage /
  app.notification / phone.event artifacts. It is deterministic and independent of input order.
