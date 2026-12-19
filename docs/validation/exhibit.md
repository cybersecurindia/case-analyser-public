# Exhibit / technical details report

Module: `analyser/features/exhibit.py`. Tests: `tests/test_exhibit.py`. UI: `web/src/features/exhibit/`
(Examiner Evidence page: "Technical details…" button and row context menu; Processor Evidence & activity tab:
"Exhibit details" panel in each expanded evidence row).

## What it does

One section per evidence source, in the spirit of the X-Ways "Technical Details Report" and an FSL exhibit
description, built from data the case already holds:

| Section | Contents | Where the values come from |
|---|---|---|
| Evidence identity | case number #, label, custodian, kind (disk image / multi-image array / folder / single-file mobile extraction / mobile backup folder), source path, added by / at, status, acquisition evidence number, description, notes, manifest SHA-256 | `evidence` row; E01 header or our acquisition log for the acquisition number |
| Disk / device | make / model, serial, device label, media type, physical / write-blocker flags, capacity (bytes and sectors), sector size, number of sectors, interface | E01 header (`evidence_image.acquisition`, read when the image was added); our acquisition log JSON (`<image>.json`, `analyser/acquire`) for drives imaged by this tool (model, serial, bus, removable) |
| Mobile device and extraction | make, model, OS / version, build, serial, IMEI (shown in full: it is evidence data), IMSI, ICCID, numbers, owner, extraction type / tool / version / start / end, examiner, device time zone | `device.info` / `phone.device` artifacts (read with the alias lists of `analyser/features/devices.py`), each block naming the record id, item id and path; the acquisition-file probe stored in `evidence_source.probe` |
| Acquisition files | each file of a single-file mobile extraction (and the files a UFD/UFDX names) with size, MD5, SHA-1, SHA-256 | `evidence_source.files`, hashed by processing (`hashed_at`) |
| Image | format, EWF variant, first segment, media size, chunk size, compression, acquisition case number / examiner / dates / software / OS, segment list with sizes, stored vs computed hashes with per-algorithm result, verification status, statement (`images.verification_statement`) and time, acquisition read-error list (EWF `error2`), integrity warnings, read errors met during verification, our own acquisition (hashes, read-back verification, bad sectors, warnings), the case audit row `acquire.<status>`, the workspace register entry, array members (multi-image arrays) | `evidence_image` row; acquisition log JSON; case audit; `<workspace>/acquisitions/register.jsonl` |
| Volume layout | partition table type, sector size used, layout table (start / end sector, sectors, start byte / size in bytes, file system, label, encryption), space not covered by a listed partition, per volume: id, scheme, partition type, GUID, start, size, file system, label, **cluster / block size**, **file-system serial number**, bootable / logical flags, processed / excluded, item / deleted / listed-only counts, error; encryption (type, method, volume identifier, key protector types, state, **how it was unlocked**); volume-system records (LVM / md RAID / LDM / Storage Spaces / VeraCrypt), possible-encryption heuristics (labelled as such); volume shadow copies | `evidence_image.volumes` (written by the probe and by the scan); boot sector / superblock for cluster size and serial (see below) |
| Processing summary | items, source files, extracted items, folders, deleted entries, carved files, metadata-carved files, recovered mobile records, data size, processing exceptions, reconciliation result, image profile, processing start / finish, ingest jobs, tool versions, processing options (secrets as a count) | case database counts; `jobs`; the exception report computation (`analyser/features/exceptions.py`), so the numbers equal the exception report |

Every key/value block and table carries a `source` note (e.g. "E01 header", "phone.device record #1 (item #3,
ev1:/phone.ufdr!/report.xml)", "acquisition log usb.E01.json (SHA-256 …, matches the hash recorded at
acquisition)", "case audit row #42"). A value the case does not hold is `null` in the API and "not recorded" in
the documents; nothing is estimated.

### Output

* API: `GET /api/cases/{c}/exhibit` (all), `GET /api/cases/{c}/exhibit/{evidence_id}`; `?read_image=0` skips the
  boot-sector reads.
* Report annex "Technical details of exhibits" (report builder include option `exhibit`). There is no separate
  court profile in the report builder, so the option is **on by default** for new reports (like the exceptions
  annex). Report settings saved before this option existed have no `exhibit` key and are rendered without the
  annex, so re-rendering an old report does not change it. The "Evidence sources" annex points to it.
* Standalone document per evidence or for all evidence (HTML / PDF / Word, same renderers and styles as the
  court report): `GET /api/cases/{c}/exhibit.{html|pdf|docx}[?evidence_id=]` (browser download) and
  `POST /api/cases/{c}/exhibit/export {format, evidence_id?}` (written to `<case>/exports/`, used by the desktop
  Save dialog). Both are audited as `report.exhibit` with the file SHA-256 and the SHA-256 of the content model.
  The POST route is in `analyser/edition.py READ_ONLY_ALLOWED` (writes only under exports/, like the other
  exports), so read-only portable cases and the reader edition can view and export.
* Section 63 certificate draft (`certificate_render/section63.py`): Part A.1 lists, per evidence, the device
  identity values the case records (with their source) above the blank lines the signer completes; Part A.2 adds
  the acquisition hash values (hashes stored in the image, MD5 / SHA-1 / SHA-256 of mobile acquisition files)
  under the manifest-hash table. No statutory wording was added or changed. Helper: `exhibit.certificate_facts()`.

## Method notes

* **Sectors.** Sector numbers use the sector size recorded in the image metadata (E01 `bytes per sector`). When
  the format records none (raw, VMDK, QCOW), 512 bytes is used, which is the value the partition-table parser
  used; the source note says so. Sizes that are not a whole number of sectors show the remainder.
* **Unpartitioned space** = media size minus the top-level MBR / GPT partitions (volumes inside containers are not
  counted). The gaps include the partition table, EBRs and alignment sectors; they are not "unallocated space" in
  the file-system sense.
* **Cluster size and file-system serial** are not stored by processing. They are read from the first 4 KiB of each
  unencrypted volume at a fixed media offset, read-only, through the normal image engine, only when the image is
  reachable at generation (cached per image path, size and mtime): NTFS boot sector (bytes/sector × sectors/cluster,
  64-bit serial shown as Windows `XXXX-XXXX` plus the full value), FAT12/16/32 boot sector (serial and label only
  when the extended boot signature 0x29 is present), exFAT boot sector (shift values, serial), ext superblock
  (block size, UUID, volume name). Encrypted volumes are never decrypted for this (no keys are passed). If the
  image is not reachable (e.g. a portable case on another computer), these values are "not recorded" and the
  source note says why. APFS / HFS+ / F2FS values are not parsed.
* **Segment sizes** come from our acquisition log when the image was made by this tool, otherwise from the file
  system at generation when the segment files are reachable (the size source column says which).
* **Our acquisition records** are matched by the image path: audit rows `acquire.<status>` with that target, the
  JSON record `<image>.json` / `<image>.<n>.json` whose `image_path` is the image (its SHA-256 is compared with the
  `log_sha256` recorded in the audit row: "matches" / "DIFFERS"), and the workspace register line.
* **Secrets.** Passwords, BitLocker recovery keys, keyfiles and similar options are shown only as counts
  ("[2 supplied]"). How a volume was unlocked is shown by method ("recovery password — supplied in the evidence's
  password / recovery-key list; the secret itself is not reproduced"). As a second safeguard every string value of
  the output is scrubbed for every secret recorded in any evidence's options.
* **Determinism.** The model is a pure function of the case state (and, for boot-sector values and segment sizes,
  of the image files). Documents print the generation time; for a fixed generation time the HTML, PDF and DOCX
  bytes are identical (tested).

## Tests (`tests/test_exhibit.py`)

Synthetic inputs only: `tests/fixtures/images/synth_mbr.E01` (mtime and SHA-256 asserted unchanged), an E01 made by
`analyser/acquire` from a generated MBR + FAT16 disk (acquisition log JSON + audit row), a folder evidence, a
synthetic UFDR (`tests/fixtures/ufdr/make_ufdr.py`) as single-file mobile evidence. Asserted: evidence kinds,
identity, E01 header values, capacity in bytes and sectors, layout start / end sectors, gaps, boot-sector values
against an independent read through libewf, FAT serial and cluster size of the acquired disk against the values
written into the generated boot sector, the acquisition log (model, serial, bus, hashes, read-back result), log
tamper detection, mobile device record (model, record id source), acquisition-file MD5 / SHA-1 / SHA-256 against
hashes computed in the test, "not recorded" when the image is not read, a source note on every block, no secret in
the JSON or the rendered HTML, encryption "how unlocked" without the secret, determinism (JSON and all three
formats), report annex default on / off / old settings, certificate facts and the Section 63 draft, API routes and
the audit rows.

## Limits — needs validation on real data

* Real E01 / Ex01 images from EnCase, FTK Imager, Tableau and Guymager: header fields differ by tool (make vs model
  in one field, interface not recorded by EWF at all). Ex01 (EWF2) read-error lists are not parsed (stated in the
  output).
* NTFS / FAT / exFAT serial formatting has been checked against the bytes; it should be compared with what Windows
  (`vol`, `fsutil fsinfo ntfsinfo`) and X-Ways show for the same real volumes.
* BitLocker / LUKS / VeraCrypt descriptions come from the volume discovery records; real encrypted images with
  several protectors should be checked for the protector list wording.
* Mobile device records: field coverage depends on the decoder (UFDR, CLBX, iTunes, ADB, Oxygen); several device
  records in one extraction are all shown, each with its record id. Real extraction reports of several tool versions
  are needed.
* Volume shadow copies are listed only when they were included at processing; otherwise the document says they
  were not examined.
* Images processed by older versions may lack per-volume counts; those rows are omitted, not estimated.
