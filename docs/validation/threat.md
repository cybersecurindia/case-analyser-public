# Threat / IOC analysis (feature `threat`)

Code: `analyser/features/threat.py` (routes, jobs, hits, insights, finalise hook), `threat_yara.py`,
`threat_sigma.py`, `threat_ioc.py`, `threat_entropy.py`, `threat_store.py` (library); case schema
`analyser/core/schema_threat.sql`. UI: `web/src/features/threat/` (Threat analysis page in More views and
Tools; "Threat scan" section in the item detail Metadata tab; Overview insight). Tests: `tests/test_threat.py`,
UI: `tests/ui/threat.spec.js` (seed `tests/ui/threat_seed.py`).

**Everything here produces investigative leads.** A YARA / Sigma / IOC hit means "this rule or indicator matched";
it does not prove that a file is malware or that an attack happened. Rule and indicator quality is that of their
author or feed. No hit does not mean no malware. The UI, the Excel export and the hit detail say so.

## What it does

| Scan | Input | Output |
|---|---|---|
| YARA | item content (case store, original evidence folder or disk image via the content locator), size-bounded | rule (namespace:rule), tags, meta, up to 20 string matches with offset, length and a 48-byte preview |
| Sigma | every record of every `.evtx` item, re-read from the native with libevtx (all EventData / UserData fields) | rule title, level, tags, ATT&CK ids, event id / record id / channel / computer / time, the fields the rule refers to |
| IOC | IOC lists (TXT, CSV, STIX 2.1) | indicator, list, where found (item hash / entity / parsed record / indexed text), matched value, items and records |
| Entropy / PE | item content (whole up to 64 MB, else 16 evenly spaced 1 MiB samples) | Shannon entropy, flag when high and no recognised compressed / encrypted / media format; PE quick facts |

Library (shared by every case on the workstation, `<data_dir>/threat.db`): YARA and Sigma rule sets with immutable
**versions** (every import that changes the files creates version n+1 holding the full text, per-file SHA-256 and the
set SHA-256 over sorted `name<TAB>sha256` lines; an unchanged import creates no version), enable / disable, optional
tag for matched items, choice of the version scans use; IOC lists with import history (format, origin, SHA-256 of the
imported text, added / duplicates / invalid). Library changes are audited in the store (`/api/threat/audit`).

Case side: every run is a case job, recorded in `threat_runs` (kind, trigger, actor, parameters, rule-set uids /
names / versions / SHA-256, engine versions, statistics incl. skipped items and reasons) and audited in the case audit
trail (`threat.run`, with sources, parameters, stats, applied tags and the first 200 hits). A new run of a rule set /
list replaces that set's previous hits (history stays in `threat_runs` and the audit trail). Every hit keeps a
snapshot of its source (name, version, SHA-256). Excel export of the (filtered) hits with a Source & integrity sheet;
its SHA-256 is audited (`threat.export`). Matched items are tagged when the rule set / list names a tag (through the
automation tag helper; audited as `tag.add`). Item data and artifacts are never modified.

At ingest finalise (workstation settings, Threat page > Settings): Sigma and IOC on by default (cheap; only when an
enabled rule set / list exists), YARA and entropy off by default (can be slow). Read-only (portable) cases are never
scanned. The free reader edition cannot manage the library or start scans (`analyser/edition.py` READER_BLOCKED);
it can view hits.

## Method details

### YARA (`threat_yara.py`)
* yara-python (Apache-2.0) / libyara (BSD-3), optional. Each file is first compiled alone (per-file errors are
  reported), then all valid files are compiled together, one namespace per file. `include` is refused (a version must
  be self-contained). Externals `filename`, `filepath`, `extension`, `filetype` are defined (empty at compile time) and
  set per item at scan time (name, virtual path, extension, detected MIME).
* Scope: all files, or categories, a tag, extensions, explicit item ids. Items larger than the limit (default 64 MB,
  max 1024 MB) are skipped and counted; items whose content is neither stored nor reachable are skipped and counted.
* Identical content (same SHA-256) is scanned once; hits are attributed to every item with that content
  (`identical_content_items` in the detail).
* 60 s timeout per item (counted as `timeouts`). Severity is taken from rule meta `severity` / `level` /
  `threat_level` / `score` when present.

### Sigma (`threat_sigma.py`) - supported subset
* `logsource`: `product: windows`; `service` mapped to channels (`SERVICE_CHANNELS`: security, system, application,
  sysmon, powershell, powershell-classic, taskscheduler, windefend, wmi, dns-server, dns-client, driver-framework,
  firewall-as, bits-client, codeintegrity-operational, terminalservices-localsessionmanager, ntlm, printservice-*,
  smbclient-security, security-mitigations, applocker, shell-core, openssh, diagnosis-scripted,
  msexchange-management, appxdeployment-server, capi2, lsa-server, ldap_debug, vhdmp); `category` mapped to event
  ids (`CATEGORY_EVENTS`: Sysmon 1-29/255 categories, `process_creation` also Security 4688 with
  `NewProcessName`->`Image`, `ParentProcessName`->`ParentImage`, `SubjectLogonId`->`LogonId`; `ps_script` 4104,
  `ps_module` 4103, `ps_classic_*` 400/600/800).
* detection: maps (AND), lists of maps (OR), keyword lists (case-insensitive "contains" over every field value);
  wildcards `*` `?` with `\` escapes; `null`; numbers compared as text; modifiers `contains`, `startswith`,
  `endswith`, `all`, `re` (+`i`/`m`/`s`; case-sensitive as in the spec), `cased`, `exists`, `windash`, `base64`,
  `base64offset`, `wide`/`utf16le`/`utf16be`/`utf16`, `cidr`, `gt`/`gte`/`lt`/`lte`, `fieldref`.
* condition: identifiers, `and`/`or`/`not`, parentheses, `1 of` / `any of` / `all of` with patterns and `them`, list of
  conditions.
* **Not supported (reported per file, never evaluated, never partially evaluated):** aggregations (`| count()`),
  `timeframe`, correlation rules, multi-document collections (`action: global`), `N of` with N > 1, `expand`,
  non-Windows products, unmapped services / categories.
* Event fields: System (`EventID`, `Channel`, `Provider_Name`, `Computer`, `Level`, `Task`, `Opcode`, `Keywords`,
  `EventRecordID`, `TimeCreated`, `ProcessID`, `ThreadID`, `SecurityUserID`), every named `EventData` field, unnamed
  `EventData` values joined as `Data`, `UserData` leaf elements. Field names are matched exactly, then
  case-insensitively.
* Recovered (slack) records are evaluated too and marked `recovered`.
* Fallback: if libevtx is missing or the native is not available, the stored `win.event` / `win.evtx.record`
  artifacts are used (curated fields only, under their curated names); the run records `logs_from_artifacts` and a
  note. At most 5,000 hits are stored per rule per run (counts stay complete, `capped`).
* Rules are never bundled. SigmaHQ rules (Detection Rule License 1.1) can be imported by the examiner; keep their
  author / licence fields (files are stored verbatim).

### IOC lists (`threat_ioc.py`)
* Types: IPv4, IPv6, domain, URL, e-mail, MD5, SHA-1, SHA-256. Defanged notation is undone (`hxxp`, `[.]`, `(.)`,
  `[at]`, `[:]`). Normalisation: lower-case domains / e-mails / hashes / URL scheme and host, canonical IPs, trailing
  dot removed.
* TXT: one per line, type detected, `# comment` kept as context. CSV: `value` (or `indicator` / `ioc` / `observable`)
  column, optional `type` (MISP-style names mapped), `description` / `context` / `comment`.
* STIX 2.1: `indicator` objects with `pattern_type: stix` whose pattern is an OR of equality comparisons (`=` or `IN`)
  on `ipv4-addr`/`ipv6-addr`/`domain-name`/`url`/`email-addr` `:value` or `file:hashes.'MD5'|'SHA-1'|'SHA-256'`; an
  AND of hashes of one file is taken as those hashes. Other patterns (LIKE / MATCHES, AND across objects, qualifiers
  such as WITHIN / REPEATS / FOLLOWEDBY, other pattern types) are skipped and counted, never approximated. SCOs of the
  same types in the bundle are imported too. `valid_from` / `valid_until` are not enforced (ignored on import).
* Matching: hashes against `items.md5/sha1/sha256` (zero-byte items never match); IPs / domains / URLs / e-mails
  against extracted entities (a domain also matches its sub-domains, URLs on it and e-mail addresses at it), against
  every string value of parsed records (URLs, IPv4 addresses, e-mail addresses and host-like keys in browser history,
  connection records, e-mails, chats ...; time budget 120 s, then `partial`), and as phrases in the full-text indexes
  of items and records (same engine as Search / watch lists; first 5,000 network indicators). Text hits are marked
  "phrase found in indexed text - verify in context" (tokenisation can match e.g. `evil com` for `evil.com`).
* Watch lists: an IOC list's IPs and e-mails can be copied to a watch list (kinds ip / email; domains and URLs as
  keywords) so they are also matched across every case (`analyser/features/watchlists.py`, which the IOC matcher
  reuses for full-text phrase lookups). Hashes are left to hash sets.

### Entropy / PE (`threat_entropy.py`)
* Shannon entropy in bits per byte. Flag = entropy >= threshold (default 7.5) and size >= 4 KiB and the format does
  not explain it: MIME type (images, audio, video, fonts, archives, compressed, Office / ODF, PDF, PKCS, SQLite ...),
  extension list, or leading magic bytes. Items already marked `encrypted` are not flagged again. Purpose: possible
  encrypted containers (VeraCrypt / TrueCrypt volumes have no signature), packed / encrypted payloads, random data.
* PE quick facts (native parser, bounded): machine, linker timestamp (can be forged or zeroed - shown as such), DLL,
  subsystem, .NET, Authenticode certificate table **presence** (the signature is not validated), sections with
  entropy (a section >= 7.2 gives a low-severity "high-entropy section" hit), imphash when `pefile` is installed.

## Determinism

Same input -> same output: rule files sorted by name, namespaces derived from file names, items in id order, hits
sorted, YARA matches sorted by (namespace, rule) and strings by offset, entropy over fixed sample positions. Tested
(`test_determinism_same_input_same_hits`). Runs record rule-set versions / SHA-256 and engine versions
(yara-python / libyara, Sigma subset engine id, libevtx, pefile).

## Tests (synthetic data only)

`tests/test_threat.py`: Sigma modifiers / wildcards / null / keywords / `1 of` / base64offset / windash / cidr /
exists / category aliases / unsupported rules; XML field extraction; IOC TXT / CSV / STIX parsing incl. skipped
patterns; entropy and hand-built PE header facts; YARA compile errors, include refusal, string-instance bound; end to
end through the API: YARA import from a folder, versioning (unchanged import, v2, version switch), auto-tag, size
bound, disable; Sigma over the public `Security.evtx` test log (84 hits for EventID 4624 + LogonType 2, cross-checked
by an independent regex count over the raw XML); IOC hits by hash / entity / record / text, item section, watch-list
copy; entropy flags (random .bin flagged, random-content .zip not, PE high-entropy section), overview insight, Excel
export with SHA-256 header; finalise hook; reader edition refusal. YARA tests use a harmless marker string.

## Limits / needs real-data validation

* Sigma subset coverage on a real rule collection (e.g. SigmaHQ windows rules): measure the share reported
  unsupported and spot-check hits against a reference engine (e.g. Chainsaw / Hayabusa / pySigma+backend) on the
  same EVTX set. Field naming differences between Sysmon and Security 4688 beyond the three aliases are not mapped.
* Large cases: YARA run time and memory (content read fully up to the size limit), EVTX logs > 1 GB are not re-read
  (fallback to stored records), IOC record scan time budget (`partial`).
* IOC text hits depend on tokenisation; record scanning extracts URLs / IPv4 / e-mails by regex (IPv6 in free text
  only when the whole value is an address).
* PE parser: malformed / truncated headers report an error instead of facts; signature presence is not validity.
* Entropy thresholds: false positives on unusual compressed formats not in the list, false negatives on encrypted
  data with low-entropy padding or headers; validate on a set of known containers (VeraCrypt, BitLocker-to-go,
  packed samples from a malware lab - never committed here).
