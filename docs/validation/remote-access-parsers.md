# Remote-access parsers (Windows / macOS / Linux)

Code: `analyser/extract/parsers/remote/` (`anydesk.py`, `teamviewer.py`, `rdp.py`, `others.py`, `engine.py`,
`derived.py`, `_base.py`). It builds on `analyser/extract/parsers/windows/remote_access.py`, which still produces its
`win.remote_access` artifacts for the Windows artifacts feature. Small additions were also made to
`windows/evtx.py` (ScreenConnect and `chromoting` event handlers), `windows/registry.py` (SOFTWARE hook),
`os_dispatch.py` and `windows/__init__.py` (dispatch and derived evidence).
Tests: `tests/test_remote_parsers_windows.py` and `tests/test_remote_parsers_unix.py`. All test inputs are
synthetic, written from the formats described below.

## What it produces

| artifact | meaning |
|---|---|
| `remote.session` | One remote-control session: app, platform, direction, remote ID / IP / name, user, auth, start/end/duration, `time_basis`, `session_key`, `raw_line`, `log_path` |
| `remote.file_transfer` | One file sent or received. Where a tool logs only a folder (AnyDesk), it is one folder batch with `folder`, `files_count` and no `file_name`. Records direction (`to_this_device` / `from_this_device` / `unknown`), paths, status, method, `session_key`, `inferred`, `inference_rule` |
| `remote.tool` | Presence, installation or configuration: own ID / alias, version, unattended or permanent password **set** (the password itself is never copied), file-transfer permission settings, redirection settings, execution evidence |

Locators look like `remote:<app>:<file>:<line|row>`. Derived artifacts use `remote:<app>:evtx:<log>:<record>` or
`remote:<app>:derived:<item>:<n>`.

**Fields the source does not record are left absent.** The parsers do not guess directions, names or times. Every
artifact carries `parser_confidence` (high / medium / low) for the format reading it came from.

### Time handling

* `time_basis = "utc"`: the log writes UTC, or an explicit offset that was converted. RustDesk and RealVNC lines
  carry an offset. AnyDesk logs and TeamViewer `Connections*.txt` are interpreted as UTC on the strength of
  published research, flagged with `time_basis_assumed: true`.
* `time_basis = "local:<offset>"`: local wall-clock time with the offset known from the file itself. TeamViewer
  logs state it in their `Start: ... (UTC+5:30:00)` block. The offset is used only when every block in the file
  states the same one.
* `time_basis = "local:unknown"`: local time with no stated offset. Most other vendor logs fall here. The
  artifact's epoch `ts` is then empty, and conversion is left to the correlation feature, which knows the system
  time zone.
* Ambiguous `dd/mm/yyyy` dates are read day-first (the Indian convention). The recorded text is marked
  `(ambiguous date: day-first assumed)`. Impossible day-first values fall back to month-first, also marked.
* `start_ts` / `end_ts` / `ts` are ISO strings (`...Z` only when UTC). `*_recorded` keeps the text exactly as written.

### Recognition

Recognition is content-first. AnyDesk trace line format, TeamViewer line and start block, RustDesk header,
RealVNC `Connections:` lines and Chrome Remote Desktop host messages are recognised by content. After that the
evidence path decides: the app folder plus a log file name. Generic keyword rules only run on files already
attributed to an app, so an ordinary `notes.log` is never read as a remote-tool log (tested). Logs can be UTF-8 or
UTF-16 (with or without BOM); `os_common.text_of` decodes both. Rotated or renamed logs (`_OLD`, `.1`, `.bak`,
`ad.trace.old`) are recognised.

### Targeted mode: `PATH_PATTERNS`

Every module exports `PATH_PATTERNS`: a list of `{"platform": "windows|macos|linux", "glob": "...", "what": "..."}`
entries, case-insensitive and glob-style. `**` means any depth. A pattern starting with `/` is anchored at the
volume root. `analyser.extract.parsers.remote.PATH_PATTERNS` aggregates them all, and `remote.patterns(platform)`
filters by platform. The same locations are allow-listed in `analyser/ingest/system_paths.py` (block
`# --- remote-access ---`), so they are processed in every profile even under Program Files / ProgramData.

## Per-app coverage

Confidence key: **high** means the format is established by several public sources and the parser reads specific
lines. **medium** means some specific lines are established and the rest is best effort. **low** means only the
file locations are established, and the line format is read with generic keyword rules (session start/end words,
IPs, `ID nnn nnn nnn`, a "file" keyword plus an absolute path).

| App | Platforms | Files read | What is extracted | Confidence |
|---|---|---|---|---|
| AnyDesk | Win / macOS / Linux | `ad.trace`, `ad_svc.trace` (+ rotated), `connection_trace.txt`, `system.conf` / `service.conf` / `user.conf` | Incoming/outgoing sessions (ID, name, IP:port, auth, remote OS), session end, `Preparing files in '<folder>'` + `Preparation of N files completed (io_ok)` as a folder batch sent from this device, quoted-path download/upload lines, unquoted `Received|Downloaded|Receiving|Downloading [file] <name.ext | absolute path> [(<n> bytes)]` (to this device) and `Sent|Uploaded|Sending|Uploading ...` (from this device) - the name must end the line and carry an extension, so `Received a request ...` / `Download started` never match; this unquoted wording is NOT confirmed in a public sample and needs real-trace validation, own Client-ID, version, alias, unattended password set, security/file permission settings | high (trace / connection_trace), medium (conf keys) |
| TeamViewer | Win / macOS / Linux | `TeamViewer<NN>_Logfile.log`, `_OLD`, QuickSupport logs, `Connections_incoming.txt`, `Connections.txt`, SOFTWARE `TeamViewer` key | Participants, punch IP, session end, `Write file` / `Send file` / `Download from .. to ..` / receive / transmit lines, version and ID from the start block, connection lists with type (RemoteControl / FileTransfer / VPN), ClientID / version from the registry | medium (log), high (connection lists) |
| Remote Desktop (RDP) | Windows | `.rdp`, bitmap cache, NTUSER Terminal Server Client, EVTX, any artifact with `\\tsclient\` paths, Prefetch / BAM / ... | See next section | high (events, .rdp), inferred transfers |
| RustDesk | Win / macOS / Linux | `%AppData%\RustDesk\log\**`, `~/.local/share/logs/RustDesk`, `~/Library/Logs/RustDesk`, `RustDesk.toml`, `RustDesk2.toml`, `peers/<id>.toml` | `Connection opened from ip:port`, `Connection closed`, permanent-password acceptance, JSON `"path"` file-transfer records, own ID, permanent password set, custom rendezvous/relay server, outgoing peers (one per `peers/*.toml`, with remote host name / user / platform) | medium |
| HopToDesk | Win / macOS / Linux | `HopToDesk\log`, config | As RustDesk (it is a fork) | low |
| UltraViewer | Windows | `%AppData%\Roaming\UltraViewer\*.log/*.txt`, ProgramData / Program Files | Generic keyword rules | low |
| Splashtop | Win / macOS | `SPLog.txt`, `FTCLog.txt`, `ProgramData\Splashtop\Temp\log` | `OnUploadRequest` (file pushed TO this computer), `DownloadRequest` (file pulled FROM it), session start/stop words | low to medium |
| ScreenConnect | Windows | Application EVTX (provider `ScreenConnect Client (...)`), client folder logs | Participant connected/disconnected sessions, `Transferred files with action '<x>':` file list (one transfer per file; direction `unknown`, action recorded) | medium |
| Chrome Remote Desktop | Win (EVTX) / Linux / macOS | Application EVTX source `chromoting`, host logs, Linux syslog/journal lines | 1 client connected, 2 disconnected, 3 access denied, 4 channel IP (remote IP), 5 host started | high (message ids from the Chromium source) |
| RealVNC | Win / macOS / Linux | `vncserver*.log` (ProgramData\RealVNC-Service, /var/log, ~/.vnc) | `Connections: connected / authenticated ... as <user> / disconnected` | medium |
| TightVNC | Windows | `ProgramData\TightVNC\Server\Logs\tvnserver.log` | Generic rules after stripping the `[pid/tid]` prefix | low |
| UltraVNC | Windows | `mslogon.log`, `WinVNC.log`, `UltraVNC.ini` | Generic rules; ini: password set (not copied), FileTransferEnabled | low (logs), medium (ini) |
| TigerVNC | Linux | `~/.vnc/*.log` | Generic rules | low |
| Radmin | Windows | `rserver30\Radm_log.htm` | HTML stripped, generic rules | low |
| AnyViewer, Ammyy Admin, AeroAdmin, Supremo, Zoho Assist, LogMeIn, AirDroid (desktop) | Win (+ macOS where listed) | Logs in their ProgramData / AppData folders | Generic rules | low |
| Microsoft Quick Assist | Windows | AppX package folder (patterns only), `quickassist.exe` execution | `remote.tool` from execution evidence. No session log format is established. | low |

VNC viewer `.vnc` files become outgoing `remote.session` records with no time.

## RDP: direct and indirect evidence

* **Sessions from events** (`derived.py`, `inferred: true`, `inference_rule` states the rule):
  * Security 4624 with logon type 10 or 12 (RemoteInteractive)
  * TerminalServices-RemoteConnectionManager 1149 (network-level authentication succeeded, which does not prove a
    completed logon)
  * LocalSessionManager 21 or 25 paired with the next 23 or 24 of the same session ID and user, giving start, end
    and duration. Console (`LOCAL`) logons are skipped.
  * Security 4778 paired with 4779 on the same logon ID
  * RDPClient (ClientActiveXCore) 1024 / 1102: an **outgoing** connection to the named server
* **`.rdp` files**: host, user, gateway and `drivestoredirect` / `redirectdrives` / `redirectclipboard`. These show
  what was configured, not that a transfer happened.
* **Bitmap cache**: outgoing RDP was used from that profile.
* **Terminal Server Client MRU / Servers** (NTUSER): outgoing `remote.session` with no `start_ts`. The key's
  last-write time is kept as `key_last_written` and not presented as a session time.
* **Drive redirection (`\\tsclient\<drive>\...`)**: any artifact (LNK, Jump List, registry MRU, ShellBag, Timeline
  ...) whose data holds a `\\tsclient\` path that names a **file** produces a `remote.file_transfer` with
  `inferred: true`, `method: drive_redirection`, `client_drive` and `direction: unknown`. The rule text says the
  file on the RDP client's drive was accessed across the session; a copy is not proven by that record alone. The
  time is that of the source record (`ts_note`). Folder-only paths (ShellBags) produce nothing.
* **Clipboard (`rdpclip.exe`)**: Prefetch / BAM / Amcache / ShimCache / UserAssist execution becomes a `remote.tool`
  with kind `clipboard_redirection_process`. This shows clipboard redirection was active, not which file was copied.
  No `remote.file_transfer` is produced without a concrete file path.

Execution and installation evidence for the other tools follows the same pattern: their executables in Prefetch /
BAM / Amcache / ShimCache / UserAssist, and their `DisplayName` in Uninstall keys, give `remote.tool` with kind
`execution` or `installed`.

## Sources

Public sources were used for file locations and line wording. No code from these sources was copied. RustDesk
(AGPL-3.0) source was **read only** to learn its log message wording. Chromium (BSD) was read for the
Chrome Remote Desktop event message ids.

* Inversecos, "Forensic Analysis of AnyDesk Logs" (2021): ad.trace / ad_svc.trace / connection_trace.txt, UTC
  times, `app.prepare_task`.
* MDPI *Electronics* 13(8):1429 (2024), "Forensic Analysis of File Exfiltrations Using AnyDesk, TeamViewer and
  Chrome Remote Desktop": academic study of file-exfiltration traces of these three tools. Cited for context; only
  its abstract and search excerpts were available here.
* Public AnyDesk write-ups (search excerpts): `app.prepare_task - Preparing files in '<folder>'` followed by
  `app.local_file_transfer - Preparation of N files completed (io_ok)`. The folder is logged, the file names are not.
* Synacktiv, "Legitimate RATs: a comprehensive forensic analysis of the usual suspects": listed for artifact
  locations. Not fetched here.
* The RULER Project (remote tools pages, AnyDesk / TeamViewer / ConnectWise ScreenConnect): TeamViewer grep terms
  `Send file`, `Write file`, `Download from`; ScreenConnect Application events 100 / 101 / 201.
* Sigma rule `win_app_remote_access_tools_screenconnect_file_transfer` (provider ScreenConnect, EventID 201,
  "Transferred files with action").
* Cyberliam blog, "Remote Access | Splashtop | Persistence | DFIR" (2023): `SPlog.txt`, `FTCLog.txt` paths,
  `OnUploadRequest` / `DownloadRequest`.
* Splashtop "Remote Desktop Logs" product page: what file-transfer logs contain.
* Binalyze AIR knowledge base (collection definitions for UltraViewer, Splashtop, ScreenConnect, AnyDesk,
  TeamViewer, UltraVNC): locations only.
* TeamViewer community threads on file transfer log lines (`Write file`, `Transmit` / `Receive` in older versions).
* AnyDesk support, "What are trace files": `%AppData%\AnyDesk\ad.trace`, `%ProgramData%\AnyDesk\ad_svc.trace`.
* Chromium `remoting/host/host_event_logger_{win,posix}.cc` and `remoting/host/win/host_messages.mc.jinja2`:
  message ids 1-5 and the POSIX syslog wording (`Client connected: `, `Channel IP for client: ... ip='..'`).
* RustDesk `src/server/connection.rs` / `src/ui_cm_interface.rs` and `hbb_common` `config.rs`: `Connection opened
  from`, `Connection closed`, `Permanent password accepted`, file-transfer log records with `path`, and the TOML
  keys (`id`, `enc_id`, `password`, `[options]`, `peers/<id>.toml` with `[info]`).
* Microsoft documentation of logon types and the TerminalServices event ids. SANS "Hunt Evil" / Windows Forensic
  Analysis posters for RDP event ids and `\\tsclient` evidence.
* KAPE target definitions (MIT) for remote-admin tools: used as a cross-check of locations. They could not be
  fetched in this environment, so the paths come from the sources above. Re-check them when the network allows.

Source pages from ruler-project.github.io and docs.velociraptor.app could not be fetched here (network policy). Their
content was taken from search-result excerpts only.

## Verification status (honest)

* **Matches published excerpts**: AnyDesk trace line layout, `Incoming session request`, `Logged in from`, `Preparing
  files in`, `Preparation of N files completed (io_ok)`, `connection_trace.txt`; TeamViewer `Connections_incoming.txt`
  layout; Chrome Remote Desktop event ids and wording (from source); RustDesk log line header and messages (from
  source).
* **Built from descriptions, not seen in a complete public sample**: the exact TeamViewer `Write file` / `Send file`
  / `Download from` line layout and the `Start: ... (UTC+h:mm:ss)` block; the AnyDesk 8 download line; the
  ScreenConnect 201 message body layout (the file list is taken as the lines after the colon); Splashtop line
  timestamps; RealVNC `Connections:` wording.
* **Generic (low) only**: UltraViewer, TightVNC, UltraVNC logs, Radmin, AnyViewer, Ammyy, AeroAdmin, Supremo, Zoho
  Assist, LogMeIn, AirDroid desktop, HopToDesk. Their file-transfer direction comes from verbs in the line
  (`receive` / `download` gives `to_this_device`, `send` / `upload` gives `from_this_device`, both or neither gives
  `unknown`) and is labelled `generic: ... (direction from verbs; verify)`.
* **Not implemented**: the ScreenConnect server `Session.db` (server side only; its schema is not documented
  publicly); ScreenConnect `user.config`; AnyDesk thumbnails (they are pictures, collected by the path patterns and
  shown by the picture pipeline); Quick Assist session history (no established local log); LogMeIn / Zoho session
  databases.

### Needs real-data validation before court use

1. Generate sessions and transfers in a lab for each app and version used in Indian fraud cases (AnyDesk 7/8/9,
   TeamViewer 15, UltraViewer 6.x, RustDesk 1.2-1.4, Splashtop, AnyViewer, Quick Assist). Compare each artifact
   with the known actions, especially transfer **direction** and **time basis**.
2. UltraViewer: obtain real `%AppData%\Roaming\UltraViewer` content (connection history and logs; possibly
   Vietnamese-language strings) and add specific rules.
3. Confirm the AnyDesk UTC assumption and the TeamViewer `Connections*.txt` UTC assumption on a system with a
   non-UTC zone (IST). Check every `time_basis_assumed` artifact against a known event in the case.
4. ScreenConnect 201: confirm which side logs it and the direction of `action 'Transfer'`.
