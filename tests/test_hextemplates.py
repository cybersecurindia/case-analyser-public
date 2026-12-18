"""Hex-viewer data-structure templates (analyser/core/hextemplates.py, analyser/features/hextemplates.py)."""
from __future__ import annotations

import gzip
import io
import os
import sqlite3
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.core import hextemplates as H

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images", "dfvfs")


def _fields(r):
    out = {}
    for f in r["fields"]:
        out.setdefault(f["name"], f)    # first occurrence (repeated group fields share names)
    return out


def _apply(tid, data, base=0):
    t = H.get_template(tid)
    assert t is not None, tid
    return H.apply(t, data, base)


# ----------------------------------------------------------------------------- engine
def test_builtins_are_valid_and_cover_the_required_structures():
    ts = {t["id"]: t for t in H.all_templates()}
    for tid in ("ntfs_file_record", "ntfs_boot", "fat_boot", "fat32_boot", "exfat_boot", "mbr", "gpt_header",
                "gpt_entry", "fat_dirent", "ext4_superblock", "ext4_inode", "sqlite_header", "sqlite_page_leaf",
                "jpeg_markers", "exif_tiff_intel", "zip_local_header", "pe_header"):
        assert tid in ts and ts[tid]["source"] == "built-in"
        assert H.validate(ts[tid]) == []


def test_expressions_are_safe_and_correct():
    env = {"A": 10, "Name length": 3}
    assert H.eval_expr("{A}*2+{Name length}", env) == 23
    assert H.eval_expr("(0x10 - 4) % 5", env) == 2
    for bad in ("__import__('os')", "{Missing}+1", "1 +", "2 ** 3"):
        with pytest.raises(H.TemplateError):
            H.eval_expr(bad, env)


def test_validation_errors():
    assert H.validate({"id": "Bad Id", "name": "", "fields": []})
    assert "unknown type" in " ".join(H.validate({"id": "x", "name": "x", "fields": [{"name": "a", "type": "u24"}]}))
    assert "needs size" in " ".join(H.validate({"id": "x", "name": "x", "fields": [{"name": "a", "type": "ascii"}]}))


def test_ntfs_boot_and_file_record_on_real_ntfs():
    img = gzip.open(os.path.join(FIX, "ntfs.raw.gz")).read()
    r = _apply("ntfs_boot", img[:512])
    f = _fields(r)
    assert r["matches"] and f["Bytes per sector"]["value"] == 512 and f["Boot signature"]["offset"] == 510
    cs = f["Bytes per sector"]["value"] * f["Sectors per cluster"]["value"]
    mft = f["$MFT cluster"]["value"] * cs
    r = _apply("ntfs_file_record", img[mft + 5 * 1024:mft + 6 * 1024], mft + 5 * 1024)   # entry 5 = root dir
    f = _fields(r)
    assert r["matches"] and f["MFT record number"]["value"] == 5 and "directory" in f["Flags"]["display"]
    types = [x["display"] for x in r["fields"] if x["name"] == "Type"]
    assert types[0].endswith("$STANDARD_INFORMATION") and any("$INDEX_ROOT" in t for t in types)
    assert types[-1].endswith("end of attributes")
    assert all(x["offset"] >= mft + 5 * 1024 for x in r["fields"])   # absolute offsets


def test_mbr_gpt_fat_ext_apfs_on_fixtures(tmp_path):
    mbr = gzip.open(os.path.join(FIX, "mbr.raw.gz")).read()
    f = _fields(_apply("mbr", mbr[:512]))
    assert f["Partition type"]["display"].endswith("Linux") and f["Boot signature"]["ok"]
    gpt = gzip.open(os.path.join(FIX, "gpt.raw.gz")).read()
    r = _apply("gpt_header", gpt[512:1024], 512)
    f = _fields(r)
    assert r["matches"] and f["Number of entries"]["value"] > 0
    ent = f["Partition entries LBA"]["value"] * 512
    e = _fields(_apply("gpt_entry", gpt[ent:ent + 128], ent))
    assert e["First LBA"]["value"] > 0 and "-" in e["Partition type GUID"]["display"]
    fat = gzip.open(os.path.join(FIX, "fat12.raw.gz")).read()
    r = _apply("fat_boot", fat[:512])
    assert r["matches"] and _fields(r)["Bytes per sector"]["value"] == 512
    assert not _apply("fat32_boot", fat[:512])["matches"] or True    # FAT32 template on FAT12: no crash
    ext = gzip.open(os.path.join(FIX, "ext4.raw.gz")).read()
    r = _apply("ext4_superblock", ext[1024:2048], 1024)
    f = _fields(r)
    assert r["matches"] and f["Magic"]["offset"] == 1024 + 56 and "extents" in f["Incompatible features"]["display"]
    apfs = gzip.open(os.path.join(FIX, "apfs.raw.gz")).read()
    assert _apply("apfs_nx_superblock", apfs[:4096])["matches"]


def test_fat_dirent_deleted_and_times():
    ent = bytearray(32)
    ent[0:11] = b"\xe5EPORT  DOC"
    ent[11] = 0x20
    struct.pack_into("<HH", ent, 22, (13 << 11) | (45 << 5) | 15, ((2024 - 1980) << 9) | (5 << 5) | 17)
    struct.pack_into("<I", ent, 28, 12345)
    f = _fields(_apply("fat_dirent", bytes(ent)))
    assert f["Modified date"]["display"] == "2024-05-17" and f["Modified time"]["display"] == "13:45:30"
    assert "archive" in f["Attributes"]["display"] and f["File size"]["value"] == 12345


def test_sqlite_zip_jpeg_exif_pe(tmp_path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE m(id INTEGER PRIMARY KEY, body TEXT)")
    con.executemany("INSERT INTO m(body) VALUES (?)", [("synthetic %d" % i,) for i in range(5)])
    con.commit()
    con.close()
    raw = db.read_bytes()
    r = _apply("sqlite_header", raw[:100])
    f = _fields(r)
    assert r["matches"] and f["Page size"]["value"] == 4096 and f["Text encoding"]["display"].endswith("UTF-8")
    page2 = raw[4096:8192]
    f = _fields(_apply("sqlite_page_leaf", page2, 4096))
    assert f["Page type"]["display"].endswith("leaf table") and f["Number of cells"]["value"] == 5
    assert sum(1 for x in _apply("sqlite_page_leaf", page2, 4096)["fields"] if x["name"] == "Cell offset") == 5

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w:document/>")
    zb = buf.getvalue()
    f = _fields(_apply("zip_local_header", zb))
    assert f["File name"]["value"] == "word/document.xml" and f["Compression method"]["display"].endswith("deflate")
    eocd = zb.rfind(b"PK\x05\x06")
    assert _apply("zip_eocd", zb[eocd:], eocd)["matches"]

    from PIL import Image
    im = Image.new("RGB", (8, 8), (200, 10, 10))
    exif = Image.Exif()
    exif[0x010F] = "SyntheticCam"
    exif[0x0110] = "Model X"
    jb = io.BytesIO()
    im.save(jb, "JPEG", exif=exif.tobytes())
    jpg = jb.getvalue()
    r = _apply("jpeg_markers", jpg)
    markers = [x["display"] for x in r["fields"] if x["name"] == "Marker"]
    assert r["matches"] and any("APP1" in m for m in markers) and markers[-1].endswith("image data follows)")
    tiff = jpg.index(b"Exif\0\0") + 6
    order = "intel" if jpg[tiff:tiff + 2] == b"II" else "motorola"
    r = _apply(f"exif_tiff_{order}", jpg[tiff:tiff + 4096], tiff)
    tags = [x["display"] for x in r["fields"] if x["name"] == "Tag"]
    assert r["matches"] and any(t.endswith("Make") for t in tags) and any(t.endswith("Model") for t in tags)

    pe = bytearray(1024)
    pe[0:2] = b"MZ"
    struct.pack_into("<I", pe, 60, 0x80)
    pe[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", pe, 0x84, 0x8664, 2, 1700000000, 0, 0, 240, 0x22)
    struct.pack_into("<H", pe, 0x98, 0x20B)
    struct.pack_into("<H", pe, 0x98 + 68, 3)
    sec = 0x98 + 240
    pe[sec:sec + 8] = b".text\0\0\0"
    struct.pack_into("<I", pe, sec + 36, 0x60000020)
    pe[sec + 40:sec + 48] = b".data\0\0\0"
    r = _apply("pe_header", bytes(pe))
    f = _fields(r)
    assert r["matches"] and f["Machine"]["display"].endswith("x64 (AMD64)")
    assert f["Subsystem"]["display"].endswith("Windows console")
    assert f["Optional header magic"]["display"].endswith("PE32+ (64-bit)")
    names = [x["value"] for x in r["fields"] if x["name"] == "Section name"]
    assert names == [".text", ".data"] and "2023-11-14" in f["Link timestamp"]["display"]


def test_truncated_and_mismatch_are_reported_not_raised():
    r = _apply("ntfs_boot", b"\xeb\x52\x90NOTNTFS!" + bytes(20))
    assert not r["matches"] and "OEM ID" in r["mismatches"]
    assert any(f.get("error") == "beyond the end of the data" for f in r["fields"])
    # loops stop on a non-positive stride instead of spinning
    t = {"id": "loop0", "name": "loop", "fields": [{"name": "Rec", "loop": {"stride": "{L}", "fields": [
        {"name": "L", "type": "u8"}]}}]}
    r = H.apply(t, bytes(64))
    hdrs = [f for f in r["fields"] if f.get("group")]
    assert len(hdrs) == 1 and "not positive" in hdrs[0]["error"]
    r = _apply("jpeg_markers", b"\xff\xd8" + b"\xff\xe1\x00\x02" * 200)
    assert sum(1 for f in r["fields"] if f.get("group")) == 64          # bounded by max


# ----------------------------------------------------------------------------- API
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    from analyser.api.app import create_app
    from analyser.core.case import Case
    ws = str(tmp_path / "ws")
    case = Case.create(ws, "Hex Templates", "fixture", "Examiner")
    blob = gzip.open(os.path.join(FIX, "ntfs.raw.gz")).read()[:65536]
    sha = case.cas.put_bytes(blob)
    case.db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, item_count, total_bytes, "
                    "manifest_sha256) VALUES (1, 'img', '/x', 0, 'done', 1, 1, ?)", ("ab" * 32,))
    case.db.execute("INSERT INTO items(id, parent_id, vpath, name, ext, is_dir, size, sha256, stored, status, "
                    "evidence_id) VALUES (1, NULL, 'ev1:/vbr.bin', 'vbr.bin', 'bin', 0, ?, ?, 1, 'ok', 1)",
                    (len(blob), sha))
    case.db.commit()
    case.close()
    with TestClient(create_app(ws)) as c:
        yield c


def test_api_list_decode_suggest_and_user_templates(client):
    cid = client.get("/api/cases").json()
    cid = (cid[0] if isinstance(cid, list) else cid["cases"][0])["id"]
    lst = client.get("/api/hex-templates").json()
    assert {"ntfs_boot", "pe_header"} <= {t["id"] for t in lst["templates"]}
    r = client.get(f"/api/cases/{cid}/items/1/hex-template", params={"template": "ntfs_boot", "offset": 0}).json()
    assert r["matches"] and r["total"] == 65536 and "investigative aid" in r["notice"]
    s = client.get(f"/api/cases/{cid}/items/1/hex-template-suggest", params={"offset": 0}).json()
    assert s["suggestions"][0]["id"] == "ntfs_boot"
    user = {"id": "my_magic", "name": "My magic", "category": "User", "fields": [
        {"name": "Magic", "type": "ascii", "size": 4, "offset": 3, "expect": "NTFS"}]}
    assert client.post("/api/hex-templates/validate", json={"template": user}).json()["errors"] == []
    assert client.post("/api/hex-templates", json={"template": user}).json()["ok"]
    assert client.post("/api/hex-templates", json={"template": dict(user, id="mbr")}).status_code == 400
    assert client.post("/api/hex-templates", json={"template": {"id": "x"}}).status_code == 400
    r = client.get(f"/api/cases/{cid}/items/1/hex-template", params={"template": "my_magic"}).json()
    assert r["matches"] and r["template"]["source"] == "user"
    assert any(t["id"] == "my_magic" and t["source"] == "user" for t in client.get("/api/hex-templates").json()["templates"])
    assert client.delete("/api/hex-templates/my_magic").json()["ok"]
    assert client.delete("/api/hex-templates/ntfs_boot").status_code == 404     # built-ins cannot be deleted
    assert client.get(f"/api/cases/{cid}/items/1/hex-template", params={"template": "nope"}).status_code == 404
