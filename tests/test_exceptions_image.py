"""Exception-report reconciliation of disk-image evidence (analyser/features/exceptions.py + ingest/scan_totals.py).

Regression: the virtual "[Unallocated clusters]" item (and carved / slack / metadata-carved / VSS items) were counted
as source files while the scan never counted them, so "Bytes recorded at scan" differed on every image ingest.
Derived items are now reconciled on their own lines and the scan totals are compared category by category;
a real difference must still show.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import sqlite3

import pytest

from analyser.core.case import Case
from analyser.features import exceptions as X
from analyser.ingest import add_evidence, run_job
from test_image_ingest import _ingest as fake_ingest  # noqa: F401  (fake image engine helpers)
from test_image_ingest import engine  # noqa: F401  pytest fixture
from validation import image_validation as iv

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    d = tmp_path_factory.mktemp("img")
    src = d / "synth_mbr.raw"
    with gzip.open(os.path.join(FIX, "synth_mbr.raw.gz"), "rb") as g, open(src, "wb") as o:
        shutil.copyfileobj(g, o)
    return str(src)


@pytest.fixture(scope="module")
def planted(raw, tmp_path_factory):
    out = str(tmp_path_factory.mktemp("carve") / "carve_test.raw")
    iv.build_carving_image(raw, out)
    return out


def _run(tmp_path, path, options):
    case = Case.create(str(tmp_path / "ws"), "Image recon", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, path, "Disk", None, {"workers": 0, "ocr": False, **options}, "tester",
                           kind="image")
    case.close()
    run_job(cp, job)
    return cp, ev, job


def _summary(cp):
    case = Case(cp, readonly=True)
    try:
        return X.compute(case)["summary"]
    finally:
        case.close()


def _con(cp):
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    return con


def _bad(e):
    return {c["check"]: c for c in e["checks"] if not c["ok"]}


def _checks(e):
    return {c["check"]: c for c in e["checks"]}


def _derived(e):
    return {d["key"]: d for d in e["derived"]}


def test_image_full_profile_balances_with_unallocated_item(tmp_path, raw):
    cp, ev, job = _run(tmp_path, raw, {"image_profile": "full"})
    s = _summary(cp)
    e = s["evidence"][0]
    assert not _bad(e), _bad(e)
    assert e["balanced"] and s["reconciliation_balanced"]
    d = _derived(e)
    assert d["unallocated"]["count"] >= 1 and d["unallocated"]["bytes"] > 0 and d["unallocated"]["explain"]
    # the virtual item is not a source file and not a processing exception
    con = _con(cp)
    un = con.execute("SELECT COUNT(*), SUM(size) FROM items WHERE name='[Unallocated clusters]'").fetchone()
    assert (un[0], un[1]) == (d["unallocated"]["count"], d["unallocated"]["bytes"])
    tot = con.execute("SELECT COUNT(*), SUM(size) FROM items WHERE evidence_id=? AND is_dir=0 AND archive_depth=0",
                      (ev,)).fetchone()
    assert e["source_files"] + e["derived_items"] == tot[0]
    assert e["source_bytes"] + e["derived_bytes"] == tot[1]
    assert not any("[Unallocated clusters]" in (r or "") for r in
                   [x["vpath"] for x in X.compute(Case(cp, readonly=True))["rows"]])
    c = _checks(e)
    assert c["Unallocated clusters (virtual items) recorded at scan = in the manifest (bytes)"]["ok"]
    assert c["File-system bytes recorded at scan = bytes of source files in the manifest, excluding alternate "
             "data streams"]["ok"]
    res = json.loads(con.execute("SELECT result FROM jobs WHERE id=?", (job,)).fetchone()[0])
    assert res["scan_totals"]["complete"] and res["scan_totals"]["categories"]["unallocated"]["items"] >= 1


def test_full_carve_balances_and_alteration_shows(tmp_path, planted):
    cp, ev, job = _run(tmp_path, planted, {"image_profile": "full_carve"})
    e = _summary(cp)["evidence"][0]
    assert not _bad(e), _bad(e)
    d = _derived(e)
    assert d["carved"]["count"] > 0 and d["unallocated"]["count"] >= 1
    assert _checks(e)["Carved files + file slack + metadata carving recorded at scan = in the manifest (count)"]["ok"]
    # a deliberately altered count / size is still reported
    con = _con(cp)
    res = json.loads(con.execute("SELECT result FROM jobs WHERE id=?", (job,)).fetchone()[0])
    res["scan_totals"]["categories"]["carving"]["items"] += 1
    con.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(res), job))
    con.execute("UPDATE items SET size=size+7 WHERE id=(SELECT MIN(id) FROM items WHERE "
                "name='[Unallocated clusters]')")
    con.commit()
    con.close()
    s = _summary(cp)
    bad = _bad(s["evidence"][0])
    assert "Carved files + file slack + metadata carving recorded at scan = in the manifest (count)" in bad
    assert "Unallocated clusters (virtual items) recorded at scan = in the manifest (bytes)" in bad
    assert "Recorded evidence size = bytes of source files + derived items" in bad
    assert not s["reconciliation_balanced"] and s["totals"]["failed_checks"] >= 3


def test_on_demand_carve_job_adds_to_scan_record(tmp_path, planted):
    from analyser.ingest.carve_ingest import create_carve_job
    cp, ev, _ = _run(tmp_path, planted, {"image_profile": "full"})
    case = Case(cp)
    job = create_carve_job(case, ev, "tester", {"types": ["jpeg", "png", "pdf"]})
    case.close()
    run_job(cp, job)
    e = _summary(cp)["evidence"][0]
    assert not _bad(e), _bad(e)
    assert _derived(e)["carved"]["count"] > 0
    assert len(e["scan"]["jobs"]) == 2


def test_altered_file_system_size_shows(tmp_path, raw):
    cp, ev, _ = _run(tmp_path, raw, {"image_profile": "full"})
    con = _con(cp)
    iid = con.execute("SELECT i.id FROM items i JOIN fs_meta f ON f.item_id=i.id WHERE i.evidence_id=? AND "
                      "i.is_dir=0 AND i.archive_depth=0 AND f.stream IS NULL AND i.size>0 AND "
                      "f.volume_id NOT LIKE 'vss%' AND (i.meta IS NULL OR (json_extract(i.meta, '$.virtual') IS NULL "
                      "AND json_extract(i.meta, '$.metacarved') IS NULL AND json_extract(i.meta, '$.carved') IS NULL)) "
                      "ORDER BY i.id LIMIT 1", (ev,)).fetchone()[0]
    con.execute("UPDATE items SET size=size+1 WHERE id=?", (iid,))
    con.commit()
    con.close()
    bad = _bad(_summary(cp)["evidence"][0])
    assert "File-system bytes recorded at scan = bytes of source files in the manifest, excluding alternate data " \
           "streams" in bad


def test_legacy_job_without_category_totals(tmp_path, raw):
    cp, ev, job = _run(tmp_path, raw, {"image_profile": "full"})
    con = _con(cp)
    res = json.loads(con.execute("SELECT result FROM jobs WHERE id=?", (job,)).fetchone()[0])
    res.pop("scan_totals")
    con.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(res), job))
    con.commit()
    e = _summary(cp)["evidence"][0]
    assert not _bad(e), _bad(e)
    legacy = [c for c in e["checks"] if c["check"].startswith("Bytes recorded at scan")]
    assert len(legacy) == 1 and legacy[0]["ok"] and "unallocated" in legacy[0]["note"]
    res["bytes"] += 1
    con.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(res), job))
    con.commit()
    con.close()
    assert any(k.startswith("Bytes recorded at scan") for k in _bad(_summary(cp)["evidence"][0]))


def test_vss_files_reconciled_separately(tmp_path, engine):  # noqa: F811
    cp, ev, _ = fake_ingest(tmp_path, {"include_vss": True})
    e = _summary(cp)["evidence"][0]
    assert not _bad(e), _bad(e)
    d = _derived(e)
    assert d["vss"]["count"] >= 1
    assert _checks(e)["Volume shadow copy files recorded at scan = in the manifest (count)"]["ok"]


def test_resumed_scan_carries_over(tmp_path, engine):  # noqa: F811
    cp, ev, job = fake_ingest(tmp_path)
    c = Case(cp)
    c.db.execute("UPDATE jobs SET status='queued', pid=NULL WHERE id=?", (job,))
    c.db.commit()
    c.close()
    run_job(cp, job)
    e = _summary(cp)["evidence"][0]
    assert not _bad(e), _bad(e)
    assert e["scan"]["carried_over"]


def test_report_explains_derived_items(tmp_path, raw):
    cp, _, _ = _run(tmp_path, raw, {"image_profile": "full"})
    case = Case(cp, readonly=True)
    try:
        data = X.compute(case)
        blocks = X.summary_blocks(data, full_list=False, list_cap=10)
        text = json.dumps(blocks)
        assert "Unallocated clusters (virtual items)" in text and "not a file" in text
        xb = X.build_file(case, "xlsx", 1767225600.0, data=data)
        assert xb[:2] == b"PK"
    finally:
        case.close()
