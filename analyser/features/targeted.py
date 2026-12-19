"""Targeted processing API (analyser/ingest/targeted.py; docs/validation/targeted-processing.md).

  GET  /api/process/targeted-modules                      modules the wizard offers (label, apps, what is skipped)
  GET  /api/cases/{c}/process/targeted                    evidence processed with targeted processing (scope,
                                                          modules + versions, files not selected, upgrade state)
  POST /api/cases/{c}/process/targeted/{ev_id}/upgrade    "Process fully": queue the remaining work (no re-walk,
                                                          nothing processed twice; audited)
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.edition import LICENCE_MESSAGE, licence_ok

router = APIRouter()


@router.get("/process/targeted-modules")
def targeted_modules():
    from analyser.ingest.targeted import MANDATORY_HOOKS, REASON, public_modules
    return {"modules": public_modules(), "mandatory_steps": sorted(MANDATORY_HOOKS), "listed_reason": REASON}


@router.get("/cases/{c}/process/targeted")
def targeted_state(c: str, request: Request):
    from analyser.ingest.targeted import _options, evidence_scopes
    st = state_of(request)
    with st.ro(c) as case:
        rows = evidence_scopes(case.db)
        for r in rows:
            o = _options(case.db, r["evidence_id"])
            r["upgrade"] = o.get("targeted_upgrade")
            r["result"] = o.get("targeted_result")
        return {"evidence": rows}


@router.post("/cases/{c}/process/targeted/{ev_id}/upgrade")
def targeted_upgrade(c: str, ev_id: int, request: Request):
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    from analyser.api.routes.process import _start_ingest_jobs
    from analyser.ingest.targeted import create_upgrade_job
    st = state_of(request)
    with st.rw(c) as case:
        try:
            out = create_upgrade_job(case, ev_id, actor_of(request))
        except LookupError as e:
            raise HTTPException(404, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        case_path = case.path
    out["queued"] = _start_ingest_jobs(st, case_path, [out["job_id"]], "process-fully")
    return out
