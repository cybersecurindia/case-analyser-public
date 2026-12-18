"""Seed a SYNTHETIC case for the "Possible app data" UI test (tests/ui/app_finder.spec.js, screenshots).

    .venv/bin/python tests/ui/app_finder_seed.py <workspace>     -> prints the case id ("App-Finder-Demo")

Uses the fictional unknown-app SQLite corpus of tests/app_finder_corpus.py (AF-1), ingests it through the normal
pipeline (so detection runs in finalise like in a real case) and runs detection once more on demand when the
finalise hook found nothing (e.g. if CASE_ANALYSER_APP_FINDER=0 in the environment)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import app_finder_corpus  # noqa: E402
from analyser.core.case import Case  # noqa: E402

NAME = "App Finder Demo"


def seed(ws: str) -> str:
    os.makedirs(ws, exist_ok=True)
    src = tempfile.mkdtemp(prefix="af_ui_src_")
    try:
        corpus = app_finder_corpus.build(os.path.join(src, "phone"))
        # lay the files out under their logical app paths so the item paths look like an extraction
        lay = os.path.join(src, "extraction")
        for info in corpus.values():
            rel = info["vpath"].lstrip("/").split(":/", 1)[-1]
            dst = os.path.join(lay, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(info["path"], dst)
        py = sys.executable
        subprocess.run([py, "-m", "analyser", "create-case", "--workspace", ws, "--name", NAME, "--examiner", "DC Demo"],
                       check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
        cid = NAME.replace(" ", "-")
        subprocess.run([py, "-m", "analyser", "ingest", "--workspace", ws, "--case", cid, "--path", lay,
                        "--label", "Exhibit P1 - synthetic phone extraction", "--custodian", "Suspect A (synthetic)",
                        "--no-ocr", "--workers", "1"], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    finally:
        shutil.rmtree(src, ignore_errors=True)
    case = Case(os.path.join(ws, f"{cid}.case"))
    try:
        n = case.db.execute("SELECT COUNT(*) FROM af_candidates").fetchone()[0]
        if not n:
            from analyser.features.app_finder import detect_items
            detect_items(case, force=True)
    finally:
        case.close()
    return cid


if __name__ == "__main__":
    print(seed(sys.argv[1] if len(sys.argv) > 1 else "/tmp/af_ui_ws"))
