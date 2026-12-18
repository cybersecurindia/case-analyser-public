# Distributed processing across station PCs (design - not implemented)

Status: proposal for a decision. Nothing in this document exists in the code yet.

## 1. Goal and non-goals

Goal: let one Case Processor use the idle CPUs (and GPUs) of other PCs on the same forensic-lab LAN to process
one large evidence source faster - typically 2-6 station PCs, each 8-16 cores, Gigabit Ethernet, Windows.

Non-goals: Internet / cloud processing, processing across sites, sharing one case database between examiners
(the case stays a single-writer SQLite file on the coordinator), and multi-coordinator high availability.

## 2. What limits a single PC today

Measured on the demo corpus (docs/validation/speed.md): the worker CPU time of content analysis (parsing,
text extraction, OCR, entity extraction, hashing) is >90 % of the processing time; the parent process that writes
the case database (one writer) spends ~3 ms per item. Distributing therefore pays when the per-item worker cost is
high (OCR, office/PDF text, mail stores, speech-to-text) and stops paying when the single writer saturates:
at ~3 ms/item the writer handles ~300 items/s, i.e. a corpus of mostly tiny e-mails does not get faster beyond
~1-2 helper PCs, while a corpus of scanned PDFs scales almost linearly with cores.

## 3. Architecture

```
            Case Processor PC (coordinator)                        Station PCs (workers)
  +-------------------------------------------------+        +--------------------------------+
  | Ingestor (existing)                              |        | "Case Analyser Worker" service |
  |  scan -> task queue -> [local pool] + [remote]   |  TLS   |  same build/version            |
  |  single DB writer (case.db), CAS store           |<------>|  process_task() (existing)     |
  |  RemotePool: lease tasks, collect results        |  LAN   |  local temp dir only           |
  +-------------------------------------------------+        +--------------------------------+
```

* **Coordinator** = the existing ingest process. Its `ProcessPoolExecutor` is wrapped by a `RemotePool` that
  looks like an executor (`submit()` -> future). Local workers and remote workers draw from the same task queue,
  so nothing above `process()` in `analyser/ingest/job.py` changes. The coordinator alone writes `case.db` and the
  content store (CAS), exactly as today: item ids, families and the audit trail are produced in one place.
* **Worker service** = the same executable started with `--worker-service` on each station PC (installed with the
  normal installer, optional Windows service). It runs `analyser.ingest.worker.process_task(task)` - the same
  pure function the local pool runs today ("never touches the DB") - and returns the result dict.
* **Task = byte range of evidence + options.** A task already carries either a path, inline bytes or a locator
  (disk-image extent list). For remote workers:
  * small objects (< 32 MiB, the existing INLINE_MAX) travel inline in the request;
  * large top-level files / image extents are *pulled* by the worker from the coordinator through a read-only
    range endpoint (`GET /blob/{task}/{offset}/{len}`), so a 50 GiB PST is never copied whole up front and
    the evidence never needs to be shared as a Windows share;
  * children (archive members, attachments) come back in the result (inline or spilled) as today and are
    re-queued by the coordinator; their own tasks may go to any worker.
* **Sharding**: dynamic work-stealing rather than fixed item ranges. The coordinator keeps the scan-ordered queue
  (heavy files first - `speed.schedule()`), and each worker leases N tasks at a time (N = 2 x its cores). Fixed
  item-id ranges were considered and rejected: one 20 GiB mail store in a range would leave the other PCs idle.
  Leases have a deadline (task_timeout); an expired lease is re-queued (the existing crash-retry path, which
  already retries a task once alone and then records it as failed).
* **CAS merge (considered, not chosen for the MVP)**: workers could write natives/thumbnails into their own local
  CAS packs and the coordinator merge them afterwards. Because the CAS is content-addressed (SHA-256), a merge is
  conflict-free and de-duplicating: copy every blob whose hash the case store lacks, verify its hash on arrival,
  then append. It saves sending bytes back for natives the coordinator would otherwise read from the evidence
  again, but it means evidence-derived bytes written by another PC end up in the store; the MVP keeps the rule
  "only the coordinator writes the CAS, from its own copy of the evidence" and uses merge only for derived,
  re-computable data (thumbnails) if network volume proves to be a problem.

## 4. Determinism and court-readiness

* `process_task()` is deterministic for a given input and software version; the result does not depend on which
  PC computed it **provided the PCs run the identical build** (same Python, parsers, Tesseract and language data,
  model files). The coordinator refuses a worker whose build fingerprint (version + SHA-256 of the bundled tools
  and models list) differs, and records the fingerprint of every worker in the audit trail ("processing used
  workers: PC-07 (fingerprint ...), PC-09 (...)").
* Item ids: top-level ids are fixed at the scan (as today). Children ids depend on the order results arrive - this
  is already true with the local multi-process pool; reports and exports key on vpath / hash, not on ids. A
  "deterministic order" option can buffer results and apply them in task order at a cost of memory/latency.
* Every result carries the SHA-256 the worker computed; for inline/pulled bytes the coordinator verifies it
  against the bytes it sent (pulled ranges are hashed on both sides). Natives are written to the CAS by the
  coordinator only, from its own copy of the evidence - a worker never supplies bytes that end up in the store.
* GPU: workers with an NVIDIA GPU take the GPU-eligible phase-2 work (speech-to-text, translation); the device
  used is recorded per result (already the case on a single PC, analyser/core/accel.py).

## 5. Security on the LAN

* Pairing: the examiner pairs a station PC once (6-digit code shown on the worker, entered on the coordinator);
  both sides store the other's public key. Transport is mutually authenticated TLS 1.3 with those pinned keys -
  no CA, no passwords on the wire, no open SMB share.
* The worker listens only when "Accept processing work" is switched on, only on the lab network interface, and
  only for paired coordinators. It keeps evidence bytes in a temp folder (optionally RAM-only) that is wiped
  after each task and on service start; nothing is written elsewhere. A worker PC never sees the case database.
* Everything a worker did is in the coordinator's audit trail (task counts, bytes, worker fingerprint), so the
  chain of custody shows which machines handled which evidence. The lab SOP must list worker PCs as forensic
  workstations (same physical security as the processing PC).
* Case Examiner (reader edition) never acts as coordinator or worker.

## 6. Failure handling

| Failure | Handling |
|---|---|
| worker crashes / PC switched off | lease expires -> task re-queued on another worker; after 2 failures the item is marked "worker crashed" (existing status) |
| network drop mid-transfer | pulled ranges are retried; result upload is idempotent (task id + attempt) |
| slow worker | leases are sized by measured throughput; at the end of the queue remaining tasks are duplicated to idle workers and the first result wins (identical by construction) |
| coordinator crash | as today: the ingest job is resumable (disk images) / restartable (folders); workers drop leases whose coordinator disappeared |
| version mismatch | worker refused at handshake, shown in the UI |
| result too large | the existing spill-to-temp mechanism; spilled children are pulled by the coordinator |

## 7. Expected gain

With W total cores (local + remote) and per-item worker cost c, single-writer cost w ~= 3 ms/item:
throughput ~= min(W / c, 1 / w). Examples: scanned-PDF corpus (c ~ 3 s/item): 4 PCs x 8 cores = 32 cores ->
~8x a single 4-core PC. E-mail-heavy corpus (c ~ 10 ms): writer-bound at ~300 items/s -> ~1.5-2x at best.
Network: Gigabit (~100 MB/s) is enough for content analysis (typically 5-30 MB/s per worker PC); hashing-only
workloads are disk/network bound and gain nothing.

## 8. Effort estimate

| Part | Effort |
|---|---|
| RemotePool executor + lease/requeue, wired into `Ingestor.process()` | 2 weeks |
| Worker service (`--worker-service`), range-pull endpoint, temp wiping | 1.5 weeks |
| Pairing, pinned-key mTLS, build fingerprint check | 1.5 weeks |
| Disk-image locators over the network (extent reads), carving/phase-2 tasks | 1 week |
| UI: worker list, pairing, live per-worker progress; audit entries | 1 week |
| Tests: equivalence (distributed == local on corpora), fault injection, Windows service install | 2 weeks |
| Validation & documentation (SOP, docs/validation) | 1 week |
| **Total** | **~10 weeks for one developer** (MVP without GPU routing: ~6 weeks) |

Prerequisites already in place: pure worker function, task/result dicts, crash-retry, spill to temp, two-phase
processing (phase 2 is the work that benefits most), per-stage profiling to show the gain.

## 9. Recommendation

Worth building only if the lab regularly processes sources dominated by OCR / large documents / mail stores /
audio (multi-hour jobs). For e-mail-heavy or small sources, two-phase processing (first results fast) and a
GPU for speech/translation give most of the benefit at no infrastructure cost. A cheaper intermediate step is
"run phase 2 on another PC": copy the case after phase 1 and let a second PC do OCR/transcription into it - no
networking protocol needed, but the case must then be copied back (merge is NOT supported; only one copy may be
written to).
