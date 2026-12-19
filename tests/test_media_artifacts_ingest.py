"""Media artifacts end to end: a synthetic evidence folder is ingested with the CLI, then the finalise results
(thumbnail source matching, Quick Look renders, Chromium blockfile objects, Live Photo pairs, web-video groups) and the
API are checked."""
from __future__ import annotations

import gzip
import importlib.util
import json
import pathlib
import sqlite3
import subprocess
import sys

import pytest

from tests import media_artifacts_samples as S

FIX = pathlib.Path(__file__).parent / "fixtures" / "windows"
_spec = importlib.util.spec_from_file_location("hivebuild", FIX / "hivebuild.py")
hb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hb)
T0 = S.ts("2024-03-05 10:00:00")
WMP_LW = S.ts("2024-03-07 19:00:00")
CHROME = "win/Users/ravi/AppData/Local/Google/Chrome/User Data/Default/Cache/Cache_Data/"
EDGE = "win/Users/ravi/AppData/Local/Microsoft/Edge/User Data/Default/Cache/"


def photos_sqlite() -> bytes:
    import os
    import tempfile
    fd, p = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    con = sqlite3.connect(p)
    con.executescript("CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY, ZDIRECTORY TEXT, ZFILENAME TEXT, ZKINDSUBTYPE "
                      "INTEGER, ZMEDIAGROUPUUID TEXT);"
                      "INSERT INTO ZASSET VALUES (1, 'DCIM/100APPLE', 'IMG_0002.HEIC', 2, 'AB12CD34-0000-4000-8000-"
                      "000000000002');"
                      "INSERT INTO ZASSET VALUES (2, 'DCIM/100APPLE', 'IMG_0003.JPG', 0, NULL);")
    con.commit()
    con.close()
    b = open(p, "rb").read()
    os.unlink(p)
    return b


def ntuser() -> bytes:
    K = hb.K
    root = K("ROOT", subkeys=[K("Software", subkeys=[K("Microsoft", subkeys=[K("MediaPlayer", subkeys=[
        K("Player", subkeys=[K("RecentFileList", [hb.sz("File0", "C:\\Users\\ravi\\Videos\\handover.wmv")],
                               lw=WMP_LW)])])])]), K("Control Panel"), K("Environment")])
    return hb.build(root, "\\??\\C:\\Users\\ravi\\ntuser.dat")


def build_folder(dest: pathlib.Path) -> dict:
    present = S.picture((200, 30, 30), size=(64, 48), pattern=1)   # identical copy kept as a user picture
    big = S.picture((30, 160, 60), size=(640, 480), pattern=2)    # the 'original' of a resized thumbnail
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(big))
    im.thumbnail((96, 72))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    small = out.getvalue()
    gone = S.picture((90, 20, 160), size=(64, 48), pattern=5)      # no source in the case
    ix, qdata = S.quicklook([{"folder": "/Users/ravi/Pictures", "name": "gone.jpg", "w": 8, "h": 6,
                              "rgba": S.rgba(8, 6, (0, 0, 255)), "last_hit": "2024-03-04 08:00:00", "size": 12345,
                              "modified": "2024-02-01 00:00:00"}])
    pic = S.picture((10, 10, 10), pattern=3)
    vid_hdr = "HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n"
    blk = S.blockfile([
        {"url": "https://bf.example.test/small.gif", "headers": "HTTP/1.1 200 OK\r\nContent-Type: image/gif\r\n",
         "body": b"GIF89a" + b"\x01\x00\x01\x00\x00\x00\x00;", "req": T0, "resp": T0},
        {"url": "https://bf.example.test/big.jpg", "headers": "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n",
         "body": pic + b"\x00" * 2000, "req": T0, "resp": T0 + 2}], T0 - 100)
    jpg_mp, video = S.motion_photo("google_new")
    files = {
        "win/Users/ravi/AppData/Local/Microsoft/Windows/Explorer/thumbcache_256.db":
            S.thumbcache(32, [(0x1111, present), (0x2222, small), (0x3333, gone)]),
        "win/Users/ravi/Pictures/kept.jpg": present,
        "win/Users/ravi/Pictures/original_large.jpg": big,
        "win/Users/ravi/Pictures/old/Thumbs.db": S.thumbsdb([(1, "holiday.jpg", "2023-05-01 10:00:00", S.picture((5, 5, 200))),
                                                              (12, "secret.jpg", "2023-06-01 10:00:00", S.picture((200, 200, 5)))]),
        "win/Users/ravi/Pictures/old/holiday.jpg": S.picture((250, 250, 250), size=(300, 200)),
        "win/Users/ravi/NTUSER.DAT": ntuser(),
        "win/Users/ravi/AppData/Roaming/vlc/vlc-qt-interface.ini": S.VLC_INI.encode(),
        "mac/private/var/folders/ab/cd/C/com.apple.QuickLook.thumbnailcache/index.sqlite": ix,
        "mac/private/var/folders/ab/cd/C/com.apple.QuickLook.thumbnailcache/thumbnails.data": qdata,
        "mac/Users/ravi/Library/Caches/com.apple.Safari/Cache.db": S.safari_cachedb([
            {"url": "https://s.example.test/v.mp4", "stamp": "2024-03-05 10:01:00",
             "headers": {"Content-Type": "video/mp4"}, "fs": "ABCD-1234"}]),
        "mac/Users/ravi/Library/Caches/com.apple.Safari/fsCachedData/ABCD-1234": S.mp4_clip(b"safv"),
        CHROME + "00000000000000a1_0": S.simple_entry("https://img.example.test/a/photo.jpg",
                                                      gzip.compress(pic, mtime=0),
                                                      "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n"
                                                      "Content-Encoding: gzip\r\n", T0, T0 + 1),
        CHROME + "00000000000000b1_0": S.simple_entry("https://v.example.test/videoplayback?id=abc&itag=22&range=0-99",
                                                      b"A" * 100, vid_hdr, T0, T0 + 5),
        CHROME + "00000000000000b2_0": S.simple_entry("https://v.example.test/videoplayback?id=abc&itag=22&range=100-199",
                                                      b"B" * 100, vid_hdr, T0, T0 + 6),
        **{EDGE + k: v for k, v in blk.items()},
        "phone/DCIM/100APPLE/IMG_0001.JPG": S.live_still(),
        "phone/DCIM/100APPLE/IMG_0001.MOV": S.live_movie(),
        "phone/DCIM/100APPLE/IMG_0002.HEIC": b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64,
        "phone/DCIM/100APPLE/IMG_0002.MOV": S.mp4_clip(b"mov2"),
        "phone/PhotoData/Photos.sqlite": photos_sqlite(),
        "phone/DCIM/Camera/PXL_0001.MP.jpg": jpg_mp,
    }
    for rel, b in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    return {"video": video, "present": present, "small": small}


@pytest.fixture(scope="module")
def media_case(tmp_path_factory):
    root = pathlib.Path(__file__).resolve().parents[1]
    src = tmp_path_factory.mktemp("mediasrc")
    info = build_folder(src)
    ws = tmp_path_factory.mktemp("media_ws")

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=root, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "Media artifacts").strip().splitlines()[-1]
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Test", "--no-ocr")
    return str(ws), cid, info


def _client(ws):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    return TestClient(create_app(ws))


def test_thumbnail_matching(media_case):
    ws, cid, info = media_case
    with _client(ws) as cl:
        r = cl.get(f"/api/cases/{cid}/media-artifacts/thumbnails", params={"page_size": 500}).json()
        rows = {(x["cache"] or {}).get("cache_entry_hash") or (x["cache"] or {}).get("original_name")
                or (x["cache"] or {}).get("source_path"): x for x in r["rows"]}
        assert rows["0000000000001111"]["source_status"] == "source_present"
        assert rows["0000000000001111"]["method"] == "identical_sha256"
        assert rows["0000000000001111"]["best_item"]["name"] == "kept.jpg"
        assert rows["0000000000002222"]["source_status"] == "source_present"
        assert rows["0000000000002222"]["method"] == "perceptual_hash"
        assert rows["0000000000002222"]["best_item"]["name"] == "original_large.jpg"
        assert rows["0000000000003333"]["source_status"] == "no_match"
        assert rows["holiday.jpg"]["method"] == "recorded_name" and rows["holiday.jpg"]["source_status"] == "source_present"
        assert rows["secret.jpg"]["source_status"] == "no_match"
        ql = rows["/Users/ravi/Pictures/gone.jpg"]
        assert ql["format"] == "quicklook" and ql["source_status"] == "no_match" and ql["has_thumb"]
        png = cl.get(f"/api/cases/{cid}/media-artifacts/derived/{ql['derived_id']}/content")
        assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
        s = cl.get(f"/api/cases/{cid}/media-artifacts/summary").json()
        assert s["thumbnails"]["total"] == 6 and s["thumbnails"]["by_status"]["no_match"] == 3


def test_thumbnail_deleted_source(media_case):
    """A match that is a deleted file -> source_deleted (fs_meta as written by the disk-image ingest)."""
    ws, cid, info = media_case
    from analyser.core.case import Case
    from analyser.features import media_artifacts as M
    case_dir = next(p for p in pathlib.Path(ws).rglob("case.db")).parent if list(pathlib.Path(ws).rglob("case.db")) \
        else None
    with _client(ws) as cl:
        kept = [x for x in cl.get(f"/api/cases/{cid}/media-artifacts/thumbnails").json()["rows"]
                if (x["cache"] or {}).get("cache_entry_hash") == "0000000000001111"][0]
    case = Case(str(case_dir))
    try:
        case.db.execute("INSERT OR REPLACE INTO fs_meta(item_id, deleted) VALUES (?, 1)", (kept["best_item_id"],))
        M._step_thumbnails(case)
        case.db.commit()
        st = case.db.execute("SELECT source_status FROM media_thumb_status WHERE thumb_key=?", (kept["key"],)).fetchone()
        assert st[0] == "source_deleted"
        case.db.execute("DELETE FROM fs_meta WHERE item_id=?", (kept["best_item_id"],))
        M._step_thumbnails(case)
        case.db.commit()
    finally:
        case.close()


def test_live_and_motion_photos(media_case):
    ws, cid, info = media_case
    with _client(ws) as cl:
        r = cl.get(f"/api/cases/{cid}/media-artifacts/live-photos").json()
        by = {p["still"]["name"]: p for p in r["pairs"]}
        assert by["IMG_0001.JPG"]["movie"]["name"] == "IMG_0001.MOV"
        assert by["IMG_0001.JPG"]["method"] == "content_identifier" and by["IMG_0001.JPG"]["content_id"] == S.LIVE_ID
        assert by["IMG_0002.HEIC"]["movie"]["name"] == "IMG_0002.MOV" and by["IMG_0002.HEIC"]["method"] == "photos_sqlite"
        assert "IMG_0003.JPG" not in by
        assert len(r["motion_photos"]) == 1 and r["motion_photos"][0]["still"]["name"] == "PXL_0001.MP.jpg"
        lp = cl.get(f"/api/cases/{cid}/artifacts", params={"type": "media.live_photo"}).json()
        assert lp["total"] == 2


def test_played_and_timeline(media_case):
    ws, cid, info = media_case
    with _client(ws) as cl:
        r = cl.get(f"/api/cases/{cid}/media-artifacts/played").json()
        targets = {x["data"]["target"]: x for x in r["rows"]}
        assert targets["C:\\Users\\ravi\\Videos\\handover.wmv"]["ts"] == "2024-03-07T19:00:00Z"
        assert "D:\\clips\\raid.mkv" in targets
        ev = cl.get(f"/api/cases/{cid}/timeline/events", params={"date_from": "2024-03-07", "date_to": "2024-03-08"}).json()
        assert "handover.wmv" in json.dumps(ev)


def test_cache_objects_and_video(media_case):
    ws, cid, info = media_case
    with _client(ws) as cl:
        r = cl.get(f"/api/cases/{cid}/media-artifacts/cache", params={"kind": "all", "page_size": 500}).json()
        by = {x["data"]["url"]: x for x in r["rows"]}
        img = by["https://img.example.test/a/photo.jpg"]
        assert img["body"]["name"] == "photo.jpg" and img["body"]["has_thumb"]
        assert img["data"]["cache_format"] == "chromium_simple" and "viewed" in r["presence"]
        bf = by["https://bf.example.test/big.jpg"]
        assert bf["data"]["cache_format"] == "chromium_blockfile" and bf["body"]["name"] == "f_000002"
        small = by["https://bf.example.test/small.gif"]
        assert small["derived"]["has_content"]
        saf = by["https://s.example.test/v.mp4"]
        assert saf["body"]["name"] == "ABCD-1234"
        v = cl.get(f"/api/cases/{cid}/media-artifacts/video-fragments").json()
        g = {x["group_key"]: x for x in v["groups"]}["https://v.example.test/videoplayback?id=abc&itag=22"]
        assert g["mode"] == "bytes" and g["runs"][0]["pieces"] == 2 and g["runs"][0]["size"] == 200
        d = cl.get(f"/api/cases/{cid}/media-artifacts/derived/{g['runs'][0]['derived_id']}/content")
        assert d.content == b"A" * 100 + b"B" * 100
        s = cl.get(f"/api/cases/{cid}/media-artifacts/summary").json()
        assert s["artifact_counts"]["web.video_fragment"] >= 1


def test_finalise_is_idempotent(media_case):
    ws, cid, info = media_case
    from analyser.core.case import Case
    from analyser.features import media_artifacts as M
    case_dir = next(pathlib.Path(ws).rglob("case.db")).parent
    case = Case(str(case_dir))
    try:
        q = ("SELECT type, COUNT(*) FROM artifacts WHERE type IN ('media.live_photo', 'web.cache_object', "
             "'web.video_fragment') GROUP BY type")
        before = dict(case.db.execute(q).fetchall())
        n_der = case.db.execute("SELECT COUNT(*) FROM media_derived").fetchone()[0]
        assert M.on_ingest_finalise(case, "test") is None, "nothing new to do"
        case.db.commit()
        assert dict(case.db.execute(q).fetchall()) == before
        assert case.db.execute("SELECT COUNT(*) FROM media_derived").fetchone()[0] == n_der
    finally:
        case.close()
