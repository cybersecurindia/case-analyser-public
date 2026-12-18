# Validation Plan

Status: DRAFT for review by the validating examiner and the approving officer. Version of the plan: 1 (tool 1.0.0).

## 1. Purpose and principles

This plan defines how Case Analyser is tested before it is used for casework, so that the results can be relied
on, reproduced by another person and explained in court. It follows the structure used in commonly applied digital
forensic tool-validation practice (for example the NIST Computer Forensics Tool Testing methodology, SWGDE
recommendations for validation testing, and the method-validation expectations of ISO/IEC 17025 clause 7.2.2 as
applied by forensic regulators):

1. define the **requirements** the tool must meet for the intended use;
2. define **test cases** that exercise each requirement on data whose correct result is known (**ground truth**);
3. state the **expected result** and the **acceptance criterion** before running the test;
4. run the tests, record **actual results**, the **environment** and the **tool version**;
5. show **repeatability** (same input, same result);
6. record **known limitations** and the conclusion, which a competent person reviews and **signs off**.

Nothing in this plan or in the validation report is an accreditation or a certification. Conformance with any of
the frameworks named above has not been assessed; they are named only to explain the structure.

## 2. Intended use and scope

In scope (tested by the automated suite):

* processing of logical folders handed over after seizure: hashing of every file, expansion of archives, mail
  stores, e-mails and embedded objects with hashing of every member;
* identification of file types / categories, text and metadata extraction for the formats in `docs/FORMATS.md`;
* e-mail parsing and conversation threading; entity extraction (IBAN, payment cards, crypto addresses, phone
  numbers); keyword search;
* reporting of items that could not be processed (encrypted, corrupt, unsupported) instead of skipping them;
* integrity: the self-contained case (content store), the evidence source manifests, the tamper-evident audit log.

Not in scope of this version of the suite (must be validated separately before such use, see
`known-limitations.md`): disk-image parsing (E01/raw/VMDK/VHD/QCOW2, file systems, deleted files, volume shadow
copies), OCR accuracy, Windows/Google Takeout artifact interpretation, picture similarity, near-duplicate grouping,
prioritised review models, translation of any result into a legal conclusion.

## 3. Requirements

| ID | Requirement | Suite / test cases |
|---|---|---|
| R1 | Every file in the evidence source is recorded (nothing silently skipped). | DS-01 |
| R2 | The SHA-256 / MD5 / size recorded for every file and every extracted member equals an independent calculation. | DS-02, DS-03 |
| R3 | Financial identifiers present in the data are extracted. | DS-04.* |
| R4 | E-mails are parsed and counted correctly; conversations are grouped consistently. | DS-05, DS-06 |
| R5 | Items are classified consistently (category counts). | DS-07 |
| R6 | Items that cannot be processed are reported with a status (encrypted / corrupt), never skipped. | DS-08 |
| R7 | Keyword search finds the expected items for a fixed term list. | DS-09 |
| R8 | Each format in the corpus reaches at least its recorded support level. | FC-001 … |
| R9 | Processing the same input twice gives the same content results. | DT-01 … DT-10 |
| R10 | The case is self-verifying: audit log chain, stored natives, evidence manifests; tampering is detected. | IN-01 … IN-04 |

## 4. Ground truth and data sets

| Data set | What it is | Source of expected values |
|---|---|---|
| Demo data set | Fictional "Operation Silver Harbour" seizure (`python -m analyser demo-data`, fixed seed; 251 files, 4 evidence folders, nested zip/7z/tar/gz, mbox/eml/PST, scans, traps: unknown-password 7z, corrupt zip, extension mismatch). | **independent**: `demo/verify_demo_data.py` walks the data with the Python standard library and third-party readers (no Case Analyser code) and computes file and member hashes, e-mail counts, IBANs and card numbers with its own regular expressions; **planted**: identifiers written by the generator (`demo/story.py`); **baseline**: `validation/datasets/demo/ground_truth.json` (category counts, thread count, entity sets, keyword hits) - an earlier run of the tool, which becomes ground truth only after a person has reviewed it (fields `reviewed_by`, `reviewed_at`). |
| Format corpus | `tests/corpus`: 211 real-world and synthetic files, provenance and licences in `tests/corpus/manifest.json`. | **corpus-expected**: `tests/corpus/expected.json` (minimum support level per file). |
| Custom data set | Any folder with a ground-truth JSON (see `validation/README.md`); used by the fast automated test. | as supplied |

Important: some archives in the demo data set (7z with AES, zip timestamps) are not byte-identical between two
generations; the suite therefore computes the independent file and member hashes on the data set it actually
processes. Baseline values that depend on content (counts, entities, keyword hits) are stable across generations.

## 5. Acceptance criteria

* Every test case with result **PASS**; **INFO** cases are reported but are not criteria; **SKIP** must be justified
  (e.g. OCR-dependent corpus file when OCR is off).
* Any **FAIL** blocks the release for the affected function until explained and either fixed or recorded as a
  known limitation by the approving officer.
* Baseline comparisons (source `baseline`) detect *changes*; a change is acceptable only after a person has
  established that the new value is correct and updated the baseline (`tools/validate.py --update-baseline`,
  then review).

## 6. Repeatability and reproducibility

* Repeatability (same machine): suite DT processes the same source twice with different worker counts and compares
  items, stored content, extracted text, entities, e-mails, threads, evidence manifests and keyword hits.
* Byte identity of `case.db` and content-store packs is reported for information only: they contain processing
  timestamps and store content in completion order, so byte identity is not expected and not claimed.
* Reproducibility (another machine / person): run `python tools/validate.py` on the target installation; the report
  records OS, Python, SQLite, every installed library with the SHA-256 of its RECORD file, the OCR engine and the
  tool version with its git commit. OCR is off by default so results do not depend on the installed OCR engine.

## 7. Procedure

1. Install the release to be validated (docs/RELEASE.md) on a reference machine; record the installer SHA-256.
2. Run `python tools/validate.py --examiner "<name>"` (or Tools › Court readiness › Validation in the Examiner).
3. Review every FAIL / SKIP / INFO and the known limitations; compare with the previous validation report.
4. Sign the sign-off section of the PDF report; file the PDF, the JSON and their SHA-256 with the release records.

## 8. Re-validation triggers

A new validation report is required for every release (any change of `__version__`), after updating Python
libraries or bundled tools (Tesseract, 7-Zip), on a new operating-system version, and whenever a FAIL is fixed.

## 9. Records

Keep: the validation report (PDF + JSON), the reviewed ground-truth file, the installer SHA-256 (`SHA256SUMS.txt`),
the release tag, and the signed sign-off. The JSON contains the complete run log.
