"""Forensic imaging (analyser/acquire, analyser/features/acquire.py) - docs/validation/acquisition.md.

Synthetic sources only: a generated "disk" (MBR + random + text + zero regions), a reader shim that injects read
errors, a folder tree for logical acquisition. E01 output (own writer) is read back with libewf (pyewf), with the
image engine, and - when installed - checked with ewfverify / ewfinfo (libewf tools)."""
from __future__ import annotations

import fcntl
import hashlib
import os
import random
import shutil
import struct
import subprocess
import threading
import time
import zipfile

import pytest

from analyser.acquire import engine as E
from analyser.acquire.ewf_writer import segment_extension
from analyser.acquire.logical import acquire_logical, verify_zip
from analyser.acquire.sources import FileSource, ImageSource, Source

pyewf = pytest.importorskip("pyewf")

META = {"case_number": "CR-117/2026", "evidence_number": "EV-03", "examiner": "निरीक्षक Sharma",
        "description": "Synthetic USB stick", "notes": "seized at site\ttab"}


def make_disk(path, size=3 * 1024 * 1024 + 512 * 7, seed=7, rand=1_400_000) -> bytes:
    rnd = random.Random(seed)
    b = bytearray(size)
    b[446:462] = bytes([0x80, 0, 2, 0, 0x0B, 0, 0, 0]) + struct.pack("<II", 2048, 4000)
    b[510:512] = b"\x55\xaa"
    rand = min(rand, size // 2)
    b[4096:4096 + rand] = rnd.randbytes(rand)
    txt = (b"Synthetic evidence text. " * 4000)[:max(0, size - 1024 * 1024 - 4096)]
    b[1024 * 1024:1024 * 1024 + len(txt)] = txt
    assert len(b) == size
    with open(path, "wb") as f:
        f.write(b)
    return bytes(b)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def req(dest, name, fmt="e01", **kw):
    r = {"format": fmt, "dest_dir": str(dest), "name": name, "metadata": META, "compression_level": 6,
         "segment_size": 0, "retries": 2, "verify": True}
    r.update(kw)
    return r


def read_ewf(first: str) -> tuple[bytes, object]:
    h = pyewf.handle()
    h.open(pyewf.glob(first))
    data = h.read_buffer(h.get_media_size())
    return data, h


class FaultySource(Source):
    """Reader shim: a byte buffer that fails reads touching ``bad`` sectors (always) and ``flaky`` sectors (the
    first ``flaky_failures`` attempts) - simulates a failing disk without touching any device."""
    kind = "device"

    def __init__(self, data: bytes, bad=(), flaky=(), flaky_failures=2, sector_size=512):
        self.data = data
        self.size = len(data)
        self.sector_size = sector_size
        self.path = "/dev/synthetic-faulty"
        self.bad = set(bad)
        self.flaky = {s: flaky_failures for s in flaky}
        self.info = {"model": "SYNTH FAULTY DISK", "serial": "SN-0001", "bus": "USB", "removable": True}
        self.calls = 0

    def read(self, offset, length):
        self.calls += 1
        first, last = offset // self.sector_size, (offset + length - 1) // self.sector_size
        for s in range(first, last + 1):
            if s in self.bad:
                raise OSError(5, f"I/O error (synthetic) at sector {s}")
            if self.flaky.get(s, 0) > 0:
                self.flaky[s] -= 1
                raise OSError(5, f"I/O error (synthetic, transient) at sector {s}")
        return self.data[offset:offset + length]


# ------------------------------------------------------------------------------------------ E01
def test_e01_roundtrip_libewf_engine_and_metadata(tmp_path):
    src_path = tmp_path / "disk.bin"
    data = make_disk(src_path)
    before = (sha(src_path.read_bytes()), os.stat(src_path).st_mtime_ns)
    out = tmp_path / "out"
    out.mkdir()
    src = FileSource(str(src_path))
    # the source descriptor is read-only at the OS level
    assert fcntl.fcntl(src.fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
    rec = E.acquire(src, req(out, "usb", segment_size=1024 * 1024, compression_level=1))
    src.close()
    assert rec["status"] == "verified", rec.get("error")
    assert len(rec["segments"]) >= 2           # split into .E01, .E02 ...
    assert [os.path.basename(s["path"]) for s in rec["segments"]][:2] == ["usb.E01", "usb.E02"]
    assert all(s["size"] <= 1024 * 1024 + 64 * 1024 for s in rec["segments"])
    assert rec["acquisition_hashes"]["sha256"] == sha(data)
    assert rec["acquisition_hashes"]["md5"] == hashlib.md5(data).hexdigest()
    # source unchanged
    assert (sha(src_path.read_bytes()), os.stat(src_path).st_mtime_ns) == before
    # libewf reads it back bit for bit, with stored MD5 + SHA-1 and the case metadata
    got, h = read_ewf(str(out / "usb.E01"))
    assert got == data
    hv = h.get_hash_values()
    assert hv["MD5"] == hashlib.md5(data).hexdigest() and hv["SHA1"] == hashlib.sha1(data).hexdigest()
    hdr = h.get_header_values()
    assert hdr["case_number"] == "CR-117/2026" and hdr["evidence_number"] == "EV-03"
    assert hdr["examiner_name"] == "निरीक्षक Sharma"        # header2 is UTF-16
    assert hdr["notes"] == "seized at site tab"             # tabs cannot be stored in the header
    assert hdr["description"] == "Synthetic USB stick"
    assert h.get_bytes_per_sector() == 512 and h.get_media_size() == len(data)
    h.close()
    # the image engine (used by ingest) opens it too and reports the acquisition metadata
    from analyser.image import open_image
    img = open_image(str(out / "usb.E01"))
    try:
        assert img.size == len(data)
        assert img.read(0, len(data)) == data
        acq = img.acquisition()
        assert acq["md5"] == hashlib.md5(data).hexdigest()
        assert acq["case_number"] == "CR-117/2026"
        assert acq["error_ranges"] == []
    finally:
        img.close()
    v = rec["verification"]
    assert v["reader"] == "libewf (pyewf)" and v["stored_match"] and all(c["match"] for c in v["compare"].values())


def test_e01_libewf_tools_accept_the_image(tmp_path):
    if not shutil.which("ewfverify"):
        pytest.skip("ewfverify (libewf-tools) not installed")
    data = make_disk(tmp_path / "d.bin", size=2 * 1024 * 1024)
    for lvl in (0, 1, 9):
        src = FileSource(str(tmp_path / "d.bin"))
        rec = E.acquire(src, req(tmp_path, f"img{lvl}", compression_level=lvl, segment_size=1024 * 1024))
        src.close()
        assert rec["status"] == "verified"
        r = subprocess.run(["ewfverify", "-q", rec["image_path"]], capture_output=True, text=True, timeout=120)
        assert r.returncode == 0 and "SUCCESS" in r.stdout, r.stdout + r.stderr
    info = subprocess.run(["ewfinfo", str(tmp_path / "img9.E01")], capture_output=True, text=True).stdout
    assert "CR-117/2026" in info and hashlib.md5(data).hexdigest() in info


def test_e01_4k_sectors_and_padding(tmp_path):
    data = make_disk(tmp_path / "d.bin", size=1024 * 1024)
    src = FileSource(str(tmp_path / "d.bin"), sector_size=4096)
    rec = E.acquire(src, req(tmp_path, "s4k", sector_size=4096))
    src.close()
    assert rec["status"] == "verified"
    got, h = read_ewf(rec["image_path"])
    assert h.get_bytes_per_sector() == 4096 and got == data
    h.close()
    # odd-sized source: E01 pads the last sector with zeros; both hashes are recorded
    odd = data[:100_001]
    (tmp_path / "odd.bin").write_bytes(odd)
    src = FileSource(str(tmp_path / "odd.bin"))
    rec = E.acquire(src, req(tmp_path, "odd"))
    src.close()
    assert rec["status"] == "verified" and rec["padding_bytes"] == 512 - 100_001 % 512
    assert rec["source_hashes"]["sha256"] == sha(odd)
    assert rec["acquisition_hashes"]["sha256"] == sha(odd + b"\0" * rec["padding_bytes"])
    assert any("not a whole number" in w for w in rec["warnings"])


def test_segment_naming():
    assert segment_extension(1) == "E01" and segment_extension(99) == "E99"
    assert segment_extension(100) == "EAA" and segment_extension(101) == "EAB"
    assert segment_extension(775) == "EZZ" and segment_extension(776) == "FAA"


# ------------------------------------------------------------------------------------------ bad sectors
def test_bad_sectors_retry_zero_fill_and_error2(tmp_path):
    data = make_disk(tmp_path / "d.bin", size=2 * 1024 * 1024)
    bad = {100, 101, 102, 103, 3000}
    flaky = {2048, 2049}                                      # recovered by the retries
    src = FaultySource(data, bad=bad, flaky=flaky, flaky_failures=2)
    rec = E.acquire(src, req(tmp_path, "faulty", retries=2))
    assert rec["status"] == "verified"
    assert rec["bad_sector_count"] == 5
    assert rec["bad_sector_ranges"] == [{"first_sector": 100, "count": 4}, {"first_sector": 3000, "count": 1}]
    expect = bytearray(data)
    for s in bad:
        expect[s * 512:(s + 1) * 512] = b"\0" * 512
    expect = bytes(expect)
    assert rec["acquisition_hashes"]["sha256"] == sha(expect)
    got, h = read_ewf(rec["image_path"])
    assert got == expect                                       # flaky sectors were read on retry, not zeroed
    h.close()
    from analyser.image import ewf_sections
    scan = ewf_sections.scan([rec["image_path"]])
    assert [(e["start_sector"], e["sector_count"]) for e in scan["error_ranges"]] == [(100, 4), (3000, 1)]
    E.write_record(rec)
    log = open(rec["log_txt"], encoding="utf-8").read()
    assert "Bad sectors (zero-filled in the image): 5" in log and "sectors 100 - 103 (4)" in log
    assert "SYNTH FAULTY DISK" in log and "SN-0001" in log
    # with no retries the transient sectors are lost too (FTK-like behaviour, recorded)
    src = FaultySource(data, bad=bad, flaky=flaky, flaky_failures=2)
    rec0 = E.acquire(src, req(tmp_path, "faulty0", retries=0))
    assert rec0["bad_sector_count"] == 7


# ------------------------------------------------------------------------------------------ raw
def test_raw_split_and_conversion_from_e01(tmp_path):
    data = make_disk(tmp_path / "d.bin", size=3 * 1024 * 1024)
    src = FileSource(str(tmp_path / "d.bin"))
    rec = E.acquire(src, req(tmp_path, "rawimg", fmt="raw", segment_size=1024 * 1024 + 512))
    src.close()
    assert rec["status"] == "verified"
    names = [os.path.basename(s["path"]) for s in rec["segments"]]
    assert names == ["rawimg.001", "rawimg.002", "rawimg.003"]
    assert [s["size"] for s in rec["segments"]] == [1024 * 1024 + 512] * 2 + [len(data) - 2 * (1024 * 1024 + 512)]
    assert b"".join((tmp_path / n).read_bytes() for n in names) == data
    # raw -> E01 -> raw conversion keeps every byte (image source opened through the image engine)
    isrc = ImageSource(str(tmp_path / "rawimg.001"))
    assert isrc.size == len(data)
    rec2 = E.acquire(isrc, req(tmp_path, "conv", fmt="e01"))
    isrc.close()
    assert rec2["status"] == "verified" and rec2["acquisition_hashes"]["sha256"] == sha(data)
    isrc = ImageSource(rec2["image_path"])
    assert isrc.info["stored_hashes"]["md5"] == hashlib.md5(data).hexdigest()
    rec3 = E.acquire(isrc, req(tmp_path, "back", fmt="raw"))
    isrc.close()
    assert (tmp_path / "back.001").read_bytes() == data and rec3["status"] == "verified"


# ------------------------------------------------------------------------------------------ verification
def test_verification_detects_mismatch(tmp_path):
    data = make_disk(tmp_path / "d.bin", size=1024 * 1024)
    src = FileSource(str(tmp_path / "d.bin"))
    rec = E.acquire(src, req(tmp_path, "r", fmt="raw"))
    src.close()
    p = rec["image_path"]
    with open(p, "r+b") as f:                 # tamper with the IMAGE (never the source)
        f.seek(5000)
        f.write(b"X")
    v = E.verify_image(p, rec["acquisition_hashes"])
    assert v["result"] == "mismatch" and not v["compare"]["sha256"]["match"]
    # E01 without compression: a changed byte in a chunk breaks its Adler-32 or the hash
    src = FileSource(str(tmp_path / "d.bin"))
    rec = E.acquire(src, req(tmp_path, "e", compression_level=0))
    src.close()
    raw = bytearray(open(rec["image_path"], "rb").read())
    i = raw.find(data[4096:4096 + 64])
    assert i > 0
    raw[i + 10] ^= 0xFF
    open(rec["image_path"], "wb").write(bytes(raw))
    v = E.verify_image(rec["image_path"], rec["acquisition_hashes"])
    assert v["result"] == "mismatch"
    # a wrong expected hash is reported as a mismatch as well
    src = FileSource(str(tmp_path / "d.bin"))
    rec = E.acquire(src, req(tmp_path, "ok", verify=False))
    src.close()
    assert rec["status"] == "acquired" and "verification" not in rec
    bad = dict(rec["acquisition_hashes"], md5="0" * 32)
    assert E.verify_image(rec["image_path"], bad)["result"] == "mismatch"
    assert E.verify_image(rec["image_path"], rec["acquisition_hashes"])["result"] == "match"


def test_never_overwrites_and_cancel_cleans_up(tmp_path):
    make_disk(tmp_path / "d.bin", size=1024 * 1024)
    (tmp_path / "x.E01").write_bytes(b"existing")
    src = FileSource(str(tmp_path / "d.bin"))
    with pytest.raises(E.AcquireError, match="never overwritten"):
        E.acquire(src, req(tmp_path, "x"))
    assert (tmp_path / "x.E01").read_bytes() == b"existing"
    ev = threading.Event()

    def prog(p):
        ev.set()

    big = make_disk(tmp_path / "big.bin", size=8 * 1024 * 1024)
    slow = FaultySource(big)
    orig = slow.read

    def slow_read(o, n):
        time.sleep(0.05)
        return orig(o, n)
    slow.read = slow_read
    t0 = time.time()
    rec = E.acquire(slow, req(tmp_path, "cancelme"), progress=prog, cancel=ev)
    assert rec["status"] == "cancelled" and time.time() - t0 < 5
    assert not list(tmp_path.glob("cancelme.E*"))
    E.write_record(rec)
    assert "cancelled" in open(rec["log_txt"], encoding="utf-8").read()
    src.close()


def test_acquisition_log_txt_pdf_json(tmp_path):
    make_disk(tmp_path / "d.bin", size=1024 * 1024)
    src = FileSource(str(tmp_path / "d.bin"))
    rec = E.acquire(src, req(tmp_path, "logged"))
    src.close()
    out = E.write_record(rec)
    assert rec["log_txt"].endswith("logged.E01.txt") and os.path.isfile(rec["log_pdf"])
    txt = open(rec["log_txt"], encoding="utf-8").read()
    for s in ("Case Number:        CR-117/2026", "Examiner:           निरीक्षक Sharma",
              rec["acquisition_hashes"]["md5"], rec["acquisition_hashes"]["sha256"], "Verification result:   MATCH",
              "read-only", "Acquisition started:"):
        assert s in txt
    assert set(out) == {rec["log_txt"], rec["log_pdf"], rec["log_json"]}
    assert open(rec["log_pdf"], "rb").read(5) == b"%PDF-"


# ------------------------------------------------------------------------------------------ logical
def test_logical_zip_keeps_structure_times_and_hashes(tmp_path):
    root = tmp_path / "Docs"
    (root / "sub" / "deeper").mkdir(parents=True)
    (root / "empty").mkdir()
    files = {"a.txt": b"alpha", "sub/b.bin": os.urandom(300_000), "sub/deeper/रिपोर्ट.txt": "हिंदी".encode(),
             "zero.dat": b""}
    for rel, b in files.items():
        (root / rel).write_bytes(b)
    os.utime(root / "a.txt", ns=(1_500_000_000_987_654_300, 1_600_000_000_123_456_700))  # (atime, mtime)
    os.symlink("a.txt", root / "link-to-a")
    before = {rel: (sha((root / rel).read_bytes()), os.stat(root / rel).st_mtime_ns) for rel in files}
    out = tmp_path / "out"
    out.mkdir()
    rec = acquire_logical([str(root)], req(out, "docs", fmt="zip"))
    assert rec["status"] == "verified", rec.get("error")
    assert rec["logical"]["files"] == 4 and rec["logical"]["symlinks"] == 1 and rec["logical"]["folders"] == 4
    assert {rel: (sha((root / rel).read_bytes()), os.stat(root / rel).st_mtime_ns) for rel in files} == before
    with zipfile.ZipFile(out / "docs.zip") as z:
        names = set(z.namelist())
        assert {"Docs/a.txt", "Docs/sub/b.bin", "Docs/sub/deeper/रिपोर्ट.txt", "Docs/empty/",
                "_acquisition/manifest.csv"} <= names
        for rel, b in files.items():
            assert z.read("Docs/" + rel) == b
        zi = z.getinfo("Docs/a.txt")
        assert zi.compress_type == zipfile.ZIP_STORED
        tag, ln = struct.unpack_from("<HH", zi.extra, 0)
        assert tag == 0x000A
        mtime_ft = struct.unpack_from("<Q", zi.extra, 12)[0]
        assert mtime_ft == 116444736000000000 + 1_600_000_000_123_456_700 // 100
        man = z.read("_acquisition/manifest.csv").decode()
    assert hashlib.sha256(files["sub/b.bin"]).hexdigest() in man
    assert "2020-09-13T12:26:40.123456700Z" in man          # exact mtime in the manifest
    assert "link-to-a" in man and ",a.txt," in man           # symlink recorded with its target, not followed
    assert (out / "docs.zip.manifest.csv").read_bytes() == man.encode()
    # tampering with the container is detected by the verification
    rows = [{"path": "Docs/a.txt", "type": "file", "md5": hashlib.md5(b"other").hexdigest(),
             "sha256": sha(b"other")}]
    v = verify_zip(str(out / "docs.zip"), rows, rec["acquisition_hashes"])
    assert v["result"] == "mismatch" and v["file_mismatches"][0]["path"] == "Docs/a.txt"
    with pytest.raises(E.AcquireError, match="inside a source folder"):
        acquire_logical([str(tmp_path)], req(out, "loop", fmt="zip"))


# ------------------------------------------------------------------------------------------ real block device
def test_loop_device_if_available(tmp_path):
    """Image a real block device (loop device backed by a synthetic file) when running as root with losetup."""
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() != 0 or not shutil.which("losetup"):
        pytest.skip("needs root and losetup")
    data = make_disk(tmp_path / "loop.bin", size=2 * 1024 * 1024)
    r = subprocess.run(["losetup", "-f", "--show", "-r", str(tmp_path / "loop.bin")], capture_output=True,
                       text=True)
    if r.returncode != 0:
        pytest.skip(f"losetup unavailable: {r.stderr.strip()}")
    dev = r.stdout.strip()
    try:
        from analyser.acquire.drives import list_sources
        from analyser.acquire.sources import DeviceSource
        listed = [d for d in list_sources()["drives"] if d["path"] == dev]
        assert listed and listed[0]["size"] == len(data) and listed[0]["bus"].startswith("Loop")
        src = DeviceSource(dev, "device", {"model": "loop"})
        assert src.size == len(data) and src.sector_size in (512, 4096)
        rec = E.acquire(src, req(tmp_path, "loopimg"))
        src.close()
        assert rec["status"] == "verified" and rec["acquisition_hashes"]["sha256"] == sha(data)
    finally:
        subprocess.run(["losetup", "-d", dev], capture_output=True)
    assert sha((tmp_path / "loop.bin").read_bytes()) == sha(data)


# ------------------------------------------------------------------------------------------ API
@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.core.case import Case
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.delenv("CASE_ANALYSER_EDITION", raising=False)
    ws = tmp_path / "ws"
    c = Case.create(str(ws), "Imaging case", "", "QA")
    cid, cpath = c.id, c.path
    c.close()
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "cid": cid, "cpath": cpath, "ws": str(ws)}


def _wait(client, jid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/acquire/jobs/{jid}").json()
        if j["status"] not in ("queued", "running", "finalising"):
            return j
        time.sleep(0.1)
    raise AssertionError("acquisition job did not finish")


def test_api_acquire_add_to_case_audit_and_register(api, tmp_path, monkeypatch):
    import json
    import sqlite3
    cl = api["client"]
    H = {"X-Examiner": "Examiner One"}
    s = cl.get("/api/acquire/sources", headers=H)
    assert s.status_code == 200 and "elevated" in s.json() and isinstance(s.json()["drives"], list)
    data = make_disk(tmp_path / "evid.bin", size=1024 * 1024)
    out = tmp_path / "images"
    out.mkdir()
    body = {"source": {"kind": "file", "path": str(tmp_path / "evid.bin")}, "format": "e01", "dest_dir": str(out),
            "name": "EV-03", "segment_size_mb": 0, "compression_level": 6, "metadata": META,
            "case": {"id": api["cid"], "add_as_evidence": True, "label": "USB stick EV-03"}}
    chk = cl.post("/api/acquire/check", json=body, headers=H).json()
    assert chk["problems"] == [] and chk["source_size"] == len(data) and chk["warnings"]
    r = cl.post("/api/acquire/start", json=body, headers=H)
    assert r.status_code == 409 and "Confirm these warnings" in r.json()["detail"]     # warnings must be acknowledged
    r = cl.post("/api/acquire/start", json={**body, "acknowledge_warnings": True}, headers=H)
    assert r.status_code == 200, r.text
    j = _wait(cl, r.json()["job_id"])
    assert j["status"] == "verified", j
    assert j["record"]["acquisition_hashes"]["sha256"] == sha(data)
    assert os.path.isfile(j["record"]["log_txt"]) and j["record"]["log_txt"].endswith("EV-03.E01.txt")
    assert j.get("evidence", {}).get("evidence_id"), j.get("evidence_error")
    # refuse to overwrite through the API
    r = cl.post("/api/acquire/start", json={**body, "acknowledge_warnings": True}, headers=H)
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    time.sleep(0.3)
    con = sqlite3.connect(os.path.join(api["cpath"], "case.db"))
    try:
        acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'acquire.%' ORDER BY id")]
        ev = con.execute("SELECT label, source_root FROM evidence").fetchall()
    finally:
        con.close()
    assert acts[:2] == ["acquire.start", "acquire.verified"]
    assert ev and ev[0][0] == "USB stick EV-03" and ev[0][1].endswith("EV-03.E01")
    reg = [json.loads(x) for x in open(os.path.join(api["ws"], "acquisitions", "register.jsonl"), encoding="utf-8")]
    assert reg[-1]["status"] == "verified" and reg[-1]["actor"] == "Examiner One" and len(reg[-1]["entry_sha256"]) == 64
    # bad requests
    assert cl.post("/api/acquire/start", json={**body, "format": "zip"}, headers=H).status_code == 400
    assert cl.post("/api/acquire/check", json={**body, "source": {"kind": "floppy", "path": "x"}}).status_code == 400
    # logical through the API
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "f.txt").write_bytes(b"hello")
    r = cl.post("/api/acquire/start", json={"source": {"kind": "logical", "paths": [str(tmp_path / "folder")]},
                                            "format": "zip", "dest_dir": str(out), "name": "folder-image",
                                            "metadata": META}, headers=H)
    assert r.status_code == 200, r.text
    j = _wait(cl, r.json()["job_id"])
    assert j["status"] == "verified" and j["record"]["logical"]["files"] == 1
    # reader edition: blocked, GET included
    monkeypatch.setenv("CASE_ANALYSER_EDITION", "reader")
    assert cl.get("/api/acquire/sources").status_code == 403
    assert cl.post("/api/acquire/start", json=body).status_code == 403
    assert cl.get("/api/acquire/jobs").status_code == 403
