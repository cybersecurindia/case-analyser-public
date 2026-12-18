# Re-queuing a full ingest of an evidence that already has items

Code: `analyser/ingest/reingest.py`, `Ingestor.purge_previous` / `insert_item` / `_write_artifacts_comms` in
`analyser/ingest/job.py`; API `POST /api/cases/{c}/evidence/{id}/reingest {confirm?}` (`analyser/api/routes/process.py`).
Tests: `tests/test_requeue_ingest.py`.

## Problem fixed
Re-running an ingest job for an evidence whose ingest had FINISHED failed with
`IntegrityError: FOREIGN KEY constraint failed` (folder and single-file evidence): the purge of the earlier items
deleted `items` while feature tables with FOREIGN KEYs to them (e.g. `sig_analysis`, `fs_meta`, `phone_*`,
`portable_structural`, `recovery_status`, `review_*`) still had rows. Interrupted jobs rarely had such rows, so they
worked. The old purge also silently deleted tags, findings and finding links.

## Semantics now
Every table referring to items / artifacts (FOREIGN KEYs from the schema + `item_id` / `artifact_id` columns) is
classified as DERIVED (deleted, children first), ANNOTATION (examiner work: tags, record tags, findings, finding
links, key evidence, person photo, chronology item links, review coding / redactions / batches / productions, TAR and
prioritisation decisions / scope / elusion samples) or RECORD (history / snapshots: audit, coding history, diary,
removed-tag archive, batch logs, exports ... never touched). An unclassified table counts as ANNOTATION (conservative);
a test fails when a table in a new case is unclassified.

* No annotation refers to the evidence's items: earlier items + derived rows are removed and the source re-ingested.
* Annotations exist, not confirmed: the job is refused (`jobs.status='failed'`, `phase='refused'`, message pointing to
  Re-process, `result.refused=true`), nothing is deleted, the evidence keeps status `done`; audited
  `ingest.reingest.refused`. The API answers 409 before queuing anything.
* Annotations exist, confirmed (`params.reingest.confirm`, API `{"confirm": true}`): annotated items and the folders
  above them are kept. When the re-scan finds the same vpath the kept row is reused (same id; derived data replaced;
  annotated artifacts matched by (type, locator, title, time) keep their ids). Kept items / annotated artifacts not
  produced again are kept and marked `meta._superseded` / `data._superseded` (as Re-process does). Audited
  `ingest.reingest.request`, `ingest.reingest.confirmed`, `ingest.reingest.kept`.

Disk images are not re-ingested this way (they resume; use Resume or Re-process).

## Limits / needs real-data validation
* Reuse is by vpath; container members whose names were de-duplicated (`name (2).ext`) get the same vpath only when
  the container's member order is unchanged.
* Annotations stored only as JSON snapshots (diary refs, assistant notes) are not re-linked; they keep their snapshot.
* Feature-specific derived data of reused items (faces, transcripts, translations ...) is removed and recomputed only
  by the features that recompute missing rows on finalise / on demand.
* Not yet exercised on large real cases (performance of the purge uses temp tables; expected linear).
* No UI button yet: the API exists; Re-process remains the recommended action.
