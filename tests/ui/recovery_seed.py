"""Seed a workspace for tests/ui/recovery.spec.js: the metadata-carving scenario image (validation/recovery_validation.py)
processed with metadata carving on (case 'Recovery-validation').

    .venv/bin/python tests/ui/recovery_seed.py /tmp/rc_ws
    .venv/bin/python -m analyser serve --workspace /tmp/rc_ws/recovery-case --port 8941
    BASE=http://localhost:8941 node tests/ui/recovery.spec.js
"""
from __future__ import annotations

import gzip
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)


def main(ws: str) -> None:
    from validation.recovery_validation import build_recovery_image, evaluate_ingest
    os.makedirs(ws, exist_ok=True)
    raw = os.path.join(ws, "synth_mbr.raw")
    with gzip.open(os.path.join(ROOT, "tests", "fixtures", "images", "synth_mbr.raw.gz"), "rb") as s, \
            open(raw, "wb") as d:
        shutil.copyfileobj(s, d)
    out = os.path.join(ws, "recovery.raw")
    truth = build_recovery_image(raw, out)
    r = evaluate_ingest(out, truth, ws)
    print("seeded:", r["ok"], r["job_status"], os.path.join(ws, "recovery-case"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/rc_ws")
