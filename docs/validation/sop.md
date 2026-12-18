# Standard Operating Procedure — DRAFT

Processing and examination of logically acquired digital evidence with Case Analyser.

Status: DRAFT. To be adapted to the agency's existing SOPs, approved by the head of the unit and reviewed with each
release. Items in [brackets] are for the agency to decide.

## 1. Purpose and scope
Processing of evidence handed over as logical folders (and, once separately validated, disk images) and the
examination and reporting of the results with Case Analyser [version range validated: see the current validation
report].

## 2. Prerequisites
1. Only a release that has a signed validation report for this installation may be used for casework.
2. The installation is on the **stable** update channel (`channel.txt` = `stable`) or pinned (`pinned.txt`); the
   installed version is recorded in the case (Help › About; manifest.json).
3. Examiners are trained on this SOP and the user manual; their name is set in Options (recorded in the audit log).
4. Evidence is a verified working copy; the original remains sealed. [Write-blocker / copy procedure reference.]

## 3. Case creation and intake
1. Create the case with case number / FIR, agency / unit, offence and examiner.
2. Add each evidence source separately with a meaningful label and custodian; supply known passwords.
3. Record in the case notes: seizure memo reference, acquisition hash of the working copy [and who made it].

## 4. Processing
1. Use the default processing options unless the case requires otherwise; record deviations in the case notes.
2. After processing, review the exception report; every item not fully processed is either resolved
   (password, retry) or recorded as a limitation in the report.
3. Record the evidence source manifest SHA-256 of each source in the case papers.

## 5. Integrity checks
1. Run Tools › Court readiness › Integrity (quick) at the start of each examination session; a red integrity banner
   stops work on the case until the cause is established and documented.
2. Run the full check and the full native verification before producing a report or certificate.
3. Copy the audit chain head (row and hash) into the case papers whenever a report or certificate is issued.

## 6. Examination
1. Bookmark findings with notes; every finding keeps item id, path and SHA-256.
2. Verify any automatically derived result (entities, artifacts, similarity, translations) against the source item
   before relying on it.

## 7. Reporting and production
1. Generate the court report from findings; check the methodology and limitations sections.
2. Exports / productions: keep the manifest with SHA-256 of every file.
3. Section 63 certificate: generate the draft; complete Part A with the person in charge of the device / activities
   and Part B with the expert; legal counsel reviews the wording; sign; file the signed copy and the hash list.

## 8. Records and retention
Keep with the case: case folder (or portable copy), reports and their SHA-256, signed certificate, chain head,
validation report reference, examiner notes. [Retention period.]

## 9. Deviations and incidents
Record any deviation from this SOP, any integrity flag and any tool error with date, examiner and action taken.
