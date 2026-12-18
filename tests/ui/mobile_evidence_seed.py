"""Seed for tests/ui/mobile_evidence.spec.js: an empty case + SYNTHETIC mobile extractions to add as evidence.

    .venv/bin/python tests/ui/mobile_evidence_seed.py /tmp/mob_ws
writes /tmp/mob_ws/Mobile-Demo.case and /tmp/mob_ws/_src/{Kestrel_A51.ufdr, pixel-encrypted.ab, iPhone backup/,
legacy.xry} and prints the source folder.
"""
from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures", "ufdr"))

from analyser.core.case import Case  # noqa: E402
from tests.test_mobile_containers_fixtures import build_adb, build_itunes_backup  # noqa: E402
import make_ufdr as M  # noqa: E402


def main(ws: str):
    shutil.rmtree(ws, ignore_errors=True)
    os.makedirs(ws)
    Case.create(ws, "Mobile Demo", examiner="DC Demo").close()
    src = os.path.join(ws, "_src")
    os.makedirs(src)
    M.build(os.path.join(src, "Kestrel_A51.ufdr"))
    build_adb(os.path.join(src, "pixel-encrypted.ab"), password="pw1")
    build_itunes_backup(os.path.join(src, "iPhone backup"))
    with open(os.path.join(src, "legacy.xry"), "wb") as f:
        f.write(b"\0" * 64)
    print(src)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/mob_ws")
