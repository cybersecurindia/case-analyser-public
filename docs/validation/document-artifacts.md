# Document artifacts — validation notes

Closes gaps against the Magnet AXIOM "Documents" artifact category: notes, unsaved / recovered documents,
recent-document lists of the common editors and readers, Office owner files, Google Docs offline copies, and a single
"Documents activity" view. Synthetic test data only (tests/test_document_artifacts*.py, fixtures generated in
tests/doc_artifacts_synth.py).

## What was added

| Area | Module | Output |
|---|---|---|
| Microsoft Sticky Notes (Win10/11 `plum.sqlite`; Win7/8 `StickyNotes.snt`) | parsers/documents/sticky.py | `document.note` (plain text with formatting tokens removed, raw text kept, theme, created / modified UTC, deleted flag + DeletedAt); generic SQLite extraction kept |
| Windows 11 Notepad TabState / WindowState | parsers/documents/notepad.py | `document.unsaved` labelled **UNSAVED BUFFER** (text with edit chunks applied, text at last save, backing file path, encoding, file last-write time, header and chunk CRC results); state-only files and window tab lists as `document.recent` |
| Notepad++ session.xml, config.xml History, backup\ | parsers/documents/notepad.py | open tabs (+ FILETIME of the original file), recent files; backups = `document.unsaved` (backup time from the file name kept as LOCAL) |
| Office owner files `~$*` | parsers/documents/office.py | `document.owner_file` with the user name (UTF-16 copy preferred) |
| Office AutoRecover / backup (`.asd`, `.wbk`, `.xar`) and `Office\UnsavedFiles\` | parsers/documents/office.py | content type decided by content (OLE streams / OOXML parts), extracted with the normal extractors; `document.unsaved` labelled **RECOVERED DOCUMENT**; document metadata kept |
| Office upload cache (`OfficeFileCache\*.fsd|*.fsf`) | parsers/documents/office.py | best effort: document names / URLs found in the file (`document.cloud`), support level *partial* |
| LibreOffice / OpenOffice `registrymodifications.xcu` | parsers/documents/office.py | PickList in order (URL, path, title, filter, pinned) — no per-entry time exists |
| WordPad / Paint Recent File List, Office Reading Locations, Office File MRU items without time (2007), Office Open Find File Name MRU (2003/2007), Adobe Acrobat / Reader `cRecentFiles` / `cRecentFolders` (sDate with zone converted, without zone kept as recorded), Foxit MRU / Recent lists | parsers/windows/docmru.py (hooked from registry.parse_ntuser) | `document.recent` (registry locator `win:reg:NTUSER:...`) |
| Google Docs offline (Chromium IndexedDB `https_docs.google.com_0.indexeddb.leveldb`) | parsers/documents/gdocs.py + leveldb_min.py | best effort: document id, title, type, modified time, text from Kix insert commands → `document.cloud` |
| Google Drive for desktop `metadata_sqlite_db` / `mirror_metadata_sqlite` | parsers/documents/gdocs.py | Google Docs-type + office / PDF documents (title, id, MIME, modified / viewed-by-me, trashed); generic SQLite extraction kept |
| Office metadata | extract/docs.py, formats/common.py | added: OOXML Template, Characters, Lines, Paragraphs, DocSecurity, HyperlinkBase, contentStatus, language, identifier, version, `total_edit_time_minutes`; OLE total edit time + security |
| iWork (Pages / Numbers / Keynote 2013+) | formats/misc.py | text of TSWP storage archives (type 2001) and table string lists (type 6005) decoded verbatim and placed first (previously only heuristic protobuf strings); heuristic strings and Preview.pdf text still added |
| Allow-list | ingest/system_paths.py block `document-artifacts` | the files above (incl. deleted ones in triage) are always processed in disk images |
| Documents activity view | features/doc_activity.py, web/src/features/docactivity | `GET /api/cases/{c}/documents/activity` (q, source, app, unsaved, evidence_id, sort, paging) + More views › Documents activity |

Verified unchanged / already present: HWP 5 (OLE, raw-deflate BodyText sections, own reader), HWPX (zip / OWPML),
Apple Notes NoteStore.sqlite (the iOS decoder matches by table structure, so the macOS copy under
`~/Library/Group Containers/group.com.apple.notes/` is decoded too — test with a macOS path), Office File / Place MRU
with times and Trusted Documents (regextra.py), RecentDocs / Open-Save MRU, LNK and Jump Lists (incl. the Office
`Recent` folder LNKs, which the activity view labels "Microsoft Office (Recent folder)").

## Method notes and limits

* **Notepad TabState** is undocumented by Microsoft and has changed between Notepad releases. The decoder follows the
  published research layout; each file reports `crc_ok` (header CRC32 checked big- and little-endian, from offset 2
  or 3) and `edit_chunks_crc_bad`. A file whose layout does not parse falls back to the normal extraction (strings).
  **Needs real-data validation** against several Notepad versions (11.2302 … current) before court use; the saved-file
  header (`00 01` after the SHA-256) and the option-byte count are the parts most likely to differ.
* **Sticky Notes** tokens: `\id=<guid>` paragraph prefixes and simple inline toggles (`\b`, `\i`, `\ul`, `\strike` and
  their `0` forms) are removed; the raw value stays in `raw_text`. Media (ink, images) is not decoded.
* **StickyNotes.snt**: note text is taken from the RTF stream (or a UTF-16 stream); times are the OLE storage times.
* **Owner files**: the document name in the owner file name loses its first two characters for long names (Office
  behaviour); use the item's own file times for "opened at".
* **AutoRecover**: Word `.asd` written by recent Office builds is a normal container; anything not recognised is
  indexed by readable strings. UnsavedFiles items are labelled recovered documents — they never had a user-chosen name.
* **Google Docs offline**: private, changing schema; values stored in external blob files or compressed wrappers are not
  decoded; command text is in command order and can include text later deleted. Labelled *partial* everywhere.
  LevelDB checksums are not verified (stale records are evidence too); deleted keys are counted.
* **ODFC / OfficeFileCache**: content not decoded (proprietary); only names / URLs are listed.
* **Times**: UTC epoch where the source has a zone (FILETIME, .NET ticks, sDate with offset); local-time values
  (Word Reading Locations `Datetime`, Notepad++ backup names, Acrobat sDate without offset) are kept as recorded
  (`*_local` / `date_recorded`) and not converted. MRU list entries other than the first get no time (only the key
  last-written time is known, and it belongs to the most recent entry).
* **Known issue outside this feature**: the iOS Notes decoder (parsers/mobile/ios/notes.py) builds
  `COALESCE(<one column>)` when a NoteStore has only one creation-date column, which SQLite rejects; real NoteStore
  schemas have two or more creation columns, so this only affects unusual schemas. Reported to the mobile owner.

## AXIOM "Documents" coverage

| AXIOM artifact (Documents / related) | Case Analyser | Notes |
|---|---|---|
| Word / Excel / PowerPoint documents (DOC/DOCX/XLS/XLSX/PPT/PPTX, XLSB) | Covered (existing) | text + metadata; metadata extended in this work |
| PDF documents | Covered (existing) | text, metadata, OCR when scanned |
| RTF, TXT, CSV, HTML, XML, Markdown | Covered (existing) | |
| OpenDocument (ODT/ODS/ODP), flat ODF | Covered (existing) | |
| OneNote | Covered (existing, partial) | see formats coverage docs |
| Apple Pages / Numbers / Keynote | Improved | IWA storage + table text decoded verbatim |
| Hangul HWP / HWPX | Covered (verified) | HWP 3 strings only |
| E-books (EPUB, MOBI, FB2) | Covered (existing) | |
| Apple Notes (iOS + macOS) | Covered (verified for macOS path) | locked notes: title/snippet only |
| Microsoft Sticky Notes | **Added** | plum.sqlite + StickyNotes.snt |
| Windows Notepad tabs (unsaved) | **Added** | needs real-data validation |
| Notepad++ sessions / unsaved backups | **Added** | |
| Office MRU / Recent files (2010–365, incl. User MRU identities) | Covered (existing) + **completed** | untimed 2007 items, Open Find MRU, Reading Locations added |
| Office Trusted Documents | Covered (existing) | |
| Office AutoRecover / UnsavedFiles | **Added** | |
| Office owner (~$) files | **Added** | |
| Office upload cache (ODFC) | **Added (partial)** | names / URLs only |
| Adobe Acrobat / Reader recent files | **Added** | |
| Foxit recent files | **Added (best effort)** | key layout varies by version |
| WordPad / Paint recent files | **Added** | |
| LibreOffice / OpenOffice recent documents | **Added** | |
| Google Docs offline (browser) | **Added (partial)** | best effort |
| Google Drive for desktop documents | **Added** | documents only (cloud agent covers the rest) |
| LNK / Jump Lists to documents | Covered (existing) | shown in Documents activity |
| Documents activity (combined view) | **Added** | More views › Documents activity |
| Evernote, Microsoft To Do, Simplenote, Joplin | Not covered | candidates for a later batch |
| Office "Backstage" OneDrive cache (`Office\16.0\BackstageInAppNavCache`) | Not covered | JSON files are indexed as text only |

## Tests

`tests/test_document_artifacts.py` (parsers, 19 tests) and `tests/test_document_artifacts_api.py` (CLI ingest of a
synthetic user profile + the activity endpoint). UI: tsc, `npm run build`, `tests/ui/examine.spec.js` 51/51 (port 8833).
