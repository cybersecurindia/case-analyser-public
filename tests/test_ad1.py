"""AccessData AD1 logical images (analyser/ingest/logical/ad1.py).

Validation on a REAL FTK Imager image: tests/fixtures/logical/pyad1 (4 segments, AD1 v4, Apache-2.0, see README
there): every member's MD5/SHA-1 equals what FTK recorded and the image hash equals FTK's log.
Everything else uses SYNTHETIC images written by `build_ad1()` below from our own understanding of the format —
those prove the parser is self-consistent (paths, times, byte-identical data, segment joins, tampering), not that it
matches every FTK variant. docs/validation/logical-images.md lists what is and is not validated on real files.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import struct
import zipfile
import zlib

import pytest

from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.logical import ad1 as A
from analyser.ingest.options import normalise_options

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "logical", "pyad1")
REAL = os.path.join(FIX, "text-and-pictures.ad1")

REAL_FILES = {   # path -> (size, MD5 recorded by FTK Imager in the image)
    "Pictures/0-0-581-Hydrangeas.jpg": (595284, "bdf3bf1da3405725be763540d6601144"),
    "Pictures/1-0-858-Chrysanthemum.jpg": (879394, "076e3caed758a1c18c91a0e9cae3368f"),
    "Pictures/2-0-826-Desert.jpg": (845941, "ba45c8f60456a672e003a875e469d0eb"),
    "Pictures/4-0-757-Jellyfish.jpg": (775702, "5a44c7ba5bbe4ec867233d67e4806848"),
    "Pictures/5-0-762-Koala.jpg": (780831, "2b04df3ecc1d94afddff082d139c6f15"),
    "Pictures/6-0-548-Lighthouse.jpg": (561276, "8969288f4245120e7c3870287cce0ff3"),
    "Pictures/7-0-759-Penguins.jpg": (777835, "9d377b10ce778c4938b3c7e2c63a229a"),
    "Text/norvig-big.txt": (6488666, None),
}


# =====================================================================================================================
# Synthetic AD1 writer (test helper; layout as documented in analyser/ingest/logical/ad1.py)
# =====================================================================================================================
def _ts(t: float) -> bytes:
    import time
    s = time.strftime("%Y%m%dT%H%M%S", time.gmtime(int(t)))
    frac = round(t - int(t), 6)
    return (s + (f"{frac:.6f}"[1:] if frac else "")).encode()


def build_ad1(tree: list, out_dir: str, name: str = "img", *, version: int = 4, chunk: int = 4096,
              seg_size: int | None = None, source: str = "C:\\Evidence\\Export", tamper: dict | None = None,
              write_log: bool = True) -> list[str]:
    """Write <name>.ad1 (.ad2 ...) from tree nodes:
    folder {'name', 'children': [...], 'times': {7: t, 8: t, 9: t}}; file {'name', 'data', 'times', 'kind': 0|2}.
    tamper: {'swap': path} re-compresses altered content under the original hashes (consistent tampering);
            {'flip': path} damages one compressed byte; {'bad_md5': path} stores a wrong MD5."""
    tamper = tamper or {}
    L = bytearray()
    src_b = source.encode()
    fields = 92 if version >= 4 else 48
    hdr = bytearray(fields)
    hdr[0:16] = b"ADLOGICALIMAGE\x00\x00"
    struct.pack_into("<III", hdr, 16, version, 1, chunk)
    first = fields + len(src_b)
    struct.pack_into("<QQI", hdr, 28, first, first, len(src_b))
    if version >= 4:
        struct.pack_into("<Q", hdr, 52, fields)
    L += hdr + src_b
    structure: list[bytes] = []      # in file order, for the expected image hash
    content = [hashlib.md5(), hashlib.sha1()]

    def rec_chain(recs):
        start = len(L)
        out = []
        for i, (c, k, v) in enumerate(recs):
            at = len(L)
            nxt = at + 20 + len(v) if i < len(recs) - 1 else 0
            raw = struct.pack("<QIII", nxt, c, k, len(v)) + v
            L.extend(raw)
            out.append(raw)
        return start, out

    def emit(node, parent, path):
        at = len(L)
        nm = node["name"].encode()
        is_dir = "children" in node
        L.extend(bytes(48) + nm + struct.pack("<Q", parent))
        p = f"{path}/{node['name']}" if path else node["name"]
        table = 0
        size = 0
        recs = []
        times = node.get("times", {})
        if not is_dir:
            data = node["data"]
            size = len(data)
            stored = data
            if tamper.get("swap") == p:
                data = data[:-1] + bytes([data[-1] ^ 0xFF])
            table = len(L)
            pieces = [zlib.compress(data[i:i + chunk]) for i in range(0, len(data), chunk)] if data else []
            if tamper.get("flip") == p and pieces:
                b = bytearray(pieces[0])
                b[len(b) // 2] ^= 0x55
                pieces[0] = bytes(b)
            n = len(pieces)
            pos = table + 8 + 8 * (n + 1)
            bounds = [pos]
            for pc in pieces:
                pos += len(pc)
                bounds.append(pos)
            L.extend(struct.pack(f"<Q{n + 1}Q", n, *bounds))
            for pc in pieces:
                L.extend(pc)
            for i in range(0, len(data), chunk):
                for h in content:
                    h.update(data[i:i + chunk])
            md5 = hashlib.md5(stored).hexdigest()
            if tamper.get("bad_md5") == p:
                md5 = "0123456789abcdef0123456789abcdef"
            recs = [(2, 2, b"1"), (3, 3, str(size).encode())]
        else:
            recs = [(2, 2, b"3"), (3, 3, b"0")]
        recs += [(5, k, _ts(v)) for k, v in sorted(times.items())]
        recs += [(4, 0x1002, b"true" if node.get("hidden") else b"false"), (4, 0x1005, b"true")]
        if not is_dir:
            recs += [(1, 0x5001, md5.encode()), (1, 0x5002, hashlib.sha1(stored).hexdigest().encode())]
        meta_at, raws = rec_chain(recs)
        kids = node.get("children") or []
        child_addrs = []
        for k in kids:
            child_addrs.append(emit(k, at, p))
        struct.pack_into("<QQQQQII", L, at, 0, child_addrs[0] if child_addrs else 0, meta_at, table, size,
                         5 if is_dir else node.get("kind", 0), len(nm))
        for a, b in zip(child_addrs, child_addrs[1:]):
            struct.pack_into("<Q", L, a, b)
        structure.append((at, bytes(48 + len(nm) + 8), raws))
        return at

    tops = [emit(n, 0, "") for n in tree]
    for a, b in zip(tops, tops[1:]):
        struct.pack_into("<Q", L, a, b)
    trailer = bytes(range(256)) + bytes(A.TRAILER_V4 - 256) if version >= 4 else b""
    # expected image hash (header, trailer, item structures + records in file order, content digest)
    ih = [hashlib.md5(), hashlib.sha1()]
    for h in ih:
        h.update(bytes(L[:first]))
        h.update(trailer)
    for at, blank, raws in sorted(structure):
        n = len(blank)
        for h in ih:
            h.update(bytes(L[at:at + n]))
            for r in raws:
                h.update(r)
    for h, c in zip(ih, content):
        h.update(c.digest())
    payload = (seg_size - 512) if seg_size else max(len(L), 1)
    parts = [bytes(L[i:i + payload]) for i in range(0, len(L), payload)] or [b""]
    paths = []
    for i, part in enumerate(parts, start=1):
        m = bytearray(512)
        m[0:16] = A.SEG_MAGIC
        struct.pack_into("<IIIIQI", m, 16, 1, 2, i, len(parts), payload + 512, 512)
        p = os.path.join(out_dir, f"{name}.ad{i}")
        with open(p, "wb") as f:
            f.write(bytes(m) + part + (trailer if i == len(parts) else b""))
        paths.append(p)
    if write_log:
        with open(paths[0] + ".txt", "w", encoding="utf-8-sig") as f:
            f.write(f"Created By AccessData® FTK® Imager 4.7.1.2 \n\nCase Information: \nAcquired using: ADI4.7.1.2\n"
                    f"Case Number: C-77\nEvidence Number: E-1\nUnique Description: synthetic\nExaminer: Tester\n"
                    f"Notes: none\n\n------\n\nInformation for {paths[0]}:\n[Computed Hashes]\n"
                    f" MD5 checksum:    {ih[0].hexdigest()}\n SHA1 checksum:   {ih[1].hexdigest()}\n\n"
                    f"Image information:\n Acquisition started:   Mon Jan 02 10:00:00 2023\n"
                    f" Acquisition finished:  Mon Jan 02 10:00:05 2023\n Segment list:\n"
                    + "".join(f"  {p}\n" for p in paths))
    return paths


T0 = 1672653600.0      # 2023-01-02T10:00:00Z


def sample_tree(big: bytes | None = None, nested_zip: bytes | None = None) -> list:
    t = {7: T0 + 30, 8: T0, 9: T0 + 20.5}
    docs = [{"name": "report.txt", "data": b"Quarterly report: the shipment arrives on Friday.\n" * 40,
             "times": {7: T0 + 300, 8: T0 + 100, 9: T0 + 200.25}},
            {"name": "Zoë ünïcode.txt", "data": "Grüße aus München".encode("utf-8"), "times": t},
            {"name": "empty.dat", "data": b"", "times": t},
            {"name": "old-deleted.txt", "data": b"deleted but recovered", "times": t, "kind": 2, "hidden": True}]
    if big is not None:
        docs.append({"name": "big.bin", "data": big, "times": t})
    if nested_zip is not None:
        docs.append({"name": "bundle.zip", "data": nested_zip, "times": t})
    return [{"name": "Users", "times": t, "children": [
                {"name": "Ravi", "times": t, "children": [
                    {"name": "Documents", "times": {7: T0 + 5, 8: T0 + 1, 9: T0 + 2}, "children": docs},
                    {"name": "Empty folder", "times": t, "children": []}]}]},
            {"name": "notes.txt", "data": b"top level note", "times": t}]


def _sink(tmp_path, **o):
    opts = normalise_options(o)
    return ChildSink(str(tmp_path), opts, opts["max_expand_bytes"], 0)


def _expand(path_or_bytes, tmp_path, name="img.ad1", **o):
    s = _sink(tmp_path, **o)
    src = Source(data=path_or_bytes) if isinstance(path_or_bytes, bytes) else Source(path=path_or_bytes)
    try:
        expand("ad1", src, s, name)
    except LimitReached:
        pass
    return s


def _data(ch) -> bytes:
    if ch.get("data") is not None:
        return ch["data"]
    with open(ch["tmp"], "rb") as f:
        return f.read()


# =====================================================================================================================
# Real FTK Imager image
# =====================================================================================================================
def test_real_ftk_image_tree_hashes_and_image_hash(tmp_path):
    s = _expand(REAL, tmp_path, "text-and-pictures.ad1")
    assert s.status is None
    files = {c["member"]: c for c in s.children if not c.get("is_dir")}
    dirs = {c["member"]: c for c in s.children if c.get("is_dir")}
    assert set(dirs) == {"Pictures", "Text"}
    assert set(files) == set(REAL_FILES)
    for p, (size, md5) in REAL_FILES.items():
        ch = files[p]
        d = _data(ch)
        assert len(d) == size == ch["size"]
        if md5:
            assert hashlib.md5(d).hexdigest() == md5
        assert ch["meta"]["ad1_hash_check"] == "match"
        assert ch["meta"]["ad1_stored_hashes"]["sha1"] == hashlib.sha1(d).hexdigest()
    assert _data(files["Pictures/0-0-581-Hydrangeas.jpg"])[:3] == b"\xff\xd8\xff"
    # times (UTC strings in the image): created 0x8, modified 0x9, accessed 0x7
    ch = files["Text/norvig-big.txt"]
    assert ch["meta"]["ad1_times"] == {"accessed": "20180502T074419.751367", "created": "20180502T074359.549965",
                                       "modified": "20180502T074413.261481"}
    assert ch["mtime"] == pytest.approx(1525247053.261481)
    assert ch["ctime"] == pytest.approx(1525247039.549965)
    assert ch["atime"] == pytest.approx(1525247059.751367)
    assert "archive" in ch["meta"]["ad1_attributes"]
    im = s.item_meta
    assert im["ad1_version"] == 4 and im["ad1_segments"] == 4
    assert im["ad1_source"] == "C:\\Users\\pcbje\\Desktop\\Data"
    assert im["ad1_items"] == {"files": 8, "folders": 2, "match": 8}
    assert im["ad1_image_hash_check"] == "match"
    assert im["ad1_image_hash_computed"] == {"md5": "24b6c553392e92dec7b6fa9c92c0216d",
                                             "sha1": "0608982ed40664ec922f1991ac7ccf07d239ada1"}
    acq = im["acquisition"]
    assert acq["case_number"] == "Case001" and acq["examiner"] == "pcbje001"
    assert acq["evidence_number"] == "Evidence001" and acq["acquiry_software"] == "ADI3.4.3.3"
    assert acq["stored_md5"] == "24b6c553392e92dec7b6fa9c92c0216d"
    assert len(acq["segment_list"]) == 4
    s.cleanup()


def test_real_later_segment_is_marked_not_expanded(tmp_path):
    s = _expand(os.path.join(FIX, "text-and-pictures.ad3"), tmp_path, "text-and-pictures.ad3")
    assert s.children == [] and s.status is None
    assert s.item_meta["ad1_segment_of"] == "text-and-pictures.ad1"
    assert s.item_meta["ad1_segment"] == "3 of 4"


def test_real_missing_segment_keeps_readable_items(tmp_path):
    for n in (1, 2, 4):
        shutil.copy(os.path.join(FIX, f"text-and-pictures.ad{n}"), tmp_path / f"t.ad{n}")
    s = _expand(str(tmp_path / "t.ad1"), tmp_path, "t.ad1")
    assert s.status == "corrupt" and "missing" in s.detail
    ok = [c for c in s.children if not c.get("is_dir") and c["status"] is None]
    bad = [c for c in s.children if c["status"] == "corrupt"]
    assert ok and bad and all("segment 3" in c["detail"] for c in bad)
    assert all(c["meta"]["ad1_hash_check"] == "match" for c in ok)
    s.cleanup()


def test_real_sniff():
    from analyser.extract import sniff
    with open(REAL, "rb") as f:
        ti = sniff(f.read(65536), "text-and-pictures.ad1")
    assert ti.container == "ad1" and ti.category == "Archive" and not ti.encrypted and not ti.ext_mismatch
    with open(os.path.join(FIX, "text-and-pictures.ad2"), "rb") as f:
        assert sniff(f.read(65536), "text-and-pictures.ad2").container == "ad1"


# =====================================================================================================================
# Synthetic images
# =====================================================================================================================
@pytest.mark.parametrize("version", [3, 4])
def test_synthetic_tree_paths_times_data(tmp_path, version):
    tree = sample_tree()
    (paths,) = [build_ad1(tree, str(tmp_path), version=version)]
    s = _expand(paths[0], tmp_path)
    assert s.status is None
    by = {c["member"]: c for c in s.children}
    assert [c["member"] for c in s.children if c.get("is_dir")] == [
        "Users", "Users/Ravi", "Users/Ravi/Documents", "Users/Ravi/Empty folder"]
    docs = tree[0]["children"][0]["children"][0]["children"]
    for node in docs:
        ch = by[f"Users/Ravi/Documents/{node['name']}"]
        assert _data(ch) == node["data"]
        assert ch["meta"]["ad1_hash_check"] == "match"
        assert ch["mtime"] == pytest.approx(node["times"][9])
        assert ch["ctime"] == pytest.approx(node["times"][8])
        assert ch["atime"] == pytest.approx(node["times"][7])
    assert _data(by["notes.txt"]) == b"top level note"
    deleted = by["Users/Ravi/Documents/old-deleted.txt"]
    assert deleted["meta"]["deleted"] is True and "hidden" in deleted["meta"]["ad1_attributes"]
    assert by["Users/Ravi/Documents"]["mtime"] == pytest.approx(T0 + 2)
    im = s.item_meta
    assert im["ad1_version"] == version and im["ad1_source"] == "C:\\Evidence\\Export"
    assert im["ad1_image_hash_check"] == "match"
    assert im["acquisition"]["case_number"] == "C-77"
    assert im["ad1_items"]["deleted"] == 1
    s.cleanup()


def test_synthetic_multi_segment(tmp_path):
    big = os.urandom(300_000)
    paths = build_ad1(sample_tree(big=big), str(tmp_path), seg_size=65536)
    assert len(paths) >= 5
    s = _expand(paths[0], tmp_path)
    assert s.status is None
    ch = next(c for c in s.children if c["member"].endswith("big.bin"))
    assert _data(ch) == big and ch["meta"]["ad1_hash_check"] == "match"
    assert s.item_meta["ad1_segments"] == len(paths)
    assert s.item_meta["ad1_image_hash_check"] == "match"
    # upper-case extensions are joined as well
    for p in paths:
        os.rename(p, p[:-4] + p[-4:].upper())
    os.rename(paths[0] + ".txt", paths[0][:-4] + ".AD1.txt")
    s2 = _expand(paths[0][:-4] + ".AD1", tmp_path)
    assert _data(next(c for c in s2.children if c["member"].endswith("big.bin"))) == big
    s.cleanup()
    s2.cleanup()


def test_tampered_chunk_is_a_stored_hash_mismatch(tmp_path):
    target = "Users/Ravi/Documents/report.txt"
    paths = build_ad1(sample_tree(), str(tmp_path), tamper={"swap": target})
    s = _expand(paths[0], tmp_path)
    by = {c["member"]: c for c in s.children}
    ch = by[target]
    assert ch["status"] is None                          # content kept (read as stored) ...
    assert ch["meta"]["ad1_hash_check"] == "mismatch"    # ... but flagged
    assert ch["content_status"] == "corrupt"
    assert ch["content_detail"].startswith("Stored hash mismatch: MD5 stored")
    assert by["notes.txt"]["meta"]["ad1_hash_check"] == "match"
    assert s.item_meta["ad1_hash_mismatches"] == 1
    from analyser.ingest.problems import classify, describe
    assert describe(classify("corrupt", ch["content_detail"]))["title"] == "Stored hash mismatch"
    s.cleanup()


def test_wrong_stored_hash_and_damaged_chunk(tmp_path):
    paths = build_ad1(sample_tree(), str(tmp_path), tamper={"bad_md5": "notes.txt",
                                                            "flip": "Users/Ravi/Documents/report.txt"})
    s = _expand(paths[0], tmp_path)
    by = {c["member"]: c for c in s.children}
    assert by["notes.txt"]["meta"]["ad1_hash_check"] == "mismatch"
    dmg = by["Users/Ravi/Documents/report.txt"]
    assert dmg["status"] == "corrupt" and "could not be decompressed" in dmg["detail"]
    assert _data(by["Users/Ravi/Documents/Zoë ünïcode.txt"]) == "Grüße aus München".encode()
    assert s.item_meta["ad1_image_hash_check"] == "not_computed"
    s.cleanup()


def test_encrypted_ad1_detected_never_silent(tmp_path):
    hdr = A.CRYPT_MAGIC + struct.pack("<II", 1, 512) + os.urandom(2000)
    from analyser.extract import sniff
    ti = sniff(hdr, "secret.ad1")
    assert ti.container == "ad1" and ti.encrypted
    s = _expand(hdr, tmp_path, "secret.ad1")
    assert s.status == "encrypted" and s.detail.startswith("Encrypted AD1 — not opened")
    assert s.children == [] and s.item_meta["ad1_encrypted"] is True


def test_in_memory_single_segment_and_limits(tmp_path):
    paths = build_ad1(sample_tree(), str(tmp_path), write_log=False)
    with open(paths[0], "rb") as f:
        data = f.read()
    s = _expand(data, tmp_path)
    assert s.status is None and "acquisition" not in s.item_meta
    assert s.item_meta["ad1_image_hash_check"] == "not_stored"
    assert len([c for c in s.children if not c.get("is_dir")]) == 5
    s2 = _expand(data, tmp_path, max_members=3)
    assert s2.status == "limit" and len(s2.children) == 3


def test_damaged_header_is_corrupt_not_crash(tmp_path):
    paths = build_ad1(sample_tree(), str(tmp_path), write_log=False)
    with open(paths[0], "rb") as f:
        data = bytearray(f.read())
    data[512:526] = b"XXXXXXXXXXXXXX"
    with pytest.raises(A.AD1Error):
        _expand(bytes(data), tmp_path)


# =====================================================================================================================
# End to end: AD1 as evidence content (folder ingest), nested zip inside, AD1 inside a zip
# =====================================================================================================================
def _ingest(src_dir, tmp_path):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    c = Case.create(str(tmp_path / "ws"), "ad1")
    ev, job = add_evidence(c, str(src_dir), "src", None, {"workers": 0}, None)
    path = c.path
    c.close()
    run_job(path, job)
    c = Case(path)
    rows = {r["vpath"]: dict(r) for r in c.db.execute(
        "SELECT vpath, name, is_dir, size, status, status_detail, ctime, mtime, atime, md5, meta, category "
        "FROM items WHERE evidence_id=?", (ev,))}
    return c, ev, rows


def test_e2e_ingest_ad1_with_nested_zip_and_mismatch(tmp_path):
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("inner/secret.txt", "the password is swordfish")
    src = tmp_path / "evidence"
    src.mkdir()
    build_ad1(sample_tree(big=os.urandom(100_000), nested_zip=zb.getvalue()), str(src), name="export", seg_size=65536,
              tamper={"swap": "notes.txt"})
    c, ev, rows = _ingest(src, tmp_path)
    try:
        base = f"ev{ev}:/export.ad1!/"
        assert rows[f"ev{ev}:/export.ad1"]["status"] == "ok"
        assert rows[f"ev{ev}:/export.ad1"]["category"] == "Archive"
        m = json.loads(rows[f"ev{ev}:/export.ad1"]["meta"])
        assert m["logical_image"] == "AD1" and m["acquisition"]["examiner"] == "Tester"
        rep = rows[base + "Users/Ravi/Documents/report.txt"]
        assert rep["status"] == "ok" and rep["md5"] == hashlib.md5(
            b"Quarterly report: the shipment arrives on Friday.\n" * 40).hexdigest()
        assert rep["mtime"] == pytest.approx(T0 + 200.25) and rep["ctime"] == pytest.approx(T0 + 100)
        assert rep["atime"] == pytest.approx(T0 + 300)
        assert json.loads(rep["meta"])["ad1_hash_check"] == "match"
        # explicit folders keep their times, empty folders exist
        assert rows[base + "Users/Ravi/Documents"]["is_dir"] == 1
        assert rows[base + "Users/Ravi/Documents"]["mtime"] == pytest.approx(T0 + 2)
        assert rows[base + "Users/Ravi/Empty folder"]["is_dir"] == 1
        # nested container inside the AD1 is expanded as usual
        inner = rows[base + "Users/Ravi/Documents/bundle.zip!/inner/secret.txt"]
        assert inner["status"] == "ok"
        # tampered member: content kept, problem item with the hash-mismatch bucket
        bad = rows[base + "notes.txt"]
        assert bad["status"] == "corrupt" and bad["status_detail"].startswith("Stored hash mismatch")
        assert json.loads(bad["meta"])["ad1_hash_check"] == "mismatch"
        from analyser.ingest.problems import classify
        assert classify("corrupt", bad["status_detail"]) == "corrupt:hash_mismatch"
        # later segments: listed, not expanded
        seg2 = json.loads(rows[f"ev{ev}:/export.ad2"]["meta"])
        assert seg2["ad1_segment_of"] == "export.ad1"
        assert not any(v.startswith(f"ev{ev}:/export.ad2!/") for v in rows)
    finally:
        c.close()


def test_e2e_ad1_inside_zip(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    paths = build_ad1(sample_tree(), str(work), name="inner", write_log=False)
    src = tmp_path / "evidence"
    src.mkdir()
    with zipfile.ZipFile(src / "transfer.zip", "w") as z:
        z.write(paths[0], "case/inner.ad1")
    c, ev, rows = _ingest(src, tmp_path)
    try:
        v = f"ev{ev}:/transfer.zip!/case/inner.ad1!/Users/Ravi/Documents/Zoë ünïcode.txt"
        assert rows[v]["status"] == "ok" and rows[v]["size"] == len("Grüße aus München".encode())
    finally:
        c.close()
