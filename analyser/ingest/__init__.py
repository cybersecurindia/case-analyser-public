"""Ingest: walk a pre-extracted logical folder, expand containers, build the self-contained case.

Public interface (docs/ARCHITECTURE.md):
    add_evidence(case, path, label, custodian, options, actor) -> (evidence_id, job_id)
    run_job(case_path, job_id) -> None
"""
from .job import add_evidence, run_job

__all__ = ["add_evidence", "run_job"]
