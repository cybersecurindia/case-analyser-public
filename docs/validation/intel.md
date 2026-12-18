# Cross-case intelligence and watch lists — design, data minimisation, validation

Modules: `analyser/features/intel_store.py` (store), `analyser/features/intel.py` (index, matching, search),
`analyser/features/watchlists.py` (watch lists). UI: Case Examiner › Tools › *Cross-case intelligence* and
*Watch lists*; "Seen in N other cases" chips on the Entities page; Overview insights. Tests: `tests/test_intel.py`.

## 1. What is stored, where

One store per workstation: `<data_dir>/intel.db` (Windows `%LOCALAPPDATA%\CaseAnalyser\intel.db`; overridden by
`ANALYSER_DATA_DIR`). Cases stay self-contained: nothing in a case refers to the store, and the store never holds
evidence content.

| Stored per case | Not stored |
|---|---|
| case key (the case's random audit-chain id), name, folder path, created date, share setting (who / when) | evidence files, text, file names, paths inside evidence |
| per identifier: type, normalised value, number of items, first / last seen (item date), custodian names | the items themselves, snippets, any context around the identifier |

Identifier types: phone (normalised, `+CC…` where the country is known), e-mail, IBAN, card number, UPI ID,
Bitcoin / Ethereum address, IMEI, Aadhaar / Aadhaar VID, PAN, vehicle registration, device serial (phone extraction
report) and USB device serial (Windows registry), and — only when the workstation setting *index IP addresses* is
on (default off) — public IP addresses. Names of people are **not** indexed (too ambiguous); watch lists match
names inside a case instead.

### Card and Aadhaar numbers

Never stored in full — in the index, in watch-list entries, in hit history, in exports or in audit rows. The store
keeps `HMAC-SHA256(store_key, "<type>:<normalised number>")` and the last four digits. `store_key` is a random
256-bit key created with the store (`meta.hash_key`); without it the hashes cannot be tested against candidate
numbers, and hashes from different workstations are not comparable (a later server mode shares one store and
therefore one key). Tested: `test_full_numbers_never_stored` scans the raw database file for the numbers.

## 2. Opt-in per case

Setting *Share identifiers with this workstation's intelligence index* (Cross-case intelligence page):

* default **on** in the full edition for normal cases — the case is indexed at the end of every processing run
  (ingest finalise hook);
* default **off** for read-only / portable cases and in the reader edition — the examiner switches it on manually
  (works for read-only cases: nothing in the case changes; the choice is kept in the store);
* switching **off** deletes every identifier of the case from the store immediately; the case row is kept with
  `share = 0` (who / when) so the choice is remembered and the case is not re-registered by the next processing run.

For writable cases the choice is also written to `case_info.intel_share` so it travels with the case.

## 3. Matching

* **Cross-case hits** are computed live: the current case's identifiers are read from its own database and looked
  up in the store; looking up stores nothing (an unshared case can still look up). The case itself, its source case
  (for a portable copy) and other copies of the same source are never reported as "other cases".
* A hit means the same normalised identifier was extracted in both cases. It is labelled *derived* and does not
  show that it refers to the same person or that the cases are connected.
* **Access to another case's details** (item counts, dates, custodians, path, *Open*) is shown only when that case
  folder is reachable from this workstation; otherwise only its name and registration date. Other cases are never
  opened automatically — only by the examiner clicking *Open*.
* **Global search** ("where else have we seen …?") tries every plausible reading of the query (phone, card →
  hash, Aadhaar → hash, IBAN, wallet, PAN, vehicle, serial, …) for exact matches, plus substring matches (≥ 4
  characters) on non-hashed identifiers and last-4 matches for hashed ones (marked as such).

## 4. Watch lists

Shared lists (name, category, priority, source, reference, description, expiry, optional automation) with entries
of kind name / alias / phone / email / upi / wallet / vehicle / imei / iban / card / aadhaar / pan / serial / ip /
keyword / regex (+ person, note, priority, expiry). CSV import / export (`kind,value,person,note,priority,expires`;
hashed entries export masked).

Matching (at processing end for every case, on demand for one case, or for every reachable registered case):
identifier kinds compare normalised values (hash for card / Aadhaar); name / alias match person entities
(case-insensitive) or the phrase in the full-text index; keyword = full-text phrase; regex (validated, ≤ 300
characters) is applied to identifiers, item names and indexed text (first 2 MB per item; scanning stops after 60 s
and the run is marked *partial*; more than 20 distinct matched strings per entry are summarised as one hit).
Expired lists / entries are not matched.

Hits are kept as history (first / last matched, item count, first 200 item ids). If a list names a tag or a finding
folder, matched items are tagged / bookmarked through the automation module (idempotent; never for read-only
cases).

## 5. Audit

Store audit table (`/api/intel/audit`, `/api/watchlists/audit`): `intel.register`, `intel.index`, `intel.share`,
`intel.unregister`, `intel.match`, `intel.search` (query stored as SHA-256 + length, plus result counts),
`intel.settings`, `watchlist.create / update / delete / entries.add / entry.update / entry.delete / export /
match` (every hit listed). Case audit trail (hash-chained): `intel.register / index / share / unregister / match /
search` and `watchlist.match` with every hit, plus the automation's own `tag.add` / `finding.create` rows.

## 6. Limits

* Single workstation: the store is a local SQLite file. All access goes through `intel_store.connect()`; a server
  mode would replace the storage behind the same functions and add per-user case permissions in place of the
  "case folder reachable" rule.
* Identifiers are only as good as extraction (validation rules in `analyser/extract/entities.py` / `pii_in.py`).
* Phone numbers in national format without a country prefix are compared as extracted.
