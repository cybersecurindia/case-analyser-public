# Mobile extractions added directly as evidence

Code: `analyser/ingest/file_evidence.py` (probe, registration, acquisition hashes), `analyser/ingest/job.py`
(`Ingestor._scan_file`), `analyser/core/schema_file_evidence.sql` (`evidence_source`), routes
`POST /api/process/mobile-probe`, `GET /api/cases/{c}/evidence/{id}/source`; UI
`web/src/process/wizard/{SourcesStep,MobileSource}.tsx`, `web/src/process/dashboard/EvidenceTab.tsx`.
Tests: `tests/test_mobile_evidence_entry.py`, `tests/ui/mobile_evidence.spec.js` (+ `tests/ui/mobile_evidence_seed.py`).

## What it does

* A single file (UFDR, CLBX, UFD/UFDX descriptor, ADB backup, Oxygen backup when its importer recognises it,
  file-system ZIP/TAR, or any other file) can be evidence. `source_root` is the file; the scan adds it (and, for a
  descriptor, the files it names inside its folder) as top-level items; the existing container code expands them.
* iTunes / Finder and Huawei / Honor backup folders (or their `Manifest.plist` / `info.xml`) are added as folders and
  flagged as mobile backups.
* The probe detects the kind by content (`analyser/extract/sniff.py`), reads device / extraction metadata that is
  cheap to read, and checks encryption passwords (ADB master-key checksum, iTunes keybag unwrap, ZIP member read).
* Acquisition hashes = the MD5 / SHA-1 / SHA-256 the processing computes for each top-level file, copied into
  `evidence_source.files`; the court integrity check re-compares them with the item table.

## Method / determinism

Same input -> same items, same manifest hash (tested: re-process and resume give identical counts and manifest).
The probe never writes; adding is audited (`evidence.add` with kind, container, device, files; passwords masked).

## Limits

* Device fields in the probe are best effort (first 4 MiB of a UFDR `report.xml`; UFD/UFDX values as written;
  platform markers of a ZIP/TAR, TAR listing stops after ~4 s). Processing produces the authoritative device record.
* `.xry`, `.xrycase`, `.bec`, `.mfdb` and other vendor formats are refused with export guidance
  (`analyser/ingest/logical/vendor_guide.py` when present); nothing is parsed.
* iTunes password checks on real iOS 10.2+ backups run PBKDF2 with ~10 million rounds: **Check** can take several
  seconds.
* Re-running a job of evidence that already finished processing fails in `purge_previous` with a foreign-key error
  for folders and single files alike (pre-existing; a real interrupted job is fine). Use Re-process instead.

## Needs real-data validation

All inputs are synthetic. Validate with real UFED (UFDR, CLBX, UFD + ZIP, UFDX collections), iTunes encrypted
backups, ADB backups and GrayKey / Elcomsoft ZIP/TAR outputs: probe fields, password checks, sibling resolution
(Windows paths, case differences) and the acquisition hashes against the hashes the tool recorded.
