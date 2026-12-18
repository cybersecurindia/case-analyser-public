# Person profiles, entity resolution and co-location — validation notes

Feature: `persons` (analyser/features/persons.py, persons_graph.py, persons_profile.py, colocation.py;
schema analyser/core/schema_persons.sql; UI web/src/features/persons/). Tests: tests/test_persons.py (synthetic data).

## What it does

1. **Entity resolution (examiner-controlled).** The examiner decides which identifiers belong to one person: phone
   numbers, e-mail addresses, WhatsApp JIDs, Telegram / Signal / Instagram / Facebook / X / Snapchat usernames or ids,
   UPI IDs, bank accounts, IMEIs, devices (evidence), custodians and — weakly — names. The tool **suggests**; it never
   merges on its own.
2. **Person profile.** Identifiers (with the evidence each was attached on), names under which they are recorded
   (aliases), photo, contact cards / account records, devices, communications (by channel, counterparts, full list),
   e-mails, money (`finance.transaction`), locations, watch-list hits and identifiers seen in other cases (shared
   intelligence store), findings and chronology facts, timeline, decision history. Export: Word, PDF, Excel.
3. **Co-location.** When two subjects (person / device / custodian / identifier) were within *D* metres within *T*
   minutes (GPS positions, same Wi-Fi access point, same cell identity), with every record pair listed; and "who was
   near this place at this time". The offline basemap (Locations map) is shown for the selected meeting's window.
4. **Analyse filter.** `filters.person = [id]` restricts any search to the items reached by the person's identifiers
   (entity hits, communications, e-mails sent) — derived table `person_items`, rebuilt after each decision and after
   ingest finalise.

## Method

### Normalisation (persons_graph.py)
* Phone: `+<country><number>`; Indian national forms (`98765 43210`, `09876543210`, `919876543210`, `0091…`,
  `+91-…`) → `+919876543210`; other countries need a `+` / `00` prefix (as in `analyser.extract.entities.norm_phone`).
* E-mail: lower case; Gmail / Googlemail ignore dots and `+tag` in the local part, so those variants are one address
  (`Ravi.Mehta+x@googlemail.com` = `ravimehta@gmail.com`). Other providers: lower case only.
* WhatsApp: `<digits>@s.whatsapp.net` / `@c.us` → the digits (the JID encodes the phone number). `@lid` JIDs do not
  encode a number and are not linked to one.
* UPI: `name@handle` with a handle without dots (distinguishes UPI IDs from e-mail addresses).
* IMEI: first 14 digits (TAC + serial; the 15th is a Luhn check digit, some records omit it).
* Names (aliases / weak hints only): Unicode NFKC, case-folded, punctuation removed (Indic vowel signs kept);
  Devanagari transliterated (ITRANS-like, `analyser.features.fuzzy.deva_to_latin`), each word reduced with the
  Indian-name phonetic key (`fuzzy.indian_key`: aa/a, sh/s, ph/f, v/w, doubled letters…), honorifics dropped, words
  sorted. `Mohammed Shaikh` = `Muhammad Sheikh`; `राजेश कुमार` = `Rajesh Kumar`.

### Evidence links and confidence (fixed heuristics — investigative aid, not probabilities)
| basis | meaning | one record |
|---|---|---|
| wa_jid | WhatsApp JID contains the phone number | 0.95 |
| device_record | IMEI / SIM number in the device's own record (`device.info`, UFDR `phone.device`) | 0.90 |
| owner_card | the device owner's own contact card ("my card") → that device | 0.80 |
| account | account record on a device (`phone.account`, `social.account`, `account.*`) → that device | 0.80 |
| contact_card | identifiers listed together in one contact card | 0.75 |
| upi_mobile | UPI ID whose local part is a 10-digit mobile number | 0.60 |

Independent records (different source items) asserting the same link combine as `1 − Π(1 − c)`, capped at 0.99.
A suggestion's confidence is the weakest link of its maximum-confidence spanning tree. Strength labels: strong ≥ 0.90,
good ≥ 0.75, moderate otherwise. Default threshold 0.60 (examiner can raise it to 0.75 / 0.90).

Guards: (a) **names never create links** — name similarity only produces a separate "possible match (names only)"
hint between existing persons (confidence 0.3), which cannot be accepted as a merge; (b) a number saved in contact
cards under ≥ 4 unrelated name keys (e.g. an office landline) is marked **shared** and contact-card links through it
are not used for grouping; (c) contact records with more than 12 identifiers (group lists) do not link; (d) links and
suggestions the examiner rejects are not proposed again (until the rejection is undone).

### Decisions, audit, reversibility
Every change is a decision (`person_decisions`) made of primitive operations (create person, set field, attach / move /
detach identifier, reject / unreject). Each decision is written to the case audit trail as `persons.<action>` with its
operations, the persons touched and — for accepted suggestions — the evidence shown (links, records, confidence,
engine version). Undo applies the inverse operations newest-first after checking that each operation is still in
effect; if a later decision changed the same rows, undo is refused (409) until that later decision is undone. Undo is
itself a decision. Attached identifiers keep the basis (links + record titles) they were attached on.
Exports (`persons.export`, `colocation.export`) record the file SHA-256 and the parameters.

### Profile sections
Communications: `comms` rows whose sender / recipient is one of the person's identifiers (raw Gmail variants found and
included), or `(device owner)` on an item of the person's devices. Money: `finance.transaction` records on the
person's devices ("own") or naming one of their UPI IDs / bank accounts (or a mobile-number UPI ID of their phone)
as counterparty. Locations: see co-location attribution. Watch lists: hits of this case whose matched value
normalises to one of the identifiers (name-only watch-list entries are labelled weak). Other cases:
`intel.cross_case` restricted to the person's identifiers (live, nothing stored).

### Co-location (colocation.py)
Attribution of each position: *device* (the device's own location record), *picture* (EXIF / video position of a
picture on the device — the camera's position; may have been received), *shared_by* (a map link the person sent in a
chat), *party* (a telecom record with coordinates naming the person's number, e.g. CDR tower position, if such
records exist). Pair test: haversine distance ≤ D (optionally + both accuracy radii) and |Δt| ≤ T. Pairs no more than
T apart form one meeting. Excluded: the same record on both sides, and both positions from files with the same
SHA-256 (a forwarded picture) — counted and reported. Wi-Fi: the same BSSID (normalised MAC) with times within T
(known-network last-joined / last-associated times). Cell: the same MCC-MNC-LAC/TAC-CI or CGI within T, when records
carry cell identities (most extractions do not; this is stated in the result). Positions whose time has no zone
(camera clock) are flagged "time uncertain". All parameters, engine and tool version are returned and written into
exports.

## Limits
* Suggestions depend entirely on what parsers recorded; contact cards are the owner's own labels and can be wrong.
* Shared / family / business numbers can still link different people when they appear in fewer than 4 unrelated
  names — check the records ("Show the records behind this") before accepting.
* Names as identifiers (kind `name`) match chat senders recorded only by name; names are not unique.
* Co-location of pictures shows where cameras were; a received picture carries the sender's position. Wi-Fi
  known-network times are "last joined", not a full history. Cell coverage can span kilometres.
* `person_items` covers entity hits, communications and e-mails sent; it does not include every file on a
  person's device (use the evidence filter for that). Items of chat databases are whole databases.
* The read-only guard blocks exports from read-only (portable) cases (POST); viewing works.
* Very large cases: the identifier graph is rebuilt in memory when the artifact / comms counts change (cached per
  database version); co-location caps at 300,000 positions per subject and 100,000 pairs (reported as truncated).

## Needs validation on real data
* Precision of suggestions on real handsets (Indian contact books with nicknames, shared family numbers, dual SIMs).
* Field names of account / social / telecom records from every parser (persons_graph.record_identifiers reads a list
  of aliases per field); cell-identity keys of the telecom feature once it exists.
* UPI mobile-number handles vs. the registered number (the 0.60 confidence is a heuristic).
* Co-location against a known ground truth (two test phones carried together / apart).
