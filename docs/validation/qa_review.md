# Peer review / QA — validation notes

Feature: `analyser/features/qa_review.py` (+ `schema_qa_review.sql`); UI `web/src/features/qareview/`
(More views › Peer review (QA), Tools › Court workflow; QA badge on each finding). Tests: `tests/test_qa_review.py`.

## What it does
* A second examiner opens a review (title, designation, optional report under review — its file hashes are
  snapshotted). Scope = the findings at opening (or a given list).
* Checklist (configurable template per computer, `<data dir>/qa_checklist.json`; copied into each review).
  Answers yes / no / N/A; "No" needs a comment.
* Per finding: verified / disputed / query (comment required) and the examiner's "response" (does not change the
  status). Each verdict stores the SHA-256 of the finding's content; a later change to the finding shows
  **"changed since review"** (review page, finding badge, report annex).
* Answers and verdicts are **append-only** (SQLite triggers refuse UPDATE/DELETE); history is shown and kept.
* Sign-off: reviewer name, designation, conclusion (approved / approved with comments / not approved — "approved"
  is refused while disputes or queries are open), comment, UTC time. A canonical JSON statement (checklist,
  verdicts with finding hashes, report file hashes, audit-chain head, declaration) is stored with its SHA-256; the
  review is then frozen (trigger). Optional DSC signature over the statement (detached CMS; copy
  `exports/qa-review-<id>-signoff.json(.p7s)`), verifiable on the page and with the signing tool.
* Report: annex "Peer review (quality assurance)" — included automatically when the case has a review
  (report option `qa_review`: null = automatic, true/false = force).
* Audit: `qa.open`, `qa.checklist`, `qa.finding`, `qa.signoff`, `qa.verify` (hash-chained).
* Reader edition: works for the reviewer in the free Case Examiner on cases that are not read-only; even if
  `READER_CAN_ANNOTATE` is set to False, the `/qa/reviews…` write endpoints stay allowed (edition.py
  `READER_REVIEW_ALLOWED`). Read-only portable cases cannot be reviewed in place (they cannot be changed).

## Legal wording
The reviewer's declaration is user-supplied (`/api/court-texts`, Digital signatures › Settings › Legal wording).
Until entered, a clearly marked placeholder is printed and the statement records `declaration_is_placeholder`.

## Limits / needs validation
* The default checklist is a generic peer-review list, not an accredited SOP — agencies should replace it with
  their own (ISO/IEC 17025 lab procedures etc.).
* "Self review" (reviewer also authored findings in scope) is flagged, not prevented.
* Identity of the reviewer is the examiner name set in the application unless the sign-off is DSC-signed.
