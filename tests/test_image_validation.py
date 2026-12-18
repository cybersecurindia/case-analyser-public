"""Disk-image validation runner (validation/image_validation.py): every fixture image with known truth is compared
with the engine; carving recall/precision on the planted image; JSON + Markdown report for tools/validate.py."""
from __future__ import annotations

import json
import os

import pytest

from validation import image_validation as iv


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("imgval")
    return iv.run(str(out)), out


def test_report_all_pass(report):
    rep, _ = report
    fails = [(c["id"], c["expected"], c["actual"], c["notes"]) for c in rep["test_cases"] if c["result"] != "PASS"]
    assert not fails, fails
    assert rep["summary"]["verdict"] == "PASS" and rep["summary"]["total"] >= 90


def test_report_covers_every_aspect(report):
    rep, _ = report
    ids = {c["id"] for c in rep["test_cases"]}
    for suffix in ("-LIST", "-SIZE", "-DEL", "-SHA", "-TIME", "-ADS"):
        assert any(i.endswith(suffix) for i in ids), suffix
    for i in ("IM-synth_mbr_E01-ACQ", "IM-synth_mbr_E01-VER", "IM-synth_mbr_raw-PT", "IM-DF-EWF-ACQ", "IM-DF-GPT",
              "IM-PT-mbr.raw", "IM-DF-VSS", "IM-DF-NTFS-ADS", "IM-CV-RECALL", "IM-CV-PARTIAL", "IM-CV-PRECISION",
              "IM-CV-INGEST", "IM-CV-SQLITE"):
        assert i in ids, i
    for c in rep["test_cases"]:      # engine report format (validation/engine.py tc())
        assert {"id", "suite", "title", "requirement", "method", "expected", "actual", "result", "source",
                "notes"} <= set(c) and c["suite"] == "images"
    apfs = next(c for c in rep["test_cases"] if c["id"].startswith("IM-DF-apfs"))
    assert "experimental" in apfs["notes"]


def test_carving_metrics(report):
    rep, _ = report
    m = rep["metrics"]["carving"]
    assert m["intact_recall"] == 1.0 and m["precision"] == 1.0 and m["partial_flagged"] == m["partial_total"]
    ig = rep["metrics"]["carving_ingest"]
    assert ig["duplicate_items"] == ig["duplicates_marked"] == 1 and ig["intact_in_case"] == ig["intact_total"]
    assert ig["sqlite_deleted_rows_recovered"] >= ig["sqlite_deleted_rows"] // 2


def test_report_files(report):
    rep, out = report
    js = [f for f in rep["files"] if f.endswith(".json")][0]
    md = [f for f in rep["files"] if f.endswith(".md")][0]
    assert os.path.dirname(js) == str(out)
    with open(js, encoding="utf-8") as f:
        d = json.load(f)
    assert d["format"] == "case-analyser-image-validation" and d["test_cases"]
    text = open(md, encoding="utf-8").read()
    assert "| IM-CV-RECALL |" in text and "## Carving" in text


def test_suite_appends_engine_cases(tmp_path):
    cases: list = []
    m = iv.suite_images(cases, str(tmp_path), carving=False)
    assert not ({"carving", "carving_ingest"} & set(m)) and cases and all(c["result"] == "PASS" for c in cases)


def test_fixtures_untouched(tmp_path):
    before = {n: os.path.getmtime(os.path.join(iv.FIX, n)) for n in os.listdir(iv.FIX)}
    iv.expand_fixtures(str(tmp_path))
    assert {n: os.path.getmtime(os.path.join(iv.FIX, n)) for n in os.listdir(iv.FIX)} == before
