# Mobile extractions — overview

How a phone extraction travels through Case Analyser, the same pipeline a mobile forensic suite uses:

```
container  ->  platform detection  ->  logical file tree  ->  app decoders  ->  deleted-record recovery  ->  artifacts  ->  views
(CLBX, UFD,     (device.info:          (device / logical    (structure-     (SQLite WAL / journal /       (chats, calls,   (Devices & apps,
 iTunes, ADB,    model, OS, IMEI,       paths + original     matched,        freelist)                     contacts, ...)   Conversations,
 FFS zip/tar,    tool, extraction)      times)               Android / iOS)                                                Timeline, Map ...)
 UFDR)
```

| Stage | Where | Documentation |
|---|---|---|
| Containers (this page) | `analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup,mobile_detect,ufdr}.py`, dispatch `analyser/ingest/containers.py`, recognition `analyser/extract/sniff.py` | `docs/validation/mobile-containers.md` |
| Decoder context, SQLite sidecars, selective decoding | `analyser/extract/parsers/mobile/__init__.py`, `analyser/extract/sqlite_sidecars.py` | `docs/validation/mobile-plumbing.md` |
| App decoders | `analyser/extract/parsers/mobile/{android,ios}/` | `docs/validation/mobile-ios.md` (and the Android counterpart) |
| Cellebrite reader reports (UFDR) | `analyser/extract/parsers/ufdr`, `analyser/features/phone.py` | `docs/FORMATS.md` |
| Devices & apps view | `analyser/features/devices.py`, `web/src/features/devices/` | `docs/validation/mobile-devices-ui.md` |

## Adding a phone extraction as evidence

Evidence is always a folder (or a disk image). Put the extraction in a folder exactly as the tool wrote it and add
the folder; every supported form is recognised by its content:

| What you have | What the case shows |
|---|---|
| `*.clbx` (Cellebrite full file system) | the device's file system under its original paths (`private/var/mobile/...`), times from the CLBX metadata |
| UFED folder: `*.ufd` + `*.zip` (+ `*.ufdx` above several extraction folders) | the ZIP re-rooted to device paths (`Dump/data/data/x` → `data/data/x`), the `.ufd` values (device, tool, times as written) and a check of the SHA-256 it records; missing files are problems |
| `*.ufdr` (reader report) | decoded records + files at their device paths (existing UFDR support) |
| iTunes / Finder backup folder (`Manifest.plist`, `Manifest.db`, `00/…`) or a ZIP of it | files under `Domain/relativePath` below `Manifest.plist`; **encrypted backups are decrypted with the case passwords** |
| `*.ab` (`adb backup`) | `apps/<package>/…` members with their on-device path in the item metadata; encrypted backups decrypted with the case passwords |
| GrayKey / Elcomsoft / Magnet / TWRP full-file-system `.zip` / `.tar` | expanded as usual + the device detected from `build.prop` / `SystemVersion.plist` / commcenter / packages |

**Passwords**: put iTunes backup passwords and ADB backup passwords in the evidence's password list (the same list
used for ZIP / Office / Signal). Each password is tried in order; the item metadata says which one worked
(`decrypted with case password #n`), never the password itself. A backup no password opens is a problem item
"Encrypted — supplied passwords did not work".

**Limits**: a phone file system has 0.5–2 million files; the default `max_members` (100,000) stops expansion early
(status `limit`, device record still produced). Raise `max_members` and `max_expand_bytes` for mobile evidence.

## The device record

Each container produces ONE `device.info` artifact and the same values as `meta.mobile_device` on the container
item: platform, make, model, device name, OS + version, build, serial, IMEI(s), phone numbers, ICCID, time zone,
extraction type, tool + version, container (+ version), acquisition time, encrypted flag, and for detected dumps
`value_sources` (which member each value came from). Values are copied from the extraction as written; nothing is
inferred beyond the platform.

## Plumbing the lead must wire (owned by worker / job)

1. **Container artifacts** — `ChildSink.artifacts` (containers.py) holds the `device.info` record. In
   `analyser/ingest/worker.py::process_task`, after `expand(...)` and next to the `item_meta` merge:

   ```python
   if getattr(sink, "artifacts", None):   # container-level records (mobile device.info)
       res["an"]["artifacts"] = (res["an"].get("artifacts") or []) + sink.artifacts
   ```

   `job.handle` already writes `an["artifacts"]` for any item, containers included (verified in a simulation: the
   Devices summary then lists CLBX / iTunes / ADB / FFS-zip cards).
2. **Logical paths** — container children carry device / logical paths in `member`, so the plumbing's
   `logical_path` (vpath without `evN:`) already reads `/ffs.clbx!/private/var/mobile/...`,
   `/Backup/Manifest.plist!/AppDomain-…/Documents/ChatStorage.sqlite`, `/x.ab!/apps/<pkg>/db/x.db`. Child meta adds
   `ios_domain` / `ios_relative_path` (iTunes) and `android_device_path` (ADB: `/data/data/<pkg>/databases/x.db`); a
   decoder that wants the on-device path of an ADB member can read it from there if the plumbing passes item meta.
3. **Folder-form iTunes backups** — the folder scan also ingests the hashed originals. Optional improvement: when a
   folder contains `Manifest.plist` + `Manifest.db`/`.mbdb`, the scan could mark the `xx/<40 hex>` files as
   "listed-only" (hash, no content analysis) so decoders do not run twice on unencrypted backups.
