# Known Limitations

Status: maintained with each release. The validation report repeats this list together with every corpus format
below the "Full" support level (generated from `docs/formats_coverage.json`, see `docs/FORMATS.md`).

## Scope

* The validated workflow is **logical folders** (files as handed over after seizure). Acquisition, physical
  extraction, carving of deleted data and decryption of unknown passwords are not performed.
* Disk-image support (E01/raw/VMDK/VHD/QCOW2, file systems) is **not covered** by the current validation suite and
  must be validated separately before it is relied on.
* Windows / Google Takeout artifact interpretation, picture similarity, near-duplicate grouping, prioritised review
  and translation are examination aids; their output must be verified by the examiner against the source item.

## Formats

* Formats listed in `docs/FORMATS.md` as **Partial** (printable strings only), **Detected** (identified but no
  content) or **Text+metadata** (no faithful native view) are processed with the stated limitation.
* No sample was available for: ANSI PST, DBX, NSF, EDB, OXPS, ISCII text, OOXML Strict DOCX/PPTX; real OLM / Eudora /
  Zimbra / Thunderbird .msf and real OST were tested only with synthetic or derived samples (`docs/FORMATS.md`).
* Encrypted items are reported with status `encrypted` and are not examined unless the password is supplied.

## Extraction and search

* OCR results depend on the OCR engine, its version and language data; OCR is excluded from the default validation
  run. Scanned documents without OCR are searchable only by metadata.
* Entity extraction (phone numbers, names, places) is pattern / dictionary based and can produce false positives
  and false negatives; IBAN and card numbers are checksum-validated (IBAN mod-97, Luhn).
* Keyword hits depend on the extracted text; content inside formats with limited support may not be searchable.
* Time stamps are stored in UTC; local-time display depends on the selected time zone. File-system times of loose
  files are those of the copy that was processed (the evidence handed over), not necessarily the original device.

## Integrity features

* The audit log is **tamper-evident, not tamper-proof**: a change, deletion or insertion of an audit row after it
  was sealed is detected; someone with write access to `case.db` who recomputes the whole chain after the change
  is detected only by comparing with a chain head published outside the case folder (reports, certificates,
  validation reports, `manifest.json` copies). Keep a copy of the chain head with the case papers.
* Rows that existed before chaining was introduced are chained retroactively at the first open with version 1.0.0
  (`audit_chain_started_at`); for them the chain only proves they did not change afterwards.
* A row written by a code path that does not seal immediately is sealed by the next writer or at the next case
  open; until then it is reported as "pending".
* Opening a case verifies the chain in full up to 50,000 audit rows; above that it verifies from the last
  checkpoint plus a random sample of 2,000 earlier rows. The Integrity panel's full check and the validation suite
  re-hash every row.
* The quick integrity check re-hashes a random sample of stored natives (up to 64 / 256 MiB); the full native
  verification job re-hashes every one.
* Pack-file hashes in `manifest.json` are recorded per appended segment; bytes appended after the last manifest
  update are reported as "grew since the last manifest update", not as an error.

## Section 63 certificate template

* The generated document is a **draft template**, not a certificate. It does not reproduce the statutory wording of
  the Schedule to the Bharatiya Sakshya Adhiniyam, 2023; placeholders mark where that text belongs. See
  `section63-notes.md`.
* Devanagari text in the certificate / validation-report PDFs uses the bundled Noto Sans Devanagari font; it is
  shaped (conjuncts, vowel signs) only when the optional `uharfbuzz` package is installed, as in court reports.

## Validation suite

* Baseline expected values (category counts, threads, entity sets, keyword hits) come from an earlier run of the
  tool; they detect changes but are not independent proof until reviewed by a person.
* The suite validates the installation it runs on. A source installation and a frozen (PyInstaller) build must
  each be validated; the frozen build needs `validation/` and `tools/` packaged (see docs/RELEASE.md).
* Byte identity of the case database between two runs is not achieved (timestamps, job ids); content identity is.
