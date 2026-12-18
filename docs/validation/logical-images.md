# Logical evidence containers: AD1 and L01/Lx01 — format notes and validation status

Logical images hold a folder tree in one segmented file. The tool expands them as containers
(`analyser/ingest/logical/ad1.py`, `analyser/ingest/logical/ewf_logical.py`; container kinds `ad1` and
`ewf_logical`). Their members get the same processing as files in a folder: type detection, extraction, nested
archives and mail stores, entities and search. The images are only read. Nothing is mounted or written.

## What the examiner gets

| | AD1 (FTK Imager custom content image) | L01 / Lx01 (EnCase logical evidence file) |
|---|---|---|
| Detection | `ADSEGMENTEDFILE\0` (segment), `ADCRYPT\0` (encrypted) | `LVF\x09\x0d\x0a\xff\x00` (L01), `LEF2\r\n\x81\x00` (Lx01), EVF with media type 0x0e |
| Segments | `.ad1`, `.ad2` … are joined from the first segment (any letter case). Later segments are listed with `meta.ad1_segment_of` and are not expanded again | `.L01`, `.L02` … joined through libewf (`pyewf.glob`). Later segments get `meta.l01_segment_of` |
| Tree | Original names and paths. Folders become folder items with their own times, and empty folders are kept | Same |
| Times | created → `ctime`, modified → `mtime`, accessed → `atime`. Raw strings are kept in `meta.ad1_times`, and NTFS MFT-changed and $FILE_NAME times are added when present | created, modified (written), accessed, plus entry-modified (`meta.l01_entry_modified`) and deletion time (`meta.l01_deleted_time`) |
| Attributes | `meta.ad1_attributes` (hidden, system, read-only, archive, encrypted, compressed …), `meta.ad1_attrs` (short name, owner SID, MFT record …), and `deleted` for entry type 2 | `meta.l01_attributes` (hidden, system, deleted, stream, link …) from the ltree flags |
| Per-file hash check | MD5/SHA-1 are recomputed while the data is read, then `meta.ad1_hash_check = match / mismatch / not_stored` | Same, from the stored MD5 (and SHA-1 if present): `meta.l01_hash_check` |
| Image-level | `meta.acquisition` from FTK's `<image>.ad1.txt` log (case and evidence numbers, examiner, notes, software, start/end, stored image MD5/SHA-1, segment list). `meta.ad1_image_hash_check` holds FTK's image hash, recomputed in the same pass (`match / mismatch / not_stored / not_computed`) | `meta.acquisition` from the EWF header values (case, evidence number, examiner, notes, dates, software) and stored media hashes |
| Encrypted | Status `encrypted`, detail "Encrypted AD1 — not opened (…)". Never silent | libewf error mentioning encryption → status `encrypted` |
| Damage | A damaged chunk or a missing segment affects only the members involved: they become `corrupt` placeholders with the reason, and the other members are kept. Missing segments set the container to `corrupt` and list them in `meta.ad1_missing_segments` | An unreadable entry becomes a `corrupt` placeholder. A file that libewf cannot open makes the container `corrupt` |

A **stored-hash mismatch** keeps the member's content as it was read. The member gets status `corrupt` with the
detail "Stored hash mismatch: MD5 stored …, computed …". It is counted in the Processor problem summary and in the
exception report under the bucket **"Stored hash mismatch"** (`corrupt:hash_mismatch`,
analyser/ingest/problems.py). The guards (`max_members`, `max_expand_bytes`, `max_ratio`, `max_depth`) apply as for
any other container.

## AD1 format: sources and decisions

The parser is our own implementation. No code was copied, and GPL/AGPL code was read only to learn constants.
These public descriptions informed it:

* P. C. Bjelland, *AccessData Format (AD1) specification* (pyad1, `documentation/AccessData Format (AD1).asciidoc`,
  Apache-2.0) — segment margin, image header, item header, chunk table, metadata records, image verification idea.
* SecurityRonin/ad1-forensic `docs/format.md` (Apache-2.0) — logical addressing across segments, header field
  offsets (v4 name address), `ADCRYPT` detection.
* TRACE Forensic Toolkit `trace_app/core/ad1.py` module description (MIT) — segment size field (u64 @32), image-hash
  composition (header, 372-byte v4 trailer, structures, content digest), the companion `.ad1.txt` log.
* fox-it/dissect.evidence `c_ad1.py` (AGPL-3.0; constant names only, no code) — attribute keys
  (0x7 accessed, 0x8 created, 0x9 modified, 0xa002 MFT changed, flag keys, entry type 2 = deleted).
* tmreyno/CORE `docs/formats/AD1.md` (MIT) — confirmation of the item and metadata offsets.

**Timestamp keys.** The public notes disagree here: pyad1 and ad1-forensic say 0x8 is "modified", while
dissect.evidence and TRACE say 0x8 is "created" and 0x9 is "modified". The real sample supports the second
reading. A file downloaded at 07:43:59 finished at 07:44:13 (0x8 < 0x9), and the folders' 0x9 values come just
after their last file was added. The raw strings are always kept in `meta.ad1_times`, so the mapping can be
re-checked. The times are stored as UTC strings. The sample's access times (07:46:59) come right before the
acquisition start, which FTK logged as 09:47:47 local time (UTC+2), and this confirms UTC.

**Encrypted AD1 (ADCRYPT).** Public notes (ad1-forensic, cick `doc/ewf.md`, and the GPL exhume_body reader) describe
a 512-byte+ header with a PBKDF2-derived key and AES. We have no real encrypted sample to test a decryptor
against. A decryptor tested only against our own encryptor would prove nothing, so decryption is **not
implemented**. Encrypted images are always reported as `encrypted` ("Encrypted AD1 — not opened").

## L01 / Lx01

These files are read through libewf-python's file-entry API (`handle.get_root_file_entry()`, sub-entries, `read`,
times, `md5_hash_value`/`sha1_hash_value`). libewf does not expose an entry's flags, so the parser reads them from
the EWF1 `ltree` text. That text is described in the libewf documentation "Expert Witness Compression Format",
chapter "Ltree section" (GFDL). The flags cover folder vs. empty file, deleted, hidden/system and the deletion
time. They are used only when the ltree rows line up with libewf's entries by name and position. For Lx01 only
libewf's values are used: a folder is an entry with sub-entries, so an empty Lx01 folder appears as an empty file.

## Validation status (be clear about what is proven)

| Claim | Real file? | Evidence |
|---|---|---|
| AD1 v4 multi-segment parse, tree, names, sizes | **Real**: FTK Imager 3.4.3.3 image from pyad1 (`tests/fixtures/logical/pyad1`, 4 segments, Apache-2.0) | `tests/test_ad1.py::test_real_ftk_image_tree_hashes_and_image_hash` |
| AD1 per-file content correct | **Real**: all 8 files hash to the MD5/SHA-1 that FTK recorded in the image | same test |
| AD1 image hash = FTK log | **Real**: MD5 24b6c553… / SHA-1 0608982e… recomputed and equal to the `.ad1.txt` values | same test |
| AD1 companion log parsing | **Real**: FTK 3.4.3.3 log | same test |
| AD1 times are UTC, key mapping | Real (inferred from consistency of the sample, see above) | same test |
| AD1 v3 layout | Synthetic only | `test_synthetic_tree_paths_times_data[3]` |
| AD1 deleted entries, hidden flag, empty folders/files, Unicode names | Synthetic only | `tests/test_ad1.py` |
| AD1 tampered chunk → mismatch, damaged chunk → corrupt, missing segment | Synthetic; the missing segment is also tested on the real image | `tests/test_ad1.py` |
| AD1 "Custom Content Image([Multi])" header variant, NTFS attribute keys (0xa0xx) | **Not validated** (no sample) | — |
| ADCRYPT detection | Synthetic header only | `test_encrypted_ad1_detected_never_silent` |
| L01 tree, times, data, stored MD5 check, multi-segment | **Synthetic only**: E01 written by `ewfacquire` (libewf-tools 20140814) and converted to L01 by `tests/test_l01.py::make_l01` (LVF signature, media type 0x0e, ltree section per the libewf documentation). libewf parses it, but it is not an EnCase/FTK-made file | `tests/test_l01.py` |
| Lx01 (EWF2) | **Not validated**: libewf-tools cannot write it and no openly licensed sample was found | — |
| Nested containers inside AD1/L01, AD1 inside ZIP, end-to-end ingest, exception bucket | Synthetic | `test_e2e_*` in both files |

**Samples requested.** Please provide real samples so these can be validated:

* an L01 made by EnCase or FTK Imager, ideally also an Lx01, each with the acquisition report;
* an AD1 v3 image;
* a "Custom Content Image([Multi])" AD1 with several sources;
* an AD1 with NTFS metadata (deleted files, ADS);
* an encrypted AD1 (ADCRYPT) with its password, so decryption can be implemented and tested against a real file.
