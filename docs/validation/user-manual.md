# User Manual — outline

Status: OUTLINE. Sections marked *(to write)* need screenshots and agency-specific wording. Existing detail:
`README.md`, `docs/DESKTOP.md`, `docs/FEATURES_B1.md`, `docs/FORMATS.md`, `docs/IMAGES.md`, `demo/DEMO_SCRIPT.md`.

## Part 1 — Introduction
1. What the tool does and does not do (logical folders; no acquisition, no carving; see known-limitations.md).
2. Editions: Case Analyser (Processor + Examiner) and the free Case Examiner reader.
3. Installation, update channel (stable releases only, docs/RELEASE.md), verifying the installer SHA-256.
4. Version and build: Help › About; every report, manifest and audit row carries the version.

## Part 2 — Processor workflow (evidence intake and processing)
1. Before processing: write-blocked / read-only copy of the evidence; record the seizure reference.
2. Create a case: name, case number / FIR, agency, examiner. *(to write)*
3. Add evidence: folder or disk image, custodian, label, passwords, processing options (OCR, natives, limits).
4. Monitor processing; read the exception report (items not fully processed, reconciliation with the source).
5. Check the evidence source manifest SHA-256 and the integrity panel before handing the case to examiners.
6. Hand-over: the case folder is self-contained; portable read-only copy for other examiners.

## Part 3 — Examiner workflow (review and reporting)
1. Open a case (read-only access to evidence; every view, search, export is audited).
2. Overview and insights; integrity banner (what it means, what to do).
3. Search and filter; keyword lists; entities; communications; timeline; artifacts.
4. Findings (bookmarks) and the court report builder (HTML / PDF / DOCX with provenance).
5. Exports: natives with manifest; production sets; hash verification of every output.
6. Court readiness: integrity check (quick / full, published chain head check), Section 63 certificate draft,
   validation report.

## Part 4 — Integrity and chain of custody
1. Hashes recorded (SHA-256 / MD5 per file and member; source manifest hash).
2. Audit log and its hash chain; what "tamper-evident" means; keeping the chain head with the case papers.
3. Full native verification job; manifest.json anchors.

## Part 5 — Troubleshooting and support *(to write)*

## Annexes
* Query syntax (Help › Query syntax), keyboard shortcuts, glossary *(to write)*.
