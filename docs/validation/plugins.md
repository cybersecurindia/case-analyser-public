# Examiner plugins — validation notes

Feature: analyser/plugins/* (API, manifest, store, worker, host, runner), analyser/features/plugins.py (HTTP API,
ingest hook), analyser/core/schema_plugins.sql, web/src/features/plugins/* (Plugins page, Reports-page panel, item
menu "Plugin actions"). SDK: docs/plugins/README.md. Tests: tests/test_plugins.py (18 tests).

## What it does

Examiners add parsers, enrichers, report sections and actions as Python packages (plugin.json + modules), installed
globally (`<data dir>/plugins`) or into a case (`<case>/plugins`), enabled per case after reviewing the declared
permissions and the package SHA-256. Parsers run on matching items at ingest (new items) and on demand; enrichers over
the whole case; report plugins produce a section rendered to HTML / PDF / Word with a provenance annex; actions run on
the selected items.

## Method

* **Integrity / provenance.** Package SHA-256 over the sorted file list (`path\tsize\tsha256\n`, same scheme as the
  evidence manifest); recorded at install, re-verified on every listing / run (tampered packages never run), bound
  to the case at enable time (an upgraded package must be re-enabled), and written into every run row
  (`plugin_runs`), every record (`data._plugin`, locator `plugin:<id>@<version>:…`), every tag (`by_user`) and every
  audit entry (`plugins.enable / disable / settings / run / report_export / clear / install / uninstall`).
* **Isolation.** Separate *spawn* worker process per run; parent kills it on the time limit; crash / out-of-memory
  detected from the process exit; POSIX address-space limit; PEP 578 audit hook blocking network, processes, ctypes,
  links, writes outside a scratch folder, reads of case / workspace / data / evidence folders; JSON-only, size-capped
  wire protocol (the parent never unpickles plugin data); evidence bytes only through a read-only RPC stream.
* **Validation of results** (host.py): types, sizes, ranges (timestamps 1900–2100), categories, comm indexes, report
  block types; a bad result writes nothing for that item / run. Writes are buffered and committed only after a
  successful call.
* **Determinism.** Items processed in id order; stable locators; re-runs update records in place (same ids);
  `PYTHONHASHSEED=0` in the worker; report sections compared byte-for-byte in the tests.

## Tested (synthetic data only)

Install from folder and zip (same hash), upgrade, expect-hash refusal, tamper detection, zip-slip / native code /
network permission / syntax error refusals; enable requires the exact hash, permissions and code acknowledgement;
parser records with provenance, comms and searchable text; determinism of re-runs (identical rows, same ids); enricher
tags, settings override, replace-not-accumulate; report section (JSON) identical on repeat, HTML / Word / PDF files
written to exports/ and audited; action plugin on a selection (tags + records); missing permissions → PermissionDenied
and nothing written; malformed result rejected; time-out kill (2 s limit, run continues); crash isolation (`os._exit`
in one item, the next item still parsed, server healthy); network blocked; reading `case.db` blocked; writing outside
the scratch folder blocked; SQLite in the scratch folder and `ctx.open()` work; memory limit (Linux); ingest hook
parses new items of a second evidence ingest and plugin failures do not fail the ingest; reader edition gets 403 for
plugin writes / runs; clear results.

## Limits (state these if plugin output is relied on)

* **Python cannot be fully sandboxed.** Audit hooks are a guard against buggy code, not a security boundary. A
  malicious plugin could bypass them. Only trusted plugins should be installed; the product says so on every screen.
* No memory limit on Windows; best effort on macOS. No CPU limit beyond the wall-clock time limit.
* Read guards cover the case, its workspace, the data folder and evidence source roots known to the case; other
  locations on the computer are readable by plugin code (they are not evidence of this case).
* Plugins run at the end of ingest (finalise phase), sequentially, one item at a time per plugin — not in the
  parallel ingest workers. Large cases with broad `match` rules will take correspondingly long.
* Report plugins produce a separate document, not a chapter inside the main court report (the main report builder
  was not changed).
* Plugin output is the plugin author's interpretation: the product validates structure, not correctness.

## Needs real-data validation

* Throughput of parser plugins on large cases (RPC stream reads of multi-GB items; one spawn per plugin per run).
* Windows and macOS behaviour of the worker (spawn in the frozen build, audit-hook coverage, path normalisation on
  network shares, no memory limit on Windows).
* Real third-party plugin packages (encodings, nested packages, data files) and the time limits chosen.
