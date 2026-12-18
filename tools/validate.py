"""Reproducible validation suite -> Validation Report (PDF + JSON). Methodology: docs/validation/validation-plan.md.

    python tools/validate.py                         # all suites (demo, corpus, determinism, integrity, images), OCR off
    python tools/validate.py --suites demo,integrity --out ./validation-out
    python tools/validate.py --ocr                   # include OCR (results then depend on the OCR engine/version)
    python tools/validate.py --components            # regenerate docs/validation/third-party-components.md
    python tools/validate.py --update-baseline       # write validation/datasets/demo/ground_truth.json from this
                                                     # run (a PERSON must review it before it is committed)

Exit code: 0 when no test case FAILED, 1 otherwise. The engine lives in validation/engine.py.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_engine():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    spec = importlib.util.spec_from_file_location("ca_validation_engine", os.path.join(ROOT, "validation", "engine.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ca_validation_engine"] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(ROOT, "validation", "reports"))
    ap.add_argument("--suites", default="demo,corpus,determinism,integrity,images")
    ap.add_argument("--ocr", action="store_true")
    ap.add_argument("--demo-dir", help="use an already generated demo data set")
    ap.add_argument("--corpus-only", help="substring filter for corpus paths (quick runs)")
    ap.add_argument("--examiner", help="name recorded as 'run by'")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--keep", action="store_true", help="keep the temporary workspace")
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--components", action="store_true",
                    help="only (re)generate docs/validation/third-party-components.md and exit")
    a = ap.parse_args(argv)
    eng = load_engine()
    if a.components:
        p = os.path.join(ROOT, "docs", "validation", "third-party-components.md")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(eng.components_markdown())
        print("written:", p)
        return 0
    suites = tuple(s.strip() for s in a.suites.split(",") if s.strip())
    unknown = set(suites) - set(eng.ALL_SUITES)
    if unknown:
        ap.error(f"unknown suites: {', '.join(sorted(unknown))}")

    def progress(phase, msg):
        print(f"[{phase}] {msg}", flush=True)

    rep = eng.run(os.path.abspath(a.out), suites=suites, ocr=a.ocr, demo_dir=a.demo_dir, corpus_only=a.corpus_only,
                  progress=progress, keep=a.keep, examiner=a.examiner, workers=a.workers)
    s = rep["summary"]
    for c in rep["test_cases"]:
        if c["result"] in ("FAIL", "SKIP"):
            print(f"  {c['result']:4s} {c['id']:10s} {c['title']}: expected {c['expected']} / actual {c['actual']}"
                  + (f" ({c['notes'][:200]})" if c["notes"] else ""))
    print(f"\nResult: {s['verdict']}  " + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items()))
          + f"  ({s['duration_secs']} s)")
    for f in rep.get("files", []):
        print(f"  {os.path.join(os.path.abspath(a.out), f['file'])}  sha256 {f['sha256']}")
    if a.update_baseline:
        if "demo" not in suites:
            ap.error("--update-baseline needs the demo suite")
        gt = eng.build_baseline(rep)
        os.makedirs(os.path.dirname(eng.DEMO_GT), exist_ok=True)
        with open(eng.DEMO_GT, "w", encoding="utf-8") as f:
            json.dump(gt, f, indent=1, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        print(f"baseline written: {eng.DEMO_GT} - review it before committing (reviewed_by is empty)")
    return 1 if s["counts"].get("FAIL") else 0


if __name__ == "__main__":
    sys.exit(main())
