"""Format coverage over the real-world corpus (tests/corpus): every document / mail sample is ingested through the
CLI into one case, the source is deleted, and each file's support level is measured (tools/coverage_report.py).

* test_baseline[...]  — a file must not drop below its recorded `min` level (regression guard).
* test_target[...]    — xfail (with the recorded reason) while a file is below its `target` level (default Full).
* corpus integrity    — sha256 / size / licence of every corpus file match tests/corpus/manifest.json.

When support improves, raise the baselines with:  python tools/coverage_report.py --update-expected
(writes tests/corpus/expected.json and docs/FORMATS.md). To pin a better reason for a known gap, set
"reason_fixed" on the entry in expected.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, "tests", "corpus")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import coverage_report as cr  # noqa: E402

MANIFEST = cr.corpus_manifest()
EXPECTED = cr.load_expected()
PATHS = [m["path"] for m in MANIFEST]
ALLOWED_LICENCES = {"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause", "CC0-1.0", "Public-Domain"}
MAX_CORPUS_BYTES = 40 * 1024 * 1024
OCR_DEPENDENT = {"files/other/testOCR.pdf"}


def _ocr_available() -> bool:
    try:
        from analyser.extract import ocr
        return bool(ocr.available_engines())
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="session")
def coverage():
    rep = cr.run(ocr=True)
    return {r["path"]: r for r in rep["rows"]}


def _ids(p: str) -> str:
    return p.split("/", 1)[1]


# ------------------------------------------------------------------ corpus integrity (fast)
def test_corpus_manifest_matches_files():
    on_disk = set()
    for d, _, fs in os.walk(os.path.join(CORPUS, "files")):
        for f in fs:
            on_disk.add(os.path.relpath(os.path.join(d, f), CORPUS).replace(os.sep, "/"))
    assert on_disk == set(PATHS), {"unlisted": sorted(on_disk - set(PATHS)), "missing": sorted(set(PATHS) - on_disk)}
    total = 0
    for m in MANIFEST:
        with open(os.path.join(CORPUS, *m["path"].split("/")), "rb") as f:
            data = f.read()
        assert hashlib.sha256(data).hexdigest() == m["sha256"], m["path"]
        assert len(data) == m["size"], m["path"]
        assert m["licence"] in ALLOWED_LICENCES, (m["path"], m["licence"])
        assert m["source"], m["path"]
        if m["origin"] == "real-world":
            assert m["source"].startswith("https://raw.githubusercontent.com/"), m["path"]
        total += len(data)
    assert total < MAX_CORPUS_BYTES, total


def test_expected_covers_corpus():
    missing = [p for p in PATHS if p not in EXPECTED]
    assert not missing, f"no baseline for {missing}: run python tools/coverage_report.py --update-expected"
    for p, e in EXPECTED.items():
        assert e["min"] in cr.LEVELS and e.get("target", "Full") in cr.LEVELS, p


def test_windows_safe_names():
    bad = [p for p in PATHS if any(c in p for c in ':*?"<>|')]
    assert not bad, bad


# ------------------------------------------------------------------ support levels (one ingest per session)
@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_baseline(coverage, path):
    exp = EXPECTED.get(path)
    if exp is None:
        pytest.skip("no baseline yet")
    if path in OCR_DEPENDENT and not _ocr_available():
        pytest.skip("needs an OCR engine")
    r = coverage[path]
    got, want = cr.level_index(r["level"]), cr.level_index(exp["min"])
    assert got >= want, (f"{path} regressed: {r['level']} < baseline {exp['min']} ({r['level_why']}; "
                         f"status={r['status']} {r.get('status_detail')}; mime={r['mime']}; text={r['text_chars']}; "
                         f"children={r['children']}; viewer={r.get('render_kind')} {r.get('render_error') or ''})")


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_target(coverage, path):
    exp = EXPECTED.get(path) or {}
    target = exp.get("target", "Full")
    r = coverage[path]
    if cr.level_index(r["level"]) < cr.level_index(target):
        pytest.xfail(f"{r['format']}: {r['level']} < {target} — {exp.get('reason_fixed') or r['level_why']}")


def test_case_is_self_contained(coverage):
    """Rendering happens after the source folder was deleted: nothing may fail with a missing-native error."""
    bad = [p for p, r in coverage.items() if r.get("render_reason") == "native_missing"
           or "not in the case store" in str(r.get("render_error") or "")]
    assert not bad, bad
