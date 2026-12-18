"""External reference-data validation harness (validation/reference, tools/validate_reference.py).

The public reference images are not in the repository; the end-to-end tests use the synthetic self-test definition
(tests/fixtures/images/synth_gpt_fat32.raw.gz). Set CA_REFDATA_DIR to a folder with the downloaded DFTT zips to
also run the DFTT definitions (slow-ish, network-free).
"""
from __future__ import annotations

import copy
import json
import os
import zipfile

import pytest

from validation.reference import harness as H

ROOT = H.ROOT


def test_every_definition_is_valid_and_cites_sources():
    ds = H.list_datasets()
    assert len(ds) >= 20
    assert not [d for d in ds if str(d.get("title", "")).startswith("INVALID")]
    for d in ds:
        full = H.load_dataset(d["id"])
        for c in full["checks"]:
            assert c.get("source"), (d["id"], c["id"])
        if full["status"] == "answer-key-transcribed":
            # transcribed DFTT keys: every image whose page states a hash carries it, plus the page's provenance
            assert full["answer_key"]["url"].startswith("https://") and len(full["answer_key"]["sha256"]) == 64
            assert all(spec.get("sha256") for spec in full["images"].values())
        if full["status"] == "answer-key-pending":
            # nothing invented: pending datasets carry no expected hashes or values, only manual review items
            assert all(not (spec.get("published") or {}) for spec in full["images"].values())
            assert {c["type"] for c in full["checks"]} == {"manual"}


def test_dftt_values_match_published_pages():
    """Spot-check transcribed values against the DFTT pages (retrieved 2026-12-18)."""
    d6 = H.load_dataset("dftt-06-fat-undelete")
    assert d6["images"]["main"]["published"]["md5"] == "4aeb06ecd361777242ab78735d51ace6"
    f = {c["path"]: c for c in d6["checks"] if c["type"] == "fs_file" and c.get("md5")}
    assert f["\\sing.dat"]["md5"] == "59b20779f69ff9f0ac5fcd2c38835a79" and f["\\sing.dat"]["size"] == 780
    assert "c4f3b9a0f17d464f4fc61b94ecf6cc21" in f["\\frag1.dat"]["known_incorrect"]
    d11 = H.load_dataset("dftt-11-carve-fat")
    c = {x["id"]: x for x in d11["checks"]}
    assert c["C01"]["md5"] == "e72f388b36f9370f19696b164c308482" and c["C01"]["offset"] == 281 * 512
    assert c["C03"]["expectation"] == "informational"          # deliberately corrupted JPEG
    d1 = H.load_dataset("dftt-01-extended-partition")
    starts = [v["start_sector"] for v in d1["checks"][0]["expected"]]
    assert starts == [63, 52416, 104832, 157311, 209727, 262143]


def test_definition_rules_reject_unsourced_values():
    d = copy.deepcopy(H.load_dataset("synthetic-selftest"))
    d["checks"][0].pop("source")
    d["checks"][1]["md5"] = "NOT-HEX"
    d["checks"].append({"id": "X", "type": "keyword", "title": "t", "term": "x", "source": "s"})
    d["images"]["main"]["published_source"] = None
    probs = " ".join(H.check_definition(d))
    assert "F01: 'source'" in probs and "lowercase hex" in probs and "expect_in" in probs
    assert "published_source" in probs


def test_path_matching_and_posix_translation():
    assert H.path_matches("\\dir1\\dir2\\frag3.dat", "/_ir1/dir2/frag3.dat", fat_deleted=True)
    assert not H.path_matches("\\dir1\\frag3.dat", "/_ir1/frag3.dat")
    assert not H.path_matches("/file1.dat", "/file11.dat", fat_deleted=True)
    assert H.path_matches("/Mult1.dat:ADS", "/mult1.dat:ADS")
    import re
    rx = H.posix_to_python("f[a-z]r[0-9]?s[[:space:]]*t")
    assert re.search(rx, "xx first yy") and re.search(H.posix_to_python("f[[:alpha:]]rst"), "first")


def test_resolve_image_from_zip_folder_and_file(tmp_path):
    z = tmp_path / "dl" / "pack.zip"
    z.parent.mkdir()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("pack/../evil/img.dd", b"x" * 10)        # member path is never used for the output name
        zf.writestr("pack/readme.txt", b"r")
    spec = {"file": "img.dd"}
    work = tmp_path / "work"
    p, how = H.resolve_image(spec, str(z), [], str(work))
    assert open(p, "rb").read() == b"x" * 10 and os.path.dirname(p) == str(work / "images")
    assert "extracted" in how
    assert H.locate_image(spec, None, [str(z.parent)]) == str(z)
    assert H.locate_image({"file": "nothere.dd"}, None, [str(z.parent)]) is None
    with pytest.raises(FileNotFoundError):
        H.resolve_image({"file": "nothere.dd"}, None, [str(z.parent)], str(work))


def _run(tmp_path, ds, formats=("json", "html")):
    return H.run(ds, out_dir=str(tmp_path / "out"), formats=formats)


def test_selftest_end_to_end_report(tmp_path):
    rep = _run(tmp_path, "synthetic-selftest", formats=("json", "html", "pdf"))
    res = {c["id"]: c["result"] for c in rep["test_cases"]}
    assert rep["summary"]["verdict"] == "PASS", [c for c in rep["test_cases"] if c["result"] == "FAIL"]
    for k in ("HASH-main-SHA256", "PROC-main", "F01", "F04", "F05", "K01", "K02"):
        assert res[k] == "PASS", k
    assert res["M01"] == "MANUAL" and res["V01"] == "INFO"
    fmts = {f["format"]: f for f in rep["files"]}
    assert set(fmts) == {"json", "html", "pdf"}
    js = json.load(open(fmts["json"]["path"], encoding="utf-8"))
    assert js["tool"]["build"]["full_version"] and js["machine"]["cpu_count"] and js["settings"]["image_profile"]
    assert js["dataset"]["definition_sha256"] and js["timing"]["process_s"] >= 0
    page = open(fmts["html"]["path"], encoding="utf-8").read()
    assert "Reference Data Validation Report" in page and "Sign-off" in page and "Git commit" in page
    assert open(fmts["pdf"]["path"], "rb").read(5) == b"%PDF-"


def test_wrong_expectations_fail_and_wrong_image_skips(tmp_path):
    d = copy.deepcopy(H.load_dataset("synthetic-selftest"))
    for c in d["checks"]:
        if c["id"] == "F02":
            c["sha256"] = "0" * 64
    d["checks"].append({"id": "K99", "type": "keyword", "title": "absent term", "term": "zz-not-in-image-zz",
                        "expect_in": ["/Docs/A.TXT"], "source": "test"})
    rep = _run(tmp_path / "a", d)
    res = {c["id"]: c for c in rep["test_cases"]}
    assert res["F02"]["result"] == "FAIL" and res["K99"]["result"] == "FAIL"
    assert rep["summary"]["verdict"] == "FAIL"

    d2 = copy.deepcopy(H.load_dataset("synthetic-selftest"))
    d2["images"]["main"]["published"] = {"sha256": "1" * 64}
    rep2 = _run(tmp_path / "b", d2)
    res2 = {c["id"]: c["result"] for c in rep2["test_cases"]}
    assert res2["HASH-main-SHA256"] == "FAIL" and res2["F01"] == "SKIP" and "PROC-main" not in res2


def test_cli_list_and_check(capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("validate_reference", os.path.join(ROOT, "tools",
                                                                                     "validate_reference.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.main(["--check-definitions"]) == 0
    out = capsys.readouterr().out
    assert "dftt-07-ntfs-undelete" in out and "definitions: OK" in out
    assert m.main([]) == 2


@pytest.mark.skipif(not os.environ.get("CA_REFDATA_DIR"), reason="set CA_REFDATA_DIR to the downloaded DFTT zips")
def test_dftt_ntfs_undelete_with_downloaded_image(tmp_path):
    rep = H.run("dftt-07-ntfs-undelete", out_dir=str(tmp_path), search_dirs=[os.environ["CA_REFDATA_DIR"]],
                formats=("json",))
    assert rep["summary"]["verdict"] == "PASS"
