# Key evidence (star) — module, snapshots and exports

Module: `analyser/features/key_evidence.py`, schema `analyser/core/schema_key_evidence.sql`,
UI `web/src/features/keyevidence/` (module page `KeyEvidencePage.tsx`; the star controls `StarButton` /
`StarBulkButton` are placed beside every Tag control), tests `tests/test_key_evidence.py`.

## What it does
The examiner marks single **items** (file, e-mail, document, picture) or single **records** (a chat message, call,
location, web visit … — rows of `artifacts`) as *key evidence* with one click on the amber star beside the Tag
control, or stars every result of a search ("Star all N results", optional family). Starred entries are collected in
the **Key evidence** module (case rail, *More views*, *Tools › Key evidence*; route `/cases/:id/key-evidence`):

* ordered list in the examiner's order of importance (rank 1 = most important): drag the grip or use ↑/↓;
  ordering by date or by starring time is a view only;
* filters: kind (items / records), type (item category or record type), evidence source, custodian, date
  (document date of items, time of records; UTC), free text over name, path, hashes, note and examiner;
* note per entry, edited inline (printed with the entry in every export);
* open the item (own window) / show in Analyse; for chat records *Open message in context* (conversation view
  scrolled to the message) and *Open source item*;
* *Promote to finding*: creates a finding (significance Key) through the ordinary findings API, the note becomes
  its comment;
* remove (single / selection), selection for export;
* export (selection or everything the filters show):
  * **Key evidence package (ZIP)** — one folder per entry `001_<name>` (rank order). A starred item: its native
    file. A starred record: `record.txt` (readable) and `record.json` (the snapshot), and the source item's native
    once under `_sources/`. `manifest.csv` and `manifest.json` list every file with SHA-256 and MD5, the original
    virtual path, evidence, custodian, note, rank, who starred it and when, the hashes recorded in the snapshot and
    whether the case still matches; plus `README.txt` and the HTML key evidence document. Natives can be left out.
  * **Word / PDF / HTML document** "Key evidence" — rendered with the court report renderers
    (`analyser/features/report_render`): overview table, then one entry per star with identifiers, path, MD5 /
    SHA-1 / SHA-256, times in the chosen zone (with the zone and the time basis of device-local records), the
    examiner's note, a thumbnail for pictures, the message text with sender / recipient / time for chat records and
    the parsed fields; a *Certificate* section and a file index.
  * **Excel** — `features/xlsx_export.py` kind `key_evidence` (one row per entry + Source & integrity sheet).
* main court report: include option `key_evidence` adds the annex *Key evidence* (Reports page checkbox).

## Method
* Table `key_evidence(id, kind 'item'|'artifact', target_id, item_id, note, rank, by_user, at, snapshot JSON,
  ttype, evidence_id, custodian, doc_ts, updated_at, updated_by)`, `UNIQUE(kind, target_id)`. `item_id` is the item
  itself or the source item of a record (so portable cases carry the stars of the items they contain — the generic
  per-item table rule of `features/portable.py`).
* **Snapshot at starring time**: item virtual path, name, size, MD5, SHA-1, SHA-256, MIME, category, document /
  modified / created / accessed / e-mail sent times, evidence id and label, custodian, family; for records also the
  type, category, title, time, locator and the parsed fields (first 60 fields, long values capped at 4,000
  characters), with the hashes of the source item.
* **Verification on every listing / export** (`current`): an item exists if the id still names the same virtual
  path; a record exists if the id still names a record of the same source item, type and locator (record ids can be
  reused after re-processing — a different record under the same id is reported as *missing*, not silently
  accepted). `sha256_matches` compares the current SHA-256 of the item (records: the source item) with the snapshot.
  The ZIP additionally compares the SHA-256 of the packaged native with the snapshot.
* Rank is a contiguous 1..n; new stars are appended; `PUT {rank}` moves an entry to that position, `POST /reorder`
  sets an explicit order; removing renumbers.
* **Audit** (case audit chain): `key_evidence.add` (targets with rank, path, SHA-256, locator; source = explicit
  targets or the search request; family expansion), `key_evidence.remove` (each removed entry with its snapshot
  hashes, note, who starred it and when), `key_evidence.update` (note before / after with SHA-256 of the new note,
  rank before / after), `key_evidence.reorder` (order before / after), `key_evidence.export` (format, file name,
  SHA-256 and size of the produced file, entry ids, time zone, number of files in a package).
* **Read-only (portable) cases**: GETs and `POST /key-evidence/export` are allowed (`analyser/edition.py`
  `READ_ONLY_ALLOWED`; the export writes only a file under `exports/` and an audit row, like `/export`); every other
  mutation is refused by the default-deny guard (tests walk the real router: `tests/test_portable.py`).
  **Reader edition**: like item tags — starring allowed while `READER_CAN_ANNOTATE` is on, refused when strict;
  export always allowed.
* **Determinism**: for the same case state, request and generation time the ZIP package and the HTML / PDF / DOCX
  documents are byte-identical (fixed entry order, ZIP time stamps = generation time, sorted JSON; tested). The
  Excel workbook's content is identical; its file bytes differ because the XLSX container records its own creation
  time. Tool name and version, generation time and examiner are recorded in the manifest / document.
* **Certificate text**: the software ships no statutory wording. The document prints the text stored under
  *Tools › Court workflow › Legal wording* → "Key evidence certificate (e.g. Section 63 certificate)"
  (`signing_texts.py` key `key_evidence_certificate`), or a clearly marked placeholder, followed by blank
  Name / Designation / Place / Date / Signature lines and the list of entries with their SHA-256.

## Limits
* A star is the examiner's annotation and ordering — not evidence in itself; the UI and documents say so.
* Snapshots of records keep at most 60 parsed fields; the full record stays in the case.
* Natives are packaged from the case store, the original source path, or the disk image; an item whose content is
  not available gets a `NATIVE_NOT_INCLUDED.txt` notice in its folder (and the manifest still lists the snapshot).
* The ZIP is built in memory in the request (fine for typical key-evidence sets; a starred multi-GB native would
  be slow — no background job yet).
* `POST /key-evidence/search` stars at most 100,000 items per request.
* Date filter is on UTC calendar days.

## Needs real-data validation
* Verification after real re-processing (items re-numbered, records re-parsed) on a large mobile case.
* Package size / time with large natives (videos) and with records whose source is a multi-GB database.
* Word/PDF layout of very long chat messages and of many (hundreds of) entries.
* The certificate wording and layout with the agency's own text (legal review is the user's).
