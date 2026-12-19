# Administration and extensibility

Setting up and extending the tool for a unit: case templates, automation, hash sets, custom artifacts and plugins; the access rules; the audit log and integrity verification; backups and data locations.

## Case templates

A **case template** is a versioned JSON data file that sets up a case for one crime type. Templates are applied in the
new-case wizard or later from **Case templates** (*More views*, *Tools*).

| Part | Becomes in the case |
|---|---|
| keyword packs (English, Hindi in Devanagari, romanised Hindi / Hinglish, a few regional-script terms) | one keyword list per pack, named `<template>: <pack>` |
| regex patterns for identifiers the entity extractors do not already produce | one keyword list per pattern |
| priority-review rules | automation rules `[<template>] <rule>` (tag or finding folder) run after processing |
| report sections | top-level finding folders (the report outline) |
| investigative checklist | checklist rows the examiner answers (status + note) |
| processing preset | merged into Case Processor's options in the new-case wizard (the examiner reviews it) |
| artifact categories / entity types to look at first, processing notes, hash-set guidance, handling note | shown on the applied template card |

**Bundled templates** (all version 1.0.0, status **starter**): cyber financial fraud (UPI / OTP / KYC, loan app,
investment / task, sextortion, "digital arrest", mule accounts), NDPS (narcotics), POCSO / CSAM (hash-set driven),
cheating / impersonation / forgery (IT Act 66C / 66D), murder / missing person (pattern of life), corruption /
disproportionate assets, terrorism / UAPA (generic indicators only), online gambling / betting, cyber-stalking /
harassment, data theft / insider.

Patterns add what the engine does not already extract: UTR / RRN references next to their label, TRON / USDT-TRC20
addresses, `.onion` addresses, Telegram / WhatsApp links, APK names, AnyDesk IDs, coordinates and map links, PGP blocks,
file-transfer sites, rupee / lakh / crore amounts and others. Identifiers the engine already extracts (UPI IDs, Aadhaar,
PAN, IFSC, IMEI, cards, crypto addresses …) are referenced by type, not re-implemented.

* **Apply** shows a preview (create / reuse per object); nothing is written until confirmed. Existing objects with
  the same name are reused, never modified, so re-applying is idempotent. Every application records the exact
  template JSON and its SHA-256 and is audited (`template.apply` …).
* **Test on this case** reports what a template's lists and rules would hit, read-only (also allowed on read-only
  cases).
* **Remove** deletes only the lists, rules and empty folders that the application created.
* **Library**: bundled templates are read-only; examiners can import, copy, edit and export templates (user templates
  in `<data_dir>/templates/`, changes logged with old and new SHA-256). Indic-script terms are stored as regular
  expressions with script-aware word boundaries, so माल ("goods") does not hit inside मालिक ("owner").

![Case template library: ten starter templates by crime type, each with its packs, terms, patterns, rules, report sections and checklist questions.](img/a-templates.jpg)

> **Limit:** templates are **starter lists** chosen from public reporting; slang is regional and changes quickly, and
> agencies must add local terms. Matching is literal or regex (no stemming or transliteration). The POCSO template
> ships no hash sets and has no nudity or age classifier; the terrorism template deliberately contains no religious,
> political or ethnic terms. Hit rates on real cases (false positives and recall), review of Hindi / regional terms by
> native speakers, and fit with each agency's charge-sheet / FSL report structure still need validation
> (`docs/validation/templates.md`). Keyword hits and rule tags are leads for review, never evidence.

## Automation rules

**Automation** (Ctrl+Shift+8) runs rules after every processing run and on demand. A rule is a **condition** - a
search, a hash-set category, a keyword list, or an entity type - and an **action** - apply a tag, create one finding per
matched item in a finding folder (at most 500 per run, skipping items already bookmarked there), or raise an alert shown
as an Overview insight. Every condition is evaluated by the search engine, so a rule matches exactly the items the
equivalent search shows. Actions are idempotent; each run is recorded and audited with the actor
`automation:<rule name>`. Item data is never modified.

New cases get three default rules (only the first enabled): *Known-bad hash hits → finding folder "Known-bad hash
matches" (key)*, *Card numbers → tag "Financial"* and *Crypto wallets → tag "Crypto"*.

![Automation: three rules with their conditions and actions, and the run history.](img/e-automation.jpg)

## Hash sets and NSRL

**Hash sets** (Ctrl+Shift+6) match items against hash libraries shared by every case on the workstation
(`<data_dir>/hashsets.db`). Import formats (auto-detected): plain lists (one MD5/SHA-1/SHA-256 per line, `#`
comments), CSV with a hash column, **NSRL RDSv3 SQLite** (`FILE` table) and legacy `NSRLFile.txt`, **Project VIC VICS
JSON** and **CAID**. Large files are streamed. Each set has a category: **known bad**, **known good**, **alert** or
**custom**.

* Matching joins on the strongest common algorithm (SHA-256, then SHA-1, then MD5). An entry matches only if every hash
  present in both the entry and the item agrees - an MD5 match whose SHA-1 disagrees is a conflict, never a hit.
  **Zero-byte items are never matched** (the empty-content hash appears in many reference sets and proves nothing).
* At the end of processing every set of category known bad, alert or known good is matched automatically; *Match
  against this case* re-runs it. A snapshot of set name, category and label is stored with each hit.
* In Analyse: the facet *hash category*, the filters *hide known good* and `hash:known_bad`; Overview insights flag
  known-bad matches; the rail shows a count dot; the report can include a hash-hits annex. For disk images, *Also hash
  listed-only system files* lets NSRL-style known-good sets filter operating-system files.

![Hash sets: a known-bad and a known-good set; the library with import details; hits in this case.](img/e-hashsets.jpg)

Hash-set management and matching are processing functions: they are refused in the reader edition.

## Custom artifacts

**Custom artifacts** (*Tools*) are examiner-defined parsers for apps the built-in parsers do not know, without a
software update. A definition (JSON) says which files it reads (file name globs, path globs, required tables and
columns, content regex, MIME type, maximum size) and what records it produces from them: **SQLite** queries, **text /
regex** lines, **JSON**, **CSV** or **XML** records, with field mappings, timestamp presets (Unix s/ms/µs/ns,
WebKit, Cocoa, .NET ticks, FILETIME, ISO text and `strptime` formats with a stated zone; values outside 1970-2100
are rejected so a wrong preset is visible) and optional communications mapping so messages appear
in Conversations and the communications graph.

* Definitions live in the **case** (travel with it, apply to it only) or in the shared **library**
  `<data_dir>/custom_artifacts/` (exported and imported as files between labs; six examples are shipped, disabled for
  ingest).
* **Live test** shows what a definition produces on a chosen item before it is saved; *Run on case* applies it;
  *Apply at ingest* runs it in later processing.
* SQL safety: exactly one `SELECT`/`WITH` statement; the database is a temporary copy opened read-only and
  immutable with `query_only`; an SQLite authorizer allows only reads, and a timeout stops long queries.
* Every produced record carries the definition id, version and SHA-256 in its data and locator
  (`custom:<id>@v<version>:…`), and every change is audited.
* Advanced: a definition can call a Python plugin (examiner-supplied code, see *Plugins*).

![Custom artifacts: a shipped example definition (Android call log) with its match rules; library and case definitions.](img/a-custom.jpg)

## Plugins and the SDK

Plugins add **parsers**, **enrichers**, **report sections** and **actions** in Python without changing the product
(plugin API 1.0, `docs/plugins/README.md`). A plugin is a folder or ZIP with `plugin.json` (id, name, version, author,
description, API version, kind, permissions, match rules, settings) and Python modules.

| Kind | Runs | Produces |
|---|---|---|
| parser | on matching items at ingest (new items) and on demand | records (artifacts), tags, notes |
| enricher | over the whole case | records / tags derived from existing data |
| report | when a report is built | a report section rendered to HTML / PDF / Word with a provenance annex |
| action | on the selected items | results recorded in the run log |

* **Permissions** are declared - `read_items`, `read_artifacts`, `write_artifacts`, `write_tags` - and shown
  before install and before enabling; enabling requires confirming the exact list and the package SHA-256. A plugin
  that asks for `network` is refused at install.
* Plugins run in a **separate process** with a time limit and, where the operating system allows it, a memory limit;
  everything they return is validated before it is written.
* Installed globally (`<data_dir>/plugins`) or into a case (`<case>/plugins`), and **enabled per case** after
  reviewing the declared permissions and the package SHA-256. Every install, enable, run and uninstall is recorded;
  results carry the plugin id, version and package hash.
* Plugins are refused in the reader edition (installing, enabling and running, including report plugins) and in
  read-only cases. Listing plugins and reading the run log remain available.

![Plugins: a parser plugin with its permissions, limits, results in this case and settings.](img/a-plugins.jpg)

> **Important:** plugins are code. Python cannot be fully sandboxed: a deliberately malicious plugin can find ways
> around the guards. **Install and enable only plugins from people you trust**, keep the package hash the product
> records, and validate what a plugin reports before relying on it in a report. Plugin throughput on large cases,
> Windows/macOS worker behaviour and real third-party packages still need validation (`docs/validation/plugins.md`).

## Access rules: editions and read-only cases

The rules described in *Editions* are enforced centrally by one ASGI middleware (`ReadOnlyGuard`) for every request,
so a page cannot bypass them:

1. read requests (GET/HEAD/OPTIONS) are always allowed;
2. in the reader edition, any path in `READER_BLOCKED` is refused;
3. for a read-only case, any change not in `READ_ONLY_ALLOWED` is refused (default-deny);
4. in the reader edition with `READER_CAN_ANNOTATE = False`, every change to a case is refused except peer-review
   writes.

| Policy switch (`analyser/edition.py`) | Shipped value | Effect |
|---|---|---|
| `READER_CAN_ANNOTATE` | `True` | reader may tag, bookmark and report in cases that are not read-only |
| `READER_CAN_EXPORT_PORTABLE` | `True` | reader may produce a portable case |
| `licence_ok()` | returns `True` | licensing hook for Case Processor (see *Licensing*) |

The Desktop applications additionally protect the local server: each launch creates a random token; the window's first
request exchanges it for an HttpOnly, SameSite=Strict cookie, and every `/api/*` request without that cookie (or the
`X-App-Token` header) is refused with 401.

## Audit log and integrity verification

### The audit log

**Audit log** (*Tools*, *More views*) lists every action on the case, newest first, with examiner, action, target, details
and time (UTC), filterable by action. Examples of recorded actions: `item.view`, `item.export`, `search`, `tag.add`,
`tag.remove`, `tag.undo`, `finding.create`, `report.create`, `export`, `court.certificate`, `integrity.check`,
`signing.sign`, `ingest.start`, `acquire.<status>`, `template.apply`, `threat.run`, `data_export.done`.

![Audit log: 331 entries; integrity checks, certificate generation, report and export entries with their SHA-256 values.](img/a-audit.jpg)

Every row is sealed into the **SHA-256 hash chain**:

```
canonical = JSON (sorted keys, no whitespace, UTF-8) of
            {"v": 1, "id", "at", "actor", "action", "target", "detail", "sealed_at", "tool_version"}
row_hash  = sha256(canonical + previous row_hash)
genesis   = sha256("case-analyser/audit-chain/v1:" + chain_id)     # chain_id: random id kept in the case
```

Sealing happens in the same transaction as the insert; rows written by other code paths are sealed by the next writer
or at the next case open (reported as "pending" until then). Opening a case verifies the chain in full up to 50,000
rows, above that from the last checkpoint plus a random sample of 2,000 earlier rows; the Integrity panel's full check
and the validation suite re-hash every row. Rows that existed before chaining was introduced were chained
retroactively at the first open with version 1.0.0; for them the chain proves only that they did not change
afterwards.

![Evidence page in Case Examiner: evidence sources with manifest SHA-256 values, recorded processing phases, Technical details… and Verify case integrity.](img/e-evidence.jpg)

### Verification functions

| Function | Where | What it checks |
|---|---|---|
| Verify case integrity | Tools, Evidence page | job that re-hashes every stored native against its SHA-256 |
| Integrity panel (quick / full) | Tools › Court readiness | schema, audit chain, sample or all natives, `manifest.json` vs packs, evidence source manifests |
| Check a chain head | Court readiness | compares an anchor printed in an earlier report or certificate with the case |
| Self-contained status / verify | Portable case page | natives stored vs not stored, missing blobs; re-hash of every blob |
| Image verification | Case Processor | full re-hash of a disk image against its stored acquisition hash |
| Download re-verification | Reports, court files | a generated file is re-hashed against its recorded SHA-256 before download |

## Backups, records and retention

Case Analyser has **no built-in backup function**. Because a case is self-contained, backing it up means copying the
whole `<name>.case` folder (with the applications closed, so the SQLite database is not being written); a portable
case is a smaller, read-only alternative for handing over selected material. After copying, open the copy and run
*Verify case integrity* and the Integrity panel's full check; compare the chain head with the original.

The draft SOP (`docs/validation/sop.md`) asks agencies to keep with each case: the case folder (or a portable copy),
reports and their SHA-256 values, the signed certificate, the audit chain head, the reference of the validation
report for the installed version, and the examiner's notes, for a retention period the agency decides. A signed
**case hash manifest** (*Digital signatures*) is a convenient anchor held outside the case.

## Data locations and settings

| Location | Content |
|---|---|
| `%LOCALAPPDATA%\CaseAnalyser\` (Windows; `~/.local/share/CaseAnalyser/` elsewhere; override `ANALYSER_DATA_DIR`) | `settings.json`, `recent.json`, logs (`processor`, `examiner`, `setup`, `update`, `launch`), WebView2 profile, workstation libraries: `hashsets.db`, `intel.db`, `threat.db`, `custom_artifacts/`, `templates/`, `hex_templates/`, `plugins/`, `signing/` (configuration and trust anchors), `carving_signatures.json`, `qa_checklist.json`, `throughput.json`, `acceleration.json` |
| `Documents\Cases` (override `ANALYSER_CASE_DIR`) | default folder for new cases |
| `<install folder>\tools\` | portable 7-Zip, Tesseract and `tessdata`, downloaded models (`tools\models`) |
| `<case>\logs\` | ingest job logs |
| `<case>\exports\` | every produced file |

Tool locations can be overridden with `ANALYSER_TESSERACT`, `ANALYSER_7Z` and `ANALYSER_UNRAR`; models with
`ANALYSER_MODELS`; GPU use with `ANALYSER_GPU=off|auto`. While the application runs, `/api/system` reports the
detected OCR engines and archive tools.
