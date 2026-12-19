"""Seed a SYNTHETIC case for the Remote access UI test (tests/ui/remote_access.spec.js).

    ANALYSER_DATA_DIR=<appdata> .venv/bin/python tests/ui/remote_access_seed.py <workspace>   -> prints the case id

Uses tests/remote_access_fixtures.py (no real personal data) and stores the correlation (as finalise would)."""
from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from analyser.features import remote_access as R  # noqa: E402
import remote_access_fixtures as F  # noqa: E402


def seed(ws: str) -> str:
    os.makedirs(ws, exist_ok=True)
    for d in os.listdir(ws):
        if d.lower().startswith("remote-access-synthetic"):
            shutil.rmtree(os.path.join(ws, d))
    ids = F.build_case(ws, "Remote-access synthetic")
    case = ids["case"]
    R.rebuild(case, "seed", trigger="finalise")
    case.db.commit()
    cid = case.id
    with open(os.path.join(ws, "remote_access_ids.txt"), "w") as fh:
        fh.write(f"{ids['pc']} {ids['phone']} {ids['invoice']}\n")
    case.close()
    return cid


if __name__ == "__main__":
    print(seed(sys.argv[1]))
