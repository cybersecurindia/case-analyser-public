"""Media artifacts: parsers (thumbcache, Thumbs.db, Quick Look, Live / Motion Photos, players, registry MRUs) and the
shared browser-cache library (Chromium Simple / sparse / blockfile, Firefox cache2, Safari Cache.db, fragments).
All fixtures are synthetic (tests/media_artifacts_samples.py)."""
from __future__ import annotations

import gzip
import importlib.util
import io
import pathlib
import sqlite3

import pytest

from analyser.extract import analyse, sniff
from analyser.extract.model import AnalyseOptions
from analyser.extract.parsers import browser_cache as bc
from analyser.extract.parsers.browser_cache import fragments
from analyser.extract.parsers.media_artifacts import livephoto, players, quicklook, thumbcache
from analyser.ingest.containers import ChildSink, Source, expand
from tests import media_artifacts_samples as S

FIX = pathlib.Path(__file__).parent / "fixtures" / "windows"
_spec = importlib.util.spec_from_file_location("hivebuild", FIX / "hivebuild.py")
hb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hb)
T0 = S.ts("2024-03-05 10:00:00")


def run(name, b, path=None):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    a = analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions(logical_path=path))
    kids = []
    if ti.container:
        sink = ChildSink(None, {"max_members": 1000, "max_ratio": 100, "passwords": []}, 10 ** 9, len(b))
        expand(ti.container, Source(data=b), sink, name)
        kids = sink.children
    return ti, a, kids


def types(a, t):
    return [x for x in a.artifacts if x["type"] == t]


# ============================================================================================ thumbnail caches
@pytest.mark.parametrize("ver,label", [(20, "Windows Vista"), (21, "Windows 7"), (31, "Windows 8.1"),
                                       (32, "Windows 10/11")])
def test_thumbcache_versions(ver, label):
    pics = [S.picture((200, 30, 30)), S.picture((0, 0, 255), fmt="PNG")]
    b = S.thumbcache(ver, [(0x1122334455667788, pics[0]), (0xAA, pics[1])], empty_hash=0xBB)
    h, entries = thumbcache.parse_thumbcache(b)
    assert h["windows"] == label
    assert [e["hash"] for e in entries] == ["1122334455667788", "00000000000000aa", "00000000000000bb"]
    assert entries[0]["image"] == pics[0] and entries[1]["ext"] == "png" and entries[2]["empty"]
    if ver >= 26:
        assert entries[0]["width"] == 96
    ti, a, kids = run(f"thumbcache_{ver}.db", b)
    assert ti.container == "media_thumbcache"
    th = types(a, "media.thumbnail")
    assert len(th) == 2 and th[0]["data"]["cache_entry_hash"] == "1122334455667788"
    assert th[0]["locator"].startswith("thumbcache:offset=")
    assert [k["name"] for k in kids] == ["1122334455667788.jpg", "00000000000000aa.png"]
    assert kids[0]["data"] == pics[0], "thumbnail exported unchanged"
    assert kids[0]["meta"]["thumbnail_cache"]["image_offset"] == entries[0]["data_offset"]


def test_thumbcache_resync_and_index_file():
    b = S.thumbcache(32, [(1, S.picture()), (2, S.picture((1, 2, 3)))])
    i = 24   # first entry damaged: the parser resynchronises on the next entry signature
    damaged = b[:i] + b"XXXX" + b[i + 4:]
    h, entries = thumbcache.parse_thumbcache(damaged)
    assert [e["hash"] for e in entries] == ["0000000000000002"] and h["resynchronised_at"]
    assert not thumbcache.is_thumbcache(b"IMMM" + b"\x00" * 40)


def test_thumbsdb_catalog():
    pics = [S.picture(), S.picture((0, 255, 0))]
    b = S.thumbsdb([(1, "holiday.jpg", "2023-05-01 10:00:00", pics[0]), (12, "secret.jpg", "2023-06-01 10:00:00",
                                                                         pics[1])])
    ti, a, kids = run("Thumbs.db", b)
    assert ti.container == "media_thumbsdb"
    th = types(a, "media.thumbnail")
    assert {x["data"]["original_name"] for x in th} == {"holiday.jpg", "secret.jpg"}
    sec = [x for x in th if x["data"]["original_name"] == "secret.jpg"][0]
    assert sec["data"]["stream"] == "21" and sec["ts"] == S.ts("2023-06-01 10:00:00")
    assert sorted(k["name"] for k in kids) == ["thumb_1_holiday.jpg", "thumb_21_secret.jpg"]
    assert {k["data"] for k in kids} == set(pics)


# ============================================================================================ Quick Look
def test_quicklook_index_and_render(tmp_path):
    ix, data = S.quicklook([{"folder": "/Users/ravi/Pictures", "name": "gone.jpg", "w": 8, "h": 6,
                             "rgba": S.rgba(8, 6), "last_hit": "2024-03-04 08:00:00", "size": 12345,
                             "modified": "2024-02-01 00:00:00"}])
    _ti, a, _k = run("index.sqlite", ix, "/private/var/folders/x/y/C/com.apple.QuickLook.thumbnailcache/index.sqlite")
    th = types(a, "media.thumbnail")
    assert len(th) == 1
    d = th[0]["data"]
    assert d["source_path"] == "/Users/ravi/Pictures/gone.jpg" and d["source_size"] == 12345
    assert th[0]["ts"] == S.ts("2024-03-04 08:00:00") and d["source_modified"] == "2024-02-01T00:00:00Z"
    p = tmp_path / "ql_test.sqlite"
    p.write_bytes(ix)
    con = sqlite3.connect(p)
    rows = quicklook.read_index(con)
    con.close()
    png = quicklook.render(rows[0], data)
    from PIL import Image
    im = Image.open(io.BytesIO(png))
    assert im.size == (8, 6) and im.convert("RGB").getpixel((0, 0)) == (255, 0, 0)
    assert quicklook.render({**rows[0], "bitmapdata_location": len(data)}, data) is None


# ============================================================================================ Live / Motion Photos
def test_live_photo_content_identifiers():
    _ti, a, _k = run("IMG_0001.JPG", S.live_still())
    assert a.meta["apple_content_id"] == S.LIVE_ID
    mv = S.live_movie()
    assert livephoto._keys_ilst(mv[mv.find(b"moov") + 4:]) == S.LIVE_ID
    _ti, a, _k = run("IMG_0001.MOV", mv)
    assert a.meta["apple_content_id"] == S.LIVE_ID
    _ti, a, _k = run("plain.jpg", S.picture())
    assert "apple_content_id" not in a.meta


@pytest.mark.parametrize("style", ["google_new", "google_old", "samsung"])
def test_motion_photo(style):
    jpg, video = S.motion_photo(style)
    ti, a, kids = run("PXL_0001.MP.jpg", jpg)
    assert ti.container == "media_motion_photo" and ti.category == "Picture"
    assert a.meta["motion_photo"]["video_length"] == len(video)
    assert types(a, "media.motion_photo")
    assert len(kids) == 1 and kids[0]["data"] == video and kids[0]["name"] == "PXL_0001.MP_motion.mp4"
    assert a.thumb, "the still is still analysed as a picture"


def test_motion_photo_rejects_bad_offset():
    jpg, video = S.motion_photo("google_old")
    bad = jpg.replace(b'MicroVideoOffset="', b'MicroVideoOffset="9')
    f = io.BytesIO(bad)
    assert livephoto.locate_motion_video(f, len(bad)) is None


# ============================================================================================ players
def test_player_files():
    _ti, a, _k = run("vlc-qt-interface.ini", S.VLC_INI.encode())
    p = types(a, "media.played")
    assert [x["data"]["target"] for x in p] == ["C:\\Users\\ravi\\Videos\\meeting cut.mp4",
                                                "https://media.example.test/live/stream.m3u8", "D:\\clips\\raid.mkv"]
    assert p[0]["data"]["resume_position_s"] == 125.0 and p[0]["ts"] is None
    _ti, a, _k = run("mpc-hc64.ini", S.MPC_INI.encode())
    assert [x["data"]["target"] for x in types(a, "media.played")] == ["D:\\clips\\raid.mkv",
                                                                       "C:\\Users\\ravi\\Videos\\b.avi"]
    _ti, a, _k = run("PotPlayerMini64.ini", S.POT_INI.encode())
    assert types(a, "media.played")[0]["data"]["target"] == "E:\\movies\\sample.mp4"
    _ti, a, _k = run("ml.xspf", S.XSPF.encode())
    assert types(a, "media.played")[0]["data"]["duration_s"] == 30.0
    _ti, a, _k = run("medialibrary.db", S.medialibrary_db(), "/data/data/org.videolan.vlc/app_db/medialibrary.db")
    p = types(a, "media.played")
    assert len(p) == 1 and p[0]["ts"] == S.ts("2024-03-06 21:15:00") and p[0]["data"]["play_count"] == 3
    assert types(a, "db.table"), "generic SQLite extraction kept"


def test_ntuser_media_mru():
    K = hb.K
    lw = S.ts("2024-03-07 19:00:00")
    root = K("ROOT", subkeys=[K("Software", subkeys=[
        K("Microsoft", subkeys=[K("MediaPlayer", subkeys=[K("Player", subkeys=[
            K("RecentFileList", [hb.sz("File0", "C:\\v\\newest.wmv"), hb.sz("File1", "C:\\v\\older.wmv")], lw=lw)])])]),
        K("MPC-BE", subkeys=[K("Recent File List", [hb.sz("File1", "D:\\x.mkv")], lw=lw)]),
        K("RealNetworks", subkeys=[K("RealPlayer", subkeys=[K("6.0", subkeys=[K("Preferences", subkeys=[
            K("MostRecentClips1", [hb.sz("", "http://r.example.test/clip.rm")], lw=lw)])])])])]),
        K("Control Panel"), K("Environment")])
    _ti, a, _k = run("NTUSER.DAT", hb.build(root, "\\??\\C:\\Users\\op\\ntuser.dat"))
    p = types(a, "media.played")
    got = {(x["data"]["player"], x["data"]["target"]): x for x in p}
    assert got[("Windows Media Player", "C:\\v\\newest.wmv")]["ts"] == lw
    assert got[("Windows Media Player", "C:\\v\\older.wmv")]["ts"] is None, "only the newest MRU entry gets the time"
    assert ("MPC-BE", "D:\\x.mkv") in got and ("RealPlayer", "http://r.example.test/clip.rm") in got


# ============================================================================================ browser caches
HDR_JPG = ("HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Encoding: gzip\r\n"
           "Date: Tue, 05 Mar 2024 10:00:00 GMT\r\nLast-Modified: Mon, 04 Mar 2024 09:00:00 GMT\r\n")


def test_chromium_simple_entry_gzip():
    pic = S.picture()
    e = S.simple_entry("https://img.example.test/a/photo.jpg", gzip.compress(pic, mtime=0), HDR_JPG, T0, T0 + 1)
    o = bc.parse_simple_entry(e, "0123456789abcdef_0")
    assert o.url == "https://img.example.test/a/photo.jpg" and o.status == 200 and o.content_type == "image/jpeg"
    assert o.times == {"request_time": T0, "response_time": T0 + 1}
    body, note = o.decoded_body()
    assert body == pic and "gzip" in note
    s = o.summary()
    assert s["http_date_utc"] == "2024-03-05T10:00:00Z" and s["last_modified_utc"] == "2024-03-04T09:00:00Z"
    assert "viewed" in s["presence"] and s["provenance"]["body_offset"] > 0
    ti, a, kids = run("0123456789abcdef_0", e)
    art = types(a, "web.cache_object")[0]
    assert art["ts"] == T0 + 1 and art["title"].startswith("In cache: ")
    assert kids[0]["data"] == pic and kids[0]["meta"]["web_cache"]["url"] == o.url


def test_brotli_body_optional():
    pytest.importorskip("brotli")
    import brotli
    o = bc.CachedObject("chromium_simple", "k", "https://x.test/a.html", headers=[("Content-Encoding", "br")],
                        body=brotli.compress(b"<html>hi</html>"))
    assert o.decoded_body() == (b"<html>hi</html>", "brotli-decoded (Content-Encoding: br)")


def test_chromium_sparse_and_blockfile():
    sp = S.sparse_entry("https://v.example.test/vid.mp4", [(0, b"a" * 100), (100, b"b" * 50), (300, b"c" * 10)])
    o = bc.parse_simple_entry(sp, "0123456789abcdef_s")
    assert o.cache_format == "chromium_sparse" and [(x, len(y)) for x, y in o.sparse] == [(0, 100), (100, 50), (300, 10)]
    data, gaps = bc.sparse_assemble(o)
    assert data == b"a" * 100 + b"b" * 50 and gaps == [[150, 300]]
    pic = S.picture()
    files = S.blockfile([
        {"url": "https://bf.example.test/small.gif", "headers": "HTTP/1.1 200 OK\r\nContent-Type: image/gif\r\n",
         "body": b"GIF89a" + b"x" * 50, "req": T0, "resp": T0},
        {"url": "https://bf.example.test/big.jpg", "headers": "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n",
         "body": pic * 3, "req": T0, "resp": T0 + 2}], T0 - 100)
    objs = list(bc.parse_blockfile(files.get))
    assert [o.url for o in objs] == ["https://bf.example.test/small.gif", "https://bf.example.test/big.jpg"]
    assert objs[0].body.startswith(b"GIF89a") and objs[0].provenance["file"] == "data_1"
    assert objs[1].body_ref == {"file": "f_000002"} and objs[1].body == pic * 3
    assert bc.index_header(files["index"])["created"] == T0 - 100
    assert list(bc.parse_blockfile({"index": files["index"]}.get)) == [], "missing data files: nothing invented"


def test_firefox_cache2_entry():
    url = "https://ff.example.test/p.png"
    png = S.picture(fmt="PNG")
    e = S.firefox_entry(url, png, "HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n", T0, T0 - 5)
    name = S.firefox_name(url)
    o = bc.parse_firefox_entry(e, name)
    assert o.url == url and o.body == png and o.times["last_fetched"] == T0 and o.provenance["fetch_count"] == 2
    assert bc.detect(e[:64], name, "/p/cache2/entries/" + name) == "firefox_cache2"
    ti, a, kids = run(name, e, "/Users/x/AppData/Local/Mozilla/Firefox/Profiles/p/cache2/entries/" + name)
    assert ti.container == "web_cache_entry"
    assert types(a, "web.cache_object")[0]["data"]["cache_format"] == "firefox_cache2"
    assert kids[0]["data"] == png
    # a 40-hex name that is not a cache2 entry is left alone
    ti, a, kids = run("A" * 40, b"not a cache entry at all" * 10)
    assert ti.container is None and not types(a, "web.cache_object")


def test_safari_cachedb():
    pic = S.picture()
    db = S.safari_cachedb([
        {"url": "https://s.example.test/x.jpg", "stamp": "2024-03-05 10:00:00",
         "headers": {"Content-Type": "image/jpeg", "Content-Encoding": "gzip"}, "body": pic},
        {"url": "https://s.example.test/v.mp4", "stamp": "2024-03-05 10:01:00", "headers": {"Content-Type": "video/mp4"},
         "fs": "ABCD-1234"}])
    ti, a, kids = run("Cache.db", db)
    c = types(a, "web.cache_object")
    assert [x["data"]["url"] for x in c] == ["https://s.example.test/x.jpg", "https://s.example.test/v.mp4"]
    assert c[0]["ts"] == T0 and c[1]["data"]["body_ref"] == {"fs_cached_data": "ABCD-1234"}
    assert len(kids) == 1 and kids[0]["data"] == pic, "CFNetwork stores bodies decoded: not gunzipped again"


def test_fragments_grouping():
    segs = [{"url": f"https://v.test/videoplayback?id=abc&itag=22&range={a}-{b}", "content_range": None,
             "data": bytes([65 + i]) * (b - a + 1), "source": {"n": i}}
            for i, (a, b) in enumerate([(100, 199), (0, 99), (200, 249), (400, 409)])]
    segs += [{"url": f"https://cdn.test/live/seg-{n}.m4s", "data": f"S{n}".encode(), "source": {}} for n in (1, 2, 4)]
    segs += [{"url": "https://cdn.test/live/init.mp4", "data": b"\x00\x00\x00\x10ftypisommoov", "source": {}}]
    g = {x["key"]: x for x in fragments.group(segs)}
    yt = g["https://v.test/videoplayback?id=abc&itag=22"]
    assert yt["mode"] == "bytes" and yt["gaps"] == [[250, 400]]
    assert yt["assembled"][0] == b"B" * 100 + b"A" * 100 + b"C" * 50 and yt["runs"][0]["pieces"] == 3
    dash = g["https://cdn.test/live/seg-#.m4s"]
    assert dash["mode"] == "numbered" and dash["gaps"] == [[2, 4]]
    assert dash["assembled"][0] == b"S1S2" and dash["runs"][1]["first_number"] == 4
    assert fragments.group(list(reversed(segs))) == fragments.group(segs), "deterministic"


def test_url_from_key():
    assert bc.url_from_key("1/0/_dk_https://a.com https://a.com https://cdn.a.com/x.jpg") == "https://cdn.a.com/x.jpg"
    assert bc.url_from_key("a,~1577836800,:https://x.test/y?z=1") == "https://x.test/y?z=1"
    assert bc.url_from_key("O^partitionKey=%28https%2Cexample.com%29,:https://x.test/") == "https://x.test/"


def test_system_paths_allow_list():
    from analyser.ingest.system_paths import classify
    assert classify("/private/var/folders/ab/cd/C/com.apple.QuickLook.thumbnailcache/index.sqlite") == "artifact"
    assert classify("/private/var/folders/ab/cd/C/com.apple.QuickLook.thumbnailcache/thumbnails.data") == "artifact"
    assert classify("/Users/r/AppData/Local/Microsoft/Windows/Explorer/thumbcache_256.db") == "artifact"
    assert classify("/Program Files/VideoLAN/VLC/vlc.exe") == "system"


def test_band_index_matches_brute_force():
    import random
    from analyser.features.media_artifacts import THUMB_DISTANCE, _BandIndex
    rnd = random.Random(7)
    base = [rnd.getrandbits(64) for _ in range(300)]
    rows = [(i, h) for i, h in enumerate(base)]
    for i, h in enumerate(base[:100]):   # near copies with 0..8 flipped bits
        x = h
        for b in rnd.sample(range(64), i % 9):
            x ^= 1 << b
        rows.append((1000 + i, x))
    idx = _BandIndex(rows)
    for q in base[:60]:
        brute = sorted(((i, (q ^ h).bit_count()) for i, h in rows if (q ^ h).bit_count() <= THUMB_DISTANCE),
                       key=lambda x: (x[1], x[0]))
        assert idx.near(q) == brute


def test_other_cache_db_untouched(tmp_path):
    p = tmp_path / "Cache.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t(a)")
    c.execute("INSERT INTO t VALUES (1)")
    c.commit()
    c.close()
    _ti, a, kids = run("Cache.db", p.read_bytes())
    assert a.status is None and not kids and not types(a, "web.cache_object") and types(a, "db.table")
