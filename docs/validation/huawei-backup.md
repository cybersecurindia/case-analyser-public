# Huawei / Honor HiSuite and KoBackup backups — validation notes

**Status: UNVERIFIED against real HiSuite / KoBackup backups.** Every test uses synthetic backups that a test helper
(`tests/test_huawei_backup.py`, `build_huawei_backup`) writes with the same scheme the importer reads. The tests show
that the importer matches the published scheme. They do not show that it matches what a given HiSuite or KoBackup
version writes. Do not rely on decoded output in court until a real backup of the same tool version has been checked
as described below.

## What it does

* **Code:** `analyser/ingest/logical/huawei_backup.py` (container),
  `analyser/extract/parsers/mobile/android/huawei.py` (database decoder).
* **Dispatch:** `analyser/extract/sniff.py` uses the kinds `huawei_info` and `huawei_zip`;
  `analyser/ingest/containers.py` maps them to `huawei_backup_info` and `huawei_backup`.
* **Recognition is by content.** An `info.xml` counts as a backup when it has the `<info.xml>` root with `<row>`
  elements, or the `HeaderInfo` / `BackupFile*` tables. A ZIP counts as a backup when a folder in it holds such an
  `info.xml` next to `.db`, `.tar`, `.apk` or `.enc` files, or next to sub-folders.
* **Entry points:**
  * **The backup folder:** pick the folder or its `info.xml`. The folder is scanned, and its `info.xml` expands the
    backup that sits beside it.
  * **A ZIP of the backup.**
  * **A backup inside other evidence:** a backup folder inside an evidence folder is found by the folder scan, and a
    zipped backup is found anywhere. An `info.xml` inside a disk image or an archive, without its folder, gives
    metadata and a device record only.
* **Output paths:**

  | Backup file | Shown in the case as |
  |---|---|
  | `<pkg>.tar` and `<pkg>.tar.N` | `data/data/<pkg>/…` |
  | `<pkg>.apk` | `data/app/<pkg>-1/base.apk` |
  | Media | `storage/…`, or the original device path given in a Multimedia XML |
  | Huawei databases | `huawei_backup/db/<name>.db` |

  Each member's metadata records:
  * the backup file it came from
  * the decryption scheme used
  * whether the content was verified (`decrypt_content_verified`)
  * for tar members: the tar member name, mode, uid and gid
* **Device record:** one `device.info` artifact, also stored as `meta.mobile_device`. It is built from these
  `info.xml` fields:

  | Device record field | Taken from |
  |---|---|
  | make / brand | `BackupFilePhoneInfo.productManufacturer` / `productBrand` |
  | model | `productModel` |
  | os_version, sdk | `versionRelease`, `versionSdk` |
  | build | `displayId` |
  | emui_version | `romVersion`, `emuiVersion` and similar columns |
  | board_platform | `boardPlatform` |
  | serial_hash | `snHash`. This is a hash, **not** a serial number, and is never stored as `serial`. |
  | backup time | `HeaderInfo.dateTime` (epoch ms, UTC) |
  | backup format | `HeaderInfo.version` / `miniVersion` |
  | tool version | `BackupFileVersionInfo.softVersion`, or HiSuite's `backupinfo.ini` when present |

  The record also holds the number of modules and app packages.
* **Decoder:** the decoder recognises Huawei's own `*_tb` tables by their structure:

  | Database | Tables |
  |---|---|
  | contact.db | `raw_contacts_tb` / `data_tb` |
  | calllog.db | `calls_tb` |
  | sms.db | `sms_tb`, `pdu_tb` / `part_tb` / `addr_tb` |
  | calendar.db | `Events_tb` / `Reminds_tb` |
  | Memo.db | `*note_items_tb` and `*note_items_new_tb` |

  Contacts, calls and SMS/MMS go through the existing AOSP telephony decoder, using TEMP views that give the tables
  their provider names. So they produce the same artifact types and the same communication records as an Android
  file system. Calendar entries become `calendar.event` and notes become `note`. Rows the phone had marked deleted
  are kept and flagged `deleted`. Every artifact records `source_format`, `source_table` and `source_db`.

## Encryption scheme (ported from kobackupdec, MIT; see docs/THIRD_PARTY.md)

| Step | Method |
|---|---|
| Backup key (KoBackup "v4") | `PBKDF2-HMAC-SHA256(password, pwkey_salt[:16], 5000)` → AES-256-GCM, nonce `pwkey_salt[16:32]`, unwraps `e_perbackupkey[:32]` |
| Password confirmation | the GCM tag of `e_perbackupkey`, or `checkMsg` |
| Iterations fallback | if 5000 iterations confirm nothing, 10 000 is tried once, as one recovery write-up reported |
| Backup key without `e_perbackupkey` | the password itself |
| `.db` / `.tar` module files | AES-256-CTR, key `PBKDF2(backup key, encMsgV3[:32], 5000)`, counter `encMsgV3[32:]` (kobackupdec). Otherwise AES-256-GCM with `PBKDF2(password, encMsgV3[:32], 5000)` and a trailing 16-byte tag (HiSuite 11+, as published by hisuite-backup-decrypt) |
| CTR acceptance | accepted only when the decrypted header is the expected one (SQLite / ustar / ZIP) |
| GCM acceptance | only with a valid tag |
| HiSuite 11+ password check | `checkMsgV3` (HMAC over the encrypted module file) |
| PMS split parts `<pkg>.tar.N` | AES-256-GCM per part, `PBKDF2(backup key, encMsgV3[:32], 10000)`. Each part must authenticate; parts are joined in numeric order; a missing or out-of-order part is reported and that app is skipped |
| Multimedia `.enc` | AES-128-CTR with `SHA-256(backup key)[:16]` and the `<Iv>` from the XML (kobackupdec). Otherwise, when `backupinfo.ini` has `derivedSalt`, AES-256-CTR with `scrypt(SHA-256(password), derivedSalt, 2^15, 8, 2)` (HiSuite 14, as published). Accepted when the decrypted header is a known file type |

**Media without a known header.** For media from a verified KoBackup v4 backup, a decrypted file whose header is not
a known type is still emitted. It is flagged `decrypt_content_verified: false`, because AES-CTR has no tag and there
is no other way to check it.

**Passwords.**
* Passwords come only from the evidence / case password list.
* Each password goes through the fixed variants above once. Nothing is generated or brute-forced; a test checks this.
* The metadata records which list entry worked (`case password #n`) and how it was confirmed, never the password.
* When no password works:
  * the status is `encrypted`, with a note
  * the device record is still written
  * in a ZIP, the encrypted files stay at their ZIP paths, marked `encrypted backup content (not decrypted)`

## Known limits

* **Folder form does not duplicate files.** Only files that needed decryption are emitted, plus split tars.
  Plaintext `.db`, `.tar` and `.apk` files are already items of the evidence folder, and the normal tar expander
  opens plaintext tars. The cost is that plaintext app tars in a folder keep their backup path (`<pkg>.tar/…`)
  instead of `data/data/<pkg>/…`. A ZIP of the same backup maps everything.
* **Split parts in folder form.** The folder scan also sees the parts of a plaintext PMS split `<pkg>.tar.0`, `.1`, …
  `.tar.0` may be opened by the ordinary split / tar logic in addition to this importer.
* **Encrypted files of any size** are decrypted by streaming to a temporary file (and a ZIP member is first copied
  out). That needs free space in the case's temporary folder.
* **Not supported:**
  * HarmonyOS 2+ / HiSuite backups that use `info.json` with `backupKey` / `backupSalt` (a different scheme).
  * HiSuite's self-generated password mode (kobackupdec does not support it either).
  * Media `*_MediaInfo.db.enc` index files.
  * Phone Clone transfers.
* **`checkMsgV3`** is used only to confirm a password, and only when `info.xml` has no `checkMsg` /
  `e_perbackupkey`. Its formula is published by a single source.
* **Other `.xml` files** in the backup are treated as descriptors and are not emitted as members.

## Versions the scheme is believed to cover (from public sources, unverified here)

| Tool / version | Basis |
|---|---|
| KoBackup on EMUI 8–10 (phone-side backups in `Huawei/Backup/backupFiles1/…`), backup format with `e_perbackupkey` + `pwkey_salt` | kobackupdec (tested by its authors on EMUI 9/10 era backups) |
| HiSuite ≤ 10.x PC backups | kobackupdec README and forum reports ("works up to HiSuite 10.x") |
| HiSuite 11.x – 14.0.0.370 PC backups (GCM module files, `checkMsgV3`, scrypt media) | hisuite-backup-decrypt README (tested by its author on 14.0.0.370; 13.x "probably") |
| PMS split app tars (`backupVersion` 31 era) | kobackupdec PMS-split addition |
| HiSuite ≤ 9.1.0.305 | the same scheme. CVE-2019-5263 (a weak password check) is **not** exploited; only supplied passwords are tried |

## What needs real-data validation

Do this with a backup the examiner made of a test phone with known data:

1. **Several tool versions:** one KoBackup (EMUI 9/10) backup, one HiSuite 10.x and one HiSuite 12–14 backup, each
   encrypted with a known password.
2. **Hashes:** compare the decrypted `.db` / `.tar` hashes with kobackupdec or hisuite-backup-decrypt output for the
   same backup.
3. **Counts:** check record counts against `recordTotal` in `info.xml` (shown as `module_records` in the container
   metadata): contacts, calls, SMS/MMS, calendar and notes.
4. **Time zone:** check times against the phone. Huawei tables store epoch ms in UTC; MMS `pdu_tb.date` is in
   seconds.
5. **Device record:** check model, EMUI version and backup time against the phone and the HiSuite UI.
6. **Tar layout:** confirm which of the two forms real app tars use, so the `data/data/<pkg>` mapping is right.
   * whole tars: member paths include the package folder
   * split tars: paths are relative to the package folder
7. **Wrong password:** a wrong password must give status `encrypted`, and must never produce output.
