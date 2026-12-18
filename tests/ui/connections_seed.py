"""Seed a SYNTHETIC case for the File provenance + Super timeline UI test (tests/ui/connections.spec.js).

    ANALYSER_DATA_DIR=<appdata> .venv/bin/python tests/ui/connections_seed.py <workspace>   -> prints the case id

Uses the synthetic builder of tests/test_connections_provenance.py (no real personal data) plus a burst of log
records so the density chart has a spike, then builds both derived indexes."""
from __future__ import annotations

import os
import pathlib
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from analyser.features import connections_provenance as CP  # noqa: E402
from analyser.features import supertimeline as ST  # noqa: E402
import test_connections_provenance as T  # noqa: E402


def seed(ws: str) -> str:
    os.makedirs(ws, exist_ok=True)
    for d in os.listdir(ws):
        if d.startswith("Provenance-synthetic") or d.startswith("provenance-synthetic"):
            shutil.rmtree(os.path.join(ws, d))
    ids = T.build_case(pathlib.Path(ws))
    case = ids["case"]
    for day in range(0, 20):
        for i in range(3 + (day % 4)):
            T._art(case, ids["file"], "win.evtx.record", T.T0 + day * 86400 + i * 600, f"Logon event {day}-{i}", {}, "Log")
    for i in range(120):                       # one busy afternoon
        T._art(case, ids["file"], "win.evtx.record", T.T0 + 8 * 86400 + 3600 + i * 20, f"Burst {i}", {}, "Log")
    case.db.commit()
    CP.build_index(case)
    ST.build(case)
    case.db.commit()
    cid = case.id
    with open(os.path.join(ws, "connections_ids.txt"), "w") as fh:
        fh.write(f"{ids['file']} {ids['lnk_e']}\n")
    case.close()
    return cid


if __name__ == "__main__":
    print(seed(sys.argv[1]))
