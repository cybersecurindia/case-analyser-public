## Artifacts

**Artifacts** (Ctrl+8) lists every parsed record - web visits, searches, downloads and bookmarks, chat messages,
contacts, calendar events, GPS locations, database tables, call logs, app usage, Windows and OS records, financial
transactions, device records and more (Appendix B lists the record types). Filter by type, text, date, tag, source
item or record locator; the detail drawer shows every field, the source item, the locator inside the source (for
example `chat=7700147;msg=1009`) and the record id, with *Add to findings*, *Open conversation* and *Source item*.
Records can be tagged and starred individually.

![Artifacts: record types with counts; chat messages from a Telegram export; the record drawer with every field and its locator.](img/e-artifacts.jpg)

**Custom artifacts** (Part V) and **plugins** add record types without a software update.

## Speech-to-text and translation

### Speech-to-text and video key frames

With the processing option *Transcribe audio & video* (or the item action), audio and video are transcribed offline
with faster-whisper (Whisper models in CTranslate2 format; tiny, base, **small** (default) or medium), with
voice-activity filtering. Each transcript segment has start/end times, text, a model score and the writing system of
the output; repetitive output typical of noise is flagged "likely hallucination". The transcript is appended to the
item's indexed text between marker lines, so search and keyword lists cover spoken words, and every line carries
the label `auto-transcript` and its time code:

```
=== Automatic transcript — verify against the audio ===
[whisper-small (faster-whisper 1.2.1), language hi (0.97), derived - not evidence text]
[auto-transcript 00:12.0-00:15.5] spoken words …
=== End of automatic transcript ===
```

*Bookmark segment* creates a text-excerpt finding over one line, so a report quotes `[auto-transcript …]` and never
presents it as original text. For videos, up to 60 **key frames** are extracted (scene changes plus a uniform fill)
and shown under the player. Each transcript records the item SHA-256 at transcription time, the engine and model, the
SHA-256 of the model file, language, decoder and settings; the native is never modified.

![Transcript tab of a video: segments with time codes and model scores, the "verify against the audio" banner and the key-frame strip.](img/e-transcript.jpg)

### Machine translation

With *Translate foreign-language text to English* (or *Translate (machine)* on an item), text is translated offline
with CTranslate2 and SentencePiece using Argos models from an allow-list: **Hindi → English**, **English → Hindi**,
**Bengali → English** and **Urdu → English**. Translation is sentence-aligned and shown side by side in the item's
**Translation** tab and under chat bubbles; translations are indexed, so an English search can find Hindi text.
Romanised Hindi is transliterated by rules before translation (shown to the examiner).

![Translation tab: Devanagari source and machine translation side by side, with the "not a certified translation" banner.](img/e-translation.jpg)

> **Important:** a machine translation is **not a certified translation**; the original text is authoritative. The
> validation note records honest quality observations: formal Devanagari sentences usually give a usable gist; short
> colloquial chat lines, slang, code words, numbers and times, and romanised Hindi are frequently wrong or
> misleading (for example the word माल - "goods" - read as a name). No model is available for Marathi, Gujarati, Punjabi, Tamil, Telugu,
> Kannada, Malayalam or Odia; such sentences are marked "Not translated - no model installed". Non-commercial models
> (NLLB-200, M2M-100, SeamlessM4T) are refused by the licence guard.

> **Limit:** automatic transcripts are derived by speech recognition: words, names and numbers can be wrong. Verify
> against the audio before quoting. Models are downloaded on demand (Hugging Face) and verified against pinned
> SHA-256 values; afterwards transcription runs offline.

## Raw search

**Raw search** (*More views*, *Tools*) searches the bytes of disk images independently of the index: allocated files,
deleted data, slack, unallocated space and partition gaps.

* **Scope**: *physical* (every byte of the media, plus the decrypted content of unlocked BitLocker/LUKS volumes) or
  chosen *areas* per volume (everything, allocated, unallocated, file slack) and *outside partitions*. Volume shadow
  copies are not searched.
* **Terms** (up to 200): text in any script, encoded as ASCII/Latin-1, UTF-8, UTF-16LE and/or UTF-16BE;
  case-insensitive by default; whole word; GREP / regular expressions (with POSIX classes, so `[\u0900-\u097F]+` finds
  Devanagari in UTF-8/UTF-16); hex with `??` wildcards.
* **Fragmented files**: terms split across two non-adjacent data runs of a file are found at the junction and flagged
  *Fragmented*.
* **Attribution** of every hit: file (with offset in the file), resident (inside an MFT record), deleted, slack,
  file-system structures, unallocated, outside partitions, encrypted, or volume.
* **Per hit**: media offset, sector, volume and volume offset, location, owner, file offset, preview and the SHA-256 of
  the ±256-byte context; the preview re-reads the bytes and shows whether the context still hashes to the recorded
  value.
* **Actions**: open the owning item; *Bookmark hit* (a finding recording offsets, location, owner, image path and
  context hash); *Carve around hit*; CSV / Excel export with a source sheet (audited with SHA-256).

![Raw search: eight hits across allocated files, slack, deleted data, unallocated space and an unpartitioned gap; the selected hit is fragmented across two data runs and its context hash is verified.](img/e-rawsearch.jpg)

> **Limit:** compressed (NTFS LZNT1) and EFS-encrypted content is not decompressed; HFS+, APFS and F2FS hits are
> attributed only to *unallocated* or *allocated, not attributed*; hits per chunk and per run are capped (flagged).
> Real-data validation is still needed on large NTFS volumes, E01 with read errors, BitLocker volumes, exFAT and GPT
> disks with many partitions (`docs/validation/rawsearch.md`).

## Carving and recovery

Recovery of deleted data from disk images has four parts. All of them run during processing (profile *Full +
carving*, or deleted-file recovery in the other profiles) or later through **Refine**.

### Deleted entries and deleted-file status

Deleted entries still referenced by the file system (free MFT entries, FAT 0xE5 entries, exFAT not-in-use sets, ext
deleted inodes) are listed in place with a deleted flag. Each deleted entry gets a **deleted-file status** checked
against the allocation bitmaps:

| Status | Meaning |
|---|---|
| recoverable | the entry's clusters are still free |
| partially overwritten | some clusters are in use by other data (percentage and byte ranges recorded) |
| overwritten | all clusters reused: **listed with metadata only, never hashed or extracted** |
| fragmentation suspected | FAT/exFAT: the contiguous run crosses another entry's clusters |
| resident / no content / unknown | data inside the record; no data; not determinable |

FAT and exFAT content is recovered assuming contiguous clusters (FAT chains are zeroed on delete); the method is
recorded with the status.

The **File system** tab of an item from a disk image shows the volume, file system, MFT entry and sequence (or inode),
parent reference, attributes, owner, allocation and state and, for deleted entries, the recovery section with the
deleted-file status and how it was determined.

![File system tab of a deleted PDF on a synthetic NTFS image: deleted and unallocated flags, MFT entry 76 / sequence 2, and the recovery section (deleted, recoverable; no cluster now allocated to another file).](img/e-filesystem.jpg)

### Metadata carving

Orphaned file-system records in unallocated space - NTFS FILE records (fix-ups verified), FAT orphan directory clusters
(including long names), exFAT entry sets (checksum verified), ext4 inode copies in the journal, NTFS `$LogFile` record
images and `$I30` index slack - are placed under `[Recovered by metadata carving]/<original path or [Path unknown]>`
with their original names, sizes and times, the source offset, the validation performed and a confidence.

### File carving

The carving engine scans unallocated space (and optionally the whole volume) for file signatures and follows each
candidate with a **format-aware carver** that finds the end from the file's structure and validates it (for example
JPEG segment walk and decode, PNG chunk CRCs, PDF cross-reference, ZIP central directory and member CRCs, OLE2
allocation tables, SQLite page count and `quick_check`). Coverage includes pictures (JPEG, PNG, GIF, BMP, TIFF, camera
raw, WebP, HEIC/AVIF, PSD …), video (MP4/MOV/3GP, AVI, MKV/WebM, FLV, WMV …), audio (WAV, AIFF, MP3, AAC, AMR, Ogg,
FLAC, M4A), documents (PDF, OOXML/ODF/ZIP, OLE2 DOC/XLS/PPT/MSG, RTF, HTML, XML, PostScript, WordPerfect, OneNote,
DjVu, CHM, vCard, iCalendar), mail (PST/OST, DBX, mbox, EMLX, EML), archives (RAR, 7z, GZIP, BZIP2, XZ, CAB),
system records (EVTX files and chunks, registry hives and bins, LNK, Prefetch, `$I` records, SQLite WAL, USN records),
Tally XML exports and dBase/FoxPro tables. Bifragmented JPEGs are reassembled; file slack is carved; examiners can
add their own signatures (global or per case; the digest of the set used is recorded).

On the Evidence page, the disk-image panel of each image has a **File carving** section: *Carve…* (or *Carve
again…*) opens the carving options - the file types grouped by family, each family and type switchable - and starts
a carving job; *Signatures…* manages the examiner's own signatures. After a run the section reports the carved files
(added, found, complete, partial), duplicates of file-system files, dropped invalid candidates, the bytes scanned and,
per source (unallocated space, file slack), the counts per type.

![Carve files from this image: file types by family (documents, mail, pictures, archives, system records, Tally, other) with per-family counts of the types selected.](img/p-carve.jpg)

![File carving section of a synthetic NTFS image processed with Full + carving: 8 files carved from unallocated space, all complete, 2 marked as duplicates of file-system files, counts per type.](img/p-carve-report.jpg)

* Carved files are **never given an invented name or path**: `[Carved files]/Carved_<sector>[_<byte>].<ext>` and
  `[File slack]/Slack_<sector>_<byte>.<ext>` per volume. Each records offset, sector, method, validation (`valid` /
  `partial`), source (unallocated / slack / volume), fragment runs and, when byte-identical to a file-system file,
  `duplicate_of`.
* Invalid candidates (a signature without a parsable structure) are dropped unless *keep invalid* is set.
* **SQLite deleted-record recovery** (best effort) reads freelist pages, freeblocks and unallocated gaps of carved and
  live databases; recovered rows are records marked `recovered`.

### Signature analysis

Every item gets a signature status comparing content with extension: match, alias, **mismatch** (bad signature),
newly identified, unknown signature, unknown, not applicable.

### Refine

**Refine** runs processing steps later on an evidence item or a selection: deleted-file status, metadata carving, file
carving, signature analysis, hashing of listed-only items, known-file (hash-set) matching and Windows artifact parsing.
Each step is idempotent, audited, run as a job and recorded with its settings in the exception report.

![Refine volume snapshot: the processing steps that can be run later on an evidence item, each with what it does; metadata carving with its scope and the NTFS index-slack option.](img/p-refine.jpg)

> **Limit:** FAT fragmented deleted files are recovered only up to the first fragment boundary (flagged, never
> guessed). NTFS records continued in attribute-list extensions are listed without content; NTFS-compressed data is
> not decompressed by metadata carving; ext2/3 block-map inodes are listed without content; HFS+/APFS have no metadata
> carving. Carving was measured on a planted synthetic image (15/15 intact files recovered, 4/4 partial detected,
> 19/19 precision, 0/8 decoys kept) and on DFTT reference images #11 and #12 (Part VI). Carved content is contiguous
> from the header except reassembled JPEGs.

## Hex view and data-structure templates

The **Hex** tab shows the original bytes of any item (paged; for listed-only and `[Unallocated clusters]` items read
from the image). A byte range can be selected and bookmarked as a hex excerpt (up to 1 MiB, with its SHA-256).

![Hex tab: the original bytes of an e-mail, with a selected range that can be bookmarked as a hex excerpt.](img/e-hex.jpg)

**Templates** decode the bytes at an offset into named fields - X-Ways-style - with absolute offset, size, value, raw
bytes and notes; clicking a field highlights its bytes. *Suggest* lists templates whose expected values match at the
offset, and each field shows *ok* / *≠ expected*. Built-in templates: MBR, GPT header and entry, NTFS boot sector,
NTFS FILE record (with attribute chain), $STANDARD_INFORMATION, $FILE_NAME, FAT12/16 and FAT32 boot sectors, exFAT boot
sector, FAT 8.3 and LFN entries, ext2/3/4 superblock and inode, SQLite header and b-tree pages, JPEG markers, EXIF/TIFF
IFD0, ZIP local / central / end records, PE/COFF headers, APFS container superblock, F2FS superblock. User templates
are JSON data (not code) in `<data_dir>/hex_templates/` or added in the panel.

![Hex template "ZIP local file header" applied at offset 0 of a DOCX: fields, values and the expected-signature check.](img/e-hextemplate.jpg)

> **Limit:** a template shows what the bytes *would mean* as that structure; a matching signature is a strong hint,
> not proof. NTFS fix-ups are not applied. Templates are read-only.

## Threat analysis

**Threat analysis** (*More views*, *Tools*) is malware triage:

| Scan | Input | Output |
|---|---|---|
| YARA | item content, size-bounded | rule, tags, metadata, up to 20 string matches with offset and preview |
| Sigma | every record of every `.evtx` item, re-read from the native | rule title, level, tags, ATT&CK ids, event / record id, channel, computer, time and the fields the rule refers to |
| IOC lists | TXT, CSV, STIX 2.1 | indicator, list, where found (item hash, entity, parsed record, indexed text), matched value |
| Entropy / PE | item content | Shannon entropy flagged when high and no known compressed/encrypted/media format; PE quick facts |

Rule sets and IOC lists live in a workstation library with **immutable versions** (full text, per-file SHA-256 and a
set SHA-256). Every run records the rule-set versions and hashes, engine versions, parameters and statistics, and is
audited. At the end of processing, Sigma and IOC scans run by default when an enabled rule set exists; YARA and
entropy are off by default. Matched items can be tagged automatically. Item data is never modified. The reader
edition can view hits but not manage the library or run scans.

![Threat analysis: hits from YARA, entropy/PE and Sigma rules with severity, source, item and matched values.](img/e-threat.jpg)

> **Limit:** Sigma is a natively implemented subset (rules using unsupported features are reported as unsupported);
> no rules are bundled (SigmaHQ rules are under the DRL 1.1 licence and must be imported with their attribution). YARA
> requires the optional `yara-python` package. Results are leads to verify; tested on synthetic data only
> (`docs/validation/threat.md`).

## File provenance

**File provenance** (*More views*, *Tools*) answers *where did this file come from and what happened to it?* For one
file, record or identifier it builds a bounded graph and a time-ordered **provenance story** from: browser downloads,
the Zone.Identifier stream (ZoneId, HostUrl, ReferrerUrl), history visits of the same URL, LNK files and Jump Lists
(volume label, serial, drive type), RecentDocs and OpenSaveMRU, ShellBags, Prefetch, Amcache (SHA-1), BAM / UserAssist
/ SRUM, Recycle Bin, USN journal (MFT entry and sequence), copies with the same SHA-256 in any evidence, e-mail
attachments, chat media, Google Drive metadata and USB devices.

Every link carries exactly **one matching rule and a confidence**; nodes are never merged:

| Rule | Confidence |
|---|---|
| same SHA-256 / SHA-1 / MD5 / media hash; URL; value in the same record; the file's own ADS; container tree; USB serial / volume GUID | high |
| full path recorded = file-system path (same evidence only, drive letter ignored) | high (medium if several files share the path) |
| USN MFT entry + sequence | high (medium if the name differs) |
| ShellBag folder = folder holding the file; same name and size; LNK volume label = portable-device name | medium |
| name only; drive letter | low |

![File provenance of a document: graph of linked records and the provenance story (browsed folder, page visited, download, file created, opened via shortcut, RecentDocs entry, USB volume).](img/e-provenance.jpg)

The report option *connections* adds a "File provenance" annex for chosen items.

> **Limit:** path matching ignores the drive letter; logical (folder) evidence has no original Windows path, so only
> name/size and hash rules apply; volume serials of image volumes are not exposed, so an LNK on a removable volume is
> linked to a USB device only by name (medium) or drive letter (low). Needs validation on real Windows 10/11 images and
> phone extractions (`docs/validation/connections.md`).

## Dashboards

**Dashboards** (*More views*, *Tools*) pivots a measure - items, e-mails, chat messages, bytes or keyword hits - by up
to two dimensions (custodian, category, evidence, file type, language, sender domain, tag, a review coding field,
year, month, week, day) as a bar, stacked, line or heat chart and a pivot table, optionally within a search scope.
Clicking a bar or cell opens exactly those items in Analyse. Dashboards can be saved, exported as PNG (with SHA-256)
or to Excel with a source sheet stating the counting rules.

![Dashboards: items by custodian as a bar chart and pivot table.](img/e-dashboards.jpg)

## Cross-case intelligence and watch lists

### Cross-case intelligence

One store per workstation (`<data_dir>/intel.db`) indexes the **identifiers** of every case that shares them: phones,
e-mails, IBANs, card numbers, UPI IDs, Bitcoin/Ethereum addresses, IMEIs, Aadhaar/VID, PAN, vehicle registrations,
device and USB serials (and public IP addresses only if enabled; default off). It stores no evidence files, text,
file names or context, only the identifier, counts, first/last seen and custodian names.

* **Card and Aadhaar numbers are never stored in full**: only a keyed hash (HMAC-SHA256 with a random per-store key)
  and the last four digits.
* Sharing is **opt-in per case**: on by default for normal cases in the full edition, off for read-only cases and in
  the reader edition; switching it off deletes the case's identifiers from the store immediately.
* **Cross-case hits** show identifiers of this case that also occur in other cases, labelled *derived*: a hit does not
  show that it is the same person or that the cases are connected. Another case's details are shown only when its
  folder is reachable, and other cases are never opened automatically.
* **"Where else have we seen…?"** searches every registered case for a value.

![Cross-case hits: identifiers in this case, sharing switch, and the global "where else have we seen" search.](img/e-intel.jpg)

### Watch lists

Watch lists hold persons of interest and identifiers (name, alias, phone, e-mail, UPI, wallet, vehicle, IMEI, IBAN,
card, Aadhaar, PAN, serial, IP, keyword or regular expression), with category, priority, source, reference and
expiry. They are matched at the end of processing for every case, on demand for one case, or against every reachable
case; hits are kept as history and can tag or bookmark matched items. CSV import/export (hashed entries export
masked). All intelligence and watch-list actions are audited in the store and in the case audit trail.

> **Limit:** single workstation only (a local SQLite store); identifiers are only as good as extraction
> (`docs/validation/intel.md`).

## AI assistant (optional)

The **AI assistant** (*More views*, *Tools*) answers questions about the case and summarises conversations, item
selections or persons, **offline**, with a local language model (Qwen2.5 Instruct 0.5B, 1.5B or 7B in GGUF format via
llama-cpp-python, installed on demand and pinned by SHA-256; models under non-commercial or research licences are
refused).

* **Ask**: passages are retrieved by full-text search (including stored machine translations; duplicates collapsed),
  numbered `[S1]…` and given to the model, which must cite them.
* **Sentence check** (`lexical-v1`): every sentence must cite labels that were actually given; cited items must still
  exist; quoted text and every number of two or more digits must occur in a cited passage; and the share of the
  sentence's content words found in the cited passages decides *supported* (≥ 60 %), *partly supported* (35-60 %) or
  *flagged* (< 35 %). Flagged sentences are shown struck through with the reason and are excluded from saved notes.
* A checked answer can be saved as a note labelled **"AI-generated summary"**. The assistant never tags items or creates
  findings. Every run records the model, its SHA-256, the parameters and the prompt.

![AI assistant: an answer with two sentences flagged (no source cited) and one partly supported sentence with its citations.](img/e-assistant.jpg)

> **Important:** the assistant is an **investigative aid, not evidence**. The check is lexical: it catches invented
> citations, numbers and quotes but not a sentence that reuses the source's words with a wrong meaning (swapped payer
> and payee, negation). Small models often omit citations; Hindi output quality is lower than English; quality must
> be assessed on real, representative case data before operational use. Report wording: "AI-generated summary,
> checked lexically against the cited items" (`docs/validation/assistant.md`).
