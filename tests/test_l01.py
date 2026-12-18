"""EnCase logical evidence files L01 (analyser/ingest/logical/ewf_logical.py, via libewf's file-entry API).

No openly licensed real L01/Lx01 sample was found, and libewf's tools cannot write logical evidence files.
The L01 files here are SYNTHETIC: `ewfacquire` (libewf-tools) acquires a raw "media" made of the file contents, then
`make_l01()` turns that E01 into an L01 the way the libewf documentation describes it ("LVF" signature, media type
0x0e, an `ltree` section listing the file entries with binary extents into the media data). libewf itself then parses
it, so these tests prove our use of libewf's API and our hash verification — not compatibility with EnCase/FTK
output. Lx01 (EWF2) is untested (no writer, no sample). See docs/validation/logical-images.md.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib

import pytest

pyewf = pytest.importorskip("pyewf")
pytestmark = pytest.mark.skipif(shutil.which("ewfacquire") is None, reason="needs ewfacquire (libewf-tools)")

from analyser.ingest.containers import ChildSink, LimitReached, Source, expand  # noqa: E402
from analyser.ingest.logical import ewf_logical as L  # noqa: E402
from analyser.ingest.options import normalise_options  # noqa: E402

T0 = 1500000000


# =====================================================================================================================
# Synthetic L01 writer (E01 from ewfacquire -> L01)
# =====================================================================================================================
def _sections(d: bytes):
    off, out = 13, []
    while True:
        typ, nxt, size = struct.unpack_from("<16sQQ", d, off)
        t = typ.rstrip(b"\0").decode()
        if t in ("done", "next"):
            out.append((t, b"", size))
            return out
        out.append((t, d[off + 76:nxt], size))
        off = nxt


def _desc(t: str, nxt: int, size: int) -> bytes:
    raw = t.encode().ljust(16, b"\0") + struct.pack("<QQ", nxt, size) + bytes(40)
    return raw + struct.pack("<I", zlib.adler32(raw))


def _media_logical(body: bytes) -> bytes:
    b = bytearray(body)
    b[0] = 0x0E                                    # media type: logical evidence
    if len(b) >= 1052:
        struct.pack_into("<I", b, 1048, zlib.adler32(bytes(b[:1048])))
    return bytes(b)


_COLS = ["p", "n", "id", "opr", "src", "sub", "cr", "ac", "wr", "mo", "dl", "aq", "ha", "sha", "ls", "be", "du", "lo",
         "po", "pm"]


def _ltree(tree: list, total: int, with_md5: bool) -> str:
    L = ["5", "rec", "tb\tcl", f"{total}\t1", "",
         "perm", "1\t1", "p\tn\ts\tpr\tnta\tnti", "0\t1", "1\t\t\t10\t\t", "0\t1", "1\tgroup\t\t10\t\t", "0\t0",
         "0\tEveryone\tS-1-1-0\t2\t2032127\t0", "",
         "srce", "1\t1", "p\tn\tid\tev\ttb\tlo\tpo\tah\tgu\taq", "0\t1", "1\t\t\t\t\t\t\t\t\t", "0\t0",
         f"0\tsource\t1\tEV-1\t{total}\t-1\t-1\t{'0' * 32}\t0\t{T0}", "",
         "sub", "1\t1", "p\tn\tid\tnu\tco\tgu", "0\t1", "1\t\t\t\t\t", "0\t0", "0\tsubject\t1\t\t\t0", ""]
    rows: list[str] = []
    n = [0]

    def emit(e):
        n[0] += 1
        kids = e.get("children")
        rows.append(f"0\t{len(kids or [])}")
        t = e.get("times", (0, 0, 0, 0))
        if kids is not None:
            v = dict(p="1", n=e["name"], id=str(n[0]), opr=str(0x02000000 | e.get("flags", 0)), src="1", sub="1",
                     cr=str(t[0]), ac=str(t[1]), wr=str(t[2]), mo=str(t[3]), dl="", aq=str(T0), ha="", sha="",
                     ls="0", be="", du="", lo="-1", po="-1", pm="0")
        else:
            v = dict(p="", n=e["name"], id=str(n[0]), opr=str(e.get("flags", 0x8)), src="1", sub="1",
                     cr=str(t[0]), ac=str(t[1]), wr=str(t[2]), mo=str(t[3]), dl=str(e.get("dl", "")), aq=str(T0),
                     ha=e["md5"] if with_md5 else "0" * 32, sha=e["sha1"] if with_md5 else "",
                     ls=str(e["size"]), be=f"1 {e['off']:x} {max(e['size'], 1):x}", du="", lo="-1", po="-1", pm="0")
        rows.append("\t".join(v[c] for c in _COLS))
        for k in kids or []:
            emit(k)

    emit({"name": "", "children": tree})
    L += ["entry", f"{n[0]}\t1", "\t".join(_COLS)] + rows + [""]
    return "\n".join(L) + "\n"


def make_l01(tree: list, out_dir: str, name: str = "evidence", *, segment_bytes: int | None = None,
             tamper: str | None = None, with_md5: bool = True, keep_evf: bool = False) -> list[str]:
    """tree: folders {'name', 'children', 'times'}, files {'name', 'data', 'times', 'flags'?, 'dl'?};
    times = (created, accessed, written, entry modified) POSIX. tamper: file name whose stored bytes are altered
    after the hashes were recorded."""
    work = tempfile.mkdtemp(dir=out_dir)
    media = bytearray()

    def place(nodes):
        for e in nodes:
            if e.get("children") is not None:
                place(e["children"])
                continue
            e["off"], e["size"] = len(media), len(e["data"])
            e["md5"] = hashlib.md5(e["data"]).hexdigest()
            e["sha1"] = hashlib.sha1(e["data"]).hexdigest()
            media.extend(e["data"] or b"\0")
            if e["name"] == tamper and e["data"]:
                media[e["off"]] ^= 0xFF
    place(tree)
    total = len(media)
    media.extend(bytes((-len(media)) % 32768))
    raw = os.path.join(work, "media.raw")
    with open(raw, "wb") as f:
        f.write(media)
    cmd = ["ewfacquire", "-u", "-q", "-t", os.path.join(work, "acq"), "-c", "none", "-f", "encase6", "-d", "sha1",
           "-C", "CASE-L01", "-D", "synthetic L01", "-e", "Examiner L", "-E", "EV-L01", "-N", "test"]
    if segment_bytes:
        cmd += ["-S", str(segment_bytes)]
    subprocess.run(cmd + [raw], check=True, capture_output=True)
    segs = sorted(p for p in os.listdir(work) if p.startswith("acq.E"))
    lt = _ltree(tree, total, with_md5).encode("utf-16-le")
    lhdr = bytearray(hashlib.md5(lt).digest() + struct.pack("<Q", len(lt)) + bytes(24))
    struct.pack_into("<I", lhdr, 24, zlib.adler32(bytes(lhdr)))
    out = []
    for i, sname in enumerate(segs, start=1):
        with open(os.path.join(work, sname), "rb") as f:
            d = f.read()
        secs = []
        for t, body, size in _sections(d):
            if t in ("volume", "disk", "data"):
                body = _media_logical(body)
            secs.append((t, body, size))
        if i == len(segs):
            last_t2 = max(j for j, s in enumerate(secs) if s[0] == "table2")
            secs.insert(last_t2 + 1, ("ltree", bytes(lhdr) + lt, None))
        buf = bytearray((L.E01_MAGIC if keep_evf else L.L01_MAGIC) + d[8:13])
        for t, body, size in secs:
            off = len(buf)
            if t in ("done", "next"):
                buf += _desc(t, off, size)
            else:
                buf += _desc(t, off + 76 + len(body), 76 + len(body)) + body
        ext = ("E" if keep_evf else "L") + f"{i:02d}"
        p = os.path.join(out_dir, f"{name}.{ext}")
        with open(p, "wb") as f:
            f.write(buf)
        out.append(p)
    shutil.rmtree(work, ignore_errors=True)
    return out


def sample_tree(big: bytes | None = None, nested: bytes | None = None) -> list:
    files = [{"name": "letter.txt", "data": b"Dear Sir, the meeting is moved to Tuesday.\n" * 30,
              "times": (T0 + 1, T0 + 2, T0 + 3, T0 + 4)},
             {"name": "empty.txt", "data": b"", "times": (T0, T0, T0, T0)},
             {"name": "Grüße.txt", "data": "Grüße".encode(), "times": (T0, T0, T0, T0)},
             {"name": "gone.txt", "data": b"deleted file content", "times": (T0, T0, T0, T0), "flags": 0x80 | 0x2,
              "dl": T0 + 99}]
    if big is not None:
        files.append({"name": "big.bin", "data": big, "times": (T0, T0, T0, T0)})
    if nested is not None:
        files.append({"name": "pack.zip", "data": nested, "times": (T0, T0, T0, T0)})
    return [{"name": "C", "times": (T0 - 10, T0 - 9, T0 - 8, T0 - 7), "children": [
                {"name": "Docs", "times": (T0 - 5, T0 - 4, T0 - 3, T0 - 2), "children": files},
                {"name": "Empty dir", "times": (T0, T0, T0, T0), "children": []}]},
            {"name": "photo.bin", "data": bytes(range(256)) * 40, "times": (T0 + 10, T0 + 11, T0 + 12, T0 + 13)}]


def _sink(tmp_path, **o):
    opts = normalise_options(o)
    return ChildSink(str(tmp_path), opts, opts["max_expand_bytes"], 0)


def _expand(p, tmp_path, name=None, **o):
    s = _sink(tmp_path, **o)
    src = Source(data=p) if isinstance(p, bytes) else Source(path=p)
    try:
        expand("ewf_logical", src, s, name or (os.path.basename(p) if isinstance(p, str) else "x.L01"))
    except LimitReached:
        pass
    return s


def _data(ch) -> bytes:
    if ch.get("data") is not None:
        return ch["data"]
    with open(ch["tmp"], "rb") as f:
        return f.read()


# =====================================================================================================================
def test_sniff_l01_vs_e01(tmp_path):
    from analyser.extract import sniff
    (p,) = make_l01(sample_tree(), str(tmp_path))
    with open(p, "rb") as f:
        ti = sniff(f.read(65536), "evidence.L01")
    assert ti.container == "ewf_logical" and ti.category == "Archive" and not ti.ext_mismatch
    # a physical E01 (media type fixed) is not a container
    raw = tmp_path / "disk.raw"
    raw.write_bytes(os.urandom(65536))
    subprocess.run(["ewfacquire", "-u", "-q", "-t", str(tmp_path / "disk"), "-c", "none", "-f", "encase6",
                    str(raw)], check=True, capture_output=True)
    with open(tmp_path / "disk.E01", "rb") as f:
        assert sniff(f.read(65536), "disk.E01").container is None
    # an E01 whose volume section says "logical evidence" (0x0e) is
    (q,) = make_l01(sample_tree(), str(tmp_path), name="logical_e", keep_evf=True)
    with open(q, "rb") as f:
        head = f.read(65536)
    assert L.head_kind(head) == "e01_logical" and sniff(head, "logical_e.E01").container == "ewf_logical"
    assert L.head_kind(b"LEF2\r\n\x81\x00" + bytes(100)) == "lx01"


def test_tree_names_times_data_and_hashes(tmp_path):
    tree = sample_tree()
    (p,) = make_l01(tree, str(tmp_path))
    s = _expand(p, tmp_path)
    assert s.status is None
    by = {c["member"]: c for c in s.children}
    assert [c["member"] for c in s.children if c.get("is_dir")] == ["C", "C/Docs", "C/Empty dir"]
    for e in tree[0]["children"][0]["children"]:
        ch = by[f"C/Docs/{e['name']}"]
        assert _data(ch) == e["data"] and ch["size"] == len(e["data"])
        assert ch["ctime"] == e["times"][0] and ch["atime"] == e["times"][1] and ch["mtime"] == e["times"][2]
        assert ch["meta"]["l01_hash_check"] == "match"
        assert ch["meta"]["l01_entry_modified"] == e["times"][3]
    assert _data(by["photo.bin"]) == bytes(range(256)) * 40
    gone = by["C/Docs/gone.txt"]["meta"]
    assert gone["deleted"] is True and "hidden" in gone["l01_attributes"] and gone["l01_deleted_time"] == T0 + 99
    assert by["C/Docs"]["mtime"] == T0 - 3 and by["C/Docs"]["ctime"] == T0 - 5
    im = s.item_meta
    assert im["logical_image"] == "L01" and "l01_ltree_note" not in im
    assert im["acquisition"]["case_number"] == "CASE-L01" and im["acquisition"]["examiner_name"] == "Examiner L"
    assert im["l01_items"]["files"] == 5 and im["l01_items"]["folders"] == 3 and im["l01_items"]["deleted"] == 1
    s.cleanup()


def test_multi_segment(tmp_path):
    big = os.urandom(2_600_000)
    segs = make_l01(sample_tree(big=big), str(tmp_path), segment_bytes=1024 * 1024)
    assert len(segs) >= 3 and segs[1].endswith(".L02")
    s = _expand(segs[0], tmp_path)
    ch = next(c for c in s.children if c["member"] == "C/Docs/big.bin")
    assert _data(ch) == big and ch["meta"]["l01_hash_check"] == "match"
    assert s.item_meta["l01_segments"] == len(segs)
    s2 = _expand(segs[1], tmp_path)
    assert s2.children == [] and s2.item_meta["l01_segment_of"] == "evidence.L01"
    s.cleanup()


def test_tampered_data_is_stored_hash_mismatch(tmp_path):
    (p,) = make_l01(sample_tree(), str(tmp_path), tamper="letter.txt")
    s = _expand(p, tmp_path)
    by = {c["member"]: c for c in s.children}
    ch = by["C/Docs/letter.txt"]
    assert ch["status"] is None and ch["content_status"] == "corrupt"
    assert ch["content_detail"].startswith("Stored hash mismatch: MD5 stored")
    assert ch["meta"]["l01_hash_check"] == "mismatch"
    assert by["photo.bin"]["meta"]["l01_hash_check"] == "match"
    assert s.item_meta["l01_hash_mismatches"] == 1


def test_no_stored_hash_and_in_memory(tmp_path):
    (p,) = make_l01(sample_tree(), str(tmp_path), with_md5=False)
    with open(p, "rb") as f:
        data = f.read()
    s = _expand(data, tmp_path, "nested.L01")
    assert s.status is None
    assert {c["meta"]["l01_hash_check"] for c in s.children if not c.get("is_dir")} == {"not_stored"}


def test_not_an_l01_is_corrupt(tmp_path):
    bad = L.L01_MAGIC + b"\x01\x01\x00\x00\x00" + os.urandom(4000)
    with pytest.raises(L.EWFLogicalError):
        _expand(bad, tmp_path, "bad.L01")


def test_e2e_ingest_l01_with_nested_zip_and_mismatch(tmp_path):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("inside/plan.txt", "meet at the harbour at midnight")
    src = tmp_path / "evidence"
    src.mkdir()
    make_l01(sample_tree(nested=zb.getvalue()), str(src), tamper="Grüße.txt")
    c = Case.create(str(tmp_path / "ws"), "l01")
    ev, job = add_evidence(c, str(src), "src", None, {"workers": 0}, None)
    path = c.path
    c.close()
    run_job(path, job)
    c = Case(path)
    try:
        rows = {r["vpath"]: dict(r) for r in c.db.execute(
            "SELECT vpath, is_dir, status, status_detail, ctime, mtime, atime, meta, category FROM items "
            "WHERE evidence_id=?", (ev,))}
        base = f"ev{ev}:/evidence.L01!/"
        assert rows[f"ev{ev}:/evidence.L01"]["category"] == "Archive"
        assert rows[f"ev{ev}:/evidence.L01"]["status"] == "ok"
        letter = rows[base + "C/Docs/letter.txt"]
        assert letter["status"] == "ok" and letter["mtime"] == T0 + 3 and letter["ctime"] == T0 + 1
        assert json.loads(letter["meta"])["l01_hash_check"] == "match"
        assert rows[base + "C/Empty dir"]["is_dir"] == 1
        assert rows[base + "C/Docs/pack.zip!/inside/plan.txt"]["status"] == "ok"
        bad = rows[base + "C/Docs/Grüße.txt"]
        assert bad["status"] == "corrupt" and bad["status_detail"].startswith("Stored hash mismatch")
    finally:
        c.close()
