# Processing speed: two-phase processing, estimates, GPU, profiling

Code: analyser/ingest/speed.py (profiler, estimates, two-phase overlay, scheduling), analyser/ingest/deep.py
(phase 2), analyser/core/accel.py (GPU), analyser/features/speed.py (API), web/src/features/speed (UI).
Tests: tests/test_speed.py. Design (not implemented): docs/design/distributed-processing.md.

## 1. Two-phase processing ("first results fast")

Evidence option `two_phase` (Processor wizard: Processing options > Speed > "First results fast"; default off).

**Phase 1** = the normal ingest with these steps held back:

| Deferred | How phase 1 differs | Phase 2 |
|---|---|---|
| OCR of scanned PDF pages / TIFF scans (option `ocr`) and pictures (`ocr_images`) | OCR off; PDFs with scanned pages record `ocr_skipped` | the items are re-analysed with OCR on |
| Full text of very large documents | the first 1,000,000 characters are indexed (`max_text_chars`) | items whose text reached the cap are re-analysed with the full limit (5,000,000) |
| Speech-to-text (`transcribe`), translation (`translate`) | the finalise hooks skip evidence whose phase 2 has not started | run by the finalise of the phase-2 job |
| Carving (disk images, profile `full_carve`) | needs `carve_ingest.wanted()` to honour `ing.defer_carve` (see "Open" below) | an on-demand carve job is queued, unless carving already ran |

Everything else is phase 1: hashing (MD5/SHA-1/SHA-256), signature/type detection, metadata, container expansion,
e-mail (headers and bodies), chats, calls, contacts, SMS, app and browser artifacts, entities, thumbnails,
picture fingerprints, dedup, threads, keyword lists, hash-set matching and the other finalise hooks.

When phase 1 finishes, the items that need more work are written to `deep_items` (reason ocr / full_text /
transcription) and a phase-2 job is queued (`jobs.kind='ingest'`, `params.deep`); the ingest process runs it
after any other queued phase-1 jobs, so all sources become reviewable first. Phase 2 re-analyses exactly those
items with the evidence's full options through the re-process machinery (natives from the case store, source,
or image locator; a native whose SHA-256 differs is never used), WITHOUT adding re-process history to the item
metadata, then re-runs finalise for the case.

**While phase 2 is pending/running** the Examiner shows an orange banner ("Deep processing not complete ...
search results and counts can still grow"), items waiting show a badge ("OCR pending" / "full text pending
(first 1,000,000 characters indexed)"), and the search API adds `deep_pending` to results.

**Resumable**: an item leaves `deep_items` in the same transaction that writes its new results. A stopped
phase 2 (cancelled / failed / interrupted) is re-queued with POST /api/cases/{c}/process/deep/{ev}/resume and
continues with the items still pending. Audit: ingest.phase2.queued / .start / .done / .cancelled / .failed /
.resume.

**Equivalence (determinism)**: the final case after phase 2 equals a single-phase run. Verified
* tests/test_speed.py::test_two_phase_equals_single_phase - synthetic corpus with a scanned PDF, a fax TIFF, a
  PDF inside a ZIP, an e-mail and a 1 MB text whose marker word lies beyond the first 1,000,000 characters;
* the demo corpus (4 sources, 2,511 items, workers=0): items (all columns), FTS text+metadata, artifacts, e-mails,
  entities, keyword hits, communications and evidence manifest hashes are identical.
Not compared because they differ between ANY two runs (single-phase too): the source files' last-access time
(the OS updates it on every read) and the OCR duration recorded in metadata (`meta.ocr.secs`); audit/job rows.
With a worker pool (workers > 0) child item ids depend on completion order in single-phase runs as well; the
comparison then holds by vpath, not by id.

Timing on the demo corpus (serial, this shared build machine, so only indicative): single phase 57 s for all four
sources; two-phase: all four sources reviewable after ~35 s, phase 2 (5 OCR items) finished at 53 s. The gain is
proportional to the share of OCR / transcription / huge documents in the evidence.

## 2. Processing-time estimate

Before starting (Processor review step, POST /api/process/estimate) and inside the job right after the scan (log
line "estimated processing time ..."), from per-group counts and bytes of the top-level files (archive, mail store,
e-mail, PDF, office, picture, video, audio, database, text, other): seconds per item + seconds per MiB per group
(defaults measured on the demo corpus) divided by the effective worker count, plus separate terms for OCR (TIFF
scans; an assumed 3 % of PDFs being 3-page scans), speech-to-text (audio/video MiB x real-time factor, faster on a
GPU) and translation. Shown as a range (low - high, most likely). Uncalibrated range: x0.5 - x2 (OCR: x0.1 - x2).

Calibration: every finished run stores in <data_dir>/throughput.json the ratio actual/predicted per stage (scan,
process, finalise) and learned per-group costs; later estimates use the median ratio and the 10th-90th percentile
spread of the last 20 runs. The job result keeps `estimate` and the actual stage times; GET /api/process/throughput
lists the recent runs (actual vs estimate).

Accuracy so far (demo, uncalibrated defaults, serial): estimates 7-33 s / 14-133 s / 2-8 s / 6-25 s vs actual
17 / 23 / 2 / 15 s - actual inside the range for all four; the OCR term dominates the width (unknown share of
scans before processing). Needs real-data calibration (below).

## 3. GPU

analyser/core/accel.py detects NVIDIA CUDA through `ctranslate2.get_cuda_device_count()`, onnxruntime's
providers and `nvidia-smi`. Used automatically when present (setting "Use the GPU when available", stored in
<data_dir>/acceleration.json; environment ANALYSER_GPU=off|auto wins); never required:
* faster-whisper: device cuda, compute type float16 (CPU: int8); translation (CTranslate2): device cuda;
* ONNX picture models: CUDAExecutionProvider with onnxruntime-gpu.
If loading on the GPU fails (driver, memory) the CPU is used for the rest of the process and the reason is shown.
The device is recorded in each transcript (`detail.device`, `compute_type`), each translation's model info
(`device`) and the job profile (`profile.device`). GPU and CPU results can differ slightly (float16 vs int8):
that is why the device is recorded; re-running on the same device reproduces the result.

**Unverified**: no NVIDIA GPU on the build machine - the CUDA path was exercised only with a simulated detection
(tests); it needs a test on a lab PC with an NVIDIA GPU (driver + CUDA 12 / cuDNN 9 for CTranslate2 4.x).

## 4. Per-stage profiling

Every ingest job result now carries `profile`: stage times (scan/process/finalise), worker seconds per file group
(items, seconds, share, slowest item), finalise steps and each feature hook timed separately, the bottleneck, and
the device summary. The same lines are written to the processing log ("stage times ...", "worker time by file
group ...", "slowest stage ...").

Findings on the demo corpus (2,252 files, serial worker CPU 57.6 s):
* the slowest individual items are all OCR: one fax TIFF 5.8 s, four scanned PDFs 3.4-4.6 s each -> ~22 s, 38 %
  of all worker CPU for 5 of 2,252 files (eng+hin Tesseract). Two-phase processing moves them out of phase 1.
* e-mail: 958 .eml in ~8.4 s (9 ms each): MIME parse ~40 %, simhash ~17 %, language detection ~16 %, entities ~12 %.
* finalise and all feature hooks: < 0.4 s per source (fuzzy index and intel hooks are the largest).
* the parent (single DB writer) spends ~3 ms per item; with 4 workers it was not the bottleneck.

Cheap fixes made:
1. **simhash vectorised with numpy** (analyser/extract/simhash.py; numpy is a core dependency): bit-identical
   output (test compares with the pure-Python reference on 2,367 demo texts and in tests/test_speed.py),
   1.09-1.29 s -> 0.30-0.42 s CPU for the demo's texts (~3.5x); per e-mail ~2.5 ms -> ~0.5 ms. Overall ~1.5 % of
   demo worker CPU - small, but it is per item on every text-bearing file.
2. **Heavy files first** (speed.schedule; only with a worker pool): OCR candidates (PDF, TIFF), big mail stores /
   archives are submitted before the rest so no single slow file runs alone at the end of the process phase.
   Simulated from the measured per-file costs: process-phase makespan 16.1 s -> 14.6 s with 4 workers (-9 %;
   the source with the scanned PDFs 6.6 s -> 5.1 s, -23 %, now at its lower bound). Top-level item ids are fixed at
   the scan, so results are unchanged.
Wall-clock A/B runs on the build machine were not meaningful (load average 17-25 on 4 cores from other jobs:
run-to-run noise larger than the effect), so the numbers above are CPU time and a scheduling simulation.

## Limits / needs real-data validation

* Equivalence was tested on synthetic and demo data; repeat on a real (non-personal) seized-media-like corpus,
  with workers > 0 (compare by vpath), and with disk images.
* Carving deferral needs one line in analyser/ingest/carve_ingest.py `wanted()`:
  `and not getattr(ing, "defer_carve", False)` (owned by the carving work; not done here). Without it carving
  stays in phase 1 and phase 2 does not carve again.
* Estimates need a few runs per machine to calibrate; the OCR share of PDFs is a guess until the first run.
* GPU path unverified on real hardware.
* A pending translation of an evidence whose phase 2 was cancelled is not done by other sources' finalise; resume
  phase 2.
