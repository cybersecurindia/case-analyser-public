# Case Analyser plugin SDK (plugin API 1.0)

Plugins let an examiner add **parsers**, **enrichers**, **report sections** and **actions** in Python without
changing the product — like EnScript, X-Ways X-Tensions or Physical Analyzer Python scripts.

> **Plugins are code.** A plugin runs with the permissions it declares, in a separate process with a time limit,
> a memory limit (where the operating system allows it) and no network access, and everything it returns is
> validated before it is written. But Python cannot be fully sandboxed: a deliberately malicious plugin can find
> ways around the guards. **Install and enable only plugins from people you trust**, keep the package hash that
> the product records, and validate what a plugin reports before you rely on it in a report.

Contents: [Quick start](#quick-start) · [Package format](#package-format) · [plugin.json](#pluginjson) ·
[Kinds and entry points](#kinds-and-entry-points) · [API reference](#api-reference) · [Permissions](#permissions) ·
[Isolation and limits](#isolation-and-limits) · [Results, provenance and re-runs](#results-provenance-and-re-runs) ·
[Installing, enabling, running](#installing-enabling-running) · [Editions](#editions) · [Versioning](#versioning) ·
[Examples](#examples) · [HTTP API](#http-api)

## Quick start

```
my-plugin/
  plugin.json
  plugin.py
```

```json
{
  "id": "acme-notes-parser", "name": "ACME Notes", "version": "1.0.0", "author": "Your name / unit",
  "description": "Parses ACME Notes export files.", "api_version": "1.0", "kind": "parser",
  "permissions": ["read_items", "write_artifacts"],
  "match": {"ext": ["acmenotes"]}
}
```

```python
from analyser.plugins import api

def parse(item, stream, ctx):
    r = api.Result()
    for n, line in enumerate(stream.read().decode("utf-8", "replace").splitlines(), 1):
        r.add_artifact(api.artifact("acme.note", line[:120], {"text": line}, locator=f"line={n}"))
    return r
```

Zip the folder (or keep it as a folder), then **Tools › Plugins › Install plugin…**, review the permissions and the
SHA-256, install, and **Enable for this case…**. Parser plugins then run on matching items at every ingest and
when you press **Run now**.

## Package format

A plugin package is a folder, or a `.zip` of it, with `plugin.json` at its root (a `.zip` may also contain exactly
one top-level folder holding `plugin.json`). It contains the Python module(s) of the plugin and optional data files
(JSON, CSV, text, images …).

Refused at install time: native code and scripts (`.so .pyd .dll .dylib .exe .bat .cmd .ps1 .sh .js .jar …`),
compiled bytecode (`.pyc`), links, absolute or `..` paths in a `.zip`, more than 500 files, files over 20 MB, more
than 50 MB in total, Python files with syntax errors, an invalid `plugin.json`, a plugin asking for network access.
`__pycache__` folders are ignored.

**Package SHA-256** — computed over the sorted lines `"<relative path>\t<size>\t<sha256>\n"` of every file
(forward slashes; the install record `.install.json` and `__pycache__` excluded). The same files give the same hash
whether installed from a folder or a `.zip`, and the value can be recomputed with any SHA-256 tool. It is recorded at
install, re-checked **every time the plugin is listed or run** (a package whose files changed after installation is
reported *Tampered* and does not run), bound to the case when the plugin is enabled, and written to every run record
and audit entry.

Install locations: `<data dir>/plugins/<id>/` (**global**: every case on this computer, enabled per case) or
`<case folder>/plugins/<id>/` (**case**: travels with the case). Global installs / removals are logged in
`<data dir>/plugins/audit.jsonl`; case installs in the case audit trail.

## plugin.json

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | 2–64 chars: lower-case letters, digits, `. _ -`. Also the install folder name. |
| `name` | yes | Display name (≤ 100 chars). |
| `version` | yes | `1.0`, `1.2.3`, `2.0.0-beta.1` … |
| `author` | yes | Who is responsible for the code. |
| `description` | | What it does (shown before install / enable). |
| `api_version` | yes | Plugin API version written for, e.g. `"1.0"` (see [Versioning](#versioning)). |
| `kind` | yes | `parser` \| `enricher` \| `report` \| `action`. |
| `entry` | | Module name, default `plugin` (file `plugin.py`). |
| `permissions` | yes | List (or `{name: true}` object) of `read_items`, `read_artifacts`, `write_artifacts`, `write_tags`. `network` must be absent or false — always. |
| `match` | parser | Which items the parser sees: `ext` (list, no dot), `mime` (glob patterns), `name` (glob on the file name, case-insensitive), `path` (glob on the display path `/folder/file`, `!/` separates container members), `magic` (list of `"hex"` strings or `{"offset": n, "hex": "…"}` / `{"offset": n, "text": "…"}`), `max_size_mb` (default 256). Every group given must match; any value inside a group may match. |
| `settings` | | Object of simple defaults (text, number, true/false). The examiner can override them per case; the values used are recorded with each run. |
| `limits` | | `timeout_s` (defaults: parser 60 per item, enricher 600, report / action 300; caps 600 / 3600 / 1800) and `memory_mb` (default 1024, cap 4096). |
| `run_on_ingest` | | Parsers and enrichers: run automatically at the end of every ingest (default true). |
| `label` | | Actions: menu label. |

## Kinds and entry points

| Kind | Function | Called | Returns |
|---|---|---|---|
| `parser` | `parse(item, stream, ctx)` | once per matching item — at ingest for items it has not seen, and on **Run now** for all matching items | `api.Result` or `None` |
| (optional) | `match(item) -> bool` | before `parse`, to refine `plugin.json` `match` | |
| `enricher` | `enrich(ctx)` | once per run over the whole case (after ingest; **Run now**) | `None` or a small JSON dict (summary, kept in the run log) |
| `report` | `report(ctx)` | Reports page / Plugins page **Generate** | `api.section(...)` |
| `action` | `action(ctx, item_ids)` | right-click items › **Plugin actions** | `None` or `api.action_result(message, section=None)` |

`item` (and every item returned by `ctx.items()` / `ctx.item()`) is a dict:
`id, name, path, ext, size, mime, category, md5, sha1, sha256, ctime, mtime, atime, doc_time` (epoch seconds UTC or
`None`), `status, evidence_id, parent_id, is_dir`.

`stream` is a read-only, seekable binary file object over the item's content (`read`, `seek`, `tell`, `readinto`,
iteration). It is the **only** way to an item's bytes — no path to the case store is ever handed to a plugin. For
libraries that need a real file (e.g. `sqlite3`), copy it first: `path = api.copy_to_temp(stream, ctx, item["name"])`.

## API reference

`from analyser.plugins import api` — the only product module a plugin should import.

### Constructors

| Function | Description |
|---|---|
| `api.artifact(type, title, data=None, ts=None, locator=None, category=None)` | One parsed record. `type`: dotted lower-case (`myapp.event`); built-in types (`chat.message`, `contact`, `web.visit`, `location.point`, `log.event` … — see `analyser/core/categories.py`) make records appear in the matching built-in views. `ts`: epoch seconds, a `datetime` (naive = UTC) or ISO-8601 text. `locator`: where in the source (`line=12`, `table=msgs;rowid=4`) — make it unique and stable per item. `category`: for unknown types (default `Data File`; must be a product category). `data` values: JSON types; bytes become hex, datetimes ISO text. |
| `api.Result()` | Container returned by parsers: `.add_artifact(a) -> index`, `.add_comm(index, channel, sender, recipient, ts=None)`, `.add_comms_fanout(index, channel, sender, recipients, ts=None, chat=None)` (groups > 10 collapse to `group:<chat>`, like built-in parsers), `.add_text(text, locator=None, title=None)`. |
| `api.comm(...)`, `api.text(...)` | Plain-dict forms of the above. |
| `api.epoch(value)` | Epoch seconds from number / datetime / ISO text, else `None`. |
| `api.section(title, blocks, summary=None)` | A report section. Blocks: `api.p(text, style)`, `api.subhead(text)`, `api.heading(text)`, `api.note(text, tone="info"\|"warn")`, `api.kv(rows)`, `api.stats(items)`, `api.bullet_list(items)`, `api.table(columns, rows, empty=...)` (columns: labels or `{"label", "mono", "align": "right"}`). |
| `api.action_result(message, section=None)` | What an action returns. |
| `api.copy_to_temp(stream, ctx, name)` | Copy a stream into `ctx.temp_dir`; returns the path. |
| `api.PluginError`, `api.PermissionDenied` | Raised by the API on misuse / a missing permission. |
| `api.API_VERSION`, `api.KINDS`, `api.PERMISSIONS`, `api.LIMITS` | Constants. |

### Context (`ctx`)

| Member | Permission | Description |
|---|---|---|
| `ctx.plugin` | | `{"id", "version", "sha256", "kind"}` |
| `ctx.params` | | settings: `plugin.json` defaults merged with the case's overrides |
| `ctx.case` | | `{"name", "case_number", "timezone"}` (no paths) |
| `ctx.temp_dir` | | private scratch folder, deleted after the run — the only place a plugin may write |
| `ctx.log(message)` | | a line in the run log (≤ 500 lines kept) |
| `ctx.progress(done, total=None, message=None)` | | progress for job display |
| `ctx.items(category=None, ext=None, mime=None, name_like=None, ids=None, limit=None)` | `read_items` | iterator of item dicts in id order (`name_like` uses SQL `LIKE`) |
| `ctx.item(item_id)` | `read_items` | one item dict or `None` |
| `ctx.open(item_id)` | `read_items` | read-only seekable stream over the item's content |
| `ctx.artifacts(type=None, item_id=None, limit=None)` | `read_artifacts` | iterator of `{id, item_id, type, category, ts, title, data, locator}` |
| `ctx.comms(channel=None, limit=None)` | `read_artifacts` | iterator of `{id, item_id, artifact_id, channel, sender, recipient, ts}` |
| `ctx.add_artifact(item_id, api.artifact(...))` | `write_artifacts` | add a record to an item (enrichers / actions) |
| `ctx.add_tag(item_id, tag_name, note=None)` | `write_tags` | tag an item |

### Limits applied to results

Per call: ≤ 100,000 artifacts, ≤ 200,000 comms, ≤ 1,000 text blocks (≤ 2,000,000 characters each); per artifact
≤ 256 KB of JSON, title ≤ 300, locator ≤ 500, type ≤ 64 characters; timestamps must lie in 1900–2100; tags ≤ 100
characters, ≤ 200,000 per run; report sections ≤ 2,000 blocks and ≤ 20,000 table rows. A result that breaks a rule is
rejected as a whole for that item / run (nothing of it is written) and the reason is shown in the run log.

## Permissions

| Permission | Allows |
|---|---|
| `read_items` | `ctx.items`, `ctx.item`, `ctx.open` (parsers also need it for their `stream`) |
| `read_artifacts` | `ctx.artifacts`, `ctx.comms` |
| `write_artifacts` | returning records from `parse()`, `ctx.add_artifact` |
| `write_tags` | `ctx.add_tag` |
| `network` | **never** — a plugin that asks for it is refused at install |

Parser plugins must declare `read_items` and `write_artifacts`. Permissions are shown before install and before
enabling; enabling requires confirming the exact list and the package SHA-256. A call without its permission raises
`api.PermissionDenied` in the plugin **and** is refused again by the product (the check is done on both sides).

## Isolation and limits

Each run starts a worker process (Python `multiprocessing`, *spawn*). Before any plugin code is imported the worker:

* drops the parent's environment variables and points `TEMP` / `HOME` at the run's scratch folder;
* sets an address-space limit of `limits.memory_mb` (POSIX: Linux; best effort on macOS; **no memory limit on
  Windows**) and disables core dumps;
* installs a PEP 578 audit hook that refuses: socket creation / connection / name look-ups and the standard-library
  network clients; starting or signalling processes (`subprocess`, `os.system`, `exec*`, `spawn*`, `fork`); `ctypes`;
  creating links; writing, renaming, deleting or changing files anywhere except `ctx.temp_dir`; reading files or
  listing folders under the case folder, its workspace, the application data folder and the evidence source
  folders (the plugin's own package folder excepted); opening SQLite databases outside `ctx.temp_dir`.
* hashes strings deterministically (`PYTHONHASHSEED=0`).

The parent never unpickles data from the worker: every message is size-capped JSON. The parent enforces the time
limit (the worker is killed when it is exceeded), detects crashes (including the memory limit), validates every
result and writes nothing for a failed call. Parser plugins continue with the next item after a time-out or a crash
(a fresh worker is started); a run stops after 25 consecutive failures. **A plugin failure never fails an ingest.**

**What this does not guarantee.** Audit hooks are not a security boundary: CPython documents that they can be
bypassed, and pure-Python code that is malicious from the start can find ways around them. The guards protect the
case and the ingest from *buggy* plugins; protection from *malicious* plugins rests on installing only trusted code
(shown permissions, recorded and re-verified package hash, audit trail). There is no memory limit on Windows and no
CPU-time limit other than the wall-clock time limit.

## Results, provenance and re-runs

* Every record a plugin writes carries `data._plugin = {key, id, name, version, sha256, run_id}` and the locator
  `plugin:<id>@<version>:<your locator>`; table `plugin_out` links record → plugin. Text added with `add_text()` is
  stored as a searchable `plugin.text` record of the item (the item's own extracted text is never replaced).
* Tags added by plugins are recorded with `by_user = plugin:<id>@<version>` and listed in `plugin_tags`.
* **Re-runs are deterministic and replace earlier results**: a manual run of a parser / enricher updates records with
  the same (item, locator) in place (record ids — and therefore bookmarks — stay valid), adds new ones and removes
  those not produced again; bookmarked records that disappear are kept and marked `[superseded]`. Enrichers also
  remove their own tags that were not produced again (tags an examiner added are never touched). Ingest runs of
  parsers only process items the plugin has not seen. Items whose parse failed keep their earlier records. Action
  results are additive. **Clear results** removes everything a plugin wrote.
* Every run (ingest, manual, report, action) is a row in `plugin_runs` (counts, status, settings, limits applied,
  error sample with tracebacks, the plugin's log lines) and an audit entry `plugins.run` with plugin id, version and
  package SHA-256. Report files are audited as `plugins.report_export` with their own SHA-256.
* Same package + same settings + same case content → same records, same report section (items are processed in id
  order; write plugins that do not depend on dictionary / set ordering of unhashable data, the clock or randomness).

## Installing, enabling, running

**Tools › Plugins** (also in *More views*):

1. **Install plugin…** — choose a `.zip` (or, on the desktop, a folder) and *All cases on this computer* or *This
   case only*. The package is checked and its manifest, permissions, files and SHA-256 are shown **before** anything
   is installed (nothing runs during installation). Confirm to install; the install is refused if the package changed
   between the preview and the install.
2. **Enable for this case…** — shows the permissions and SHA-256 again; tick the acknowledgement. The case records who
   enabled which package hash. If the package is later upgraded or reinstalled, it shows *Changed — re-enable* and does
   not run until you enable it again.
3. **Run now** (parsers, enrichers), **Generate** (report plugins — also on the Reports page under *Plugin report
   sections*, as a separate document with a provenance annex), right-click items › **Plugin actions** (actions).
4. **Run log** per plugin: status, counts, settings, error sample, tracebacks, `ctx.log` lines.

Settings can be changed per case on the plugin's page (recorded in the audit trail and with each run).

## Editions

Installing, enabling and running plugins is **processing**: available in Case Processor only. The free Case Examiner
(reader edition) refuses every plugin write / run request — **including report and action plugins** (decided
conservatively: a report plugin is still third-party code running against the case). It can list installed plugins
and read the run log. Read-only (portable) cases refuse plugin runs in every edition.

## Versioning

`api.API_VERSION` is `MAJOR.MINOR` (currently `1.0`). A plugin declaring `api_version` `X.Y` loads when `X` equals the
product's major version and `Y` is not newer than the product's minor version. Within a major version the API only
grows (new helpers, new optional fields); nothing documented here is removed or changes meaning. A breaking change
increments the major version, and plugins written for the old one are refused with a clear message.

## Examples

`docs/plugins/examples/` (synthetic data only):

| Folder | Kind | What it shows |
|---|---|---|
| `applog-parser` | parser | Parses the JSON log of the fictional "FictChat" app (JSON Lines or a JSON array): `chat.message` records with communication edges, login events, extracted text; uses a setting and `match()`. |
| `name-tagger` | enricher | Tags items whose names match a regular expression (settings `pattern`, `tag`); logs and returns a summary. |
| `top-senders` | report | A "Top senders" section from the communication index (counts per sender, channels, distinct recipients). |

## HTTP API

See the docstring of `analyser/features/plugins.py` for the full list. Main routes: `GET /api/plugins`,
`POST /api/plugins/inspect` / `inspect-upload` / `install` / `upload`, `DELETE /api/plugins/{id}`,
`GET /api/cases/{c}/plugins`, `POST /api/cases/{c}/plugins/{scope}/{id}/enable` (`ack_sha256`, `ack_permissions`,
`ack_code`), `…/settings`, `…/clear`, `POST /api/cases/{c}/plugins/run`, `…/{scope}/{id}/report`,
`…/{scope}/{id}/action`, `GET /api/cases/{c}/plugins/runs`.
