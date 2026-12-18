# Vendor mobile formats — validation notes

Code: `analyser/ingest/logical/{adb_backup,vendor_dumps,split_tar,vendor_guide}.py`, hooks in
`analyser/extract/sniff.py` (`_vendor_post`, MIUI check in `_binary_kind`, split-tar names) and
`analyser/ingest/containers.py` (`_mobile_after`, `expand_split`, kinds `keychain` / `vendor_guide`).
Tests: `tests/test_vendor_formats.py` (synthetic inputs only). Background: `docs/research/vendor-mobile-formats.md`.

## What it does and how

| Input | Method | Status |
|---|---|---|
| Xiaomi MIUI `.bak` | `ANDROID BACKUP` magic at a line start within the first 8 KiB, printable text before it, and a valid ADB header after it (version 1–5, compression 0/1, encryption none/AES-256). The text lines are kept as written; `key=value` / `key: value` lines and a package-name token are picked out. A `descript.xml` beside the file is read for device / MIUI version / date (tag names guessed). | Header layout **unverified** — no public spec, no sample. Plain `.ab` reading is unchanged (offset 0). |
| Magnet ACQUIRE quick image | `image_info.txt` at the root (≤ 2 folders deep) plus one of: "ACQUIRE"/"Magnet" in its text, `adb-data.tar`, `Agent Data/`, or `sdcard/` + `activity_log.txt`. `key: value` lines are kept raw and mapped by common key names. | Layout from a 2017 description — **unverified for current ACQUIRE versions**. Key names are guesses. |
| `adb-data.tar` / any tar in ADB layout | When ≥ 50 % of members are `apps/<pkg>/<token>/…`, each member gets `android_package` / `android_device_path` (same mapping as `.ab`). | Self-consistent with AOSP layout. |
| `Agent Data/*.db` | Marked `acquire_agent_copy`; well-known provider DBs get `android_device_path_inferred` (labelled inferred). Decoders / App Finder match by structure. | Mapping of agent DB names is an assumption. |
| Keychain exports (`*keychain*.plist` / `.xml`) | Name hint + content: plist (binary/XML) whose top-level classes (`genp`, `inet`, `cert`, `keys`, `idnt`) are lists of items, or generic XML whose elements carry ≥ 2 of `acct/svce/agrp/srvr/labl`. Each item → `account.credential`. Secret (`v_Data`, `data`, `password`, …): masked + SHA-256 + length unless `include_secrets`. | GrayKey `keychain.plist` and EIFT `keychain.xml` structures are **unverified** (modelled on Apple attribute names used by common keychain dumpers). |
| GrayKey / EIFT tool hints | `files_full*.zip` → tool "GrayKey (inferred from the output file name)". `data.tar` / `system.tar` with `keychain.xml` beside → EIFT. `mem.zip` beside `files_full.zip`/`keychain.plist` → memory note. | Name-based, labelled as inferred. GrayKey PDF report is indexed as a document; device fields are NOT parsed from it (layout unknown). |
| Compressed tars | `.tar.gz/.tgz/.tar.xz/.tar.bz2/.tar.zst` now run the phone platform detection. Fixed: `.bz2` decompression used a `fileobj=` keyword `BZ2File` does not accept (it previously fell back to 7-Zip or failed). | Tested synthetically. |
| Split tars | `name.tar.N` (any start 0/1, any width ≤ 4 digits) incl. `.tar.gz.N`; parts read consecutively from disk; gap → `corrupt` + `missing_parts` / `unused_parts`. Later parts record `split_volume_of`. Inside another container (no disk path) the siblings are unreachable: later parts are recorded, the first falls back to 7-Zip. | Tested synthetically. Encrypted parts (e.g. Huawei backupVersion 31) are not joined. |
| Recognise-and-guide | `identify_vendor_file(path_or_head, name)` → vendor / format / steps / `detected_by` / `confidence`. During processing, single vendor container files (XRY family, `.ofbr` when the Oxygen importer did not claim it, `.mfdb`, `.mobiledit`, `mobiledit_backup.xml`, `.spbm`, `.bk` under a Smart Switch folder, Belkasoft) keep their own type/analysis and get status `unsupported` with the guidance (problem bucket `unsupported:vendor`). Folder hints (Oppo / Vivo / Smart Switch PC / AXIOM portable case) are used only by the wizard probe, so ordinary files inside such folders do not become problem items. | XRY content signature (`XRY` + `SEC`) is from a community write-up — **unverified**. |

## Limits

- Nothing was tested against real vendor files. Every "content" signature above needs 2–3 real samples.
- Secrets: with `include_secrets` off the secret is not stored in artifacts or the text index, but the original
  keychain file is still stored as a native and can be opened in the viewer (it is evidence).
- `passwords.txt` (GrayKey) is indexed as an ordinary text file.
- The EIFT `data.tar` + `system.tar` pair produces one device record per tar when both are detected as phones
  (`system.tar` alone usually is not: no user-data tree).

## Needs real-data validation

1. MIUI `.bak` header lines and `descript.xml` tag names (several MIUI versions).
2. Current Magnet ACQUIRE `image_info.txt` keys and folder layout (Android quick, iOS quick).
3. GrayKey `keychain.plist` and EIFT `keychain.xml` structure; secret field name and encoding.
4. Whether `.xry` really starts with `XRY` and contains `SEC/` markers in the first 4 KiB.
5. Smart Switch file names (`.spbm`, `.bk`) and Oppo / Vivo backup folder names.
