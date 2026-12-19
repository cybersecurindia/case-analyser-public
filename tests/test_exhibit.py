"""Exhibit / technical details report (analyser/features/exhibit.py, docs/validation/exhibit.md).

Synthetic inputs only: the E01 fixture tests/fixtures/images/synth_mbr.E01 (opened read-only, mtime + sha256
asserted unchanged), an E01 made by analyser/acquire from a generated disk, a folder evidence, a synthetic UFDR
(tests/fixtures/ufdr/make_ufdr.py) added as single-file mobile evidence."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import struct
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from analyser.core.case import Case
from analyser.features import exhibit as X
from analyser.ingest import add_evidence, run_job
from analyser.ingest import image_ingest as ii

pyewf = pytest.importorskip("pyewf")

ROOT = os.path.dirname(os.path.abspath(__file__))
E01 = os.path.join(ROOT, "fixtures", "images", "synth_mbr.E01")
sys.path.insert(0, os.path.join(ROOT, "fixtures", "ufdr"))
import make_ufdr as M  # noqa: E402

PW = "Harbour-S3cret!"
RK = "123456-234567-345678-456789-567890-678901-789012-890123"


def _sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def _rows(ex, key):
    """{label: value} of every kv part of a section."""
    out = {}
    for s in ex["sections"]:
        if s["key"] == key:
            for p in s["parts"]:
                if p["type"] == "kv":
                    for r in p["rows"]:
                        out.setdefault(r["k"], r["v"])
    return out


def _parts(ex, key):
    return [p for s in ex["sections"] if s["key"] == key for p in s["parts"]]


def _sources(ex):
    return [p.get("source") for s in ex["sections"] for p in s["parts"] if p["type"] in ("kv", "table")]


def _make_disk(path, size=4 * 1024 * 1024, seed=3):
    """MBR + one FAT16 partition at sector 2048 (boot sector only; enough for the boot-sector values)."""
    b = bytearray(size)
    b[446:462] = bytes([0x00, 0, 0, 0, 0x06, 0, 0, 0]) + struct.pack("<II", 2048, 4096)
    b[510:512] = b"\x55\xaa"
    bs = bytearray(512)
    bs[0:3] = b"\xeb\x3c\x90"
    bs[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, 512, 4, 1, 2, 512, 4096, 0xF8, 8, 32, 64, 0, 0)
    bs[38] = 0x29
    struct.pack_into("<I", bs, 39, 0x1234ABCD)
    bs[43:54] = b"EXHIBITTEST"
    bs[54:62] = b"FAT16   "
    bs[510:512] = b"\x55\xaa"
    b[2048 * 512:2048 * 512 + 512] = bs
    b[3 * 1024 * 1024:3 * 1024 * 1024 + 4096] = random.Random(seed).randbytes(4096)
    with open(path, "wb") as f:
        f.write(b)
    return bytes(b)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("exhibit")
    fix_before = (os.path.getmtime(E01), _sha(E01))
    c = Case.create(str(tmp / "case"), "exhibit")
    c.set_info("examiner", "SI Rao")
    # 1. disk image (E01 fixture) with a password + BitLocker recovery key in the options (must never be printed)
    ev_img, _ = ii.add_image_evidence(c, E01, "Seized laptop disk", "Ravi Kestrel",
                                      {"passwords": [PW], "bitlocker_keys": [RK]}, "SI Rao")
    # 2. folder evidence
    folder = tmp / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("synthetic note")
    ev_dir, job_dir = add_evidence(c, str(folder), "Office folder", "Ravi Kestrel", {"workers": 0, "ocr": False},
                                   "SI Rao")
    # 3. single-file mobile extraction (synthetic UFDR)
    u = tmp / "phone.ufdr"
    M.build(str(u))
    ev_mob, job_mob = add_evidence(c, str(u), "Phone", "Ravi Kestrel", {"workers": 0, "ocr": False}, "SI Rao")
    # 4. E01 made by analyser/acquire (our acquisition log JSON next to it)
    from analyser.acquire import engine as AE
    from analyser.acquire.sources import FileSource
    raw = tmp / "usb.raw"
    _make_disk(str(raw))
    out = tmp / "images"
    out.mkdir()
    src = FileSource(str(raw), sector_size=512)
    src.info.update({"model": "SYNTH USB STICK", "serial": "SN-EXH-0001", "bus": "USB", "removable": True})
    rec = AE.acquire(src, {"format": "e01", "dest_dir": str(out), "name": "usb", "compression_level": 1,
                           "segment_size": 0, "retries": 0, "verify": True,
                           "metadata": {"case_number": "CR-9/2026", "evidence_number": "EXH-7",
                                        "examiner": "SI Rao", "description": "Synthetic USB", "notes": ""}})
    src.close()
    AE.write_record(rec, pdf=False)
    c.audit("acquire." + rec["status"], actor="SI Rao", target=rec["image_path"],
            detail={"status": rec["status"], "image": rec["image_path"], "hashes": rec["acquisition_hashes"],
                    "verification": (rec.get("verification") or {}).get("result"), "bad_sectors": 0,
                    "log": rec.get("log_txt"), "log_sha256": rec.get("log_sha256")})
    ev_acq, job_acq = ii.add_image_evidence(c, rec["image_path"], "USB stick", None, {"image_profile": "triage"},
                                            "SI Rao")
    c.db.commit()
    cp = c.path
    c.close()
    for j in (job_dir, job_mob, job_acq):
        run_job(cp, j)
    c = Case(cp)
    yield {"case": c, "path": cp, "img": ev_img, "dir": ev_dir, "mob": ev_mob, "acq": ev_acq, "rec": rec,
           "fix_before": fix_before, "tmp": tmp}
    c.close()


@pytest.fixture(scope="module")
def data(env):
    return X.build(env["case"])


def _ex(data, ev):
    return next(e for e in data["evidence"] if e["evidence_id"] == ev)


# ============================================================================================== model
def test_kinds_and_identity(env, data):
    kinds = {e["evidence_id"]: e["kind"] for e in data["evidence"]}
    assert kinds == {env["img"]: "disk_image", env["dir"]: "folder", env["mob"]: "mobile_file",
                     env["acq"]: "disk_image"}
    ident = _rows(_ex(data, env["img"]), "identity")
    assert ident["Label"] == "Seized laptop disk" and ident["Custodian"] == "Ravi Kestrel"
    assert ident["Added by"] == "SI Rao" and ident["Kind"] == "Disk image"
    assert ident["Exhibit / evidence number (acquisition)"] == "EV-01"            # from the E01 header
    assert ident["Description (acquisition)"] == "Synthetic test disk"
    assert ident["Source path at processing"] == E01


def test_e01_header_device_image_and_volumes(env, data):
    ex = _ex(data, env["img"])
    dev = _rows(ex, "device")
    assert dev["Capacity"] == "44,040,192 bytes (42.00 MiB) = 86,016 sectors of 512 bytes"
    assert dev["Sector size"] == "512 bytes" and dev["Media type"] == "fixed"
    assert dev["Serial number"] is None and dev["Make / model"] is None and dev["Interface (bus)"] is None
    img = _rows(ex, "image")
    assert img["Format"].startswith("EWF") and img["Acquisition case number"] == "CASE-2023-001"
    hashes = next(p for p in _parts(ex, "image") if p.get("title") == "Hashes")
    assert ["MD5", "cb826c5609834140f197483fa2b3a3df", None, "not computed"] in hashes["rows"]
    assert img["Verification status"].startswith("not_run") and img["Statement"] == "Image not re-verified by this tool."
    segs = next(p for p in _parts(ex, "image") if p.get("title") == "Segments")
    assert segs["rows"][0][2] == f"{os.path.getsize(E01):,} bytes ({os.path.getsize(E01) / 1024:.2f} KiB)"
    vol = _rows(ex, "volumes")
    assert vol["Partition table"] == "MBR (DOS partition table)" and vol["Volumes listed"] == "5"
    layout = next(p for p in _parts(ex, "volumes") if p.get("title") == "Layout")
    assert layout["rows"][0][:5] == ["Partition 1 (NTFS)", "2,048", "26,623", "24,576", "1,048,576 / 12,582,912"]
    gaps = next(p for p in _parts(ex, "volumes") if p.get("title") == "Space not covered by a listed partition")
    assert gaps["rows"][0] == ["0", "2,047", "2,048", "0", "1,048,576"]
    assert gaps["rows"][-1] == ["83,968", "86,015", "2,048", "42,991,616", "1,048,576"]
    p1 = next(p for p in _parts(ex, "volumes") if p.get("title") == "Partition 1 (NTFS)")
    r = {x["k"]: x["v"] for x in p1["rows"]}
    assert r["Start"] == "sector 2,048 (byte 1,048,576)" and r["Cluster / block size"] == "4,096 bytes"
    assert r["File-system serial number"] and "NTFS boot sector" in p1["source"]
    p5 = next(p for p in _parts(ex, "volumes") if p.get("title") == "Partition 5 (FAT)")
    assert {x["k"]: x["v"] for x in p5["rows"]}["Volume label"] == "SYNTHFAT16"


def test_boot_sector_values_match_independent_reader(env, data):
    """Cluster size / serial of the FAT partition agree with libewf + a direct read of the boot sector bytes."""
    h = pyewf.handle()
    h.open(pyewf.glob(E01))
    h.seek(20971520)
    b = h.read(512)
    h.close()
    spc, bps = b[13], struct.unpack_from("<H", b, 11)[0]
    ser = struct.unpack_from("<I", b, 39)[0]
    p5 = next(p for p in _parts(_ex(data, env["img"]), "volumes") if p.get("title") == "Partition 5 (FAT)")
    r = {x["k"]: x["v"] for x in p5["rows"]}
    assert r["Cluster / block size"] == f"{spc * bps:,} bytes"
    assert r["File-system serial number"] == f"{ser >> 16:04X}-{ser & 0xFFFF:04X}"


def test_not_recorded_without_image_read(env):
    d = X.build(env["case"], [env["img"]], read_image=False)
    p1 = next(p for p in _parts(d["evidence"][0], "volumes") if p.get("title") == "Partition 1 (NTFS)")
    r = {x["k"]: x["v"] for x in p1["rows"]}
    assert r["Cluster / block size"] is None and r["File-system serial number"] is None
    assert "not recorded" in p1["source"]


def test_parse_boot_units():
    assert X.parse_boot("ntfs", b"\0" * 512) == {}
    assert X.parse_boot("hfs", b"\0" * 4096) == {}
    assert X.parse_boot("fat", b"") == {}
    assert X.bytes_sectors(1000, 512) == "1,000 bytes = 1 sectors of 512 bytes + 488 bytes"
    assert X.size_text(None) is None and X.size_text(2048) == "2,048 bytes (2.00 KiB)"


def test_our_acquisition_record(env, data):
    ex = _ex(data, env["acq"])
    rec = env["rec"]
    devp = [p for p in _parts(ex, "device") if p.get("title") == "Drive as recorded by this tool at acquisition"]
    assert devp, "acquisition log not found"
    r = {x["k"]: x["v"] for x in devp[0]["rows"]}
    assert r["Make / model"] == "SYNTH USB STICK" and r["Serial number"] == "SN-EXH-0001"
    assert r["Interface (bus)"] == "USB" and r["Removable"] == "yes"
    log_json = rec["log_json"]
    assert f"SHA-256 {_sha(log_json)}" in devp[0]["source"] and "matches the hash recorded" in devp[0]["source"]
    acq = next(p for p in _parts(ex, "image") if p.get("title") == "Acquisition by this tool")
    a = {x["k"]: x["v"] for x in acq["rows"]}
    assert a["Acquisition SHA-256"] == rec["acquisition_hashes"]["sha256"] and a["Read-back verification"] == "match"
    assert a["Bad sectors (zero-filled)"] == "0"
    aud = next(p for p in _parts(ex, "image") if p.get("title") == "Acquisition recorded in the case audit trail")
    assert aud["source"].startswith("case audit row #")
    segs = next(p for p in _parts(ex, "image") if p.get("title") == "Segments")
    assert segs["rows"][0][3] == "acquisition log"
    assert _rows(ex, "identity")["Exhibit / evidence number (acquisition)"] == "EXH-7"
    p1 = next(p for p in _parts(ex, "volumes") if p.get("title", "").startswith("Partition 1"))
    r = {x["k"]: x["v"] for x in p1["rows"]}
    assert r["File-system serial number"] == "1234-ABCD" and r["Cluster / block size"] == "2,048 bytes"
    assert r["Volume label"] == "EXHIBITTEST"
    proc = _rows(ex, "processing")
    assert proc["Image processing profile"] == "triage" and proc["Ingest job(s)"].endswith("done")
    # the log JSON SHA-256 is compared with the audit record: tampering is shown
    with open(log_json, "a", encoding="utf-8") as f:
        f.write(" ")
    try:
        d2 = X.build(env["case"], [env["acq"]], read_image=False)
        devp = [p for p in _parts(d2["evidence"][0], "device") if p.get("title", "").startswith("Drive as recorded")]
        assert "DIFFERS from the hash recorded" in devp[0]["source"]
    finally:
        with open(log_json, "rb+") as f:
            f.truncate(os.path.getsize(log_json) - 1)


def test_folder_evidence(env, data):
    ex = _ex(data, env["dir"])
    keys = [s["key"] for s in ex["sections"]]
    assert keys == ["identity", "device", "processing"]
    assert ex["sections"][1]["parts"][0]["type"] == "note"
    proc = _rows(ex, "processing")
    assert proc["Source files"] == "1" and proc["Processing exceptions"] == "0" and proc["Reconciliation"] == "balanced"
    assert "Deleted file entries" not in proc
    assert proc["Ingest job(s)"].endswith("done") and proc["Processing finished"]


def test_mobile_single_file(env, data):
    ex = _ex(data, env["mob"])
    assert ex["kind_label"] == "Single-file mobile extraction"
    ph = _rows(ex, "phone")
    assert ph["Model"] == "SM-A515F"
    srcs = [p["source"] for p in _parts(ex, "phone")]
    assert any(re.match(r"(device\.info|phone\.device) record #\d+ \(item #\d+", s) for s in srcs)
    files = next(p for p in _parts(ex, "acquisition_files") if p["type"] == "table")
    row = files["rows"][0]
    u = env["tmp"] / "phone.ufdr"
    assert row[0] == "phone.ufdr"
    assert row[3] == hashlib.md5(u.read_bytes()).hexdigest() and row[5] == _sha(u)
    assert row[4] == hashlib.sha1(u.read_bytes()).hexdigest()


def test_sources_everywhere(data):
    for ex in data["evidence"]:
        for s in _sources(ex):
            assert s and isinstance(s, str), ex["evidence_id"]


def test_no_secrets(env, data):
    blob = json.dumps(data)
    assert PW not in blob and RK not in blob
    opts = next(p for p in _parts(_ex(data, env["img"]), "processing") if p.get("title") == "Processing options")
    assert ["passwords", "[1 supplied]"] in opts["rows"] and ["bitlocker_keys", "[1 supplied]"] in opts["rows"]
    # scrubbing also covers free text that happens to contain a secret
    assert X._scrub({"a": f"x {PW} y"}, [PW]) == {"a": "x [secret withheld] y"}


def test_encryption_how_unlocked_without_secret():
    vol = {"id": "p1", "offset": 1048576, "size": 1048576, "scheme": "gpt", "encrypted": "bitlocker", "unlocked": True,
           "fs_type": "ntfs", "display": "Partition 1 (NTFS)",
           "info": {"encryption": {"type": "bitlocker", "encryption_method": "AES-XTS 128",
                                   "unlocked_with": "recovery password",
                                   "key_protectors": [{"type": "recovery password", "identifier": "x"}]}}}
    s = X._volumes_section({"volumes": json.dumps([vol]), "media_size": 4 * 1048576}, {"sector_size": 512}, {}, False)
    enc = next(p for p in s["parts"] if p.get("title", "").startswith("Encryption"))
    r = {x["k"]: x["v"] for x in enc["rows"]}
    assert r["Encryption"] == "BitLocker" and r["Method"] == "AES-XTS 128" and r["State"] == "unlocked"
    assert r["How it was unlocked"].startswith("recovery password") and "not reproduced" in r["How it was unlocked"]
    locked = dict(vol, unlocked=False, info={"encryption": {"type": "bitlocker"}})
    s = X._volumes_section({"volumes": json.dumps([locked]), "media_size": 4 * 1048576}, {}, {}, False)
    enc = next(p for p in s["parts"] if p.get("title", "").startswith("Encryption"))
    r = {x["k"]: x["v"] for x in enc["rows"]}
    assert r["How it was unlocked"] is None and r["State"].startswith("locked")
    # no sector size recorded: 512 is stated as the parser's value, not hidden
    assert "512 bytes as used by the partition-table parser" in s["parts"][0]["source"]


def test_evidence_untouched(env):
    assert (os.path.getmtime(E01), _sha(E01)) == env["fix_before"]


# ============================================================================================== rendering
def test_determinism_and_formats(env):
    c = env["case"]
    d1 = X.build(c)
    d2 = X.build(c)
    assert json.dumps(d1, sort_keys=True) == json.dumps(d2, sort_keys=True)
    from analyser.features.report_render import render
    gen = 1_800_000_000.0
    m1, m2 = X.document_model(c, d1, gen, "SI Rao"), X.document_model(c, d2, gen, "SI Rao")
    for fmt in ("html", "pdf", "docx"):
        a, b = render(m1, fmt), render(m2, fmt)
        assert a == b, fmt
    html = render(m1, "html").decode("utf-8")
    assert "Technical details of exhibits" in html and "not recorded" in html and "Source: E01 header" in html
    assert PW not in html and RK not in html


def test_report_annex_default_on(env):
    from analyser.features.report_render import build_model, normalise_settings, render
    st = normalise_settings({"title": "Report", "formats": ["html"]})
    assert st["include"]["exhibit"] is True
    m = build_model(env["case"], st, 1, 1_800_000_000.0, "SI Rao")
    heads = [s["heading"] for s in m["sections"]]
    ann = [h for h in heads if "Technical details of exhibits" in h]
    assert len(ann) == 1 and ann[0].startswith("Annex ")
    html = render(m, "html").decode("utf-8")
    assert 'id="exhibit-1"' in html and "Cluster / block size" in html
    off = normalise_settings({"include": {"exhibit": False}})
    m = build_model(env["case"], off, 2, 1_800_000_000.0, "SI Rao")
    assert not any("Technical details" in s["heading"] for s in m["sections"])
    # settings stored before the option existed: no annex (re-rendering an old report does not change it)
    old = normalise_settings({})
    del old["include"]["exhibit"]
    m = build_model(env["case"], old, 3, 1_800_000_000.0, "SI Rao")
    assert not any("Technical details" in s["heading"] for s in m["sections"])


def test_certificate_facts(env):
    f = X.certificate_facts(env["case"], env["mob"])
    assert any(r[0] == "Model" and r[1] == "SM-A515F" for r in f["identity"])
    assert any(h[1] == "SHA-256" and h[2] == _sha(env["tmp"] / "phone.ufdr") for h in f["hashes"])
    f = X.certificate_facts(env["case"], env["img"])
    assert ["image (stored at acquisition)", "MD5", "cb826c5609834140f197483fa2b3a3df",
            "stored: image metadata (E01 hash / digest sections)"] in f["hashes"]
    f = X.certificate_facts(env["case"], env["acq"])
    assert any(r[0] == "Serial number" and r[1] == "SN-EXH-0001" for r in f["identity"])


def test_section63_certificate_uses_exhibit(env):
    from analyser.features.certificate_render import section63
    doc, _facts = section63.build(env["case"], generated_at=1_800_000_000.0, evidence_ids=[env["mob"]])
    txt = json.dumps(doc, ensure_ascii=False)
    assert "SM-A515F" in txt and _sha(env["tmp"] / "phone.ufdr") in txt
    assert PW not in txt


# ============================================================================================== API
def test_api(env):
    from analyser.api.app import create_app
    cp = env["path"]
    ws, cid = os.path.dirname(cp), os.path.basename(cp)[:-5]
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/exhibit")
        assert r.status_code == 200, r.text
        assert len(r.json()["evidence"]) == 4
        r = cl.get(f"/api/cases/{cid}/exhibit/{env['mob']}")
        assert r.status_code == 200 and r.json()["kind"] == "mobile_file"
        assert cl.get(f"/api/cases/{cid}/exhibit/999").status_code == 404
        r = cl.get(f"/api/cases/{cid}/exhibit.pdf", params={"evidence_id": env["img"]})
        assert r.status_code == 200 and r.content[:4] == b"%PDF"
        assert r.headers["x-content-sha256"] == hashlib.sha256(r.content).hexdigest()
        assert cl.get(f"/api/cases/{cid}/exhibit.txt").status_code == 400
        r = cl.post(f"/api/cases/{cid}/exhibit/export", json={"format": "docx", "evidence_id": env["acq"]})
        assert r.status_code == 200, r.text
        j = r.json()
        assert os.path.dirname(j["path"]) == os.path.join(cp, "exports") and _sha(j["path"]) == j["sha256"]
        assert cl.get(j["url"]).status_code == 200
        cl.app.state.ca.audit_flush()
    import sqlite3
    import time
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    for _ in range(100):
        rows = [json.loads(d) for (d,) in con.execute("SELECT detail FROM audit WHERE action='report.exhibit'")]
        if len(rows) >= 2:
            break
        time.sleep(0.05)
    con.close()
    assert {r["delivered"] for r in rows} == {"download", "case exports folder"}
    assert any(r["sha256"] == j["sha256"] for r in rows)
