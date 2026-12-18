# Case diary / examination record — validation notes

Feature: `analyser/features/diary.py` (+ `schema_diary.sql`); UI `web/src/features/diary/` (More views › Case
diary, Tools › Court workflow). Tests: `tests/test_diary.py`.

## What it does
* Time-stamped entries: recorded time = server clock (UTC), not settable by the client; author (examiner name);
  type (note, examination step, observation, decision, communication, evidence handling, correction); optional
  "activity time" when the work happened earlier (entry marked **late entry** if > 1 h before recording).
* References only (no attachments): item ids (snapshot of virtual path + SHA-256), finding ids (title), evidence
  ids (label), captured at entry time and part of the hashed content.
* **Append-only**: SQLite triggers refuse UPDATE/DELETE. A correction is a new entry referencing the corrected
  one; both stay in the record and exports mark them ("Correction of entry n" / "Corrected by entry m").
* Hash chain: `entry_hash = sha256(canonical_json(entry) || prev_hash)`, genesis `sha256("case-analyser/diary/v1")`.
  Each entry is audited (`diary.entry` with its hash), so the diary is also covered by the case audit hash chain.
  "Verify chain" recomputes the chain and cross-checks every entry against its audit record (detects changed,
  removed, re-ordered or un-audited entries even if the triggers were bypassed).
* Export: Word / PDF "Examination record (case diary)" — landscape table (no., recorded time in the case zone +
  UTC, examiner, type, text, references with SHA-256), chain status and head hash, declaration (user-supplied text
  or a marked placeholder), signature block. File SHA-256 audited (`diary.export`); the PDF can then be DSC-signed
  on the Digital signatures page.
* Report annex "Examination record (case diary)" (option `diary`, off by default).

## Limits / needs validation
* The recorded time is the processing computer's clock; its accuracy is not checked (record clock checks as
  diary entries).
* Someone with write access to case.db could rewrite the whole diary chain AND the audit chain; as for the audit
  log, only an anchor held outside the case (exported/signed record, case hash manifest) detects that.
* Word/PDF rendering of long Indic-script entries should be checked with real data (uses the report fonts).
