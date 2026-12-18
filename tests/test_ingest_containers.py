"""Unit tests for analyser.ingest.containers (no extract dependency)."""
from __future__ import annotations

import gzip
import io
import os
import tarfile
import zipfile
from email.message import EmailMessage

import pytest

from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.options import normalise_options


def _sink(tmp_path, **o):
    opts = normalise_options(o)
    return ChildSink(str(tmp_path), opts, opts["max_expand_bytes"], 0)


def _run(kind, data, tmp_path, name="x", **o):
    s = _sink(tmp_path, **o)
    s.src_size = len(data)
    try:
        expand(kind, Source(data=data), s, name)
    except LimitReached:
        pass
    return s


def test_zip_dirs_and_traversal(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("a/b/c.txt", "c")
        z.writestr("../../evil.txt", "e")
        z.writestr("dir/", "")
    s = _run("zip", b.getvalue(), tmp_path)
    assert sorted(c["member"] for c in s.children) == ["a/b/c.txt", "evil.txt"]


def test_zip_max_members(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i in range(10):
            z.writestr(f"f{i}.txt", str(i))
    s = _run("zip", b.getvalue(), tmp_path, max_members=3)
    assert len(s.children) == 3 and s.status == "limit"


def test_budget(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i in range(5):
            z.writestr(f"f{i}.bin", os.urandom(1000))
    s = _run("zip", b.getvalue(), tmp_path, max_expand_bytes=2500)
    ok = [c for c in s.children if c["status"] is None]
    assert len(ok) == 2 and s.status == "limit"


def test_spill_large_member(tmp_path, monkeypatch):
    import analyser.ingest.containers as C
    monkeypatch.setattr(C, "INLINE_MAX", 1000)
    data = os.urandom(5000)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("big.bin", data)
    s = _run("zip", b.getvalue(), tmp_path)
    ch = s.children[0]
    assert ch["data"] is None and open(ch["tmp"], "rb").read() == data
    s.cleanup()
    assert not os.path.exists(ch["tmp"])


def test_tgz(tmp_path):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for n, d in (("x/one.txt", b"one"), ("two.txt", b"two")):
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            ti.mtime = 1700000000
            t.addfile(ti, io.BytesIO(d))
    s = _run("gzip", b.getvalue(), tmp_path, name="a.tgz")
    assert {c["member"]: c["data"] for c in s.children} == {"x/one.txt": b"one", "two.txt": b"two"}
    assert s.children[0]["mtime"] == 1700000000


def test_gzip_name_from_header(tmp_path):
    b = io.BytesIO()
    with gzip.GzipFile(filename="orig.log", mode="wb", fileobj=b, mtime=1600000000) as g:
        g.write(b"hello")
    s = _run("gzip", b.getvalue(), tmp_path, name="renamed.gz")
    assert s.children[0]["member"] == "orig.log" and s.children[0]["data"] == b"hello"


def test_gzip_ratio_limit(tmp_path):
    data = gzip.compress(b"\x00" * (20 * 1024 * 1024))
    s = _run("gzip", data, tmp_path, name="z.bin.gz", max_ratio=10, ratio_min_bytes=1024 * 1024)
    assert s.children[0]["status"] == "limit"


def test_eml_attachments_and_nested_message(tmp_path):
    inner = EmailMessage()
    inner["Subject"] = "Inner"
    inner.set_content("inner body")
    inner.add_attachment(b"PDFDATA", maintype="application", subtype="pdf", filename="deep.pdf")
    m = EmailMessage()
    m["Subject"] = "Outer"
    m.set_content("outer body")
    m.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="a.pdf")
    m.add_attachment(b"%PDF-1.4 y", maintype="application", subtype="pdf", filename="a.pdf")
    m.add_attachment(inner)
    s = _run("eml", m.as_bytes(), tmp_path)
    names = sorted(c["member"] for c in s.children)
    assert names == ["Inner.eml", "a (2).pdf", "a.pdf"]  # deep.pdf belongs to Inner.eml


def test_mbox_split(tmp_path):
    mb = (b"From a@b Thu Jan  1 00:00:00 2025\nSubject: One\n\nbody1\n>From quoted\n\n"
          b"From a@b Thu Jan  1 00:00:00 2025\nSubject: Two/Three\n\nbody2\n")
    s = _run("mbox", mb, tmp_path)
    assert [c["member"] for c in s.children] == ["0001 One.eml", "0002 Two-Three.eml"]
    assert b"From quoted" in s.children[0]["data"]



def test_small_highly_compressible_member_is_not_limited(tmp_path):
    """Real-world case (Google Takeout): a 2.7 MB member compressed 300:1 is legitimate data, not a zip bomb."""
    import io, zipfile
    payload = b"\x00" * (2_814_564 - 64) + b"tail-of-a-sparse-db" + b"\x00" * 45
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Archive/Library/Artifacts/db.bin", payload)
    s = _run("zip", buf.getvalue(), tmp_path, name="Archive.zip")
    assert s.status != "limit"
    assert any(c.get("status", "ok") != "limit" for c in s.children if not c.get("is_dir"))


def test_large_bomb_still_limited(tmp_path):
    """A member that would expand past the exemption at an extreme ratio is still stopped."""
    s = _run("gzip", __import__("gzip").compress(b"\x00" * (8 * 1024 * 1024)), tmp_path, name="b.gz",
             max_ratio=10, ratio_min_bytes=4 * 1024 * 1024)
    assert s.status == "limit" or any(c.get("status") == "limit" for c in s.children)
