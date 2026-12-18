"""Picture intelligence: perceptual fingerprints (robustness on generated transformations), picture-kind rules on
synthetic pictures, QR finder patterns, ingest-time fingerprints, backfill job, similar search, look-alike groups,
search by uploaded picture (not stored, audited), list filters, and a 200,000-picture search-time check."""
from __future__ import annotations

import io
import json
import os
import random
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from analyser.api.app import create_app
from analyser.extract import picture_intel as PI
from analyser.features import pictures as PX

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORDS = "the quick brown fox jumps over the lazy dog and keeps running along the river bank until dusk".split()


# ------------------------------------------------------------------ synthetic pictures
def font(sz):
    return ImageFont.load_default(size=sz)


def words(r, n):
    return " ".join(r.choice(WORDS) for _ in range(n))


def photo(w=1200, h=900, seed=1):
    r = random.Random(seed)
    small = Image.new("RGB", (48, 36))
    small.putdata([(r.randrange(256), r.randrange(256), r.randrange(256)) for _ in range(48 * 36)])
    im = small.resize((w, h), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))
    d = ImageDraw.Draw(im)
    for _ in range(12):
        x, y, s = r.randrange(w), r.randrange(h), r.randrange(40, 260)
        d.ellipse((x, y, x + s, y + s), fill=(r.randrange(256), r.randrange(256), r.randrange(256)))
    im = im.filter(ImageFilter.GaussianBlur(3))
    return Image.blend(im, Image.effect_noise((w, h), 14).convert("RGB"), 0.12)


def jpeg(im, q=88, exif=None):
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=q, **({"exif": exif} if exif else {}))
    return b.getvalue()


def png(im):
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def camera_exif():
    ex = Image.Exif()
    ex[0x010F], ex[0x0110] = "Canon", "EOS 80D"
    return ex.tobytes()


def phone_screenshot(w=1080, h=2340, dark=False, seed=2):
    r = random.Random(seed)
    bg, fg, b1, b2 = (((18, 18, 18), (235, 235, 235), (0, 92, 75), (38, 45, 49)) if dark else
                      ((236, 229, 221), (20, 20, 20), (220, 248, 198), (255, 255, 255)))
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, 80), fill=(0, 60, 50) if dark else (7, 94, 84))
    d.text((40, 20), "12:41", font=font(38), fill=(255, 255, 255))
    d.text((w - 260, 20), "LTE  87%", font=font(38), fill=(255, 255, 255))
    d.rectangle((0, 80, w, 230), fill=(0, 77, 64) if dark else (7, 94, 84))
    d.text((150, 120), "Ravi M.", font=font(54), fill=(255, 255, 255))
    y = 280
    while y < h - 330:
        mine, n, bw = r.random() < 0.5, r.randrange(1, 4), r.randrange(420, 780)
        x0 = w - bw - 40 if mine else 40
        d.rounded_rectangle((x0, y, x0 + bw, y + 60 * n + 40), 24, fill=b1 if mine else b2)
        for i in range(n):
            d.text((x0 + 24, y + 20 + 60 * i), words(r, 4)[: bw // 24], font=font(40), fill=fg)
        y += 60 * n + 80
    d.rectangle((0, h - 150, w, h), fill=(30, 30, 30) if dark else (245, 245, 245))
    return im


def desktop_screenshot(w=1920, h=1080, seed=3):
    r = random.Random(seed)
    im = Image.new("RGB", (w, h), (243, 243, 243))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, 40), fill=(32, 32, 32))
    d.text((16, 8), "Inbox - Mail", font=font(20), fill=(255, 255, 255))
    d.rectangle((0, 40, 300, h - 48), fill=(225, 230, 240))
    for i in range(14):
        d.text((24, 70 + i * 44), words(r, 2), font=font(20), fill=(40, 40, 60))
    for i in range(20):
        d.text((330, 70 + i * 46), words(r, 9), font=font(20), fill=(20, 20, 20))
    d.rectangle((0, h - 48, w, h), fill=(20, 30, 60))
    return im


def scan(w=1240, h=1754, seed=4, noise=True):
    r = random.Random(seed)
    im = Image.new("L", (w, h), 246)
    d = ImageDraw.Draw(im)
    d.text((120, 110), "INVOICE No. 2024-0417", font=font(44), fill=20)
    y = 240
    for i in range(30):
        d.text((120, y), words(r, 11), font=font(26), fill=30)
        y += 46 + (30 if i % 7 == 6 else 0)
    if noise:
        im = Image.blend(im, Image.effect_noise((w, h), 10), 0.08).rotate(0.6, resample=Image.BICUBIC, fillcolor=240)
    return im.convert("RGB")


def logo(sz=512, alpha=True):
    im = Image.new("RGBA", (sz, sz), (255, 255, 255, 0 if alpha else 255))
    d = ImageDraw.Draw(im)
    d.ellipse((sz * .1, sz * .1, sz * .9, sz * .9), fill=(200, 30, 45, 255))
    d.polygon([(sz * .5, sz * .22), (sz * .78, sz * .7), (sz * .22, sz * .7)], fill=(255, 255, 255, 255))
    d.rectangle((sz * .44, sz * .5, sz * .56, sz * .7), fill=(20, 40, 120, 255))
    return im


def meme(seed=5):
    im = photo(900, 900, seed).convert("RGB")
    d = ImageDraw.Draw(im)
    for y, t in ((90, "WHEN THE AUDIT"), (810, "FINDS THE LEDGER")):
        d.text((450, y), t, font=font(84), fill=(255, 255, 255), stroke_width=6, stroke_fill=(0, 0, 0), anchor="mm")
    return im


def caption_meme(seed=6):
    im = Image.new("RGB", (900, 920), (255, 255, 255))
    im.paste(photo(900, 700, seed), (0, 220))
    d = ImageDraw.Draw(im)
    d.text((30, 30), "Nobody:", font=font(52), fill=(0, 0, 0))
    d.text((30, 110), "Me at 3am checking the port", font=font(52), fill=(0, 0, 0))
    return im


def qr(modules=29, scale=10, seed=7, quiet=4):
    r = random.Random(seed)
    n = modules
    m = [[r.random() < 0.5 for _ in range(n)] for _ in range(n)]
    for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
        for y in range(-1, 8):
            for x in range(-1, 8):
                if 0 <= ox + x < n and 0 <= oy + y < n:
                    m[oy + y][ox + x] = (0 <= x <= 6 and 0 <= y <= 6) and (
                        x in (0, 6) or y in (0, 6) or (2 <= x <= 4 and 2 <= y <= 4))
    size = (n + 2 * quiet) * scale
    im = Image.new("L", (size, size), 255)
    d = ImageDraw.Draw(im)
    for y in range(n):
        for x in range(n):
            if m[y][x]:
                d.rectangle(((x + quiet) * scale, (y + quiet) * scale, (x + quiet + 1) * scale - 1,
                             (y + quiet + 1) * scale - 1), fill=0)
    return im.convert("RGB")


def kind_of(data: bytes, **ctx):
    fp = PI.fingerprint_bytes(data)
    return PI.classify(fp["feats"], ctx), fp


# ------------------------------------------------------------------ fingerprints
PHOTOS = [photo(1200, 900, seed=100 + i) for i in range(8)]
BASE = [PI.fingerprint_bytes(jpeg(p, 92)) for p in PHOTOS]


def _dist(a, b):
    return PI.hamming(int(a["phash"], 16), int(b["phash"], 16))


def test_fingerprint_shape_and_determinism():
    a, b = PI.fingerprint_bytes(jpeg(PHOTOS[0], 92)), BASE[0]
    assert a == b
    for k in ("phash", "dhash", "phash_c1", "phash_c2"):
        assert len(a[k]) == 16 and int(a[k], 16) >= 0
    assert len(bytes.fromhex(a["hist"])) == 64
    assert (a["width"], a["height"], a["algo"]) == (1200, 900, PI.ALGO)
    assert PI.hist_similarity(bytes.fromhex(a["hist"]), bytes.fromhex(a["hist"])) > 0.99


@pytest.mark.parametrize("name,fn,limit", [
    ("resize 50%", lambda im: jpeg(im.resize((600, 450)), 85), 4),
    ("resize 25%", lambda im: jpeg(im.resize((300, 225)), 85), 6),
    ("jpeg q30", lambda im: jpeg(im, 30), 4),
    ("png", lambda im: png(im), 2),
    ("brightness +20%", lambda im: jpeg(ImageEnhance.Brightness(im).enhance(1.2), 90), 8),
    ("contrast -20%", lambda im: jpeg(ImageEnhance.Contrast(im).enhance(0.8), 90), 6),
    ("greyscale", lambda im: jpeg(im.convert("L"), 90), 6),
])
def test_phash_survives_reencoding(name, fn, limit):
    ds = [_dist(PI.fingerprint_bytes(fn(p), False), b) for p, b in zip(PHOTOS, BASE)]
    assert max(ds) <= limit, (name, ds)


@pytest.mark.parametrize("frac", [0.03, 0.05, 0.10])
def test_small_central_crop_matches_through_crop_hashes(frac):
    hits = 0
    for p, b in zip(PHOTOS, BASE):
        w, h = p.size
        c = p.crop((int(w * frac), int(h * frac), int(w * (1 - frac)), int(h * (1 - frac))))
        d, how = PI.match_distance(PI.fingerprint_bytes(jpeg(c, 90), False), b)
        hits += d <= PX.DEFAULT_DISTANCE
    assert hits >= 7, (frac, hits)            # >= 7 of 8 within the default search distance


def test_distinct_pictures_are_far_apart():
    ds = [PI.match_distance(BASE[i], BASE[j])[0] for i in range(8) for j in range(i + 1, 8)]
    assert min(ds) > 14, ds


def test_exif_orientation_is_normalised():
    im = PHOTOS[1]
    ex = Image.Exif()
    ex[0x0112] = 6                              # stored rotated; viewers turn it upright
    turned = PI.fingerprint_bytes(jpeg(im.rotate(90, expand=True), 92, ex.tobytes()))
    assert _dist(turned, BASE[1]) <= 4
    assert (turned["width"], turned["height"]) == (1200, 900)


# ------------------------------------------------------------------ picture kinds
KIND_CASES = [
    ("photo with camera EXIF", lambda: jpeg(photo(), exif=camera_exif()), "photo"),
    ("photo without EXIF", lambda: jpeg(photo(seed=11)), "photo"),
    ("small photo", lambda: jpeg(photo(640, 480, 12)), "photo"),
    ("phone screenshot", lambda: png(phone_screenshot()), "screenshot"),
    ("phone screenshot dark", lambda: png(phone_screenshot(dark=True, seed=9)), "screenshot"),
    ("phone screenshot as jpeg", lambda: jpeg(phone_screenshot(seed=10), 80), "screenshot"),
    ("phone screenshot 720p", lambda: png(phone_screenshot().resize((720, 1560))), "screenshot"),
    ("desktop screenshot", lambda: png(desktop_screenshot()), "screenshot"),
    ("desktop screenshot jpeg", lambda: jpeg(desktop_screenshot(1366, 768), 85), "screenshot"),
    ("scanned page", lambda: jpeg(scan(), 80), "document"),
    ("clean page png", lambda: png(scan(noise=False)), "document"),
    ("300 dpi scan", lambda: jpeg(scan(1240, 1754, 8).resize((2480, 3508)), 75), "document"),
    ("logo with alpha", lambda: png(logo()), "graphic"),
    ("logo on white", lambda: png(logo(alpha=False).convert("RGB")), "graphic"),
    ("icon", lambda: png(logo(64)), "graphic"),
    ("logo as jpeg", lambda: jpeg(logo(400, False)), "graphic"),
    ("outlined-caption meme", lambda: jpeg(meme()), "meme"),
    ("caption-band meme", lambda: jpeg(caption_meme()), "meme"),
]


@pytest.mark.parametrize("label,make,expected", KIND_CASES, ids=[c[0] for c in KIND_CASES])
def test_picture_kind_rules(label, make, expected):
    (kind, conf, reasons), _fp = kind_of(make())
    assert kind == expected, (label, kind, reasons)
    assert 0.5 <= conf <= 0.95 and reasons


def test_kind_is_unclassified_when_no_rule_fires_and_never_raises():
    assert PI.classify({}, {})[0] == "other"
    assert PI.classify({"error": "ValueError"}, {})[0] == "other"
    flat = Image.new("RGB", (800, 600), (120, 130, 140))
    (kind, conf, why), fp = kind_of(png(flat))
    assert kind in ("other", "graphic") and why
    assert fp["feats"]["std"] < 6                  # featureless: excluded from look-alike grouping


def test_qr_finder_patterns():
    for data in (png(qr()), jpeg(qr(25, 5, 3), 85), png(qr(33, 6, 21))):
        assert PI.fingerprint_bytes(data)["feats"].get("qr") == 3
    for data in (jpeg(photo(seed=3)), png(phone_screenshot()), jpeg(scan(), 80), png(logo())):
        assert (PI.fingerprint_bytes(data)["feats"].get("qr") or 0) < 3


def test_optional_ai_is_optional(monkeypatch, tmp_path):
    monkeypatch.setenv("ANALYSER_MODELS", str(tmp_path))
    monkeypatch.setattr(PI, "model_dirs", lambda: [str(tmp_path)])
    PI._SESS.clear()
    caps = PI.ai_capabilities()
    assert caps["tags"]["available"] is False and caps["faces"]["available"] is False
    assert PI.ai_tags(PHOTOS[0]) is None and PI.detect_faces(PHOTOS[0]) is None
    PI._SESS.clear()
    for m in PI.MODELS.values():
        assert len(m["sha256"]) == 64 and m["url"].startswith("https://raw.githubusercontent.com/")


# ------------------------------------------------------------------ case: ingest, backfill, API
def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


@pytest.fixture(scope="module")
def pic_case(tmp_path_factory):
    base = tmp_path_factory.mktemp("pictures")
    src, ws = base / "Gallery", base / "ws"
    (src / "DCIM").mkdir(parents=True)
    (src / "Shared").mkdir()
    files = {}
    for i in range(4):
        p = photo(1200, 900, seed=40 + i)
        files[f"DCIM/IMG_{i}.jpg"] = jpeg(p, 90, camera_exif())
        if i < 2:
            files[f"Shared/WA_{i}.jpg"] = jpeg(p.resize((600, 450)), 60)                         # resized + recompressed
            files[f"Shared/edit_{i}.jpg"] = jpeg(ImageEnhance.Brightness(p).enhance(1.15).crop((60, 45, 1140, 855)), 85)
    files["DCIM/copy_of_IMG_3.jpg"] = files["DCIM/IMG_3.jpg"]                                     # byte-identical
    files["Shared/Screenshot_1.png"] = png(phone_screenshot())
    files["Shared/scan_invoice.jpg"] = jpeg(scan(), 80)
    files["Shared/logo.png"] = png(logo())
    files["Shared/pay_qr.png"] = png(qr())
    files["Shared/blank1.png"] = png(Image.new("RGB", (640, 480), (255, 255, 255)))
    files["Shared/blank2.png"] = png(Image.new("RGB", (800, 600), (0, 0, 0)))
    for name, data in files.items():
        (src / name).write_bytes(data)
    cid = _run("create-case", "--workspace", str(ws), "--name", "Pictures", "--examiner", "DC Test").strip()
    _run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--no-ocr", "--custodian", "Sam Okoro")
    app = create_app(str(ws))
    with TestClient(app) as client:
        yield {"client": client, "cid": cid, "db": str(ws / f"{cid}.case" / "case.db"), "files": files, "app": app}


def _con(pc):
    con = sqlite3.connect(pc["db"])
    con.row_factory = sqlite3.Row
    return con


def _ids(pc):
    con = _con(pc)
    try:
        return {r["name"]: r["id"] for r in con.execute("SELECT id, name FROM items WHERE category='Picture'")}
    finally:
        con.close()


def test_ingest_stores_fingerprints_and_kinds(pic_case):
    con = _con(pic_case)
    n_pic = con.execute("SELECT COUNT(*) FROM items WHERE category='Picture'").fetchone()[0]
    rows = {r["name"]: r for r in con.execute(
        "SELECT i.name, i.meta, p.* FROM picture_fp p JOIN items i ON i.id = p.item_id")}
    assert n_pic == len(pic_case["files"]) == len(rows)
    for name, r in rows.items():
        assert r["source"] == "native" and r["algo"] == PI.ALGO and len(r["phash"]) == 16
        assert r["kind"] in PI.CATEGORIES and r["method"] == PI.METHOD and json.loads(r["reasons"])
        assert "_picture_fp" not in (r["meta"] or "")           # the item's own metadata is not polluted
    assert rows["IMG_0.jpg"]["kind"] == "photo" and rows["IMG_0.jpg"]["camera"] == "Canon EOS 80D"
    assert rows["Screenshot_1.png"]["kind"] == "screenshot"
    assert rows["scan_invoice.jpg"]["kind"] == "document"
    assert rows["logo.png"]["kind"] == "graphic"
    assert rows["pay_qr.png"]["has_qr"] == 1 and rows["IMG_0.jpg"]["has_qr"] == 0
    # ingest-time fingerprint == fingerprint of the stored native
    again = PI.fingerprint_bytes(pic_case["files"]["DCIM/IMG_0.jpg"])
    assert (rows["IMG_0.jpg"]["phash"], rows["IMG_0.jpg"]["dhash"]) == (again["phash"], again["dhash"])
    con.close()


def test_look_alike_groups(pic_case):
    c, cid, ids = pic_case["client"], pic_case["cid"], _ids(pic_case)
    g = c.get(f"/api/cases/{cid}/pictures/groups").json()
    assert g["derived"] is True and g["total"] == 2
    members = sorted(sorted(m["item"]["name"] for m in grp["members"]) for grp in g["groups"])
    assert members == [["IMG_0.jpg", "WA_0.jpg", "edit_0.jpg"], ["IMG_1.jpg", "WA_1.jpg", "edit_1.jpg"]]
    for grp in g["groups"]:
        assert grp["size"] == 3 and grp["distinct_files"] == 3
        assert all(m["distance"] <= PX.GROUP_DISTANCE for m in grp["members"])
    # byte-identical copies alone, unrelated photos and blank pictures do not form look-alike groups
    con = _con(pic_case)
    for name in ("IMG_2.jpg", "IMG_3.jpg", "copy_of_IMG_3.jpg", "blank1.png", "blank2.png", "logo.png"):
        assert con.execute("SELECT group_id FROM picture_fp WHERE item_id=?", (ids[name],)).fetchone()[0] is None, name
    con.close()
    r = c.get(f"/api/cases/{cid}/pictures", params={"group": g["groups"][0]["group_id"]}).json()
    assert r["total"] == 3 and all(p["group_size"] == 3 for p in r["items"])


def test_similar_search(pic_case):
    c, cid, ids = pic_case["client"], pic_case["cid"], _ids(pic_case)
    r = c.get(f"/api/cases/{cid}/pictures/similar", params={"item_id": ids["IMG_0.jpg"]}).json()
    assert r["query"]["item"]["id"] == ids["IMG_0.jpg"] and r["derived"] is True
    assert sorted(m["item"]["name"] for m in r["items"]) == ["WA_0.jpg", "edit_0.jpg"]
    by = {m["item"]["name"]: m for m in r["items"]}
    assert by["WA_0.jpg"]["distance"] <= 4 and by["WA_0.jpg"]["match"] == "whole"
    assert by["edit_0.jpg"]["match"] == "crop" and 0 < by["edit_0.jpg"]["score"] <= 1
    assert all(m["kind"] == "photo" and m["item"]["vpath"] for m in r["items"])
    r = c.get(f"/api/cases/{cid}/pictures/similar", params={"item_id": ids["IMG_3.jpg"], "max_distance": 6}).json()
    assert [(m["item"]["name"], m["match"], m["distance"]) for m in r["items"]] == [("copy_of_IMG_3.jpg", "identical file", 0)]
    assert c.get(f"/api/cases/{cid}/pictures/similar", params={"item_id": 999999}).status_code == 404
    pic_case["app"].state.ca.audit_flush()
    con = _con(pic_case)
    a = con.execute("SELECT target, detail FROM audit WHERE action='pictures.similar' ORDER BY id LIMIT 1").fetchone()
    assert a["target"] == str(ids["IMG_0.jpg"]) and len(json.loads(a["detail"])["sha256"]) == 64
    con.close()


def test_search_by_uploaded_picture_is_not_stored_and_is_audited(pic_case):
    import hashlib
    c, cid = pic_case["client"], pic_case["cid"]
    con = _con(pic_case)
    before = (con.execute("SELECT COUNT(*) FROM items").fetchone()[0], con.execute("SELECT COUNT(*) FROM blobs").fetchone()[0],
              con.execute("SELECT COUNT(*) FROM picture_fp").fetchone()[0])
    con.close()
    query = jpeg(photo(1200, 900, seed=41).resize((500, 375)), 55)          # a new re-encode of IMG_1
    r = c.post(f"/api/cases/{cid}/pictures/search-by-image", files={"file": ("suspect.jpg", query, "image/jpeg")},
               data={"max_distance": "10"}, headers={"X-Examiner": "DC Test"})
    assert r.status_code == 200, r.text
    j = r.json()
    sha = hashlib.sha256(query).hexdigest()
    assert j["query"]["sha256"] == sha and j["query"]["stored"] is False and j["exact"] == []
    assert sorted(m["item"]["name"] for m in j["items"]) == ["IMG_1.jpg", "WA_1.jpg", "edit_1.jpg"]
    # byte-identical upload -> reported as identical file
    j2 = c.post(f"/api/cases/{cid}/pictures/search-by-image",
                files={"file": ("x.jpg", pic_case["files"]["DCIM/IMG_2.jpg"], "image/jpeg")}).json()
    assert len(j2["exact"]) == 1 and j2["items"][0]["match"] == "identical file" and j2["items"][0]["score"] == 1.0
    bad = c.post(f"/api/cases/{cid}/pictures/search-by-image", files={"file": ("x.txt", b"not a picture", "text/plain")})
    assert bad.status_code == 400
    pic_case["app"].state.ca.audit_flush()
    con = _con(pic_case)
    after = (con.execute("SELECT COUNT(*) FROM items").fetchone()[0], con.execute("SELECT COUNT(*) FROM blobs").fetchone()[0],
             con.execute("SELECT COUNT(*) FROM picture_fp").fetchone()[0])
    assert after == before
    a = con.execute("SELECT actor, detail FROM audit WHERE action='pictures.search_by_image' ORDER BY id LIMIT 1").fetchone()
    d = json.loads(a["detail"])
    assert a["actor"] == "DC Test" and d["query_sha256"] == sha and d["stored"] is False and d["results"] == 3
    assert d["query_name"] == "suspect.jpg"
    con.close()


def test_list_filters_and_counts(pic_case):
    c, cid = pic_case["client"], pic_case["cid"]
    get = lambda **p: c.get(f"/api/cases/{cid}/pictures", params=p).json()
    allp = get()
    n = len(pic_case["files"])
    assert allp["total"] == n == allp["counts"]["all"] and allp["counts"]["unindexed"] == 0
    assert sum(allp["counts"][k] for k in PI.CATEGORIES) == n
    p0 = allp["items"][0]
    assert p0["derived"] is True and p0["item"]["category"] == "Picture" and "tags" in p0["item"]   # ItemSummary intact
    assert {p["item"]["name"] for p in get(category="screenshot")["items"]} == {"Screenshot_1.png"}
    assert {p["item"]["name"] for p in get(category="qr")["items"]} == {"pay_qr.png"}
    cam = get(camera="Canon EOS 80D")
    assert cam["total"] == 5 and all(p["camera"] == "Canon EOS 80D" for p in cam["items"])
    assert get(has_gps="true")["total"] == 0 and get(has_gps="false")["total"] == n
    big = get(min_size=1000)
    assert big["total"] >= 1 and all(min(p["width"], p["height"]) >= 1000 for p in big["items"])
    assert get(q="WA_")["total"] == 2 and get(custodian="Sam Okoro")["total"] == n and get(custodian="Nobody")["total"] == 0
    names = [p["item"]["name"] for p in get(sort="name", page_size=50)["items"]]
    assert names == sorted(names, key=str.lower) and len(names) == n
    assert get(page=2, page_size=5)["page"] == 2 and len(get(page=2, page_size=5)["items"]) == 5
    assert c.get(f"/api/cases/{cid}/pictures", params={"category": "bogus"}).status_code == 400
    st = c.get(f"/api/cases/{cid}/pictures/status").json()
    assert st["pictures"] == n == st["indexed"] and st["pending"] == 0 and st["groups"] == 2 and st["qr"] == 1
    assert st["cameras"] == [{"name": "Canon EOS 80D", "count": 5}]
    assert st["ai"]["notice"] == "AI-suggested, verify manually"
    d = c.get(f"/api/cases/{cid}/pictures/item/{p0['item']['id']}").json()
    assert len(d["fingerprint"]["phash"]) == 16 and "flat" in d["feats"] and len(d["sha256"]) == 64


def test_backfill_job_for_cases_without_fingerprints(pic_case):
    c, cid = pic_case["client"], pic_case["cid"]
    con = _con(pic_case)
    want = {r["item_id"]: (r["phash"], r["dhash"], r["kind"], r["group_id"]) for r in con.execute("SELECT * FROM picture_fp")}
    con.execute("DELETE FROM picture_fp")                 # a case processed before picture intelligence existed
    con.commit()
    con.close()
    st = c.get(f"/api/cases/{cid}/pictures/status").json()
    assert st["indexed"] == 0 and st["pending"] == len(want)
    assert c.get(f"/api/cases/{cid}/pictures").json()["counts"]["unindexed"] == len(want)
    assert c.get(f"/api/cases/{cid}/pictures/similar", params={"item_id": next(iter(want))}).status_code == 409
    job = c.post(f"/api/cases/{cid}/pictures/index", json={}, headers={"X-Examiner": "DC Test"}).json()["job_id"]
    for _ in range(300):
        j = c.get(f"/api/cases/{cid}/jobs/{job}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.1)
    assert j["status"] == "done", j
    con = _con(pic_case)
    got = {r["item_id"]: (r["phash"], r["dhash"], r["kind"], r["group_id"]) for r in con.execute("SELECT * FROM picture_fp")}
    assert got == want                                    # backfill reproduces the ingest-time result exactly
    a = con.execute("SELECT actor, detail FROM audit WHERE action='pictures.index' ORDER BY id DESC LIMIT 1").fetchone()
    assert a["actor"] == "DC Test" and json.loads(a["detail"])["fingerprinted"] == len(want)
    # originals untouched
    assert con.execute("SELECT COUNT(*) FROM items WHERE meta LIKE '%picture_fp%'").fetchone()[0] == 0
    con.close()


def test_search_time_for_200k_pictures():
    r = random.Random(5)
    n = 200_000
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE picture_fp(item_id INTEGER PRIMARY KEY, phash TEXT, phash_c1 TEXT, phash_c2 TEXT)")
    h = lambda: f"{r.getrandbits(64):016x}"
    rows = [(i + 1, h(), h(), h()) for i in range(n)]
    near = int(rows[10][1], 16) ^ 0b1011
    rows[777] = (778, f"{near:016x}", h(), h())
    con.executemany("INSERT INTO picture_fp VALUES (?,?,?,?)", rows)
    idx = PX.PictureIndex(con)
    q = {"phash": rows[10][1], "phash_c1": rows[10][2], "phash_c2": rows[10][3]}
    best = 9.0
    for _ in range(3):
        t = time.perf_counter()
        res = idx.search(q, 10)
        best = min(best, time.perf_counter() - t)
    assert res[11] == (0, "whole") and res[778] == (3, "whole") and len(res) <= 4
    assert best < 0.2, f"similar search over 200k fingerprints took {best * 1000:.0f} ms"
