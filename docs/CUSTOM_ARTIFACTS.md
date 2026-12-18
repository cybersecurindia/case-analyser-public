# Custom artifacts

Examiner-defined parsers for apps the built-in parsers do not know, in the spirit of AXIOM's custom artifacts:
no software update is needed to parse a new app's database, log or export.

* Engine: `analyser/extract/custom/` (defs, timeconv, sqlsafe, paths, engine, sandbox, library, examples, hook)
* Case storage, jobs, API: `analyser/features/custom_artifacts.py`, tables in `analyser/core/schema_custom.sql`
* UI: Case Examiner → **Tools → Custom artifacts** (`/cases/:caseId/custom-artifacts`, `web/src/features/custom/`)
* Tests: `tests/test_custom_artifacts.py`

## Where definitions live

| Scope | Location | Use |
|---|---|---|
| Case | table `custom_artifact_defs` in `case.db` | travels with the case (portable cases, archive); applies to this case only |
| Library | `<data_dir>/custom_artifacts/<id>.json` (one file per definition) | shared by every case on this computer; copy the files, or Export / Import, to share between labs |

`<data_dir>` is `%LOCALAPPDATA%\CaseAnalyser` on Windows (`ANALYSER_DATA_DIR` overrides it). Library changes are
appended to `<data_dir>/custom_artifacts/audit.jsonl`; case changes go to the case audit log. Every audit entry
names the definition id, version and SHA-256 (plus the code SHA-256 for plugins).

A definition is addressed as `<scope>:<id>`, e.g. `case:fictchat` or `library:example-android-calllog`.

### Versioning and integrity

* `sha256` is the SHA-256 of the canonical JSON of the definition's **content** (everything except bookkeeping:
  `version`, `author`, `created`, `modified`, `enabled`, `example`, `plugin_ack`, `scope`). Saving a changed
  definition increments `version`; saving without changes keeps it.
* Exports never carry `enabled`; the importing lab decides. Import recomputes every SHA-256 and reports
  `verified`, `no hash in file` or `MISMATCH` (also audited).

## Definition format (JSON)

```json
{
  "id": "android-calllog", "name": "Android call log", "version": 1, "author": "DS Kerr",
  "description": "calls table of calllog.db", "enabled": false,
  "kind": "sqlite",
  "match": {"name": ["calllog.db"], "tables": ["calls"], "columns": {"calls": ["number", "date"]}},
  "outputs": [{
    "name": "calls", "artifact_type": "custom.android.call", "category": "Contacts",
    "sql": "SELECT _id AS _rowid, number, date, duration, type FROM calls",
    "fields": [
      {"name": "number", "source": "number", "type": "text", "entity": "phone"},
      {"name": "date", "source": "date", "type": "timestamp", "preset": "unix_ms"},
      {"name": "duration_s", "source": "duration", "type": "int"},
      {"name": "type", "source": "type", "type": "int"}],
    "title": "Call {number} ({duration_s} s)", "ts_field": "date",
    "comms": {"channel": "call", "party": "number", "direction_field": "type", "outgoing": ["2"]}
  }]
}
```

### Match rules (all given rules must hold)

| Key | Kinds | Meaning |
|---|---|---|
| `name` | all | globs on the file name, case-insensitive (`*.db`, `calllog.db`) |
| `path` | all | globs on the item path (`*/com.fictchat/*`) |
| `mime` | all | globs on the detected MIME type |
| `content` | all | regex searched in the first 64 KiB (decoded as text) |
| `max_size_mb` | all | larger items are skipped (default 2048 for SQLite, 256 otherwise) |
| `tables`, `columns` | sqlite | required tables / `{table: [columns]}` |
| `keys` | json | paths that must exist (`conversations[*].messages`) |
| `root` | xml | root element name (namespaces ignored) |
| `headers` | csv | required header columns |

At least one rule is required (also for plugins), so a definition never opens every item of a case.

### Outputs (record sources)

| Kind | Source keys | Field `source` means |
|---|---|---|
| `sqlite` | `sql` (one read-only SELECT), `timeout` (s, default 30) | column name (case-insensitive) or `#n` |
| `regex` | `pattern` (named groups), `mode` `line` \| `multiline`, `flags` (`imsx`), `encoding` | group name |
| `json` | `records` path, `jsonl` | path relative to the record; `^.key` = key of the enclosing object |
| `csv` | `delimiter` (empty = detect, `\t` = TSV), `header`, `skip_rows`, `encoding` | header name, `#n` or `colN` |
| `xml` | `xpath` (ElementTree subset: `./sms`, `.//msg[@type='1']`) | `@attr`, `child`, `child/@attr`, `.` |
| `python` | `code` (module source) | key of the yielded dict |

JSON paths: `$`, `a.b`, `a[*]`, `a[0]`, `a[-1]`, `*` (all values), `["key.with.dots"]`.

Fields: `name`, `source`, `type` = `text` · `int` · `float` · `bool` · `timestamp` · `hex`; optional `label`,
`entity` (`auto` = run the entity extractor on the value, or a fixed type such as `phone`, `email`, `upi`).
Without any fields every column / group / key is kept as-is (useful for a first live test; the editor can turn the
result into a field list).

Other output keys: `artifact_type` (your own name, e.g. `custom.fictchat.message`; built-in types are refused),
`category` (one of the case categories, default *Data File*), `title` (template with `{field}`), `ts_field` (the
timestamp field that places the record on the timeline), `max_records` (default 200 000), `comms`.

### Timestamp presets

| Preset | Raw value |
|---|---|
| `unix_s` / `unix_ms` / `unix_us` / `unix_ns` | since 1970-01-01 UTC |
| `webkit_us` | microseconds since 1601-01-01 UTC (Chrome, WebKit, Electron apps) |
| `cocoa_s` / `cocoa_ns` | seconds / nanoseconds since 2001-01-01 UTC (Apple Core Data, iOS sms.db) |
| `dotnet_ticks` | 100 ns ticks since 0001-01-01 (taken as UTC) |
| `filetime` | Windows FILETIME, 100 ns since 1601-01-01 UTC |
| `iso` | ISO-8601 text; an offset in the value wins, otherwise the field's `tz` (default UTC) is applied |
| `format` | `strptime` format in `format`, timezone as for `iso` |
| `auto` | number unit by magnitude, else ISO |

**Timezone note.** Numeric epochs are UTC by definition. Text times without an offset are ambiguous: set `tz`
(`UTC`, `+05:30`, `IST`) to the zone of the device that wrote them. The basis used is stored with every record
(`data._ts_basis`) and the raw value in `data._raw`. Values outside 1970–2100 are rejected as *out of range* so a
wrong preset is visible in the live test instead of producing a plausible-looking wrong date.

### Communications

`comms` turns records into sender → recipient links (Communications, Connections, entity graph):

* `party` + `direction_field` + `outgoing` values: the other side is the device owner, shown as `(device owner)`
  (call logs, SMS, single-device app databases), or
* `sender` + `recipient` fields.

`text` and `chat` name the message text and thread fields; `channel` is `sms`, `chat`, `call`, `email` or `other`.
With `"conversation": true` (sms / chat only) the records are stored as `chat.message` artifacts so they open in the
**Conversations** view; the definition's own type is kept in `data.custom_type`. All other outputs keep their own
artifact type and appear on the Artifacts page under that name.

## Running definitions

* **At ingest**: definitions with *Apply at ingest* switched on (case and library) run during ingest finalise
  after the built-in parsers, on every item they have not scanned before (table `custom_artifact_scans`), so adding
  evidence never duplicates results. `analyse()` also has a worker-side hook that applies a definitions bundle
  exported to `ANALYSER_CUSTOM_ARTIFACTS` (`export_active_bundle()`); artifacts produced there are adopted at
  finalise.
* **Run on case** (`POST /api/cases/{c}/custom-artifacts/run {definition_ids}`): a background job that reads the
  matching items from the case store (no re-ingest) and **replaces** the definition's previous results. Records
  produced again (same item + output + row / line / record) are updated in place and keep their artifact ids, so
  findings stay valid; records no longer produced are deleted, except bookmarked ones, which are kept with a
  `[superseded]` title and `data._custom.superseded = true`. Search index, comms and entity hits are refreshed;
  the timeline reads artifacts directly.
* **Clear results** removes everything a definition produced in the case.

Every artifact records its provenance:

* `data._custom` = `{definition_id, definition_name, version, sha256, kind, scope, output, artifact_type}`;
* locator `custom:<id>@v<version>:<output>:<row=n;rowid=…|line=n|record=n|element=n>`;
* table `custom_artifact_out` links artifact → definition key, version and SHA-256;
* run history (`custom_artifact_runs`) and the audit log name the version and SHA-256 used.

Original data is never modified: SQLite input is always copied to a private temporary file, text formats are
only read, and nothing is written next to the evidence.

## Live test

The editor's **Live test** runs the definition *as edited* (unsaved changes included) on

* an item of the case — candidates are items passing the name / path / type rules, those whose first 64 KiB also
  satisfy the content rule (or the SQLite header) listed first; search by name to test any item; or
* an **uploaded sample file** that is parsed in a temporary folder and deleted — it is never added to the case.
  The test is audited with the sample's name, size and SHA-256.

It shows match reasons, every output's records (first 200) with field types, converted UTC times (hover for the
conversion basis), communications, locators, per-row errors and the exact artifact JSON that would be stored.

## SQL safety

1. Static check: exactly one statement starting with `SELECT` / `WITH`; `ATTACH`, `DETACH`, `PRAGMA`, `INSERT`,
   `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `load_extension` are refused outside strings and comments.
2. The database is a temporary copy opened `mode=ro&immutable=1` with `PRAGMA query_only=1`.
3. An SQLite authorizer allows only reads and functions (no `load_extension`, `readfile`, `writefile`), and a
   progress handler stops the query at its timeout.

## Python plugins (advanced — runs examiner-supplied code)

```python
def match(info):          # {"name", "vpath", "size", "mime", "category", "head": first 4 KiB}
    return info["name"].endswith(".fict")

def parse(stream, info):  # read-only binary stream of a copy of the item
    for n, line in enumerate(stream.read().decode().splitlines(), 1):
        yield {"line": n, "text": line, "_ts": 1709633702, "_locator": f"line={n}"}
```

**Risk.** A plugin is ordinary Python with the permissions of the user running Case Analyser: it can read and
write files, use the network and run programs. Only enable code you have reviewed or that comes from a trusted
source. Safeguards:

* plugins are **disabled by default**; saving or importing one never enables it;
* enabling requires the explicit confirmation text and is audited with the plugin's code SHA-256; any change to the
  code disables it again;
* a live test of a plugin also needs a confirmation and is audited;
* runs happen in a separate worker process with a per-item timeout (killed on timeout), never in the server process;
* a plugin that is not enabled for exactly its current code is skipped by runs and ingest.

## Shipped examples (library, disabled for ingest)

| Id | Kind | Parses |
|---|---|---|
| `example-signal-desktop` | sqlite | Signal Desktop `db.sqlite` (decrypted copy; schema subset) → conversation messages + contacts |
| `example-sms-backup-restore-xml` | xml | "SMS Backup & Restore" `<smses><sms …/>` → SMS conversations |
| `example-android-calllog` | sqlite | Android `calllog.db` / `contacts2.db` `calls` → calls with direction |
| `example-callerid-contacts` | sqlite | generic caller-ID / spam-lookup cache (Truecaller-like) → contacts |
| `example-upi-sms` | regex | UPI debit / credit SMS (Indian bank templates): amount, account, VPA, UPI ref |
| `example-generic-app-log` | regex | `timestamp LEVEL [component] message` application logs |

They are starting points: app schemas change between versions. Verify each against your data with the live test
before relying on it. They are seeded once; an example you delete is not re-created.

## API

```
GET    /api/custom-artifacts/meta | /library | /library/audit
GET    /api/cases/{c}/custom-artifacts                         case + library definitions with result stats, runs
POST   /api/cases/{c}/custom-artifacts/validate                {definition} -> {definition, errors, warnings}
POST   /api/cases/{c}/custom-artifacts                         {definition, scope}
POST   /api/cases/{c}/custom-artifacts/{scope}/{id}/enable     {enabled, ack}
DELETE /api/cases/{c}/custom-artifacts/{scope}/{id}
POST   /api/cases/{c}/custom-artifacts/{scope}/{id}/clear
POST   /api/cases/{c}/custom-artifacts/candidates              {definition, q}
POST   /api/cases/{c}/custom-artifacts/test                    {definition, item_id, confirm_plugin}
POST   /api/cases/{c}/custom-artifacts/test-upload             multipart: definition, file, confirm_plugin
POST   /api/cases/{c}/custom-artifacts/run                     {definition_ids} -> {job_id}
GET    /api/cases/{c}/custom-artifacts/export?ids=             export bundle
POST   /api/cases/{c}/custom-artifacts/export-to               {ids, dst} (desktop Save dialog)
POST   /api/cases/{c}/custom-artifacts/import                  {text, scope, overwrite}
```

Validation errors are returned as HTTP 422 `{detail: {message, errors: [{path, message}]}}`, with JSON paths such
as `outputs[0].fields[2].preset` that the editor highlights.
