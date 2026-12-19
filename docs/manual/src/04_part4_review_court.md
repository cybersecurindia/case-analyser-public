# Review and court

Turning the examination into a record that can be relied on: tags, key evidence and findings; document review, TAR, redaction and productions; peer review and the case diary; court reports, technical details of exhibits, the Section 63 certificate draft and digital signatures; exports and portable cases.

## Tags

Tags are the case's labels (name and colour) for items and for individual records. They are examiner annotations,
not evidence; reports say so. **Tags & export** (Ctrl+9) manages them: create a tag, see how many items carry it,
and open, report or export each tag.

![Tags, reports & export: a tag with its counts, tag groups (exclusive), Tag from list and Tag history / Undo.](img/r-tags.jpg)

### Tagging items

* **Tag…** (Ctrl+T, or the Tag button) on the current item or the checked items; optionally include the family.
* **Tag all N results** (Analyse › *Tag all ▾*) applies a tag to **every item matching the current query and
  filters on the server** - not only the rows on screen - with optional *include family*.
* A **preview (dry run)** shows matched, family added, targeted, already tagged, will be tagged, notes that would be
  replaced and tags an exclusive group would remove, before the *Tag N items* button is enabled. Nothing is written by
  the preview.
* Above 10,000 targeted items the examiner must type the targeted count; the server checks it again at apply time and
  refuses if the result set changed. One change may touch at most 1,000,000 items; above that the request is refused,
  never truncated.

![Tag all 38 results: the dry-run counts shown before the change is applied.](img/r-bulk.jpg){width=62%}

### Undo and history

Every tagging change is a **batch** that records each row it inserted, deleted or whose note it replaced. *Recent tag
changes / Undo…* (Analyse menu, Tags page) lists who, when, which tag, the counts and the source, and **Undo**
restores the prior state exactly - including tags removed by an exclusive group. Undo is refused, with nothing
changed, when any recorded row no longer has the state the batch left it in; an undo is itself audited and cannot be
undone (tag again instead).

### Tag from a list

Paste or import a text/CSV list: per line, a 32/40/64-hex value is matched as MD5/SHA-1/SHA-256 (so `md5sum` output and
CSV rows work), digits as an item id, anything else as a file path (case-insensitive, `\` = `/`, with or without the
evidence prefix or label; a drive letter is matched against the path after the prefix). Matched and unmatched lines
are shown before anything is applied; unmatched entries can be downloaded as CSV.

### Tag groups

Tags can be put into **groups**. In an **exclusive** group an item keeps at most one tag of the group: applying one
removes the others in the same transaction (recorded for undo and in the audit detail). Making an existing group
exclusive does not change existing data; items that already carry two tags of the group are shown as conflicts.

### Message-level (record) tags

A chat database is one item holding thousands of messages, so item tags are too coarse. Individual **records** - a
WhatsApp/SMS/Telegram message, a call, a GPS fix, a web visit - can be tagged with the same tags: in Conversations
(click, Shift+click, Ctrl+click; key **T**; *Tag all N search matches*), on the Artifacts page (multi-select, *Tag all
N*), and from the record drawer. Tagged messages show coloured chips; filters step through tagged messages. The report
option *tagged messages* adds an annex with tagged chat messages as conversation excerpts and other records as a
table with their source item, virtual path and locator.

### Review keys and tag statistics

Each examiner can choose up to nine **favourite tags** per case ("Review keys" in the detail pane); keys 1-9 toggle
them in Analyse and Shift+1-9 applies and moves on (see *Analyse and search*). Changes are audited (`tag.shortcuts`).

**Tag statistics** (*More views*) shows, per tag, items tagged, the family-inclusive count, the last change and who made
it, breakdowns per custodian and evidence, and **review progress**: over a saved search, a search or all documents,
an item counts as reviewed when it carries any tag of a chosen set. Excel export; report option *tags* adds a "Tag
summary" annex.

![Tag statistics: items per tag with families and last change; review progress per custodian.](img/r-tagstats.jpg)

## Key evidence

The **key-evidence star** (amber star beside the Tag control; key **S**; *Star all N results*) marks single items or
single records as key evidence. The **Key evidence** module (rail, *Tools*) lists them in the examiner's **order of
importance** (drag or ↑/↓; rank 1 = most important), with filters by kind, type, evidence, custodian, date and text,
a note per entry, *Open message in context*, *Promote to finding* (creates a finding of significance Key) and export.

| Export | Content |
|---|---|
| **Key evidence package (ZIP)** | one folder per entry in rank order: the native for an item; `record.txt` and `record.json` for a record plus the source item's native once under `_sources/`; `manifest.csv` / `manifest.json` with SHA-256 and MD5, original virtual path, evidence, custodian, note, rank, who starred it and when, the hashes recorded at starring and whether the case still matches; `README.txt`; the HTML document. Natives can be left out |
| **Word / PDF / HTML document** | overview table, then one entry per star with identifiers, path, MD5/SHA-1/SHA-256, times in the chosen zone, note, thumbnail or message text, a certificate section and a file index |
| **Excel** | one row per entry plus a *Source & integrity* sheet |

Each star keeps a snapshot (path, hashes, times) taken when it was starred, and the module shows whether the case still
matches it (*verified*). The report option *key evidence* adds the annex to the court report.

![Key evidence: starred chat message, e-mail and picture in rank order, each with its snapshot and verification status.](img/r-keyevidence.jpg)

## Findings

**Findings** (Ctrl+Shift+1) are the examiner's bookmarks and the backbone of the court report. A finding targets an
**item**, a **record**, an **entity** or an **excerpt** - a passage of extracted text, a run of contiguous chat
messages or a byte range of the native (up to 1 MiB) - and has a title, an examiner comment and a significance: **Key
evidence**, **Supporting** or **For review**.

* *Add to findings* (Ctrl+B) is available on items, records, entities, selected text, selected chat messages, selected
  hex ranges, raw-search hits and transcript segments.
* Every finding stores a **provenance snapshot**: item id, virtual path, name, size, MD5/SHA-1/SHA-256, type, evidence
  (label, source path, manifest SHA-256), custodian, times, record locator, the SHA-256 of the excerpt's exact text or
  bytes, capture time and tool version.
* **Linked data** is computed automatically - family, e-mail thread, the messages around a chat excerpt, participants,
  identifiers found in the target ("IBAN DE28 … - also in 42 items (3 custodians)"), connected items sharing strong
  identifiers, duplicates and near-duplicates - and each link can be included or excluded; the examiner can add
  related items.
* Findings are organised in **folders**, which form the **report outline**: drag cards into folders; nest, rename and
  reorder folders.

![Findings: two report chapters; a supporting e-mail with 67 linked records and a key-evidence chat excerpt.](img/r-findings.jpg)

![A finding's detail: examiner comment, bookmarked content, provenance snapshot and linked data with include switches.](img/r-finding-linked.jpg)

Automation rules can create findings automatically (for example one finding per known-bad hash hit in a folder
"Known-bad hash matches").

## Fact chronology

**Chronology** (*More views*, *Tools*) is a table of dated **statements of fact**, each tied to the findings and items
it rests on: date (exact, day, month or approximate, in a stated zone), description, significance (key, supporting,
background), status (**agreed**, **disputed**, **under review**), people, issues and notes. Facts can be proposed from
findings not yet used or entered by hand. Export to Word, PDF or Excel; report option *chronology* adds it as an annex.
A fact is the examiner's work product and is labelled as such in every export; it never changes item data.

![Fact chronology page (no facts yet in this case): status, significance, people and issue filters; Propose from findings.](img/r-chronology.jpg)

## Review: batches and coding

**Review** (rail) is a document-review workflow on one machine, in the style of e-discovery tools:

* **Coding fields**: defaults Relevance (Relevant / Not relevant / Needs further review), Privilege (None / Privileged
  / Partially privileged), Issues (multi-choice) and Hot document; custom fields can be added (single, multi, flag,
  text). Coding never modifies item data; current values and an append-only history (who, when, old → new) are kept.
* **Batches** of documents from a search, saved search, tag or selection, assigned to a reviewer, checked out and in.
* The **review screen** shows the document (text, native, or redaction view) with its thread and family; coding keys
  1-3 / P / H, *Save & next* (Ctrl+Enter); *Apply to family* and *Apply to exact duplicates* propagate coding (one
  history row per affected item; free-text fields are never propagated).
* The **dashboard** shows overall progress, coding breakdown, documents coded per day and reviewer productivity.
* **Prioritised review** (optional) ranks unreviewed documents by an explainable offline model trained on the current
  coding; scores are an AI-suggested priority, never a determination, and nothing is coded automatically.

![Review screen: batch progress, document list with coding state, e-mail text with keyword highlighting and the coding panel.](img/r-review.jpg)

![Review batches with reviewer, status and progress.](img/r-batches.jpg)

## Technology-assisted review (TAR)

**Technology-assisted review** (*More views*, *Tools*) implements **continuous active learning** with a documented
stopping record:

1. A **project** works over a frozen scope (whole case, saved search, tag, evidence, search, finding folder, batch or
   item list); the scope's document ids are snapshotted and their hash recorded. Refreshing the scope is an explicit,
   audited event.
2. Coding is ordinary review coding (default Relevance), so the Review screen, batches and productions see it.
3. The queue serves the top-ranked uncoded document; every tenth position is a seeded random document for
   calibration. The model (TF-IDF features, logistic regression) is retrained in the background after every ten
   decisions. Each decision records why the document was shown, its rank and score, the model version, coder and time.
4. **"Why ranked"** shows the terms that raise and lower a document's rank.
5. An **elusion test** draws a seeded random sample of the uncoded documents, coded blind; it estimates the elusion
   rate with an exact Clopper-Pearson interval, the relevant documents left, and **recall** with its interval.
6. **Stopping**: "stop supported" only when the latest current elusion test's lower recall bound reaches the target
   (default 75 % at 95 %) **and** either the knee criterion (after Cormack & Grossman 2016) or the recent-yield
   criterion is met. The examiner records *stop* (reason required) or *resume*; the statistics are stored with the
   decision.
7. The **record** (report annex *Technology-assisted review*, JSON and CSV exports) documents scope and hash, method and
   versions, seeds, coders, model history, gain curve, elusion tests and stopping decisions.

![TAR progress: gain curve against random order, and the stopping recommendation with each criterion met or not.](img/r-tar.jpg)

![TAR elusion test: seeded sample, coded blind; recall with an exact confidence interval.](img/r-elusion.jpg)

> **Limit:** recall estimates are only as good as the sample (small samples give wide intervals, shown). Quality on
> real Indian-language case data (code-mixed Hinglish, transliteration variants, OCR noise) is untested; the knee and
> yield parameters come from English e-discovery literature and are heuristics that never stop a review by themselves
> (`docs/validation/tar.md`).

## Redaction and productions

### Redaction

Documents are redacted on a PDF **rendition**: a PDF item's own bytes; a picture placed on one page; anything else a
PDF typeset from the extracted text, clearly banner-marked as a derived rendition and **not a facsimile** of the
original layout. Redaction boxes are drawn by hand or proposed by *Find* (term, regex, whole word) and carry a reason.
**Burn-in is real**: every page that carries a box is rasterised at 200 dpi, the boxes are painted on the bitmap and the
page is replaced by the image, so the text, vector and image objects of the page are gone, not covered. Originals are
never modified; removed boxes are kept for the audit trail.

![Redaction view: 13 matches of a term proposed for redaction on the derived rendition; coding panel on the right.](img/r-redact.jpg)

### Productions

A **production** is a numbered set of documents with load files and a privilege log. Numbering (for example
`PROD0000001`, endorsed on every page) is assigned once, when the production is locked by its first run; a re-run
rebuilds the files from the stored snapshot with identical numbers. Output in `<case>/exports/production-<id>/`:
`PDF/`, `NATIVES/`, `TEXT/`, `DATA/<name>.dat|.opt|.csv` load files, `privilege-log.csv|.docx` and `manifest.json`
with the SHA-256 of every file. Privileged documents are withheld with a slip sheet; spreadsheets can be produced as
natives.

![A locked production: 38 documents, 49 pages, 2 withheld, 1 redacted; output files with SHA-256; document number ranges.](img/r-production.jpg)

## Peer review (QA)

**Peer review (QA)** (*Tools › Court workflow*) lets a second examiner check the work before submission:

* open a review (title, designation, optional report under review - its file hashes are snapshotted); scope = the
  findings at opening;
* answer a **checklist** (yes / no / N/A; "No" needs a comment). The default list is generic; agencies should replace it
  with their own (configurable per computer);
* give each finding a verdict - **verified**, **disputed** or **query** - with the examiner's response; each verdict
  stores the SHA-256 of the finding's content, so a later change shows **"changed since review"**;
* **sign off** (approved / approved with comments / not approved - "approved" is refused while disputes or queries are
  open). A canonical JSON statement (checklist, verdicts with finding hashes, report hashes, audit-chain head,
  declaration) is stored with its SHA-256 and the review is frozen; it can additionally be DSC-signed.

Answers and verdicts are append-only (database triggers refuse changes). The report annex "Peer review (quality
assurance)" is included automatically when a review exists. The free reader edition can record a review on cases that
are not read-only.

![Peer review: checklist with yes/no/N/A answers and the findings tab with verdicts.](img/r-qa.jpg)

> **Limit:** the default checklist is not an accredited SOP; self-review is flagged, not prevented; the reviewer's
> identity is the examiner name set in the application unless the sign-off is DSC-signed
> (`docs/validation/qa_review.md`).

## Case diary

The **Case diary** (*Tools › Court workflow*) is the contemporaneous examination record: time-stamped entries of type
note, examination step, observation, decision, communication, evidence handling or correction, with optional
references to items (snapshot of path and SHA-256), findings and evidence.

* The recorded time is the server clock (UTC) and cannot be set by the client; an optional "activity time" records when
  the work happened (an entry more than an hour later is marked **late entry**).
* **Append-only**: database triggers refuse updates and deletions. A correction is a new entry that references the
  corrected one; both stay, marked "Correction of entry n" / "Corrected by entry m".
* Entries form a **hash chain** and each is also written to the audited case log; *Verify chain* recomputes the chain
  and cross-checks every entry against its audit record.
* Export to Word or PDF ("Examination record (case diary)") with chain status, head hash, a declaration (user-supplied
  text or a marked placeholder) and a signature block; the PDF can then be DSC-signed. Report annex option *diary*.

![Case diary: four entries including an observation corrected by a later correction entry, each with its hash.](img/r-diary.jpg)

> **Limit:** the recorded time is the processing computer's clock, whose accuracy is not checked (record clock checks
> as diary entries). As for the audit log, only an anchor held outside the case detects a rewrite of the whole chain.

## Court reports

**Reports** (Ctrl+Shift+5; *File › Court report builder*) turns findings into a court report in **HTML, PDF and Word**.
Every format is rendered from one report model, so they have the same content; each file's SHA-256 and size are
recorded and audited (`report.create`), and downloads are re-verified against the recorded hash.

![Report builder: title, examiner, confidentiality marking, chapters (finding folders in report order) and contents switches.](img/r-reports.jpg)

| Setting | Options |
|---|---|
| Title, examiner, confidentiality marking | printed on the cover and every page |
| Chapters | the finding folders to include, in report order |
| Layout | *readable* (default: short main body; full provenance and linked data in annexes under the same reference numbers F-001 …) or *detailed* (provenance tables inline) |
| Time zone | display zone of the main body (default the case zone, else UTC; always printed) |
| Executive summary | the examiner's own paragraphs |
| Contents | cover page, table of contents, case summary, evidence sources, methodology, findings, excerpts, thumbnails, linked data, glossary |

The main body contains scope and methodology (tool version, processing options per evidence, OCR engine, hash
algorithms, time-zone statement), optional notes and the findings by folder. **Annexes** (lettered in order) can
include:

| Annex | Include option |
|---|---|
| Provenance and linked data of each finding | automatic in the readable layout |
| Evidence sources (label, custodian, source path, item count, manifest SHA-256) | *evidence* |
| Processing / methodology details | *methodology* |
| Search term report | *search terms* (a keyword list) |
| Hash-set hits | *hash hits* |
| Audit summary | *audit summary* |
| File index - every file referenced with its SHA-256 | always |
| Glossary | default on |
| Processing exceptions | default on |
| Fact chronology; Case diary; Technology-assisted review; Tag summary; Tagged messages and records; Key evidence; File provenance (connections); Super timeline | the corresponding option |
| Peer review (quality assurance) | automatic when a review exists |
| **Technical details of exhibits** | *exhibit* - on by default for new reports |

Generated reports are written to `<case>/exports/report-<id>-<slug>.<ext>` and listed with their hashes. The older
one-page HTML **case report** (Tags & export) and a **search term report** remain available.

## Technical details of exhibits

The **technical details of exhibits** document describes each evidence source in the spirit of the X-Ways
"Technical Details Report" and an FSL exhibit description, built only from data the case already holds. Open it from
*Evidence › Technical details…*, from an evidence's context menu, from MIRA Process's evidence panel, or include it
in the court report.

| Section | Contents and source |
|---|---|
| Evidence identity | case evidence number, label, custodian, kind, source path, added by / at, status, acquisition evidence number, description, notes, manifest SHA-256 |
| Disk / device | make / model, serial, label, media type, physical and write-blocker flags, capacity, sector size, interface - from the E01 header, or from this tool's acquisition log |
| Mobile device and extraction | make, model, OS, build, serial, IMEI (in full - it is evidence data), IMSI, ICCID, numbers, owner, extraction type / tool / version / times, examiner, device time zone - from the device records, each block naming its record and item |
| Acquisition files | each file of a single-file mobile extraction with size, MD5, SHA-1, SHA-256 |
| Image | format, EWF variant, segments, media size, compression, acquisition data, stored vs computed hashes per algorithm, verification status and statement, read-error lists, this tool's own acquisition (hashes, verification, bad sectors), audit row and register entry, array members |
| Volume layout | partition table, layout table, unpartitioned space, per volume: scheme, type, GUID, start, size, file system, label, cluster size, **file-system serial number**, flags, item / deleted / listed-only counts; encryption (type, method, protector types, **how it was unlocked**); volume-system records; shadow copies |
| Processing summary | items, source files, extracted items, deleted entries, carved files, recovered mobile records, data size, exceptions, reconciliation result, profile, times, jobs, tool versions, options (secrets only as a count) - the same numbers as the exception report |

Every block carries a **source note** (for example "E01 header", "phone.device record #1 (item #3, …)", "case audit
row #42"). A value the case does not hold is printed as **"not recorded"**; nothing is estimated. Standalone HTML,
PDF and Word documents per evidence or for all evidence are written to `exports/` and audited (`report.exhibit`). The
read-only guard allows this export, so read-only cases and the reader edition can produce it.

![Technical details of an exhibit: evidence identity and disk/device sections, with "not recorded" where the case holds no value.](img/r-exhibit.jpg)

![PDF of the technical details: introduction and the evidence-identity block with its source note.](img/r-exhibit-pdf.jpg){width=62%}

> **Limit:** validated on synthetic images and extractions (`docs/validation/exhibit.md`). Real E01/Ex01 files from
> EnCase, FTK Imager, Tableau and Guymager differ in header fields; Ex01 read-error lists are not parsed (stated in
> the output); file-system serial formatting should be compared with Windows and X-Ways on real volumes; real
> encrypted images with several protectors and real mobile extraction reports of several tool versions are needed.

## Court readiness and the Section 63 certificate

*Tools › Court readiness…* brings together the case integrity check, the Section 63 certificate draft and the
validation runner.

![Court readiness: integrity checks with chain head, and the Section 63 certificate draft with its generated files and SHA-256 values.](img/r-court.jpg)

### Integrity panel

| Check | What it does |
|---|---|
| Schema version | the case database schema is current |
| Audit log hash chain | re-hashes the chain (quick: from the last checkpoint plus a random sample; full: every row) |
| Stored natives (content store) | re-hashes a random sample (up to 64 objects / 256 MiB); *Verify all stored natives…* re-hashes every one |
| `manifest.json` vs pack files | compares recorded pack-segment hashes; bytes appended after the last manifest update are reported as "grew", not as an error |
| Evidence source manifest hashes | recomputes each source manifest from the item table |

Any break is flagged and audited. The panel shows the **chain head** (row and hash); *Check a chain head printed in an
earlier report / certificate* compares an anchor held outside the case. The draft SOP asks examiners to run the quick
check at the start of each session and the full checks before issuing a report or certificate, and to copy the chain
head into the case papers.

### Section 63 BSA certificate draft

*Generate certificate draft* produces an **editable Word document and a PDF**, plus a CSV hash list, in `exports/`
(audited `court.certificate`). Its basis, as recorded in `docs/validation/section63-notes.md`, is Section 63 of the
Bharatiya Sakshya Adhiniyam, 2023, which replaces Section 65B of the Indian Evidence Act, 1872 and requires a
certificate in the form of the Schedule, signed by the person in charge of the device or activities (Part A) and by an
expert (Part B).

> **Important:** the generated document is a **draft template, not a certificate**. A boxed notice on the first page
> says so: the software certifies nothing. **The statutory wording of Part A and Part B is not reproduced**; the draft
> contains neutral headings and placeholders ("Insert here the statement of Part A exactly as prescribed in the
> Schedule …"). The exact statutory text must be supplied by the user from the official Gazette and reviewed by legal
> counsel, and every blank must be completed by the signers.

What the draft contains:

* **Pre-filled facts**, each marked as pre-filled and to be checked: case name / number / agency / offence /
  examiner; evidence sources with label, custodian, source path, date added, item count, size and source manifest
  SHA-256; per evidence the device identity values the case records (with their source) and the acquisition hash
  values (hashes stored in images, MD5/SHA-1/SHA-256 of mobile acquisition files); tool name, version and build; hash
  algorithms (SHA-256 primary, MD5 also recorded); the audit-log chain head.
* **Annex 1** (hash report): evidence sources and up to 1,000 original files with SHA-256; the complete list is the CSV
  generated alongside, whose SHA-256 is printed in the certificate.
* **Annex 2**: produced outputs in `exports/` with the SHA-256 computed at generation and whether it matches the hash
  recorded when the output was produced.
* **Annex 3**: integrity status at generation (audit chain verification, chain head, integrity flags).
* **Blank, highlighted fields** for everything only the signers know: deponent and expert identity, device particulars,
  ownership / control, the statements, signatures, date, time (IST) and place.

![Page 2 of a generated certificate draft (PDF): Part A with blank fields for the deponent, the highlighted placeholder for the statutory statement, and the pre-filled particulars of each evidence source followed by blanks for make, model, serial number and identifiers.](img/r-s63-draft.jpg)

Open points that the software does not decide (for the agency's legal counsel): the exact statutory wording; who signs
Part A and Part B and whether one certificate per device or per submission is needed; which hash values are to be
stated; whether the Part B expert must be an examiner notified under Section 79A of the IT Act, 2000; language and
translation requirements.

## Digital signatures (DSC)

**Digital signatures** (*Tools › Court workflow*) signs files under the case's `exports/` folder with the examiner's
**Class 3 DSC** on a USB token through PKCS#11 (ePass2003, PROXKey, mToken, SafeNet module locations are listed with
"found" markers) or, for testing and training only, a `.pfx` software certificate.

| Signature | Result |
|---|---|
| PDF | **PAdES-B-B** (or B-T with a time stamp), invisible signature, written to a new `<name>.signed.pdf` as an incremental update - the original bytes are the unchanged prefix; the source file is never modified |
| Any file | detached **CAdES-B-B/B-T** signature `<name>.p7s` (DER CMS, SHA-256) |
| Case hash manifest | `case-manifest-<UTC stamp>.json` - evidence manifest hashes, audit-chain head, SHA-256 of `manifest.json` and of every file in `exports/` - with a detached `.p7s` |

**Verify** checks a signed PDF, or a file with its `.p7s`, from the case or uploaded (nothing stored): integrity,
signature value, signer certificate, chain to an **imported** trust anchor, time stamp, PDF coverage and later
modifications. No certificates are shipped: the user imports the CCA India root and the licensed-CA certificates.
Every signature is recorded (both SHA-256 values, signer, issuer, serial, certificate hash, level, token label) and
audited; **the PIN is never stored, logged or audited**.

![Digital signatures: case hash manifest, export files with signatures, and the record of signatures made.](img/r-signing.jpg)

![Signature verification: signature intact and chained to an imported trust anchor; revocation status not checked (offline).](img/r-verify.jpg)

> **Limit:** verification is offline - **certificate revocation (CRL/OCSP) is not checked** and every result says so.
> Tested with a synthetic three-level test PKI, a PFX and a SoftHSM token. Real ePass2003, PROXKey and mToken tokens on
> Windows, opening signed PDFs in Adobe Acrobat with the CCA root trusted, independent `.p7s` verification, the
> Windows python-pkcs11 wheel and a real RFC 3161 time-stamp server are not yet verified (`docs/validation/signing.md`).

## Exports

Every export is written by a job, hashed, and recorded in the audit log with its SHA-256.

| Export | Where | What it produces |
|---|---|---|
| **Export…** (Ctrl+E) | File menu, Tags page | ZIP of natives of selected / tagged / searched items (optionally with family) with `items.csv` (path, category, dates, MD5/SHA-256, custodian, tags), `manifest.json` (SHA-256 of every exported file) and `report.html` |
| **Save native as…** (Ctrl+S) | File menu, detail pane | one original file to a chosen location (audited `item.export`) |
| **Export data…** | Tools | the Data Export module (below) |
| **Excel** | most lists | `.xlsx` of search results, entities, artifacts, conversations, timeline, findings, search-term tables, chronology, dashboard pivots, tags, key evidence, super timeline - each with a *Source & integrity* sheet (case, tool version, query and filters, time zone of every date cell, generated at / by, row counts, audit-chain head) |
| **E-mails as MBOX + EML** | Analyse › *Excel & stats* / *Excel / mail* on checked items | selected / tagged / searched e-mails as one ZIP of **EML** files per custodian and **MBOX** files that Outlook and Thunderbird import; **no PST is written** (no permissively licensed PST writer exists; writing one without validation against Outlook was judged not responsible for court use) |
| Reports, exhibits, certificates, key-evidence packages, productions | their pages | as described in their chapters |

### Data Export module

*Tools › Export data…* copies files out of the case in a five-step wizard (**Scope → Layout → Options → Output →
Review**), with a manifest of every file. Nothing in the case changes; the export is recorded in the audit log.

| Layout | Result |
|---|---|
| **Everything, as it was on the device** (tree) | `<Evidence>/<Partition>/<original path>`; deleted entries under `[Deleted]/…`; recovered, carved, slack and orphaned files keep their virtual folders; expanded containers as `<container> [expanded]/…` |
| **By category** | `<Group>/<Category>/<name>` by content type or extension; app data rendered as `Chats/`, `Calls/`, `Contacts/` … |
| **Deleted data, by category** | file-system deleted, metadata-carved and recovered objects, plus recovered database records |
| **Carved data, by category** | `Carved/<Group>/<Category>/<TYPE>/Carved_<sector>…`, slack and partial files kept apart |

Scopes: all, evidence, items, a search, tags, key evidence or folders. Filters: categories, dates, size, extensions,
custodians, *exclude known files* (known-good hash sets) and *dedupe by SHA-256*. **App data** (chats, calls, contacts,
locations with KML, web history, financial transactions, accounts) is rendered as CSV, XLSX and offline HTML: chat
pages show message bubbles with sender, recipients, text (in any script), attachments, time in the chosen zone with UTC
on hover, record id and deleted/recovered markers; every row traces back to its record, source item, path and SHA-256.

* **Overwritten deleted files are never exported** (manifest-only rows with the reason); partially overwritten files
  carry their overwritten byte ranges in the manifest.
* Every written file is hashed and re-read and compared with the SHA-256 recorded in the case (`hash_check`).
* Output to a folder or to **ZIP** (ZIP64; optional independent split volumes; optional WinZip AES-256 password, never
  stored). Names are made Windows-safe deterministically; timestamps are restored.
* `manifest.csv` / `.json` / `.xlsx`, `export_log.txt` and `export_summary.pdf`; the same case and request give a
  byte-identical `manifest.csv`. Interrupted exports can be **resumed**.
* Allowed in the reader edition and for read-only cases.

![Export data, step 2: choosing the layout (as on the device, by category, deleted data, carved data).](img/r-dataexport.jpg)

![Export finished: files exported, bytes written, manifest-only and skipped counts, files whose hash was verified; manifest and summary PDF.](img/r-dataexport-result.jpg)

![A WhatsApp conversation rendered by the data export as offline HTML: sender, Devanagari text, attachment, time with zone, record id, key-evidence and tag markers, and a deleted message recovered by the extraction tool.](img/r-chat-export.jpg)

> **Limit:** attachment resolution and app-data tables were tested on synthetic layouts only; ZIP output was verified
> with 7-Zip and Info-ZIP, not yet with Explorer, WinZip or WinRAR; performance at 1 million messages is extrapolated
> (`docs/validation/data-export.md`).

## Portable cases

**Portable case** (*File › Export portable case…*) hands over a **new, read-only case folder** holding only the
material chosen - findings (all or chosen folders), tagged items, a search, or the whole case - optionally with family
members, linked items and reports already generated. It needs neither the original case nor the source media and
opens in any MIRA Examine, including the free reader.

* Item ids, virtual paths and hashes are preserved, so findings and report references stay valid.
* Natives are copied chunk-wise as stored and their SHA-256 is re-computed while copying.
* Ancestors needed for the tree that were not selected are kept as **structural** rows (name, path, hashes) without
  content.
* The portable case is marked read-only; the read-only guard refuses every change (see *Editions*). The recipient can
  still search, view, export natives and data, verify, and produce another portable case.

The **Self-contained status** panel on the same page shows whether the open case holds everything needed (files stored,
not stored, missing content, objects, original size and size on disk) and verifies every stored object.

![Portable case: self-contained status of the case and the "Create a portable case" form.](img/r-portable.jpg)
