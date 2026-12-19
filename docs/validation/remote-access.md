# Remote access & file transfers — validation notes

Module: `analyser/features/remote_access.py` (correlation, API, Excel, report annex), schema
`analyser/core/schema_remote_access.sql` (derived tables `ra_*`), UI `web/src/features/remoteaccess/`
(route `/cases/:id/remote-access`; More views + Tools menu; Overview insight). Parsers that feed it:
`analyser/extract/parsers/remote/*` (Windows / macOS / Linux, incl. RDP derived from event logs and `\\tsclient\`
paths), `analyser/extract/parsers/mobile/{android,ios}/remote_apps.py` (see `docs/validation/remote-access-parsers.md`).
Rule-set version: `VERSION` in the module (currently 1.0); stored with every run in `ra_runs`.

## What it does
1. **Time normalisation.** Raw value and the parser's basis (`utc` / `local:<tz>` / `local:unknown`) are kept in the
   artifact; the derived UTC is stored in the `ra_*` tables with its basis in words. Zone order for local times:
   zone stated by the record → evidence time zone set by the examiner (Time zones dialog) → Windows registry
   `TimeZoneInformation` / phone `persist.sys.timezone` suggestion (labelled *suggested, not yet confirmed by the
   examiner*) → a `device_tz` field written by a parser. No zone → **no UTC is derived**, the wall-clock value is
   shown as "zone unknown" and time-window rules are skipped (noted per transfer). When a parser marks UTC as
   *assumed* for a vendor format (AnyDesk trace), the basis says so. Artifacts are never modified.
2. **Grouping (dedupe).** Records of one session in several logs (same evidence + tool + remote ID — or remote IP if
   no ID was logged — start within `session_tolerance_s`, default 120 s, compatible direction) become one session
   listing every source record and the grouping rule. Transfers: same tool, file name (or folder), direction, time
   within `transfer_tolerance_s` (10 s), size equal or unknown. Different devices are never grouped.
3. **Session link** of each transfer: the log's session key, else the session's time window (±60 s), else an open
   window of 4 h after a session without an end (`time_window_open`).
4. **Correlation** — one edge per rule, never a merge:

| rule | meaning | confidence |
|---|---|---|
| full_path | same full path (drive / volume / image prefix ignored, case-insensitive; Android storage roots unified) | high |
| name_size | same name and byte size (any evidence; "other evidence" stated) | high |
| name_in_folder | same name in the destination folder, size not recorded (low if sizes differ) | medium |
| name_only | same name elsewhere on that evidence | low |
| usn_create | USN `win.usn` create / rename of that name within ±`window_s` (60 s) | high |
| usn_mft_reference | file with the MFT entry + sequence of that USN record | high |
| logfile_name | `fs.logfile` record of that name within ±window | medium |
| mft_created | `$FILE_NAME` created / ctime of a same-name file within ±window | medium |
| opened_after | LNK / Jump List / MRU / recent document of that name, from the transfer to +`after_days` (30) | medium |
| executed_after | Prefetch (29-char names handled) / Amcache / BAM / UserAssist / ShimCache after the transfer | high for executables, else medium |
| same_sha256 | other copies with the SHA-256 of a high-confidence match | high |
| tsclient_copy | local file named like a file reached through `\\tsclient\` (RDP drive redirection) | medium |

   Verdict per transfer: `found` (high/medium match to a live file), `found_deleted` (only a deleted or
   metadata-carved entry — its overwrite status from `recovery_status` is shown), `trace_only` (journal / shortcut /
   execution records but no file) and `not_found` — both shown as "not found — possibly deleted, moved or not
   acquired"; `unknown` when the log names only a folder (AnyDesk sending side). A record never matches itself (the
   shortcut a `\\tsclient\` transfer was derived from is excluded).
5. **Fraud indicators — investigative leads, not evidence:** within `fraud_window_min` (default 60, UI 15–240)
   after the start of an incoming session on the same evidence: debit `finance.transaction` (bank / UPI SMS or
   payment app), OTP / verification SMS, bank SMS not already decoded as a transaction, new app install; remote
   tool installed ≤ `install_window_h` (24 h) before its first session (remote.tool / phone.app /
   win.program.installed); accessibility / screen-capture (app-ops PROJECT_MEDIA, macOS TCC) permission; unattended
   access configured; the same remote ID / IP on several devices of the case; remote ID / IP present in other cases
   of the workstation intelligence index. Remote IDs are registered with the cross-case index and watch lists as
   identifier type `remote_id` (public remote IPs as `ip` when IP indexing is on).

Phones: at finalise `derive_mobile` calls `derive_indicators` (analyser/extract/parsers/mobile/_remote.py) per evidence
on phone.app / app.usage / app.notification / phone.event records and stores the resulting remote.tool facts and
inferred sessions (flag `derived_at_finalise`, replaced on every run, attached to the item they came from). Both
time-basis spellings are accepted (`local:unknown` of the contract and the repo's `local_unknown`; `local_assumed` /
`local_detected` records use the zone the Time zones feature applied).

Runs at ingest finalise (with the last parameters used) and on demand (`POST …/remote-access/rebuild`, audited as
`remote_access.correlated` with parameters and counts). Read-only / portable cases without stored results are
computed live (nothing written). The tables are DERIVED for re-ingest (`analyser/ingest/reingest.py`).

## Outputs
Page (summary cards, swimlane timeline per tool and device, sessions, transfers with direction / status / match /
confidence, filters, detail panel with raw log lines + file:line, "Lines around", open log item, open matched item,
open in provenance, leads, tools & settings); Excel `xlsx_export` kind `remote_access` (Sessions, File transfers,
Matches, Leads + source & integrity sheet with parameters and rule-set version); report annex "Remote access and
file transfers" (include option `remote_access`).

## Tests
`tests/test_remote_access_feature.py` (synthetic: time conversion, grouping, session links, every rule, window
parameter, zone-unknown behaviour, leads, persistence / idempotence / audit / staleness, API, Excel, report,
intel + watch-list kinds) and `test_end_to_end_ingest_with_parsers` (`tests/remote_access_e2e.py`: two image-like
folders — AnyDesk ad_svc.trace + connection_trace, TeamViewer log in local time, `$J` USN journal, Android AnyDesk
trace + mmssms.db with OTP and UPI debit SMS — ingested by the real engine and parsers). UI:
`tests/ui/remote_access.spec.js` (44 checks, light + dark).

## Limits / needs real-data validation
- Vendor log formats and their time bases (AnyDesk UTC assumption, TeamViewer local time) must be checked against
  real installations of the versions seen in casework; parser confidence is documented by the parser agents.
- AnyDesk's sending side logs the folder, not the file names: such transfers cannot be matched by name.
- Matching by name is weak for common names (`invoice.pdf`); confidence is stated per edge — the examiner decides.
- Time-window rules depend on the derived UTC; with an unconfirmed registry zone the basis says so.
- Leads are timing / configuration heuristics: a debit after a session is consistent with remote-assisted fraud
  but also with ordinary use. They are never findings.
- Real-data validation needed: dedupe tolerance on busy multi-session logs; Android app-ops modes across OEMs;
  RDP `\\tsclient\` coverage; behaviour with very large USN journals (the scan is per name, bounded).
