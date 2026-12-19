# Examination

Working in MIRA Examine: searching and filtering, viewing items, browsing the evidence, timelines, conversations, locations, persons, devices and apps, operating-system, media, document and credential artifacts, pictures, raw search, recovery, threat analysis, provenance, dashboards, intelligence and the optional AI assistant. Each chapter states what the function shows and the limits documented for it.

## MIRA Examine at a glance

Start **MIRA Examine** from its shortcut, from *Open in MIRA Examine* in MIRA Process, by double-clicking a case's
`case.db`, or with the Explorer verb **Open in MIRA Examine** on a `.case` folder. The start page lists the cases
known on this computer and repeats the three promises of the examiner: **read-only** (source evidence is never
modified), **audited** (views, exports and reports are logged) and **verifiable** (every native is SHA-256 hashed).

![MIRA Examine start page.](img/e-start.jpg)

### Window layout

| Element | Content |
|---|---|
| Menu bar | **File** (open, recent cases, close, open item in new window, save native, export, generate report, court report builder, export portable case, exit), **Edit** (search, add to findings, tag, copy name / path / SHA-256), **View** (core views, feature views, back/forward, refresh, dark theme, timestamps, density, zoom), **Tools** (all tools and court functions), **Help** (query syntax, keyboard shortcuts, about) |
| Title area | back / forward, case name, current view, item count, the pill search box (Ctrl+F), MIRA Process button, theme switch, examiner avatar |
| Left rail | Overview, Analyse, File Tree, Pictures, Review, Findings, Key evidence, Conversations, Entities, Connections, Communications, Timeline, Keywords, Locations, Hash sets, Reports, and **More views** (…) |
| Status bar | case name and path, item count, active filters, selection, job status, *Evidence read-only* marker, examiner name, display time zone |

*More views* lists: Artifacts, Tags & export, Google Takeout, Windows artifacts, Phone extractions, Devices & apps,
Social accounts, Cross-case intelligence, Watch lists, Faces, Technology-assisted review, Search term report,
Automation, Case templates, Portable case, Case diary, Peer review (QA), Digital signatures, Evidence, Audit log,
Persons, Co-location, Tag statistics, Key evidence, Possible app data (App Finder), Threat analysis, Raw search,
Plugins, File provenance, Super timeline, Documents activity, Media artifacts and Encryption & credentials.

![The rail's "More views" menu.](img/e-more.jpg)

### Overview

The Overview page summarises the case: evidence sources, data indexed, processing status split into OK / encrypted
/ damaged / unsupported, the main custodian, e-mail volume over time, duplicates (unique / exact / near groups), a
calendar of the peak activity week, custodians, *This case* (items tagged, insights reviewed) and **Insights** -
auto-generated leads such as "1 encrypted item could not be examined", "Payment card numbers found in 6 items",
"Bitcoin addresses found in 12 items" or "1 file has an extension that does not match its content". Each insight opens
the matching items; ticking it marks it reviewed.

![Overview of the demonstration case "Operation Silver Harbour".](img/e-overview.jpg)

### Time zones

All times are stored in UTC. *View › Timestamps* chooses how they are shown: **UTC**, **Local time** (of the examiner's
computer) or **Case time zone**. *View › Timestamps › Time zones…* sets the case display zone and, per evidence, the
zone of **device-local** timestamps (records whose source stores wall-clock time without an offset - for example FAT
times, some app databases). Changing an evidence zone runs a job that recomputes the derived UTC times of those
records without re-processing and is audited with before/after counts; the raw source values are kept. Suggestions
come from the registry, EXIF offsets or phone settings. Every report and export states the zone it uses.

### Options and the examiner name

*Tools › Options…* (or the avatar) sets the **examiner name**, which is sent with every request and recorded in the
audit log, tag history, findings and signatures; the theme; density; and zoom. Set it before working on a case.

## Analyse and search

**Analyse** (Ctrl+2) is the central search page: a category tree and facets on the left, the result list in the
middle and the item detail pane on the right.

![Analyse: categories with counts, result list (e-mails with sender, recipients, size, tag and date) and the detail pane.](img/e-analyse.jpg)

### Query syntax

Search uses SQLite FTS5 with BM25 ranking. The query language (Help › Query syntax, F1):

| Query | Meaning |
|---|---|
| `cocaine shipment` | all words (implicit AND); bare words also match file names |
| `cash OR transfer` | either term; also `AND`, `NOT` and parentheses. `a (b OR c)` means `a AND (b OR c)` |
| `"bank transfer"` | exact phrase |
| `transf*` | prefix |
| `NEAR(cash deposit, 5)` | terms within 5 words of each other |
| `rajesh~`, `rajesh~1`, `rajesh~2` | fuzzy: misspellings (Damerau/OSA edit distance; automatic 1 for words of up to 5 letters, else 2) |
| `~~rajesh`, `sounds:rajesh`, `sounds:"rajesh kumar"` | sounds-like: Indian-name spellings (Mohammed/Muhammad, Laxmi/Lakshmi, Srinivas/Shreenivas, Chaudhary/Chowdhury), Double Metaphone for English, and Devanagari ↔ Latin transliteration |
| `"rajesh~ kumar"`, `NEAR(rajesh~ kumar, 5)` | fuzzy words inside phrases, NEAR and field scopes |
| `name:invoice`, `content:…`, `meta:…` | scope to file name, content or metadata |
| `ext:pdf`, `cat:Email`, `category:"Web History"` | extension / category |
| `from:alice@x.test`, `to:…`, `participant:…` | e-mail sender, recipients (To, Cc, Bcc), either side; comma lists are OR |
| `custodian:Bob`, `tag:Relevant` | custodian / tag |
| `size>10mb` | size comparison (kb, mb, gb) |
| `after:2024-01-01`, `before:2024-06-30` | date range (document date) |
| `status:encrypted`, `dup:no` | processing status; duplicates (`dup:yes` / `dup:no`) |
| `in:archive`, `in:email` | only items nested in archives / e-mails |
| `has:attachment`, `has:tagged`, `has:text` | presence filters |
| `has:ocr`, `is:scanned`, `is:needs_ocr` | text recognised by OCR; scanned documents; scanned without an OCR engine |
| `is:deleted`, `is:listed` | deleted files recovered from an image; listed-only items (content not processed) |
| `lang:hi` | detected language |
| `hash:known_bad` | items matching a hash set of that category |

An invalid query returns a query error, never a crash. The **Fuzzy** toggle in the search bar expands every plain word
of four or more letters with spelling and sounds-like alternatives (quoted phrases stay exact). Each term expands to
at most 50 real terms of this case; the alternatives found are shown and can be excluded one by one. The fuzzy
vocabulary is built at the end of processing and can be rebuilt on demand (audited `fuzzy.index`); without it, fuzzy
terms are searched literally.

![A search for "invoice": hits highlighted in the e-mail body, two results checked for a bulk action.](img/e-search.jpg)

### Facets and filters

The left column shows the category tree (Communication, Documents, Media, Web & Data, Containers, Other, with their
sub-categories) and facets computed over the current result set: custodians, evidence, tags, file types, languages,
e-mail parties (sender and recipient pickers with To/Cc/Bcc and an option to include the same person's other
addresses), hash-set categories, processing status, deleted / listed-only when present, and others. Filters combine
with the query; the status bar counts active filters. Result controls: **Dedup** (show one copy of exact duplicates),
sort (relevance, newest/oldest first, name, size), list or thumbnail grid, **Export all**, **Tag all ▾**, **Star all**
(key evidence) and **Excel & stats**.

![Thumbnail grid of pictures in Analyse with the detail pane of the selected picture.](img/e-grid.jpg)

### Keyboard review in Analyse

| Key | Action |
|---|---|
| ↑ ↓ or J K | move through results |
| Space | check / uncheck the current item |
| Enter | open a container |
| Esc | clear checked items |
| 1-9 | toggle favourite tag *n* on the current item ("review keys", chosen per examiner and case) |
| Shift+1-9 | apply favourite tag *n* and move to the next result |
| S | star / unstar the current item as key evidence |
| ? | cheat-sheet overlay |

Keys are ignored while typing, while a menu or dialog is open, and with Ctrl/Alt held. See *Tags* for review keys.

### Keyword lists

**Keywords** (Ctrl+4) holds watch lists of terms. A list is a set of terms, one per line (`/regex/` for a regular
expression, `case:` prefix for case-sensitive). Saving a list starts a scan of every item; the page then shows items
hit and total hits per term, the share of case items hit, and a **keyword × category matrix**. *Open all hits* opens
the matching items in Analyse; *Search term report* computes the formal per-term statistics. Case templates create
keyword lists automatically (one list per pack and per pattern).

![Keyword lists: a ten-term list (one regular expression) with items hit, total hits and the share of case items; per term, the items with a hit and the hit count.](img/e-keywords.jpg)

### Search term report

*Tools › Search term report* computes, for a keyword list or ad-hoc terms (one per line; `*` for prefix/suffix,
`/…/` for a regular expression), over the whole case or a search: items, hits, **unique items** (hit by no other term
in the set), **items including family** (hit items plus their e-mail/attachment family), and breakdowns by custodian
and category. Export as CSV or printable HTML (audited `report.search_terms` with the file's SHA-256). It is
designed for disclosure negotiations and court. *Search term report (current results)* runs it on the current
Analyse query.

![Search term report for five ad-hoc terms: items, hits, unique items, items including family and per-custodian bars.](img/e-str.jpg)

### Saved searches

On the Analyse page, **Saved** (in the results header, next to *Tag all*) › *Save current search…* stores the
current query, filters, sort order and fuzzy settings (including any spelling alternatives switched off) under a
name, with an optional description. The dialog shows exactly what will be stored. Choosing a saved search from the
same menu re-opens it: query, filters, sort and the Fuzzy toggle are restored. *Manage saved searches…* lists them
with their settings and lets the examiner open, rename, re-describe or delete each one. Saving, changing and deleting
are recorded in the audit log (`search.save`, `search.update`, `search.delete`, with the stored query). In a
read-only portable case saved searches can be opened but not created or changed.

Saved searches are also offered as a source for **review batches**, **technology-assisted review** scopes and
**review progress** on the Tag statistics page. A saved search stores the query, not its results: re-opening it
after more evidence has been processed can return more items.

![Save search dialog: name, optional description and a summary of the query, filters, sort and fuzzy settings that will be stored.](img/e-savedsearch.jpg)

### Entities

**Entities** (Ctrl+5) lists the identifiers extracted from text: e-mail addresses, phone numbers, URLs, domains, IP
addresses, IBANs (mod-97 checked), payment-card numbers (Luhn checked), Bitcoin and Ethereum addresses, person,
organisation and place names, and Indian identifiers - Aadhaar and Aadhaar VID (Verhoeff checked), PAN, GSTIN, TAN,
CIN, IFSC, UPI IDs, bank account numbers, passport, voter ID, driving licence, vehicle registration, PIN code and
IMEI. Each entity shows the number of items and occurrences and the custodians; a row opens the items, *Show
connections* opens the connections graph. Aadhaar numbers are displayed masked.

![Entities: types with counts; a domain selected with the items containing it.](img/e-entities.jpg)

> **Limit:** entity extraction is pattern and dictionary based and can produce false positives and false negatives;
> IBAN and card numbers are checksum-validated (`known-limitations.md`). Verify an identifier in its source item
> before relying on it.

## The item detail pane and viewers

Selecting an item opens the detail pane; *File › Open item in new window* (Ctrl+Shift+N) opens the same view in its
own window. The header shows name, custodian, path, category, size, date and tags, and the actions **Add to findings**
(Ctrl+B), **Tag** (Ctrl+T), the **key-evidence star** (S), **Parent**, **Family**, **Open** (children of a container)
and **Native** (save or open the original). The review-keys strip under the header shows the examiner's favourite
tags.

| Tab | Content |
|---|---|
| **Preview** | the native viewer: documents, spreadsheets, presentations, PDF pages, e-mail, HTML, text, pictures, audio/video, archive listings and SQLite tables rendered as a **derived reading aid** |
| **Text** | the extracted text exactly as indexed, with hits highlighted; select text to bookmark an excerpt |
| **Hex** | the original bytes, paged; select a range to bookmark a hex excerpt; data-structure templates |
| **Metadata** | every extracted metadata field (document properties, EXIF/GPS, e-mail headers, OCR engine and confidence, file-system metadata of image items, processing notes) |
| **Family & Path** | the container chain (ancestors), family members, exact duplicates and near-duplicates |
| **Entities** | identifiers found in this item |
| **Hits** | keyword-list hits with snippets |
| **Findings** | findings that target or link this item |
| **Thread** | the e-mail conversation (reply tree) |
| **Transcript** / **Translation** | when present (see *Speech-to-text and translation*) |

![Text tab with highlighted hits; a selected passage can be bookmarked as an excerpt.](img/e-text.jpg)

> **Important:** the Preview tab is a derived rendering. Natives are read only from the case store, HTML-like content
> is sanitised by a strict allow-list (no scripts, forms, frames or remote loads) and shown in a sandboxed frame with a
> network-blocking policy. **The Text and Hex tabs remain the authoritative views** of the extracted text and of the
> original bytes.

### Formats

Appendix A lists the supported formats. The format coverage report (`docs/FORMATS.md`, generated by
`tools/coverage_report.py` from a corpus of 211 files) classifies each format as **Full** (content extracted and
rendered natively), **Text+metadata** (viewer shows an approximation), **Partial** (printable strings only) or
**Detected** (identified, flagged encrypted/corrupt, no content). In the last run 176 files were Full, 19
Text+metadata, 11 Partial and 5 Detected.

## File tree

**File Tree** (Ctrl+3) browses the evidence as folders: each evidence source, its folders, and - because containers
are expanded like folders - the inside of archives, mailboxes and e-mails. Disk images show their volumes
(`Partition 2 (NTFS)`, `VSS 3 (NTFS 2024-03-01)`, `LVM vg0-root (ext)`), deleted entries in place with a deleted
flag, and the virtual folders `[Orphaned files]`, `[Recovered by metadata carving]`, `[Recovered APFS objects]`,
`[Carved files]`, `[File slack]` and `[Unallocated clusters]` (the latter opens only in the hex viewer). *Open in
Analyse* runs a search restricted to the selected folder.

![File Tree: evidence sources, folders and the detail pane of a folder.](img/e-tree.jpg)

Every item has a **virtual path** (`vpath`): `ev{N}:/` followed by the path inside the evidence, with `!/` for each
container layer, for example `ev1:/Mail/export.zip!/bob.mbox!/0001 Re- invoice.eml!/invoice.pdf`. A **family** is an
e-mail with its attachments (and anything nested in them), or a loose document with its embedded objects.

## Timeline and super timeline

### Timeline

**Timeline** (Ctrl+7) charts item dates (document date, else modified time) and artifact timestamps per year, month,
day or hour, stacked by category. Drag across the chart to zoom into a period; click a column to open that period in
Analyse; *Open range in Analyse* opens the current range. The event list below the chart is paged; *Excel* exports it.

![Timeline: 779 events across the case, per month, stacked by category; the events list below.](img/e-timeline.jpg)

### Super timeline

**Super timeline** (*More views*, *Tools › Super timeline*) materialises every timestamped event in one indexed list:

| Event type | Source | Time-basis note |
|---|---|---|
| `fs.si` | file-system times of image items ($STANDARD_INFORMATION / inode), one row per distinct time with MACB letters | UTC on NTFS/ext4/APFS; FAT/exFAT are local time |
| `fs.fn` | NTFS $FILE_NAME times | $FN later than $SI can indicate time-stomping (aid) |
| `fs.file` | times of logical files and archive members | may reflect the copy, not the original |
| `doc.time` | document dates (EXIF, document created …) | device clock |
| `email.sent` | e-mail sent time | sender's clock |
| artifact types | every parsed record with a time (web, chats, calls, event logs, USN, $LogFile, LNK, Prefetch, locations, app usage …) and secondary times inside records (USB first install / last arrival / removal, LNK target times, download finished, Amcache file times) | per record |

Filters: event types, evidence, custodian, date window, **±N minutes around** an event or time, folders (hidden by
default), deleted items only. The **event density** chart (year to minute buckets) marks gaps and spikes as
*statistical indicators*, not findings. Each evidence carries notes: its time-zone setting, counts of local-unknown /
assumed / detected times, events before 1980, and events more than a day after the evidence was added; clock skew is
stated as *not measured*. Export to CSV (UTC and display-zone columns) or Excel; the report option `supertimeline`
adds it as an annex (up to 5,000 rows).

![Super timeline of a synthetic disk image: event density, event types with counts and the event list with MACB letters and time basis.](img/e-supertimeline.jpg)

> **Limit:** validate MACB merging and $FN times against X-Ways or plaso output on a real NTFS image; density
> thresholds are heuristics; re-processing that changes existing item times is not detected automatically - use
> *Rebuild* (`docs/validation/supertimeline.md`).

## Conversations

**Conversations** (Ctrl+Shift+2) shows chat messages as threads, grouped by source and chat: WhatsApp, Telegram,
Signal, SMS/MMS, Instagram, Messenger, iMessage, social-media exports and app-decoder output. The list can be
filtered by custodian, app and tag; each conversation shows its participants, message count and date range. In a
conversation, outgoing messages are on the right; the header states the **exporting party / device owner and the rule
that established it**. Search inside a conversation steps through hits; *Tagged messages* steps through tagged
messages.

![Conversations: a Telegram chat with the exporting party identified; source item, virtual path and record locator at the bottom.](img/e-conversations.jpg)

Individual messages can be selected (click, Shift+click for a range, Ctrl+click to add) and then **tagged**,
**starred** as key evidence, copied or bookmarked as a chat excerpt (a finding that stores the exact messages and their
SHA-256). *This chat to Excel* and *Excel - all chats* export the conversations with a *Tags* column per message.
E-mail threads have their own reply-tree view in the detail pane (*Thread* tab).

## Locations

**Locations** (Ctrl+Shift+4) lists every GPS position in the case - EXIF of pictures and videos, chat locations,
app-decoder and phone-report locations, Google Takeout history - with its time, source item, custodian and device.
Each position is labelled with the nearest place from a bundled offline gazetteer (Natural Earth, public domain) and
its distance; this place name is **derived**. *Open in maps* links to an online map for the examiner's convenience;
the offline basemap is used inside the application (Co-location). Export as CSV.

![Locations grouped by nearest place, with source pictures, coordinates, camera model and custodian.](img/e-locations.jpg)

## Persons and co-location

### Persons

**Persons** (*More views*) resolves identities under the examiner's control. One person profile groups the
identifiers that belong to one person - phone numbers, e-mail addresses, WhatsApp JIDs, Telegram / Signal /
Instagram / Facebook / X / Snapchat ids, UPI IDs, bank accounts, IMEIs, devices, custodians and (weakly) names.

* The tool **suggests** links with the evidence for them (for example: e-mail and phone listed together in one
  contact card, confidence 0.75) and a fixed-heuristic confidence; **it never merges on its own**. The examiner
  accepts or rejects each suggestion; decisions are audited and reversible.
* A **profile** shows identifiers (with the evidence each was attached on), names recorded for them, contact cards,
  devices, communications by channel and counterpart, e-mails, money (`finance.transaction`), locations, watch-list
  hits, identifiers seen in other cases, findings, chronology facts, timeline and decision history. Export to Word,
  PDF or Excel.
* The Analyse filter **person** restricts any search to items reached by a person's identifiers.

![Persons › Suggestions: an e-mail/phone pair recorded together in a contact card (good, 0.75) and a weak names-only match that the tool will not merge on its own.](img/e-persons.jpg)

### Co-location

**Co-location** answers *when were two subjects (persons, devices, custodians or identifiers) within D metres within
T minutes?* using GPS positions, the same Wi-Fi access point and the same cell identity, listing every record pair, and
*who was near this place at this time?*. The selected meeting is shown on the offline basemap.

![Co-location of two persons within 100 m and 30 minutes: meetings by GPS and by a shared Wi-Fi network, each with its record pair; offline basemap.](img/e-coloc.jpg)

> **Limit:** a co-location means two location records were within the distance and time window; it does not by
> itself show that the persons met. Picture positions show where the camera was. The confidence values of person
> suggestions are heuristics, not probabilities. Validation needs real handsets (Indian contact books, shared family
> numbers, dual SIMs) and a co-location ground truth (`docs/validation/persons.md`).

## Communications and connections

### Communications graph

**Communications** (Ctrl+6) draws the parties of e-mails, chats, calls and SMS as a network merged per person: circle
size = messages, line width = messages between two parties, custodians outlined. Filter by channel and minimum number
of messages; hover a party to light its contacts; double-click to focus on its ego network; click a line to read the
messages between the two parties. The *Strongest links* panel lists the pairs with the most messages and their date
range.

![Communications graph: 30 parties, 39 links, 430 messages; strongest links on the right.](img/e-comms.jpg)

### Connections

**Connections** (Ctrl+Shift+3) builds a graph around an item, entity or person: containers and attachments, mentions,
senders and recipients, items with the same hash, e-mail threads and near-duplicates. The same machinery computes the
**linked data** of a finding (family, thread, surrounding chat messages, participants, identifiers, connected items
sharing a strong identifier, duplicates). For the *origin* of a single file see *File provenance*.

## Devices, apps, phones and accounts

### Devices & apps

**Devices & apps** summarises mobile extractions:

| Section | Content |
|---|---|
| Device cards | model, OS and version, IMEI, serial, phone numbers, owner, and the **extraction provenance**: extraction type, tool and version, container, acquisition time, examiner, evidence, source record. Evidence with decoded app records but no device record gets a card marked *Derived* |
| Apps | every decoded app per evidence: records per artifact type, first / last timestamp, records recovered from WAL / journal / free pages; *Open artifacts* opens them filtered by app |
| Installed apps | grouped by package / bundle id, with uninstalled apps flagged |
| Usage | records per day or month, top apps by foreground time |
| Financial transactions | UPI / bank transactions with direction, amount (INR unless stated), counterparty VPA / account, UPI reference (UTR/RRN), bank, and *Source SMS*; totals per counterparty and debit / credit sums are labelled **DERIVED**; CSV export (audited, SHA-256 recorded) |

![Devices & apps: three devices with extraction provenance, and the decoded apps with records recovered from the WAL.](img/e-devices.jpg)

![Financial transactions parsed from bank / UPI SMS and app records, with totals per counterparty labelled DERIVED - reconcile with the bank statement before relying on them.](img/e-finance.jpg)

> **Limit:** validated on synthetic data only (`docs/validation/mobile-devices-ui.md`); amounts and directions are as
> written in the message - the bank statement is the authoritative source.

### Phone extractions (UFDR)

**Phone extractions** shows Cellebrite UFDR reader reports: device profile, decoded records (messages, calls,
contacts, apps, accounts, Wi-Fi networks, locations), per-contact call counts, conversations, and a **hash check** of
every file the report lists against the hash Arcanix MIRA computed (`match`, `mismatch`, `not_stored`, `missing`).
Message attachments are linked to the extracted files.

### Social accounts and Google Takeout

**Social accounts** reads account-data exports of Facebook, Instagram, WhatsApp, X, Snapchat, Telegram, Apple
Messages and Signal: accounts found (platform, identifiers, export date), conversations, contacts, logins, posts,
locations, and a **derived profile** of names, usernames, e-mails, phones, IPs and devices with first / last seen.
**Google Takeout** summarises Takeout products per account: a derived person profile from autofill and account data,
reconstructed journeys, My Activity / searches / Google Pay, location visits and trips, logins and devices; Photos and
Drive metadata sidecars are linked to the files they describe.

## App Finder (possible app data)

Many apps on a phone have no built-in parser. **Possible app data** (App Finder; *More views*, *Tools*) examines every
SQLite database that no built-in parser or custom artifact definition has decoded and proposes tables that look like
chats, calls, contacts, locations, web history, transactions or other dated records.

A proposal is a **candidate**: a confidence score (0-1), a plain-language list of reasons (for example "column ZTEXT:
free text in 100 % of values"), a column profile with detected types, a field mapping and up to 10 decoded sample rows.
**Nothing is added to the case until the examiner accepts it.** The examiner can edit the mapping, preview the result,
then accept or reject. Accepted records are ordinary artifacts (chat messages appear in Conversations, calls in the
timeline and the communications graph …) marked `heuristic`, with the candidate id, a SHA-256 of the mapping, source
table and row id, the raw values and a note to verify against the source database. The mapping can be saved as a
custom artifact definition so later processing decodes the app automatically.

![App Finder: a candidate chat table in an unknown app database, with the reasons, the column profile and Accept / Reject.](img/e-appfinder.jpg)

> **Limit:** App Finder is rule based and **not validated on real extractions**. Obfuscated or non-English column
> names, SQLCipher databases, tables holding several kinds of record, ambiguous timestamp epochs and direction rules
> lower its accuracy; joins found by value overlap must be checked in the preview. The finalise step spends at most
> 120 s; use the on-demand run for the rest (`docs/validation/app-finder.md`).

## Windows and OS artifacts

**Windows artifacts** (*More views*) groups the parsed Windows records per system: system profile (computer name, OS,
install date, registered owner, time zone, last shutdown, IP addresses), user accounts, USB devices, program
execution, file / folder access, event logs, installed programs and autoruns, deleted files (Recycle Bin), network,
persistence, remote access, activity and Defender. Rows built from several artifacts (for example one USB device from
USBSTOR, MountedDevices, MountPoints2, setupapi and event logs) are labelled DERIVED and list the artifacts they came
from.

![Windows artifacts: system profile of a synthetic Windows image and the artifact families.](img/e-windows.jpg)

![USB devices merged from SYSTEM USBSTOR/USB, MountedDevices, MountPoints2, portable-device names and event logs.](img/e-usb.jpg)

Parsed sources (from `docs/validation/os-artifacts.md` and the existing Windows parsers):

| Platform | Artifacts |
|---|---|
| Windows | registry (SYSTEM, SOFTWARE, SAM, SECURITY, NTUSER, UsrClass, Amcache), event logs (EVTX, curated events for logons, RDP, tasks, process creation, Defender, USB), Prefetch, LNK and Jump Lists, ShellBags, UserAssist, BAM/DAM, ShimCache, RecentFileCache, SRUM (app, network, connectivity), Recycle Bin (`$I`, INFO2), USN journal, `$LogFile`, `$I30` slack, MRU lists incl. Office MRU and Trust Records, typed URLs, Windows Timeline (`ActivitiesCache.db`), scheduled tasks, Defender logs, AnyDesk, TeamViewer, RDP client data, WMI persistence (best effort), PowerShell history, Bluetooth, notifications (`wpndatabase.db`), network profiles |
| macOS | Unified Logs from `log show` exports (native `tracev3` partial), FSEvents, KnowledgeC, Safari, Messages, Quarantine events, TCC, Notification Center, launch agents/daemons, login/background items, recent items (`.sfl*`), shell history, SSH |
| Linux | shell histories, systemd journal, auth.log / syslog family, wtmp / btmp / utmp, lastlog, cron, systemd units, SSH (known_hosts, authorized_keys, configs), package histories (apt, dpkg, yum, dnf), time-zone files |

> **Limit:** the OS-artifact parsers were tested with synthetic inputs generated from the documented formats. Open
> gaps: Windows Search (`Windows.edb`) is not parsed; Sysmon events are indexed as text but not curated;
> Spotlight is not parsed (thumbnail caches are covered by *Media artifacts*). AnyDesk/TeamViewer times are assumed UTC (flagged); ShimCache's Windows 10/11 "executed"
> flag is shown, not interpreted; Syslog RFC 3164 lines have no year and are never placed on the timeline
> automatically. See the real-data validation table in Part VI.

### Remote access and file transfers

**Remote access** (*More views* and *Tools*) brings together sessions and files moved through remote-control tools
(AnyDesk, TeamViewer, Remote Desktop, RustDesk, AirDroid and similar) on computers and phones. Records of one session
found in several logs are grouped, each transfer is linked to its session, and each transferred file is tied to the
case by a named rule (same full path, same name and size, USN journal record, shortcut or execution trace …), with a
confidence. Transfers whose file is not in the case are shown as *not found - possibly deleted, moved or not
acquired*. The device selector limits the page to one evidence source; the time-line shows one lane per tool and
device. **Fraud leads** (for example a debit or OTP SMS shortly after an incoming session) are labelled as
investigative leads, not evidence. Times keep their recorded basis: AnyDesk and TeamViewer log times are assumed to be
UTC and flagged as assumed (`docs/validation/remote-access.md`).

The page also works on evidence added with **targeted processing** (*Analyse remote access only* in the add-evidence
wizard): only remote-access tools, their logs and the files needed to corroborate them are read and analysed, and
*Process fully* can be run later (`docs/validation/targeted-processing.md`). On NTFS volumes the default listing is
**quick triage**: the file table ($MFT) is read front to back and every entry - live, deleted and orphaned - is
written to a compact file-system listing, while only the matching files become case items. A transferred file that is
not a case item is still found in that listing and labelled *file-system listing only (content not examined)*; the
verdicts (found / found deleted / not found) are the same as with the full listing. Ticking *Full file listing
(slower)* lists every entry as a case item with metadata, as before. *Process fully* after quick triage walks the
image again and re-uses the existing items, so their ids, tags and findings are kept. The scope line, processing
report, exhibit details and audit entry state which listing was used.

![Remote access for one evidence source processed in targeted mode (synthetic disk image): an incoming AnyDesk session with its remote ID and address, one file transfer whose file is not in the case, and fraud leads labelled as investigative leads.](img/e-remote.jpg)

## Media artifacts

**Media artifacts** (*More views*) brings together traces of pictures and videos that are not ordinary files
(`docs/validation/media-artifacts.md`). Every object is linked to the cache or database it came from, with offsets.

| Source | What the case shows |
|---|---|
| **Windows thumbnail caches** (`thumbcache_*.db` of Vista to Windows 11, `Thumbs.db`) | one `media.thumbnail` record per entry and each thumbnail exported byte-for-byte as a child picture (hashed, previewed, fingerprinted); Thumbs.db names and the source file's recorded modified time |
| **macOS Quick Look** cache | records with source path, size, modified and last-hit time; thumbnails rendered to PNG as derived objects |
| **Thumbnail of a deleted or missing picture** (derived) | each thumbnail is matched against the case: identical SHA-256, the name / path the cache recorded, or a perceptual-hash lead (within 6 bits). Result: *source present*, *source is a deleted file*, or *no matching picture in the case* ("the source may have been deleted, moved or not acquired") |
| **Apple Live Photos** (derived) | still and movie paired by Apple content identifier and / or `Photos.sqlite`; a still whose movie is not in the case is listed as such |
| **Samsung / Google Motion Photos** | the embedded MP4 exported unchanged as a child item (only when the offset points at a real MP4 header) |
| **Media-player history** (`media.played`) | VLC (settings file, library playlist, media-library databases on desktop, Android and iOS), Windows Media Player, MPC-HC / MPC-BE, PotPlayer and RealPlayer recent lists; the time used is stated per source (often only the registry key's last-written time, which applies to the newest entry; VLC "times" are resume positions, shown as such) |
| **Browser caches** (`web.cache_object`) | Chromium Simple Cache (including sparse media pieces) and blockfile, Firefox cache2, Safari / WebKit `Cache.db`; decoded bodies of pictures, video, audio, playlists and documents become child items; the cache's own times are used, HTTP dates are reported separately |
| **Web video fragments** (derived) | cached video pieces grouped per resource; only provably contiguous runs are concatenated into a derived object; the pieces remain the evidence |

![Media artifacts › Thumbnail caches: thumbnails from Quick Look, thumbcache and Thumbs.db with their source-match status (no matching picture, source present, perceptual-hash lead).](img/e-media-thumbs.jpg)

![Media artifacts › Played media: media-player history from Windows Media Player and VLC, with the time basis of each entry.](img/e-media-played.jpg)

> **Important:** a browser-cache object is reported as "present in cache"; **no result says that a page or object was
> viewed**. A thumbnail match by perceptual hash is a lead to verify by eye.

> **Limit:** tested with synthetic inputs generated from the documented formats only. Thumbcache checksums are not
> verified and Windows Search database linking is not done; real Windows 8/8.1 caches were not available; the Quick
> Look pixel order is unverified (colours may be swapped) and the macOS 10.15+ layout is not read; real Chrome, Edge,
> Firefox and Safari caches of several versions still need to be checked; evicted blockfile entries are not
> recovered; Motion Photos were tested with synthetic layouts only.

## Documents activity

**Documents activity** (*More views*) is one list of document traces across applications, each row linked to the
record and source item it came from (`docs/validation/document-artifacts.md`):

| Source | Record |
|---|---|
| Microsoft Sticky Notes (`plum.sqlite`, `StickyNotes.snt`) | `document.note` - text, theme, created / modified, deleted flag |
| Windows 11 Notepad tab state | `document.unsaved`, labelled **UNSAVED BUFFER** (text with edits applied, text at last save, backing file path, CRC results) |
| Notepad++ sessions, history and backups | open tabs, recent files; backups as unsaved buffers |
| Office AutoRecover / backup files and `UnsavedFiles` | `document.unsaved`, labelled **RECOVERED DOCUMENT**; content extracted with the normal extractors |
| Office owner files `~$…` | `document.owner_file` - the user name of whoever had the document open |
| Recent-document lists: WordPad, Paint, Office Reading Locations and older Office MRUs, Adobe Acrobat / Reader, Foxit, LibreOffice / OpenOffice, Notepad++ | `document.recent` |
| Google Docs offline (browser IndexedDB), Google Drive for desktop, Office upload cache | `document.cloud` (Google Docs offline and the upload cache best effort / partial) |

Office metadata extraction was extended (template, characters, lines, paragraphs, total editing time, security
and others), and iWork 2013+ text is decoded verbatim. LNK and Jump List entries for documents also appear in the view.

![Documents activity: sticky notes (one deleted), Office registry MRU and recent-document lists of several applications, with times in UTC and the "as recorded" local times.](img/e-docactivity.jpg)

> **Limit:** synthetic test data only. The Windows 11 Notepad tab-state format is undocumented and has changed between
> releases: it **needs real-data validation against several Notepad versions** before court use. Google Docs offline
> uses a private, changing schema (partial; command text may include text that was later deleted). Local-time values
> without a zone (Word Reading Locations, Notepad++ backup names, some Acrobat dates) are kept as recorded and not
> converted; MRU entries other than the newest get no time.

## Encryption and credentials

**Encryption & credentials** (*More views*) gathers keys, stored credentials and encryption traces
(`docs/validation/crypto-credentials.md`). **Secrets are masked by default** (SHA-256 and length only); a value is
revealed only when the examiner enabled the processing option *Store keychain secret values* (`include_secrets`), or supplies a password that the
investigation lawfully holds for the decrypt action. Nothing is brute-forced.

| Area | What it does | Coverage stated in the validation note |
|---|---|---|
| **BitLocker recovery keys found in the evidence** (`crypto.recovery_key`) | the 48-digit key pattern in a BitLocker context is found in the extracted text of any item (TXT, PDF, DOCX, e-mail …) with the drive identifier when present; `.BEK` startup-key files are recognised. *Use* adds a found key to the case's unlock-key store - explicit and audited, never automatic; volumes are unlocked when the image is re-processed with the key | full; unlock on re-process |
| **Encryption and anti-forensics tools** (`crypto.tool`) | a versioned catalogue (VeraCrypt/TrueCrypt, DiskCryptor, AxCrypt, Cryptomator, Tor Browser, CCleaner/BleachBit, Eraser/SDelete, `cipher /w`, timestomp tools, steganography tools, VPN clients …) matched against installed programs, Prefetch, Amcache, ShimCache, BAM, UserAssist, autoruns, LNK/Jump Lists, SRUM and mobile app lists; a card per tool with what the evidence shows (installed / executed / autostart) and first / last seen | presence / execution; labelled an investigative aid |
| **Windows Credential Manager** (`crypto.credential`) | metadata and the protecting DPAPI master key; optional **DPAPI decryption** when the examiner supplies the user's Windows password (audited) | metadata; decrypt with the user password |
| DPAPI master keys, Windows Vaults | master keys as locators for decryption; vault header metadata | vaults partial (no vault-key decryption) |
| **Wi-Fi profiles** (`crypto.wifi`) | SSID, authentication, whether a key is present / protected | partial (SYSTEM-key decryption not implemented) |
| **Chromium saved logins** (`crypto.browser_login`) | origin, username, created / last used; the browser's key metadata | partial (v20 app-bound encryption unsupported) |
| **macOS keychains** | generic / internet password records' cleartext attributes (service, account, label, dates) | partial (password data not decrypted) |
| **Encrypted files** | one list of every item processing marked *encrypted*, with the reason and how it could be opened | full |

> **Important:** the presence of an encryption or anti-forensics tool is **not proof** that it was used to destroy or
> hide evidence; many such tools have legitimate uses, and the interface says so. Decryption and every *use recovery
> key* decision are written to the audit trail; the decrypt action is refused on read-only cases.

> **Limit:** the DPAPI implementation is exercised only against synthetic master keys and blobs; **validate against
> real Windows DPAPI material** (local and domain accounts, Vista to 11) before relying on decrypted values in court.
> Credential and vault structure offsets vary by Windows build (best effort, labelled); the macOS keychain attribute
> mapping is heuristic; anti-forensics matching is name based and needs tuning against real installations.

## Pictures, similarity and faces

### Pictures

**Pictures** shows every picture in a gallery with its dimensions, size and **picture kind** (photo, screenshot,
document/scan, graphic/logo, text on image, QR code, unclassified). Filters: camera, pixel size, evidence order, has
GPS, faces, AI tag. Every picture has **perceptual fingerprints** (64-bit DCT and gradient hashes, centre-crop variants
and a colour histogram), computed from the decoded pixels:

* **Find similar** ranks pictures by Hamming distance (0-64; re-encoded or resized copies typically 0-4, unrelated
  about 32); **Look-alike groups** gather near-identical pictures; **Search by picture** finds a picture supplied by
  the examiner.
* Picture kinds are rule-based and every decision lists the rules that fired.
* Optional small ONNX models (installed on demand, SHA-256 pinned) add content tags and face detection.

![Pictures: gallery with picture kinds and derived confidence, look-alike counts, filters.](img/e-pictures.jpg)

![Find similar: matches within 10 bits, including a cropped and re-encoded copy. A match is a lead to verify by eye.](img/e-similar.jpg)

> **Limit:** fingerprints are not cryptographic identity; a match is an investigative lead that must be verified by
> eye. Picture similarity is listed in `known-limitations.md` as an examination aid.

### Faces

**Faces** (*More views*, *Tools*) groups similar faces across pictures: YuNet face detection, SFace 128-dimension
embeddings and a deterministic clustering (mutual nearest neighbours at a cosine threshold, default 0.40, refined by
average-linkage). The examiner names a cluster (or links it to a person profile), confirms or rejects single faces
("not this person"), re-clusters with another threshold (names carry over), and uses **Find similar faces** (strong
≥ 0.50, possible ≥ 0.363). The models are downloaded on demand and pinned by SHA-256.

![Faces: clusters of similar faces with the investigative-aid notice and the clustering parameters.](img/e-faces.jpg)

> **Important:** face clusters are an **investigative aid, not identification**. Accuracy drops for small, blurred,
> side-on or masked faces, for children and older adults, and face-recognition models perform unevenly across skin
> tones, ages and genders. The 0.363 threshold was measured on adult celebrity photos (LFW) and is **not calibrated**
> for phone pictures, CCTV, children or the population of any case. Tests used synthetic images only; every match must
> be verified by a person comparing the original pictures (`docs/validation/faces.md`).
