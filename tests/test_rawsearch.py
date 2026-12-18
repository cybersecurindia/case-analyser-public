"""RAW (physical / logical) search over disk images: analyser/image/rawscan*.py + analyser/features/rawsearch.py.

A synthetic MBR + FAT16 image is built here byte by byte, so every planted term has a known offset and owner:
live file, file slack, a cluster boundary inside a contiguous file, a FRAGMENTED file (term split across two
non-adjacent clusters), a deleted file, unallocated clusters, a directory entry, the partition gap, UTF-16LE and
Devanagari UTF-8. The DFTT keyword-search images (#2 FAT, #3 NTFS, #4 ext3) are used when present locally (they are
GPL test images and are not committed).
"""
from __future__ import annotations

import os
import sqlite3
import struct
import time

import pytest

from analyser.image import open_image
from analyser.image import rawscan as R
from analyser.image.rawscan_map import Locator, junction_hits

SEC = 512
PART = 63                  # partition start sector
SPC = 4
CS = SEC * SPC             # 2048-byte clusters
RESERVED, NFATS, ROOT_ENTRIES = 1, 2, 512
NCLUST = 4200
FATSZ = -(-((NCLUST + 2) * 2) // SEC)
ROOT_SECS = ROOT_ENTRIES * 32 // SEC
HEAP = (RESERVED + NFATS * FATSZ + ROOT_SECS) * SEC           # volume offset of cluster 2
TOTAL = RESERVED + NFATS * FATSZ + ROOT_SECS + NCLUST * SPC
P0 = PART * SEC                                                 # media offset of the volume


def cl(c: int) -> int:
    """Volume offset of cluster c."""
    return HEAP + (c - 2) * CS


def build_image(path: str) -> dict:
    """Returns {name: (expected media offset, expected location, owner path)}."""
    media = bytearray((PART + TOTAL + 64) * SEC)
    vol = bytearray(TOTAL * SEC)
    # boot sector (FAT16)
    bs = bytearray(512)
    bs[0:3] = b"\xEB\x3C\x90"
    bs[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, SEC, SPC, RESERVED, NFATS, ROOT_ENTRIES, TOTAL if TOTAL < 65536 else 0,
                     0xF8, FATSZ, 63, 255, PART, TOTAL if TOTAL >= 65536 else 0)
    bs[38] = 0x29
    bs[43:54] = b"RAWTEST    "
    bs[54:62] = b"FAT16   "
    bs[510:512] = b"\x55\xaa"
    vol[0:512] = bs
    fat = bytearray(FATSZ * SEC)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)

    def chain(clusters):
        for a, b in zip(clusters, clusters[1:] + [None]):
            struct.pack_into("<H", fat, a * 2, b if b is not None else 0xFFFF)

    root = bytearray()

    def ent(name83: bytes, first: int, size: int, attr: int = 0x20, deleted: bool = False):
        e = bytearray(32)
        e[0:11] = name83
        if deleted:
            e[0] = 0xE5
        e[11] = attr
        struct.pack_into("<HHI", e, 24, 0x5000, first, size)   # date, first cluster, size
        struct.pack_into("<H", e, 16, 0x5000)
        root.extend(e)

    def put(c: int, off_in_cluster: int, data: bytes):
        o = cl(c) + off_in_cluster
        vol[o:o + len(data)] = data
    truth = {}
    # LIVE.TXT: clusters 2-3, size 3000; term at 100; slack word at file offset 3500 (cluster 3, past size)
    chain([2, 3])
    ent(b"LIVE    TXT", 2, 3000)
    body = bytearray(b"x" * 3000)
    body[100:115] = b"ALPHA live TERM"
    vol[cl(2):cl(2) + 3000] = body
    put(3, 3500 - CS, b"SLACKWORD")
    truth["alpha live term"] = (P0 + cl(2) + 100, "file", "/LIVE.TXT")
    truth["SLACKWORD"] = (P0 + cl(3) + 3500 - CS, "slack", "/LIVE.TXT")
    # CROSS.TXT: contiguous clusters 4-5; term across the cluster boundary
    chain([4, 5])
    ent(b"CROSS   TXT", 4, 4096)
    vol[cl(4):cl(4) + 4096] = b"c" * 4096
    put(4, CS - 5, b"boundaryterm")
    truth["boundaryterm"] = (P0 + cl(4) + CS - 5, "file", "/CROSS.TXT")
    # FRAG.TXT: clusters 6 -> 9 (fragmented); term split across the junction
    chain([6, 9])
    ent(b"FRAG    TXT", 6, 4096)
    vol[cl(6):cl(6) + CS] = b"f" * CS
    vol[cl(9):cl(9) + CS] = b"g" * CS
    put(6, CS - 6, b"fragme")
    put(9, 0, b"ntedword")
    truth["fragmentedword"] = (P0 + cl(6) + CS - 6, "file", "/FRAG.TXT")
    # filler clusters 7, 8 belong to FILL.BIN (so the junction is not physically adjacent)
    chain([7, 8])
    ent(b"FILL    BIN", 7, 4096)
    vol[cl(7):cl(7) + 4096] = b"\x00" * 4096
    # deleted file at cluster 10 (FAT entry free)
    ent(b"DELETED TXT", 10, 1000, deleted=True)
    vol[cl(10):cl(10) + 1000] = b"d" * 1000
    put(10, 50, b"deletedsecret")
    truth["deletedsecret"] = (P0 + cl(10) + 50, "deleted", "/_ELETED.TXT")
    # UNICODE.TXT: Devanagari UTF-8 at 0, UTF-16LE "Secret" at 500
    chain([12])
    ent(b"UNICODE TXT", 12, 2000)
    vol[cl(12):cl(12) + 2000] = b" " * 2000
    deva = "पासवर्ड".encode("utf-8")
    put(12, 0, deva)
    put(12, 500, "Secret".encode("utf-16-le"))
    truth["पासवर्ड"] = (P0 + cl(12), "file", "/UNICODE.TXT")
    truth["Secret"] = (P0 + cl(12) + 500, "file", "/UNICODE.TXT")
    # unallocated cluster 20
    put(20, 300, b"orphanterm")
    truth["orphanterm"] = (P0 + cl(20) + 300, "unallocated", None)
    # whole-word decoys in cluster 21 (unallocated): "concatenate" and " cat "
    put(21, 0, b"concatenate the cat.")
    # write structures
    ro = (RESERVED + NFATS * FATSZ) * SEC
    vol[ro:ro + len(root)] = root
    for k in range(NFATS):
        o = (RESERVED + k * FATSZ) * SEC
        vol[o:o + len(fat)] = fat
    # MBR with one partition; a term in the gap before it and after it
    mbr = bytearray(512)
    struct.pack_into("<B3sB3sII", mbr, 446, 0x80, b"\x00\x02\x00", 0x06, b"\xfe\xff\xff", PART, TOTAL)
    mbr[510:512] = b"\x55\xaa"
    media[0:512] = mbr
    media[P0:P0 + len(vol)] = vol
    media[10 * SEC + 7:10 * SEC + 14] = b"gapterm"
    truth["gapterm"] = (10 * SEC + 7, "outside", None)
    tail = P0 + len(vol) + 100
    media[tail:tail + 8] = b"tailterm"
    truth["tailterm"] = (tail, "outside", None)
    with open(path, "wb") as f:
        f.write(media)
    return truth


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("raw") / "synth.dd")
    truth = build_image(p)
    return p, truth


def _search(path, terms, scope=None, workers=0, **kw):
    img = open_image(path)
    plan = R.plan_ranges(img, scope or {"mode": "physical"})
    rep = R.scan(img, plan["ranges"], terms, workers=workers, **kw)
    loc = Locator(img)
    out = []
    for src, off, n, vi in rep["hits"]:
        v = rep["variants"][vi]
        out.append({"term": rep["terms"][v.term_idx]["term"], "encoding": v.label, "source": src, "offset": off,
                    "length": n, **loc.resolve(src, off, n)})
    return img, rep, loc, out


# ============================================================================================ engine
def test_fixture_parses_as_fat16(synth):
    img = open_image(synth[0])
    vols = img.volumes()
    assert [(v.id, v.offset, v.fs_type) for v in vols] == [("p1", P0, "fat")]
    names = {fe.path: fe.deleted for fe in vols[0].open_fs().walk()}
    assert names["/LIVE.TXT"] is False and names["/_ELETED.TXT"] is True


def test_physical_hits_offsets_and_owners(synth):
    path, truth = synth
    terms = [{"term": t} for t in truth if t != "fragmentedword"]
    _img, rep, _loc, hits = _search(path, terms)
    got = {}
    for h in hits:
        got.setdefault(h["term"], []).append(h)
    for t, (off, location, owner) in truth.items():
        if t == "fragmentedword":
            continue
        hs = [h for h in got.get(t, []) if h["media_offset"] == off]
        assert hs, (t, [(h["media_offset"], h["location"]) for h in got.get(t, [])])
        h = hs[0]
        assert h["location"] == location, (t, h)
        assert h["owner_path"] == owner, (t, h)
    # SLACKWORD is in the slack of LIVE.TXT; the boundary term is one hit in a contiguous file
    assert len(got["boundaryterm"]) == 1
    live = [h for h in got["alpha live term"]][0]
    assert live["logical_offset"] == 100 and live["volume_id"] == "p1" and live["volume_offset"] == cl(2) + 100
    # the case-insensitive literal matched mixed case bytes
    assert live["length"] == 15
    assert rep["stats"]["bytes"] == open_image(path).size


def test_encodings_utf16_and_devanagari(synth):
    path, truth = synth
    _img, _rep, _loc, hits = _search(path, [{"term": "secret", "encodings": ["latin1", "utf8", "utf16le"]},
                                            {"term": "पासवर्ड", "encodings": ["utf8", "utf16le"]}])
    sec = [h for h in hits if h["term"] == "secret"]
    enc = {(h["encoding"], h["media_offset"]) for h in sec}
    assert ("UTF-16LE", truth["Secret"][0]) in enc
    assert ("ASCII", truth["deletedsecret"][0] + 7) in enc       # 'deletedsecret' contains 'secret'
    dv = [h for h in hits if h["term"] == "पासवर्ड"]
    assert [(h["encoding"], h["media_offset"], h["owner_path"]) for h in dv] == \
        [("UTF-8", truth["पासवर्ड"][0], "/UNICODE.TXT")]
    assert dv[0]["length"] == len("पासवर्ड".encode("utf-8"))


def test_case_sensitivity_and_whole_word(synth):
    path, _ = synth
    _i, _r, _l, hits = _search(path, [{"term": "alpha live term", "case_sensitive": True},
                                      {"term": "cat", "whole_word": True, "encodings": ["latin1"]},
                                      {"term": "cat", "encodings": ["latin1"]}])
    assert not [h for h in hits if h["term"] == "alpha live term"]
    ww = [h for h in hits if h["term"] == "cat"]
    # 'concatenate the cat.': 2 occurrences without whole word, 1 with
    assert len(ww) == 3


def test_fragmented_file_found_across_junction(synth):
    path, truth = synth
    img, rep, loc, hits = _search(path, [{"term": "fragmentedword", "encodings": ["latin1"]}])
    assert hits == []                               # invisible to a purely physical scan
    vol = img.volumes()[0]
    jh = junction_hits(vol, loc.vmap("p1"), rep["variants"], rep["overlap"])
    assert len(jh) == 1
    assert jh[0]["path"] == "/FRAG.TXT" and jh[0]["offset"] == cl(6) + CS - 6 and jh[0]["logical_offset"] == CS - 6
    assert jh[0]["junction"] == {"from": cl(7), "to": cl(9), "head_bytes": 8}


def test_hex_and_regex(synth):
    path, truth = synth
    _i, _r, _l, hits = _search(path, [{"term": "67 61 70 ?? 65 72 6D", "type": "hex"},
                                      {"term": r"orphan[[:alpha:]]{4}", "type": "regex", "encodings": ["latin1"]},
                                      {"term": r"[\u0900-\u097F]{4,}", "type": "regex", "encodings": ["utf8"]}])
    by = {h["term"]: h for h in hits}
    assert by["67 61 70 ?? 65 72 6D"]["media_offset"] == truth["gapterm"][0]
    assert by["orphan[[:alpha:]]{4}"]["media_offset"] == truth["orphanterm"][0]
    assert by[r"[\u0900-\u097F]{4,}"]["media_offset"] == truth["पासवर्ड"][0]


def test_regex_safety():
    with pytest.raises(R.TermError):
        R.compile_terms([{"term": "(a+)+b", "type": "regex"}])
    with pytest.raises(R.TermError):
        R.compile_terms([{"term": r"(ab)\1", "type": "regex"}])
    with pytest.raises(R.TermError):
        R.compile_terms([{"term": "4D 5A ?", "type": "hex"}])
    R.compile_terms([{"term": r"[a-z]+@[a-z]+\.com", "type": "regex"}])


def test_chunk_boundaries_and_dedup():
    """A term straddling every chunk boundary is found exactly once per occurrence."""
    term = b"needle-term"
    chunk = 4096
    buf = bytearray(b"." * (chunk * 8))
    want = []
    for k in range(1, 8):
        o = k * chunk - 5
        buf[o:o + len(term)] = term
        want.append(o)
    comp = R.compile_terms([{"term": "needle-term", "encodings": ["latin1"]}])
    hits, _st = R.scan_range(lambda o, n: bytes(buf[o:o + n]), len(buf), 0, len(buf), comp["variants"],
                             comp["overlap"], chunk=chunk)
    assert [h[0] for h in hits] == want
    # a sub-range: a hit is reported when it STARTS in range even if it ends after it
    hits, _ = R.scan_range(lambda o, n: bytes(buf[o:o + n]), len(buf), 0, chunk - 2, comp["variants"],
                           comp["overlap"], chunk=chunk)
    assert [h[0] for h in hits] == [chunk - 5]


def test_area_scopes(synth):
    path, truth = synth
    terms = [{"term": t, "encodings": ["latin1"]} for t in ("orphanterm", "SLACKWORD", "alpha live term", "gapterm")]
    _i, _r, _l, un = _search(path, terms, {"mode": "areas", "volumes": {"p1": ["unallocated"]}})
    assert {h["term"] for h in un} == {"orphanterm"}
    _i, _r, _l, sl = _search(path, terms, {"mode": "areas", "volumes": {"p1": ["slack"]}})
    assert {h["term"] for h in sl} == {"SLACKWORD"}
    _i, _r, _l, al = _search(path, terms, {"mode": "areas", "volumes": {"p1": ["allocated"]}})
    assert {h["term"] for h in al} == {"SLACKWORD", "alpha live term"}
    _i, _r, _l, out = _search(path, terms, {"mode": "areas", "volumes": {}, "outside": True})
    assert {h["term"] for h in out} == {"gapterm"}
    assert out[0]["source"] == "media" and out[0]["location"] == "outside"


def test_worker_processes_same_result(synth):
    path, truth = synth
    terms = [{"term": t} for t in truth]
    _i, r0, _l, h0 = _search(path, terms)
    _i, r1, _l, h1 = _search(path, terms, workers=2, piece=1 << 20)
    assert r1["stats"]["workers"] == 2 or r1["stats"]["bytes_total"] < (32 << 20)
    assert [(h["source"], h["offset"], h["term"], h["encoding"]) for h in h0] == \
        [(h["source"], h["offset"], h["term"], h["encoding"]) for h in h1]


def test_cancel(synth):
    from analyser.image.errors import OperationCancelled
    img = open_image(synth[0])
    plan = R.plan_ranges(img, {"mode": "physical"})
    with pytest.raises(OperationCancelled):
        R.scan(img, plan["ranges"], [{"term": "x"}], cancel=lambda: True)


# ============================================================================================ API
def _wait(c, cid, job_id, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/cases/{cid}/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_api_end_to_end(tmp_path, monkeypatch, synth):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    from analyser.ingest import run_job
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    path, truth = synth
    ws = tmp_path / "ws"
    ws.mkdir()
    with TestClient(create_app(str(ws))) as c:
        cid = c.post("/api/cases", json={"name": "Raw"}).json()["id"]
        r = c.post(f"/api/cases/{cid}/evidence", json={"kind": "image", "path": path, "label": "Disk",
                                                       "options": {"workers": 0}})
        assert r.status_code == 200, r.text
        ev, job = r.json()["evidence_id"], r.json()["job_id"]
        cp = next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
        run_job(cp, job)
        src = c.get(f"/api/cases/{cid}/rawsearch/sources").json()
        assert src["evidence"][0]["volumes"][0]["id"] == "p1"
        assert src["evidence"][0]["outside_bytes"] > 0
        assert c.post(f"/api/cases/{cid}/rawsearch/validate", json={"terms": [{"term": "(a+)+", "type": "regex"}]}
                      ).status_code == 400
        v = c.post(f"/api/cases/{cid}/rawsearch/validate", json={"terms": [{"term": "abc"}]}).json()
        assert {x["label"] for x in v["variants"]} == {"ASCII", "UTF-16LE"}
        terms = [{"term": t} for t in ("alpha live term", "SLACKWORD", "fragmentedword", "deletedsecret",
                                       "orphanterm", "gapterm")]
        r = c.post(f"/api/cases/{cid}/rawsearch/runs", json={"evidence_id": ev, "terms": terms,
                                                             "scope": {"mode": "physical"},
                                                             "options": {"workers": 0}})
        assert r.status_code == 200, r.text
        rid, jid = r.json()["run_id"], r.json()["job_id"]
        j = _wait(c, cid, jid)
        assert j["status"] == "done", j
        run = c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}").json()
        assert run["status"] == "done" and run["hit_count"] == 6
        hits = c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}/hits").json()["hits"]
        by = {h["term"]: h for h in hits}
        con = sqlite3.connect(os.path.join(cp, "case.db"))
        item = {p: i for i, p in con.execute("SELECT f.item_id, f.fs_path FROM fs_meta f")}
        assert by["alpha live term"]["owner_item_id"] == item["/LIVE.TXT"]
        assert by["SLACKWORD"]["location"] == "slack" and by["SLACKWORD"]["owner_item_id"] == item["/LIVE.TXT"]
        assert by["fragmentedword"]["fragmented"] == 1 and by["fragmentedword"]["owner_item_id"] == item["/FRAG.TXT"]
        assert by["fragmentedword"]["preview_hit"] == "fragmentedword"
        assert by["deletedsecret"]["location"] == "deleted"
        assert by["deletedsecret"]["owner_item_id"] == item.get("/_ELETED.TXT")
        assert by["orphanterm"]["location"] == "unallocated" and by["orphanterm"]["owner_item_id"] is None
        assert by["gapterm"]["location"] == "outside" and by["gapterm"]["sector"] == 10
        for t, h in by.items():
            assert h["media_offset"] == truth[t][0], t
        assert [h["id"] for h in hits] == sorted(h["id"] for h in hits)
        # filters
        f = c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}/hits", params={"location": "slack,unallocated"}).json()
        assert f["total"] == 2
        # context (hex + text) verified against the stored hash
        ctx = c.get(f"/api/cases/{cid}/rawsearch/hits/{by['gapterm']['id']}/context").json()
        assert ctx["verified"] is True and "[gapterm]" in ctx["text"]
        ctx = c.get(f"/api/cases/{cid}/rawsearch/hits/{by['fragmentedword']['id']}/context").json()
        assert ctx["text_order"] == "logical" and "[fragmentedword]" in ctx["text"] and ctx["hit_length"] == 6
        # exports
        r = c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}/export", params={"format": "csv"})
        assert r.status_code == 200 and b"gapterm" in r.content and r.headers["x-content-sha256"]
        r = c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}/export", params={"format": "xlsx"})
        assert r.status_code == 200 and r.content[:2] == b"PK"
        # bookmark -> finding with the raw-hit provenance
        r = c.post(f"/api/cases/{cid}/rawsearch/hits/{by['SLACKWORD']['id']}/bookmark", json={})
        assert r.status_code == 200, r.text
        fnd = r.json()
        assert fnd["item_id"] == item["/LIVE.TXT"] and "slack" in fnd["comment"]
        assert c.post(f"/api/cases/{cid}/rawsearch/hits/{by['SLACKWORD']['id']}/bookmark").status_code == 409
        r = c.post(f"/api/cases/{cid}/rawsearch/hits/{by['orphanterm']['id']}/bookmark", json={"title": "Orphan"})
        assert r.status_code == 200 and r.json()["title"] == "Orphan"
        # carve around a hit: the window is saved with its hash
        r = c.post(f"/api/cases/{cid}/rawsearch/hits/{by['orphanterm']['id']}/carve",
                   json={"before": 4096, "after": 4096})
        assert r.status_code == 200, r.text
        assert r.json()["saved"][0]["kind"] == "window"
        assert os.path.isfile(os.path.join(cp, "exports", r.json()["saved"][0]["file"]))
        acts = [a for (a,) in con.execute("SELECT action FROM audit WHERE action LIKE 'rawsearch.%'")]
        for a in ("rawsearch.start", "rawsearch.run", "rawsearch.export", "rawsearch.bookmark", "rawsearch.carve"):
            assert a in acts
        # a second identical search gives identical hits (determinism)
        r2 = c.post(f"/api/cases/{cid}/rawsearch/runs", json={"evidence_id": ev, "terms": terms,
                                                              "options": {"workers": 0}}).json()
        _wait(c, cid, r2["job_id"])
        h2 = c.get(f"/api/cases/{cid}/rawsearch/runs/{r2['run_id']}/hits").json()["hits"]
        key = ("term", "encoding", "source", "offset", "location", "owner_path", "context_sha256")
        assert [tuple(h[k] for k in key) for h in hits] == [tuple(h[k] for k in key) for h in h2]
        # delete
        assert c.delete(f"/api/cases/{cid}/rawsearch/runs/{r2['run_id']}").json()["deleted_hits"] == 6
        # read-only cases may not search (writes case tables); reading stays possible
        con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
        con.commit()
        con.close()
        assert c.post(f"/api/cases/{cid}/rawsearch/runs", json={"evidence_id": ev, "terms": terms}).status_code == 403
        assert c.get(f"/api/cases/{cid}/rawsearch/runs/{rid}/hits").status_code == 200


def test_api_cancel(tmp_path, monkeypatch, synth):
    from analyser.features import rawsearch as RS
    from analyser.image.errors import OperationCancelled
    calls = {}

    def fake_search(img, params, **kw):
        calls["n"] = 1
        raise OperationCancelled("raw search cancelled")
    monkeypatch.setattr(RS, "search_image", fake_search)
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    from analyser.ingest import run_job
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    ws = tmp_path / "ws"
    ws.mkdir()
    with TestClient(create_app(str(ws))) as c:
        cid = c.post("/api/cases", json={"name": "Raw2"}).json()["id"]
        r = c.post(f"/api/cases/{cid}/evidence", json={"kind": "image", "path": synth[0], "label": "Disk",
                                                       "options": {"workers": 0, "image_profile": "triage"}})
        cp = next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
        run_job(cp, r.json()["job_id"])
        r = c.post(f"/api/cases/{cid}/rawsearch/runs", json={"evidence_id": r.json()["evidence_id"],
                                                             "terms": [{"term": "x"}]}).json()
        j = _wait(c, cid, r["job_id"])
        assert j["status"] == "cancelled"
        assert c.get(f"/api/cases/{cid}/rawsearch/runs/{r['run_id']}").json()["status"] == "cancelled"


# ============================================================================================ DFTT (optional)
DFTT = os.environ.get("DFTT_DIR") or ""   # folder holding the unzipped x-2-kwsrch-fat/ x-3-kwsrch-ntfs/ x-4-kwsrch-ext3/
DFTT_KEYS = {
    # (image, [(term, sector, offset, expected location, owner)]) - answer keys of dftt.sf.net #2 / #3 / #4
    "fat": ("x-2-kwsrch-fat/2-kwsrch-fat/fat-img-kw.dd", [
        ("first", 271, 167, "file", "/file1.dat"), ("SECOND", 272, 288, "file", "/file2.dat"),
        ("SECOND", 239, 480, "fs", "/second"), ("1cross1", 271, 508, "file", "/file1.dat"),
        ("2cross2", 273, 508, "file", "/file3.dat"), ("3cross3", 283, 508, "unallocated", None),
        ("1slack1", 272, 396, "file", "/file2.dat"), ("2slack2", 274, 508, "slack", "/file3.dat"),
        ("3slack3", 277, 385, "slack", "/file4.dat"), ("deleted", 276, 230, "deleted", "/file5.dat"),
        ("a?b\\c*d$e#f[g^", 279, 160, "file", "/file7.dat"),
        ("1fragment1", 275, 507, "file", "/file4.dat"), ("2fragment sentence2", 278, 502, "file", "/file6.dat")]),
    "ntfs": ("x-3-kwsrch-ntfs/3-kwsrch-ntfs/ntfs-img-kw-1.dd", [
        ("r-alloc", 1342, 83, "file", "/$LogFile"), ("r-alloc", 5409, 347, "resident", "/file-r-1.dat"),
        ("r-unalloc", 1350, 92, "file", "/$LogFile"), ("r-unalloc", 1915, 156, "file", "/$LogFile"),
        ("r-unalloc", 5423, 380, "deleted", "/file-r-2.dat"), ("r-fads", 1391, 43, "file", "/$LogFile"),
        ("r-fads", 5414, 331, "resident", "/file-r-3.dat"), ("r-dads", 1528, 258, "file", "/$LogFile"),
        ("r-dads", 5415, 346, "resident", "/dir-r-4"), ("n-alloc", 8050, 161, "file", "/file-n-1.dat"),
        ("n-unalloc", 8053, 86, "unallocated", None), ("n-frag", 8058, 509, "file", "/file-n-3.dat"),
        ("n-slack", 8062, 485, "slack", "/file-n-4.dat"), ("n-fads", 8067, 370, "file", "/file-n-5.dat"),
        ("n-dads", 8068, 314, "file", "/dir-n-6")]),
    "ext": ("x-4-kwsrch-ext3/4-kwsrch-ext3/ext3-img-kw-1.dd", [
        ("first", 330, 100, "fs", "/"), ("first", 392, 100, "fs", None), ("first", 432, 100, "fs", None),
        ("first", 2416, 181, "file", "/file1"), ("second", 2419, 509, "file", "/file2"),
        ("third", 2420, 80, "unallocated", None), ("slacker", 2417, 179, "slack", "/file1")]),
}


@pytest.mark.parametrize("name", sorted(DFTT_KEYS))
def test_dftt_keyword_images(name):
    rel, key = DFTT_KEYS[name]
    p = os.path.join(DFTT, rel)
    if not DFTT or not os.path.isfile(p):
        pytest.skip("DFTT keyword images not available")
    from analyser.features.rawsearch import search_image
    img = open_image(p)
    terms = sorted({t for t, *_ in key})
    res = search_image(img, {"terms": [{"term": t, "case_sensitive": True, "encodings": ["latin1"]} for t in terms],
                             "scope": {"mode": "physical"}, "options": {"workers": 0, "fragments": True}})
    got = {(h["term"], h["media_offset"] // 512, h["media_offset"] % 512): h for h in res["hits"]}
    for t, s, o, loc, owner in key:
        h = got.get((t, s, o))
        assert h is not None, (t, s, o, sorted(got))
        assert h["location"] == loc, (t, s, o, h["location"], h["label"])
        assert h["owner_path"] == owner, (t, s, o, h["owner_path"])
