"""Processing speed - API (analyser/ingest/speed.py, analyser/ingest/deep.py, analyser/core/accel.py).

  POST /api/process/estimate              {path, options}  processing-time range for a folder before it is added
  GET  /api/process/throughput            this computer's calibration: recent runs, actual vs estimated
  GET  /api/process/acceleration          GPU detection + setting + what each engine would use
  PUT  /api/process/acceleration          {gpu: 'auto' | 'off'}
  GET  /api/cases/{c}/deep/status         two-phase processing: is phase 2 (deep processing) complete?
  GET  /api/cases/{c}/deep/items/{iid}    is this item still waiting for deep processing (reason)?
  POST /api/cases/{c}/process/deep/{ev}/resume   re-queue a stopped phase 2
"""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of
from analyser.core import accel
from analyser.ingest import speed

router = APIRouter()

REASON_TEXT = {
    "ocr": "OCR (scanned pages / pictures) pending",
    "full_text": "full text pending (first 1,000,000 characters indexed)",
    "transcription": "speech-to-text pending",
}


class EstimateIn(BaseModel):
    path: str
    options: dict | None = None
    max_seconds: float | None = 10.0


@router.post("/process/estimate")
def post_estimate(body: EstimateIn):
    raw = (body.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "Folder path is required")
    path = os.path.abspath(os.path.expanduser(raw))
    from analyser.ingest.options import fs_path, normalise_options
    if not os.path.isdir(fs_path(path)):
        raise HTTPException(400, f"Folder not found: {path}")
    opts = normalise_options(body.options or {})
    counts = speed.count_folder(path, max(1.0, min(float(body.max_seconds or 10.0), 60.0)))
    est = speed.estimate(counts, opts)
    est["two_phase"] = bool((body.options or {}).get("two_phase"))
    est["path"] = path
    est["counts"] = {g: v for g, v in counts["groups"].items() if v[0]}
    est["notice"] = ("An estimate, not a promise: actual time depends on content (scanned pages, archives, mail "
                     "stores), disk speed and other programs running. It is calibrated after each run on this "
                     "computer.")
    return est


@router.get("/process/throughput")
def get_throughput():
    st = speed.load_stats()
    runs = list(reversed(st.get("runs") or []))[:20]
    return {"runs": runs, "calibrated_stages": {k: len(v) for k, v in (st.get("ratios") or {}).items()},
            "group_cost": st.get("group_cost") or {}, "file": speed.stats_path()}


class AccelIn(BaseModel):
    gpu: str


@router.get("/process/acceleration")
def get_acceleration(refresh: bool = False):
    d = accel.detect(refresh=refresh)
    return {**d, **accel.summary(),
            "notice": "An NVIDIA GPU is used automatically for speech-to-text, translation and picture models when "
                      "present (never required). Results computed on a GPU can differ slightly from CPU results; "
                      "the device used is recorded with every result and in the processing log."}


@router.put("/process/acceleration")
def put_acceleration(body: AccelIn, request: Request):
    if body.gpu not in ("auto", "off"):
        raise HTTPException(400, "gpu must be 'auto' or 'off'")
    v = accel.set_setting(body.gpu)
    return {"gpu": v, **accel.summary()}


@router.get("/cases/{c}/deep/status")
def get_deep_status(c: str, request: Request):
    with state_of(request).ro(c) as case:
        s = speed.deep_status(case.db)
        labels = {r[0]: r[1] for r in case.db.execute("SELECT id, label FROM evidence")}
    for e in s["evidence"]:
        e["label"] = labels.get(e["evidence_id"])
    if s["incomplete"]:
        s["message"] = ("Deep processing is still running: OCR, full text of very large documents, speech-to-text "
                        "and translation are not complete yet - search results and counts can still grow.")
    return s


@router.get("/cases/{c}/deep/items/{iid}")
def get_deep_item(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        r = speed.item_pending(case.db, iid)
    return {"item_id": iid, "pending": bool(r), "reason": r, "text": REASON_TEXT.get(r) if r else None}


@router.post("/cases/{c}/process/deep/{ev_id}/resume")
def post_deep_resume(c: str, ev_id: int, request: Request):
    from analyser.edition import LICENCE_MESSAGE, licence_ok
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    from analyser.api.routes.process import _start_ingest_jobs
    from analyser.ingest.deep import resume_deep
    st = state_of(request)
    with st.rw(c) as case:
        try:
            jid = resume_deep(case, ev_id, actor_of(request))
        except ValueError as e:
            raise HTTPException(404, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        cp = case.path
    queued = _start_ingest_jobs(st, cp, [jid], "deep processing")
    return {"job_id": jid, "queued": queued}
