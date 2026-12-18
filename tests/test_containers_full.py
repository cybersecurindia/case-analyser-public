"""Full container coverage: RAR (v4/v5, volumes, solid, encrypted), PST/OST, mbox variants,
emlx, OLM, 7-Zip CLI formats (cab/iso/arj/wim/split/zipx), zstd, missing-tool behaviour,
and nested chains through a real ingest.

Fixtures: tests/fixtures/containers/ (see README.md there for sources and licences).
RAR archives with custom content are produced by a tiny RAR4 'store' writer below
(RAR cannot be created by free tools); the decoders under test are real (rarfile + 7-Zip/UnRAR/unar).
"""
from __future__ import annotations

import io
import lzma
import os
import random
import shutil
import sqlite3
import struct
import sys
import tarfile
import zipfile
import zlib
from email.message import EmailMessage

import pytest

from analyser.ingest import archivetools
from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.options import normalise_options

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "containers")
RARDIR = os.path.join(FIX, "rar")
PSTDIR = os.path.join(FIX, "pst")
MISC = os.path.join(FIX, "misc")

try:
    import rarfile  # noqa: F401
    HAVE_RARFILE = True
except ImportError:  # pragma: no cover
    HAVE_RARFILE = False
try:
    import pypff  # noqa: F401
    HAVE_PYPFF = True
except ImportError:  # pragma: no cover
    HAVE_PYPFF = False


def _have_rar_tool() -> bool:
    return HAVE_RARFILE and bool(archivetools.rar_backends())


def _have_7z() -> bool:
    return archivetools.find_7z() is not None


need_rar = pytest.mark.skipif(not _have_rar_tool(), reason="no RAR backend (rarfile + 7-Zip/UnRAR/unar)")
need_7z = pytest.mark.skipif(not _have_7z(), reason="7-Zip not installed")
need_pff = pytest.mark.skipif(not HAVE_PYPFF, reason="libpff-python not installed")


# ---------------------------------------------------------------- helpers
def _sniff_kind(data: bytes, name: str):
    from analyser.extract import sniff
    return sniff(data[:65536], name, lambda: io.BytesIO(data))


def run_expand(path_or_data, tmp_path, name=None, kind=None, **o):
    opts = normalise_options(o)
    if isinstance(path_or_data, (bytes, bytearray)):
        data = bytes(path_or_data)
        src = Source(data=data)
        assert name
    else:
        path = str(path_or_data)
        name = name or os.path.basename(path)
        src = Source(path=path)
        with open(path, "rb") as fh:
            data = fh.read(65536)
    if kind is None:
        from analyser.extract import sniff
        kind = sniff(data[:65536], name, src.open).container
    sink = ChildSink(str(tmp_path), opts, opts["max_expand_bytes"], src.size())
    try:
        expand(kind, src, sink, name)
    except LimitReached:
        pass
    return sink


def child_bytes(ch) -> bytes:
    if ch.get("data") is not None:
        return ch["data"]
    with open(ch["tmp"], "rb") as fh:
        return fh.read()


def members(sink, status="any"):
    return [c["member"] for c in sink.children if status == "any" or c["status"] == status]


def unxz(src, dst_dir, name=None) -> str:
    out = os.path.join(str(dst_dir), name or os.path.basename(src)[:-3])
    with lzma.open(src) as fi, open(out, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    return out


def make_rar4(files, password=None) -> bytes:
    """Minimal RAR 2.9 writer: stored members, optional RAR3 AES-128 encryption (key derivation from rarfile)."""
    out = bytearray(b"Rar!\x1a\x07\x00")
    body = struct.pack("<BHHHI", 0x73, 0x0000, 13, 0, 0)
    out += struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body
    for name, data in files:
        nm = name.encode("ascii")
        flags = 0x8000 | 0x0020
        salt, payload = b"", data
        if password is not None:
            import rarfile as _rf
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            flags |= 0x0004 | 0x0400
            salt = os.urandom(8)
            key, iv = _rf.rar3_s2k(password, salt)
            enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
            payload = enc.update(data + b"\0" * ((-len(data)) % 16)) + enc.finalize()
        fixed = struct.pack("<IIBIIBBHI", len(payload), len(data), 3, zlib.crc32(data) & 0xFFFFFFFF,
                            0x5A8E0000, 29, 0x30, len(nm), 0x81A4 << 16 | 0x20)
        hb = struct.pack("<BHH", 0x74, flags, 7 + len(fixed) + len(nm) + len(salt)) + fixed + nm + salt
        out += struct.pack("<H", zlib.crc32(hb) & 0xFFFF) + hb + payload
    end = struct.pack("<BHH", 0x7B, 0x4000, 7)
    out += struct.pack("<H", zlib.crc32(end) & 0xFFFF) + end
    return bytes(out)


def make_pdf(text: str) -> bytes:
    """Tiny valid one-page PDF with real text (correct xref offsets)."""
    content = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def make_eml(subject, mid, body, frm="alice@example.com", to="bob@example.com", att=None, irt=None,
             date="Mon, 03 Feb 2025 09:00:00 +0000") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"], m["Date"] = frm, to, subject, mid, date
    if irt:
        m["In-Reply-To"] = irt
    m.set_content(body)
    if att:
        name, data, mt, st = att
        m.add_attachment(data, maintype=mt, subtype=st, filename=name)
    return m.as_bytes()


def mbox_of(*emls, style="mboxrd") -> bytes:
    out = b""
    for e in emls:
        e = e.replace(b"\r\n", b"\n").rstrip(b"\n") + b"\n"
        if style == "mboxrd":
            e = b"\n".join((b">" + ln) if ln.lstrip(b">").startswith(b"From ") else ln for ln in e.split(b"\n"))
        out += b"From sender@example.com Mon Feb  3 09:00:00 2025\n" + e + b"\n"
    return out


# ====================================================================== RAR
@need_rar
@pytest.mark.parametrize("fn", ["rar3-subdirs.rar", "rar5-subdirs.rar"])
def test_rar_v4_v5_subdirs(tmp_path, fn):
    s = run_expand(os.path.join(RARDIR, fn), tmp_path)
    assert s.status is None
    assert sorted(members(s, None)) == ["sub/dir1/file1.txt", "sub/dir2/file2.txt", "sub/with space/long fn.txt",
                                        "sub/üȵĩöḋè/file.txt"]
    assert child_bytes(next(c for c in s.children if c["member"] == "sub/dir1/file1.txt")) == b"file1\n"


@need_rar
@pytest.mark.parametrize("fn", ["rar5-solid.rar", "rar3-solid.rar"])
def test_rar_solid(tmp_path, fn):
    s = run_expand(os.path.join(RARDIR, fn), tmp_path)
    assert s.item_meta.get("rar_solid") is True
    assert sorted(members(s)) == ["stest1.txt", "stest2.txt"]
    ok = [c for c in s.children if c["status"] is None]
    if fn == "rar5-solid.rar" or archivetools.find_unar() or archivetools.find_unrar():
        assert len(ok) == 2 and all(c["size"] == 2048 for c in ok)
    else:  # Debian's 7-Zip 23.01 crashes on this RAR 2.9 solid sample: must be reported, never skipped
        assert all(c["status"] in (None, "corrupt") for c in s.children)


@need_rar
@pytest.mark.parametrize("first,others", [
    ("rar5-vols.part1.rar", ["rar5-vols.part2.rar", "rar5-vols.part3.rar"]),
    ("rar3-vols.part1.rar", ["rar3-vols.part2.rar", "rar3-vols.part3.rar"]),
    ("rar3-old.rar", ["rar3-old.r00", "rar3-old.r01"]),
])
def test_rar_multivolume(tmp_path, first, others):
    s = run_expand(os.path.join(RARDIR, first), tmp_path)
    assert s.status is None
    sizes = {c["member"]: c["size"] for c in s.children if c["status"] is None}
    assert sizes == {"vols/bigfile.txt": 205000, "vols/smallfile.txt": 2050}
    assert s.item_meta["rar_volumes"] == [first] + others
    for o in others:
        v = run_expand(os.path.join(RARDIR, o), tmp_path)
        assert v.children == [] and v.status is None
        assert v.item_meta["rar_volume_of"] == first


@need_rar
def test_rar_volume_inside_container_reports_missing_volume(tmp_path):
    data = open(os.path.join(RARDIR, "rar5-vols.part1.rar"), "rb").read()
    s = run_expand(data, tmp_path, name="rar5-vols.part1.rar", kind="rar")
    big = next(c for c in s.children if c["member"] == "vols/bigfile.txt")
    assert big["status"] == "corrupt" and big["detail"]


@need_rar
@pytest.mark.parametrize("fn", ["rar5-psw.rar", "rar3-comment-psw.rar"])
def test_rar_encrypted_files(tmp_path, fn):
    s = run_expand(os.path.join(RARDIR, fn), tmp_path)
    assert s.status == "encrypted" and members(s, "encrypted")
    s = run_expand(os.path.join(RARDIR, fn), tmp_path, passwords=["nope", "password"])
    assert s.status is None and members(s, None) and not members(s, "encrypted")


@need_rar
@pytest.mark.parametrize("fn,names", [("rar5-hpsw.rar", ["stest1.txt", "stest2.txt"]),
                                      ("rar3-comment-hpsw.rar", ["file1.txt", "file2.txt"])])
def test_rar_encrypted_headers(tmp_path, fn, names):
    s = run_expand(os.path.join(RARDIR, fn), tmp_path)
    assert s.status == "encrypted" and "headers" in s.detail and s.children == []
    s = run_expand(os.path.join(RARDIR, fn), tmp_path, passwords=["wrong", "password"])
    assert s.status is None and sorted(members(s, None)) == names
    assert s.item_meta["rar_header_encrypted"] is True


@need_rar
def test_rar_written_encrypted_with_password_list(tmp_path):
    data = make_rar4([("secret.txt", b"pineapple ledger\n")], password="Harbour2024!")
    s = run_expand(data, tmp_path, name="s.rar", passwords=["x", "Harbour2024!"])
    assert [child_bytes(c) for c in s.children] == [b"pineapple ledger\n"]


def test_rar_no_tool_is_unsupported_not_skipped(tmp_path, monkeypatch):
    if not HAVE_RARFILE:
        pytest.skip("rarfile not installed")
    monkeypatch.setenv("ANALYSER_NO_EXTERNAL_TOOLS", "1")
    archivetools.reset_cache()
    try:
        s = run_expand(os.path.join(RARDIR, "rar5-subdirs.rar"), tmp_path)
    finally:
        monkeypatch.delenv("ANALYSER_NO_EXTERNAL_TOOLS")
        archivetools.reset_cache()
    assert s.status == "unsupported" and "7-Zip" in s.detail
    assert len(s.children) == 4 and all(c["status"] == "unsupported" for c in s.children)


def test_rar_option_use_external_tools_off(tmp_path):
    if not HAVE_RARFILE:
        pytest.skip("rarfile not installed")
    s = run_expand(os.path.join(RARDIR, "rar3-subdirs.rar"), tmp_path, use_external_tools=False)
    assert s.status == "unsupported" and all(c["status"] == "unsupported" for c in s.children)


# ====================================================================== 7-Zip CLI formats
@need_7z
@pytest.mark.parametrize("fn", ["sample.cab", "sample.arj", "sample.wim", "sample.iso.xz"])
def test_cli_formats(tmp_path, fn):
    p = os.path.join(MISC, fn)
    if fn.endswith(".xz"):
        p = unxz(p, tmp_path)
    s = run_expand(p, tmp_path)
    assert s.status is None, s.detail
    assert sorted(members(s, None)) == ["ledger.txt", "sub/note.eml"]
    assert b"harbour account 4471" in child_bytes(next(c for c in s.children if c["member"] == "ledger.txt"))


def test_cli_formats_without_7zip_are_unsupported(tmp_path, monkeypatch):
    monkeypatch.setattr(archivetools, "find_7z", lambda: None)
    s = run_expand(os.path.join(MISC, "sample.cab"), tmp_path)
    assert s.status == "unsupported" and "7-Zip" in s.detail and "winget" in s.detail


def test_sniff_new_signatures():
    from analyser.extract import sniff
    cases = {
        "a.cab": open(os.path.join(MISC, "sample.cab"), "rb").read(),
        "a.arj": open(os.path.join(MISC, "sample.arj"), "rb").read(),
        "a.wim": open(os.path.join(MISC, "sample.wim"), "rb").read(),
    }
    for name, data in cases.items():
        assert sniff(data, name).container == name.split(".")[1]
    import zstandard
    assert sniff(zstandard.ZstdCompressor().compress(b"x" * 100), "a.zst").container == "zstd"
    assert sniff(b"!<arch>\ndebian-binary   ", "x.deb").container == "ar"
    assert sniff(b"\x1f\x9d\x90abc", "x.Z").container == "z"
    assert sniff(random.Random(7).randbytes(4096), "backup.zip.002").container == "split"
    assert sniff(b"// <!-- <mdb:mork:z v=\"1.4\"/> -->\n< <(a=c)>", "Inbox.msf").category == "Data File"


@need_7z
def test_zip_aes_and_deflate64_via_7zip(tmp_path):
    exe = archivetools.find_7z()["path"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_bytes(b"alpha bravo " * 50)
    (src / "b.txt").write_bytes(os.urandom(3000).hex().encode())
    aes, d64 = tmp_path / "aes.zip", tmp_path / "d64.zip"
    archivetools._run([exe, "a", "-tzip", "-mem=AES256", "-pS3cret!", str(aes), str(src / "a.txt")])
    archivetools._run([exe, "a", "-tzip", "-mm=Deflate64", str(d64), str(src / "a.txt"), str(src / "b.txt")])
    s = run_expand(str(aes), tmp_path)
    assert s.status == "encrypted" and members(s, "encrypted") == ["a.txt"]
    s = run_expand(str(aes), tmp_path, passwords=["no", "S3cret!"])
    assert s.status is None and [child_bytes(c) for c in s.children] == [b"alpha bravo " * 50]
    assert {i.compress_type for i in zipfile.ZipFile(d64).infolist()} == {9}
    s = run_expand(str(d64), tmp_path)
    assert s.status is None and sorted(members(s, None)) == ["a.txt", "b.txt"]


@need_7z
def test_split_7z_parts(tmp_path):
    import py7zr
    whole = io.BytesIO()
    with py7zr.SevenZipFile(whole, "w") as z:
        z.writestr(os.urandom(150_000).hex().encode(), "big.txt")
        z.writestr(b"split archive member", "small.txt")
    data = whole.getvalue()
    parts = [data[i:i + 100_000] for i in range(0, len(data), 100_000)]
    for i, p in enumerate(parts, 1):
        (tmp_path / f"set.7z.{i:03d}").write_bytes(p)
    s = run_expand(str(tmp_path / "set.7z.001"), tmp_path)
    assert s.status is None and sorted(members(s, None)) == ["big.txt", "small.txt"]
    s2 = run_expand(str(tmp_path / "set.7z.002"), tmp_path)
    assert s2.children == [] and s2.item_meta["split_volume_of"] == "set.7z.001"


@need_7z
def test_spanned_zip(tmp_path):
    if not shutil.which("zip"):
        pytest.skip("Info-ZIP not installed (needed to create the spanned sample)")
    (tmp_path / "big.txt").write_bytes(os.urandom(250_000).hex().encode())
    archivetools._run(["zip", "-q", "-s", "100k", str(tmp_path / "span.zip"), str(tmp_path / "big.txt")])
    s = run_expand(str(tmp_path / "span.zip"), tmp_path)
    assert s.status is None and [c["size"] for c in s.children] == [500_000]
    assert run_expand(str(tmp_path / "span.z01"), tmp_path).item_meta["split_volume_of"] == "span.zip"


def test_tar_zst_and_zst(tmp_path):
    import zstandard
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for n, d in (("dir/one.txt", b"one zst"), ("two.txt", b"two zst")):
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            t.addfile(ti, io.BytesIO(d))
    s = run_expand(zstandard.ZstdCompressor().compress(b.getvalue()), tmp_path, name="x.tar.zst")
    assert sorted(members(s)) == ["dir/one.txt", "two.txt"]
    s = run_expand(zstandard.ZstdCompressor().compress(b"plain"), tmp_path, name="note.txt.zst")
    assert members(s) == ["note.txt"] and child_bytes(s.children[0]) == b"plain"


@need_7z
def test_7z_python_unsupported_method_falls_back_to_cli(tmp_path):
    exe = archivetools.find_7z()["path"]
    (tmp_path / "x.exe").write_bytes(b"MZ" + os.urandom(5000))
    arc = tmp_path / "bcj2.7z"
    archivetools._run([exe, "a", "-m0=BCJ2", "-m1=LZMA", "-m2=LZMA", "-m3=LZMA", "-mb0:1", "-mb0s1:2",
                       "-mb0s2:3", str(arc), str(tmp_path / "x.exe")])
    s = run_expand(str(arc), tmp_path)
    assert s.status is None and members(s, None) == ["x.exe"]
    assert "python_error" in s.item_meta


# ====================================================================== PST / OST
@need_pff
def test_pst_contacts_calendar_distlist(tmp_path):
    s = run_expand(os.path.join(PSTDIR, "dist-list.pst"), tmp_path)
    assert s.status is None
    m = set(members(s, None))
    assert {"Top of Personal Folders/Contacts/0001 test dist list.vcf",
            "Top of Personal Folders/Contacts/0002 contact name 1.vcf",
            "Top of Personal Folders/Calendar/0001 Test appointment.ics"} <= m
    vcf = child_bytes(next(c for c in s.children if c["member"].endswith("contact name 1.vcf"))).decode()
    assert "EMAIL;TYPE=INTERNET:contact1@rjohnson.id.au" in vcf and "FN:contact name 1" in vcf
    ics = child_bytes(next(c for c in s.children if c["member"].endswith(".ics"))).decode()
    assert "DTSTART:20160802T150000Z" in ics and "SUMMARY:Test appointment" in ics
    assert s.item_meta["mail_store"] == "PST" and s.item_meta["pst_counts"]["contacts"] == 2


@need_pff
def test_pst_password_is_not_encryption(tmp_path):
    s = run_expand(os.path.join(PSTDIR, "passworded.pst"), tmp_path)
    assert s.status is None and any(x.endswith(".vcf") for x in members(s, None))


@need_pff
def test_ost_2013_messages(tmp_path):
    p = unxz(os.path.join(PSTDIR, "example-2013.ost.xz"), tmp_path)
    s = run_expand(p, tmp_path)
    assert s.item_meta["mail_store"] == "OST"
    m = members(s, None)
    assert "Root - Mailbox/IPM_SUBTREE/Inbox/0001 Microsoft Outlook Test Message.eml" in m
    assert "Root - Mailbox/IPM_SUBTREE/Sent Items/0001 Test 2.eml" in m
    from analyser.extract import mail
    r = mail.parse_eml_bytes(child_bytes(s.children[m.index("Root - Mailbox/IPM_SUBTREE/Sent Items/0001 Test 2.eml")]))
    assert r["email"]["subject"] == "Test 2" and r["email"]["sent_at"]


@need_pff
def test_ost_attachments_and_headers(tmp_path):
    p = unxz(os.path.join(PSTDIR, "pstextractortest.ost.xz"), tmp_path, "mailbox.ost")
    s = run_expand(p, tmp_path)
    by = {c["member"]: c for c in s.children}
    key = "Root - Mailbox/IPM_SUBTREE/Inbox/0007 text, jpg, pdf attachments.eml"
    assert key in by
    from analyser.extract import mail
    raw = child_bytes(by[key])
    r = mail.parse_eml_bytes(raw)
    assert r["email"]["from_addr"] == "epfromer@gmail.com"
    assert json_list(r["email"]["to_addrs"]) == ["pstextractortest@outlook.com"]
    assert r["email"]["message_id"]
    assert sorted(r["meta"]["attachments"])[0] == "Clinometer Usage.pdf"
    # attachments become children of the .eml (normal nested expansion)
    e = run_expand(raw, tmp_path, name="m.eml", kind="eml")
    att = {c["member"]: child_bytes(c) for c in e.children}
    assert att["Clinometer Usage.pdf"].startswith(b"%PDF") and att["text.txt"].startswith(b"this is a")
    # calendar folder -> .ics, holidays subfolder
    assert any(k.startswith("Root - Mailbox/IPM_SUBTREE/Calendar/United States holidays/") and k.endswith(".ics")
               for k in by)
    assert s.item_meta["pst_counts"]["messages"] >= 14


def json_list(s):
    import json
    return json.loads(s)


@need_pff
def test_pst_guards_max_members(tmp_path):
    p = unxz(os.path.join(PSTDIR, "pstextractortest.ost.xz"), tmp_path, "mailbox.ost")
    s = run_expand(p, tmp_path, max_members=5)
    assert len(s.children) == 5 and s.status == "limit"


def test_pst_unsupported_without_libpff_or_readpst(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pypff", None)  # import fails
    monkeypatch.setattr(archivetools, "find_readpst", lambda: None)
    s = run_expand(os.path.join(PSTDIR, "dist-list.pst"), tmp_path)
    assert s.status == "unsupported" and "libpff-python" in s.detail


def test_pst_readpst_fallback(tmp_path, monkeypatch):
    if not archivetools.find_readpst():
        pytest.skip("readpst not installed")
    monkeypatch.setitem(sys.modules, "pypff", None)
    p = unxz(os.path.join(PSTDIR, "example-2013.ost.xz"), tmp_path)
    s = run_expand(p, tmp_path)
    assert s.item_meta["pst_engine"].startswith("readpst")
    assert any(m.endswith("Microsoft Outlook Test Message.eml") for m in members(s, None))


# ====================================================================== MBOX / EMLX / OLM
def test_mbox_mboxrd_and_mboxo_unescape(tmp_path):
    e = make_eml("Quote", "<q@x>", "line one\nFrom here on we go\n>From already quoted\n")
    s = run_expand(mbox_of(e, e.replace(b"<q@x>", b"<q2@x>")), tmp_path, name="a.mbox", kind="mbox")
    assert len(s.children) == 2
    body = child_bytes(s.children[0])
    assert b"\nFrom here on we go\n" in body and b"\n>From already quoted\n" in body


def test_mbox_cl2_content_length_protects_unescaped_from(tmp_path):
    body = b"first\n\nFrom the desk of the director\nsecond\n"
    msg1 = (b"From: a@x.com\nSubject: CL one\nContent-Length: %d\n\n" % len(body)) + body
    msg2 = b"From: b@x.com\nSubject: CL two\nContent-Length: 4\n\nbye\n"
    mb = b"From a@x.com Mon Feb  3 09:00:00 2025\n" + msg1 + b"\nFrom b@x.com Mon Feb  3 10:00:00 2025\n" + msg2
    s = run_expand(mb, tmp_path, name="cl2.mbox", kind="mbox")
    assert members(s) == ["0001 CL one.eml", "0002 CL two.eml"]
    assert b"From the desk of the director" in child_bytes(s.children[0])


def test_mbox_wrong_content_length_falls_back(tmp_path):
    mb = (b"From a Mon Feb  3 09:00:00 2025\nSubject: one\nContent-Length: 999\n\nbody one\n\n"
          b"From b Mon Feb  3 09:00:00 2025\nSubject: two\n\nbody two\n")
    s = run_expand(mb, tmp_path, name="x.mbox", kind="mbox")
    assert members(s) == ["0001 one.eml", "0002 two.eml"]


def test_thunderbird_mbox_without_extension_and_msf(tmp_path):
    tb = (b"From - Mon Feb 03 09:00:00 2025\nX-Mozilla-Status: 0001\nX-Mozilla-Status2: 00000000\n"
          b"X-Mozilla-Keys:                                                                                 \n")
    e = make_eml("Thunderbird", "<tb@x>", "hello from thunderbird")
    data = tb + e.replace(b"\r\n", b"\n") + b"\n" + tb + make_eml("TB 2", "<tb2@x>", "x").replace(b"\r\n", b"\n")
    ti = _sniff_kind(data, "Inbox")
    assert ti.container == "mbox" and not ti.ext_mismatch
    s = run_expand(data, tmp_path, name="Inbox", kind="mbox")
    assert members(s) == ["0001 Thunderbird.eml", "0002 TB 2.eml"]
    assert _sniff_kind(b'// <!-- <mdb:mork:z v="1.4"/> -->\n< <(a=c)>', "Inbox.msf").container is None


def test_mbox_streamed_not_read_whole(tmp_path, monkeypatch):
    n = 3000
    with open(tmp_path / "big.mbox", "wb") as fh:
        for i in range(n):
            fh.write(b"From x@y Mon Feb  3 09:00:00 2025\nSubject: m%d\nMessage-ID: <%d@y>\n\n" % (i, i)
                     + b"body line\n" * 30 + b"\n")
    monkeypatch.setattr(Source, "bytes", lambda self: (_ for _ in ()).throw(AssertionError("read whole file")))
    s = run_expand(str(tmp_path / "big.mbox"), tmp_path, kind="mbox")
    assert len(s.children) == n and s.children[-1]["member"] == f"{n:04d} m{n - 1}.eml"


def test_emlx(tmp_path):
    from analyser.extract import mail
    e = make_eml("Apple mail", "<apple@x>", "hello from Mail.app",
                 att=("plan.pdf", make_pdf("Apple plan"), "application", "pdf")).replace(b"\r\n", b"\n")
    emlx = b"%d\n" % len(e) + e + b'<?xml version="1.0"?>\n<plist version="1.0"><dict/></plist>\n'
    ti = _sniff_kind(emlx, "12345.emlx")
    assert ti.container == "eml" and ti.category == "Email"
    r = mail.parse_eml_bytes(emlx)
    assert r["email"]["subject"] == "Apple mail" and r["email"]["message_id"] == "<apple@x>"
    s = run_expand(emlx, tmp_path, name="12345.emlx", kind="eml")
    assert members(s) == ["plan.pdf"]


def _olm_bytes() -> bytes:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<emails><email>
 <OPFMessageCopySubject>OLM shipment</OPFMessageCopySubject>
 <OPFMessageCopySenderAddress><emailAddress OPFContactEmailAddressAddress="viktor@harbour.example"
   OPFContactEmailAddressName="Viktor"/></OPFMessageCopySenderAddress>
 <OPFMessageCopyToAddresses><emailAddress OPFContactEmailAddressAddress="lena@harbour.example"
   OPFContactEmailAddressName="Lena"/></OPFMessageCopyToAddresses>
 <OPFMessageCopySentTime>2024-05-01T10:15:00</OPFMessageCopySentTime>
 <OPFMessageCopyMessageID>&lt;olm1@harbour.example&gt;</OPFMessageCopyMessageID>
 <OPFMessageCopyBody>&lt;html&gt;&lt;body&gt;Container 7 arrives Friday&lt;/body&gt;&lt;/html&gt;</OPFMessageCopyBody>
 <OPFMessageCopyAttachmentList><messageAttachment OPFAttachmentName="manifest.txt"
   OPFAttachmentContentType="text/plain"
   OPFAttachmentURL="Accounts/viktor@harbour.example/com.microsoft.__Attachments/m1/manifest.txt"/>
 </OPFMessageCopyAttachmentList>
</email></emails>"""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Accounts/viktor@harbour.example/com.microsoft.__Messages/Inbox/message_00001.xml", xml)
        z.writestr("Accounts/viktor@harbour.example/com.microsoft.__Attachments/m1/manifest.txt", "crates: 40")
        z.writestr("Categories.xml", "<categories/>")
    return b.getvalue()


def test_olm(tmp_path):
    from analyser.extract import mail
    data = _olm_bytes()
    ti = _sniff_kind(data, "export.olm")
    assert ti.container == "olm" and ti.category == "Mail Store"
    s = run_expand(data, tmp_path, name="export.olm", kind="olm")
    m = members(s, None)
    assert "viktor@harbour.example/Inbox/0001 OLM shipment.eml" in m and "Categories.xml" in m
    assert not any("__Attachments" in x for x in m)  # embedded into the message instead
    r = mail.parse_eml_bytes(child_bytes(s.children[m.index("viktor@harbour.example/Inbox/0001 OLM shipment.eml")]))
    assert r["email"]["from_addr"] == "viktor@harbour.example" and r["meta"]["attachments"] == ["manifest.txt"]
    assert "Container 7 arrives Friday" in r["text"]


# ====================================================================== end-to-end nested chains
@pytest.fixture(scope="module")
def chains(tmp_path_factory):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    import py7zr
    base = tmp_path_factory.mktemp("chains")
    ev = base / "evidence"
    ev.mkdir()
    # chain 1: zip -> rar -> mbox -> eml -> invoice.pdf
    inv = make_eml("Invoice 4471", "<inv4471@harbour.example>", "Please find the invoice.",
                   att=("invoice.pdf", make_pdf("Invoice 4471 QUOKKAMARLIN total 9000 EUR"), "application", "pdf"))
    reply = make_eml("Re: Invoice 4471", "<re4471@harbour.example>", "Paid.", frm="bob@example.com",
                     to="alice@example.com", irt="<inv4471@harbour.example>", date="Tue, 04 Feb 2025 10:00:00 +0000")
    rar = make_rar4([("mail/box.mbox", mbox_of(inv, reply)), ("readme.txt", b"rar readme")])
    with zipfile.ZipFile(ev / "outer.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("inner.rar", rar)
    # chain 2: rar (encrypted, password list) -> 7z -> eml
    seven = io.BytesIO()
    with py7zr.SevenZipFile(seven, "w") as z:
        z.writestr(make_eml("Bundle", "<bundle@x>", "the PANGOLINCIPHER drop is at pier 9"), "bundle/mail.eml")
    (ev / "secret.rar").write_bytes(make_rar4([("bundle.7z", seven.getvalue())], password="Harbour2024!"))
    # multi-volume RAR set
    (ev / "vols").mkdir()
    for f in ("rar5-vols.part1.rar", "rar5-vols.part2.rar", "rar5-vols.part3.rar"):
        shutil.copy(os.path.join(RARDIR, f), ev / "vols" / f)
    # Outlook stores
    shutil.copy(os.path.join(PSTDIR, "dist-list.pst"), ev / "mailbox.pst")
    shutil.copy(os.path.join(PSTDIR, "pstextractortest.ost.xz"), ev / "outlook.ost.xz")
    # Apple Mail bundle + Thunderbird profile
    (ev / "Apple" / "Inbox.mbox").mkdir(parents=True)
    (ev / "Apple" / "Inbox.mbox" / "mbox").write_bytes(mbox_of(make_eml("Apple bundle", "<ab@x>", "apple body")))
    (ev / "Thunderbird").mkdir()
    (ev / "Thunderbird" / "Inbox").write_bytes(mbox_of(make_eml("TB inbox", "<tbi@x>", "tb body")))
    (ev / "Thunderbird" / "Inbox.msf").write_bytes(b'// <!-- <mdb:mork:z v="1.4"/> -->\n< <(a=c)>\n')
    ws = base / "cases"
    case = Case.create(str(ws), "Chains", examiner="tester")
    path = case.path
    ev_id, job_id = add_evidence(case, str(ev), "Chains", "J. Doe",
                                 {"passwords": ["wrong", "Harbour2024!"], "workers": 2}, "tester")
    case.close()
    run_job(path, job_id)
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.row_factory = sqlite3.Row
    yield {"con": con, "ev": ev_id, "job": job_id}
    con.close()


def _it(con, vpath):
    r = con.execute("SELECT * FROM items WHERE vpath=?", (vpath,)).fetchone()
    assert r is not None, "missing " + vpath + "; have: " + ", ".join(
        x[0] for x in con.execute("SELECT vpath FROM items WHERE vpath LIKE ? ORDER BY id LIMIT 60",
                                  (vpath.split("!/")[0] + "%",)))
    return r


@need_rar
def test_chain_zip_rar_mbox_eml_pdf(chains):
    con, e = chains["con"], chains["ev"]
    job = con.execute("SELECT status FROM jobs WHERE id=?", (chains["job"],)).fetchone()[0]
    assert job == "done"
    pdf = _it(con, f"ev{e}:/outer.zip!/inner.rar!/mail/box.mbox!/0001 Invoice 4471.eml!/invoice.pdf")
    eml = _it(con, f"ev{e}:/outer.zip!/inner.rar!/mail/box.mbox!/0001 Invoice 4471.eml")
    assert pdf["status"] == "ok" and pdf["stored"] == 1 and pdf["archive_depth"] == 4
    assert pdf["family_id"] == eml["id"] and eml["family_id"] == eml["id"]
    hits = [r[0] for r in con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH 'QUOKKAMARLIN'")]
    assert pdf["id"] in hits
    rar = _it(con, f"ev{e}:/outer.zip!/inner.rar")
    assert rar["is_container"] == 1 and rar["category"] == "Archive"
    # threading across the nested mbox
    t = con.execute("SELECT e.thread_id FROM emails e JOIN items i ON i.id=e.item_id WHERE i.vpath LIKE ? "
                    "ORDER BY i.id", (f"ev{e}:/outer.zip!/inner.rar!/mail/box.mbox!/%",)).fetchall()
    assert len(t) == 2 and t[0][0] is not None and t[0][0] == t[1][0]


@need_rar
def test_chain_encrypted_rar_7z_eml(chains):
    con, e = chains["con"], chains["ev"]
    m = _it(con, f"ev{e}:/secret.rar!/bundle.7z!/bundle/mail.eml")
    assert m["status"] == "ok" and m["category"] == "Email"
    hits = [r[0] for r in con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH 'PANGOLINCIPHER'")]
    assert m["id"] in hits


@need_rar
def test_chain_multivolume_rar(chains):
    con, e = chains["con"], chains["ev"]
    big = _it(con, f"ev{e}:/vols/rar5-vols.part1.rar!/vols/bigfile.txt")
    assert big["status"] == "ok" and big["size"] == 205000
    p2 = _it(con, f"ev{e}:/vols/rar5-vols.part2.rar")
    import json
    assert p2["status"] == "ok" and json.loads(p2["meta"])["rar_volume_of"] == "rar5-vols.part1.rar"
    n = con.execute("SELECT count(*) FROM items WHERE vpath LIKE ?", (f"ev{e}:/vols/rar5-vols.part2.rar!/%",)).fetchone()
    assert n[0] == 0  # not expanded twice


@need_pff
def test_chain_pst_and_ost(chains):
    con, e = chains["con"], chains["ev"]
    c = _it(con, f"ev{e}:/mailbox.pst!/Top of Personal Folders/Contacts/0002 contact name 1.vcf")
    assert c["category"] == "Contacts" and c["status"] == "ok"
    folder = _it(con, f"ev{e}:/mailbox.pst!/Top of Personal Folders/Contacts")
    assert folder["is_dir"] == 1 and folder["category"] == "Folder"
    base = f"ev{e}:/outlook.ost.xz!/outlook.ost!/Root - Mailbox/IPM_SUBTREE/Inbox/0007 text, jpg, pdf attachments.eml"
    msg = _it(con, base)
    assert msg["category"] == "Email" and msg["family_id"] == msg["id"]
    pdf = _it(con, base + "!/Clinometer Usage.pdf")
    assert pdf["family_id"] == msg["id"] and pdf["status"] == "ok"
    em = con.execute("SELECT * FROM emails WHERE item_id=?", (msg["id"],)).fetchone()
    assert em["from_addr"] == "epfromer@gmail.com" and em["thread_id"] is not None and em["attachment_count"] == 3
    n = con.execute("SELECT count(*) FROM emails e JOIN items i ON i.id=e.item_id WHERE i.vpath LIKE ?",
                    (f"ev{e}:/outlook.ost.xz!/%",)).fetchone()[0]
    assert n >= 10


def test_chain_apple_bundle_and_thunderbird(chains):
    con, e = chains["con"], chains["ev"]
    assert _it(con, f"ev{e}:/Apple/Inbox.mbox/mbox!/0001 Apple bundle.eml")["category"] == "Email"
    assert _it(con, f"ev{e}:/Thunderbird/Inbox!/0001 TB inbox.eml")["category"] == "Email"
    msf = _it(con, f"ev{e}:/Thunderbird/Inbox.msf")
    assert msf["category"] == "Data File" and msf["is_container"] == 0
