"""Mobile plumbing: per-item context for the mobile decoders (logical path, sidecars, passwords, selected apps), the
file-level decoder hook, SQLite -wal / -journal sidecars (analyser/extract/sqlite_sidecars.py), selective decoding
(ingest option mobile_apps) and the transcribe / translate ingest options. Synthetic data only."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import struct
import zipfile

import pytest

from analyser.core.case import Case
from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract import sqlite_sidecars as sc
from analyser.extract.parsers import art
from analyser.extract.parsers import mobile
from analyser.ingest.options import decoders_limited_text, normalise_options


# ---------------------------------------------------------------- fixtures: synthetic WAL / journal databases
def _wal_db(d, name="msgstore.db"):
    """WAL-mode database copied while the app still has it open: 3 rows checkpointed into the main file, then (only
    in the WAL) one insert, one insert later deleted, one update. Returns (db path, wal path)."""
    os.makedirs(d, exist_ok=True)
    live = os.path.join(d, "live-" + name)
    c = sqlite3.connect(live)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE messages(_id INTEGER PRIMARY KEY, key_remote_jid TEXT, data TEXT, timestamp INTEGER)")
    c.executemany("INSERT INTO messages(key_remote_jid, data, timestamp) VALUES (?,?,?)",
                  [("919800000001@s.whatsapp.net", f"checkpointed {i}", 1700000000000 + i) for i in range(3)])
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.execute("INSERT INTO messages(key_remote_jid, data, timestamp) VALUES ('x', 'only in the wal', 1)")
    c.commit()
    c.execute("INSERT INTO messages(key_remote_jid, data, timestamp) VALUES ('x', 'deleted later', 2)")
    c.commit()
    c.execute("DELETE FROM messages WHERE data='deleted later'")
    c.commit()
    c.execute("UPDATE messages SET data='edited text' WHERE data='checkpointed 1'")
    c.commit()
    db, wal = os.path.join(d, name), os.path.join(d, name + "-wal")
    shutil.copy(live, db)
    shutil.copy(live + "-wal", wal)
    c.close()
    for x in (live, live + "-wal", live + "-shm"):
        if os.path.exists(x):
            os.remove(x)
    return db, wal


def _an(db_bytes: bytes, name="msgstore.db", sidecars=None, **kw):
    op = lambda: io.BytesIO(db_bytes)  # noqa: E731
    ti = sniff(db_bytes[:65536], name, op)
    return analyse(op, name, len(db_bytes), ti, AnalyseOptions(ocr=False, sidecars=sidecars, **kw))


def _rec(a):
    return [x for x in a.artifacts if x["type"] == sc.RECOVERED_TYPE]


def _bodies(a):
    return sorted(x["data"]["values"].get("data") for x in _rec(a))


# ---------------------------------------------------------------- options
def test_options_normalised():
    o = normalise_options({})
    assert o["mobile_apps"] is None and o["transcribe"] is False and o["translate"] is False
    o = normalise_options({"mobile_apps": ["b", "a", "a", " "], "transcribe": 1, "translate": "yes"})
    assert o["mobile_apps"] == ["a", "b"] and o["transcribe"] is True and o["translate"] is True
    assert normalise_options({"mobile_apps": "whatsapp; signal"})["mobile_apps"] == ["signal", "whatsapp"]
    assert normalise_options({"mobile_apps": []})["mobile_apps"] == []
    assert decoders_limited_text({"mobile_apps": ["whatsapp"]}) == "Decoders limited to: whatsapp"
    assert decoders_limited_text({}) is None and decoders_limited_text({"mobile_apps": None}) is None
    assert "none" in decoders_limited_text({"mobile_apps": []})


# ---------------------------------------------------------------- WAL
def test_wal_applied_and_superseded_frames_mined(tmp_path):
    db, wal = _wal_db(tmp_path / "w")
    data, wd = open(db, "rb").read(), open(wal, "rb").read()
    base = _an(data)
    assert base.meta["tables"] == {"messages": 3} and not _rec(base) and "sqlite_sidecars" not in base.meta
    assert "only in the wal" not in base.text

    a = _an(data, sidecars={"-wal": lambda: io.BytesIO(wd)})
    assert a.status is None
    assert a.meta["tables"] == {"messages": 4}                  # committed WAL content is part of the live database
    assert "only in the wal" in a.text and "edited text" in a.text and "deleted later" not in a.text
    info = a.meta["sqlite_sidecars"]["wal"]
    assert info["applied"] is True and info["frames"] == 4 and info["committed_frames"] == 4
    assert info["sha256"] and info["size"] == len(wd)
    # the deleted row and the pre-update version are recovered - marked, never mixed into the live rows / text
    assert _bodies(a) == ["checkpointed 1", "deleted later"]
    for r in _rec(a):
        d = r["data"]
        assert d["recovered"] == "wal" and d["wal_frame_state"] == "superseded" and d["table"] == "messages"
        assert "NOT part of the database" in d["note"] and r["locator"].startswith("sqlite-sidecar:wal:")
        assert r["category"] == "Database"
    assert a.meta["sqlite_sidecars"]["recovered"] == {"wal": 2}
    # deterministic
    b = _an(data, sidecars={"-wal": lambda: io.BytesIO(wd)})
    assert json.dumps(a.artifacts, sort_keys=True, default=str) == json.dumps(b.artifacts, sort_keys=True, default=str)
    assert a.text == b.text


def _rewrite_wal(wd: bytes, mutate) -> bytes:
    """Re-chain the WAL checksums after ``mutate(frames)`` changed frame headers (synthetic uncommitted tail)."""
    magic, _v, ps, _ck, s1, s2, c1, c2 = struct.unpack(">8I", wd[:32])
    big = magic == 0x377F0683
    frames = []
    off = 32
    while off + 24 + ps <= len(wd):
        frames.append([list(struct.unpack(">6I", wd[off:off + 24])), wd[off + 24:off + 24 + ps]])
        off += 24 + ps
    mutate(frames)
    out = bytearray(wd[:32])
    a, b = c1, c2
    for hdr, page in frames:
        h8 = struct.pack(">2I", hdr[0], hdr[1])
        a, b = sc._cksum(h8, a, b, big)
        a, b = sc._cksum(page, a, b, big)
        out += h8 + struct.pack(">4I", s1, s2, a, b) + page
    return bytes(out)


def test_wal_uncommitted_tail_not_applied_but_mined(tmp_path):
    db, wal = _wal_db(tmp_path / "w")
    data, wd = open(db, "rb").read(), open(wal, "rb").read()

    def drop_last_commit(frames):
        frames[-1][0][1] = 0           # the last transaction never committed

    wd2 = _rewrite_wal(wd, drop_last_commit)
    assert sc.parse_wal(wd2)["frame_states"].get("uncommitted") == 1
    a = _an(data, sidecars={"-wal": lambda: io.BytesIO(wd2)})
    assert a.meta["sqlite_sidecars"]["wal"]["applied"] is True
    assert "edited text" not in a.text and "checkpointed 1" in a.text      # the uncommitted update is not live
    states = {r["data"]["values"]["data"]: r["data"]["wal_frame_state"] for r in _rec(a)}
    assert states.get("edited text") == "uncommitted"


def test_wal_previous_generation_frames(tmp_path):
    d = tmp_path / "g"
    d.mkdir()
    live = str(d / "live.db")
    c = sqlite3.connect(live)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    c.commit()
    for i in range(30):
        c.execute("INSERT INTO t(v) VALUES (?)", (f"gen1 row {i} " + "x" * 200,))
        c.commit()
    c.execute("DELETE FROM t WHERE id > 1")
    c.commit()
    c.execute("PRAGMA wal_checkpoint(PASSIVE)")     # WAL is reset on the next write; old frames stay behind it
    c.execute("INSERT INTO t(v) VALUES ('gen2 row')")
    c.commit()
    data, wd = open(live, "rb").read(), open(live + "-wal", "rb").read()
    c.close()
    w = sc.parse_wal(wd)
    assert w["frame_states"].get("old_generation", 0) > 0
    a = _an(data, "t.db", sidecars={"-wal": lambda: io.BytesIO(wd)})
    vals = {r["data"]["values"]["v"][:12]: r["data"].get("wal_frame_state", r["data"]["recovered"]) for r in _rec(a)}
    assert "gen2 row" in a.text
    assert any(s == "old_generation" for s in vals.values())


def test_wal_not_in_wal_mode_is_not_applied(tmp_path):
    db, wal = _wal_db(tmp_path / "w")
    data = bytearray(open(db, "rb").read())
    data[18] = data[19] = 1          # header says rollback-journal mode: SQLite ignores a -wal file
    wd = open(wal, "rb").read()
    a = _an(bytes(data), sidecars={"-wal": lambda: io.BytesIO(wd)})
    info = a.meta["sqlite_sidecars"]["wal"]
    assert not info.get("applied") and "not in WAL mode" in info["status"]
    assert a.meta["tables"] == {"messages": 3}
    assert "only in the wal" in _bodies(a)            # every frame is mined (none of it is live)


def test_garbage_sidecar_is_harmless(tmp_path):
    db, _ = _wal_db(tmp_path / "w")
    data = open(db, "rb").read()
    a = _an(data, sidecars={"-wal": lambda: io.BytesIO(b"not a wal" * 10),
                            "-journal": lambda: io.BytesIO(b"\x01" * 600)})
    assert a.status is None and a.meta["tables"] == {"messages": 3}
    assert "not a valid" in a.meta["sqlite_sidecars"]["wal"]["status"]
    assert a.meta["sqlite_sidecars"]["journal"]["status"] == "not a rollback journal"


# ---------------------------------------------------------------- journal
def test_persisted_journal_mined(tmp_path):
    p = str(tmp_path / "mmssms.db")
    c = sqlite3.connect(p, isolation_level=None)
    c.execute("PRAGMA journal_mode=PERSIST")
    c.execute("CREATE TABLE sms(_id INTEGER PRIMARY KEY, address TEXT, body TEXT)")
    c.execute("BEGIN")
    c.executemany("INSERT INTO sms(address, body) VALUES (?,?)", [("+919800000000", f"hello {i}") for i in range(5)])
    c.execute("COMMIT")
    c.execute("BEGIN")
    c.execute("DELETE FROM sms WHERE body='hello 3'")
    c.execute("COMMIT")
    c.close()
    data, jd = open(p, "rb").read(), open(p + "-journal", "rb").read()
    a = _an(data, "mmssms.db", sidecars={"-journal": lambda: io.BytesIO(jd)})
    j = a.meta["sqlite_sidecars"]["journal"]
    assert j["applied"] is False and j["pages"] >= 1
    rec = _rec(a)
    assert [r["data"]["values"]["body"] for r in rec] == ["hello 3"]
    assert rec[0]["data"]["recovered"] == "journal" and rec[0]["data"]["table"] == "sms"
    assert "hello 3" not in a.text


# ---------------------------------------------------------------- decoder context + file hook
@pytest.fixture()
def probe_decoders():
    """Temporary decoders registered in the mobile registry that record the Ctx they receive."""
    seen: dict = {"sqlite": [], "file": []}
    mobile.load_all()

    def m_sql(tables, conn, ctx):
        return "probe_tbl" in tables

    def p_sql(conn, tables, limit, ctx):
        seen["sqlite"].append(ctx)
        side = ctx.sidecars("-wal") if ctx.sidecars else None
        n = conn.execute("SELECT count(*) FROM probe_tbl").fetchone()[0]
        return ([art("chat.message", None, f"probe {n}", {"app": "probe_sql", "platform": "android",
                                                           "wal": bool(side)}, "mobile:android:probe_sql:1")],
                [], {"app": "probe_sql", "messages": n})

    def m_file(head, ctx):
        return head.startswith(b"PROBEFILE")

    def p_file(opener, size, limit, ctx):
        seen["file"].append(ctx)
        with opener() as f:
            body = f.read().decode()
        return ([art("contact", None, body.split()[1], {"app": "probe_file", "platform": "ios"},
                     "mobile:ios:probe_file:1")], [], {"app": "probe_file", "text": "decoded: " + body})

    mobile._SQLITE.insert(0, ("probe_sql", "android", m_sql, p_sql))
    mobile._FILE.insert(0, ("probe_file", "ios", m_file, p_file))
    try:
        yield seen
    finally:
        mobile._SQLITE[:] = [x for x in mobile._SQLITE if x[0] != "probe_sql"]
        mobile._FILE[:] = [x for x in mobile._FILE if x[0] != "probe_file"]


def test_file_hook_and_context_direct(probe_decoders):
    body = b"PROBEFILE Ravi +919800000000"
    op = lambda: io.BytesIO(body)  # noqa: E731
    ti = sniff(body, "contacts.bin", op)
    a = analyse(op, "contacts.bin", len(body), ti,
                AnalyseOptions(ocr=False, passwords=["pw1"], logical_path="/x.zip!/private/var/mobile/contacts.bin"))
    assert [x["title"] for x in a.artifacts if x["type"] == "contact"] == ["Ravi"]
    assert a.meta["parser"] == "probe_file" and a.meta["mobile"]["decoder"] == "mobile:ios:probe_file"
    assert "decoded: PROBEFILE" in a.text and "+919800000000" in a.text      # generic text kept + decoder text
    ctx = probe_decoders["file"][-1]
    assert ctx.path == "/x.zip!/private/var/mobile/contacts.bin" and ctx.passwords == ["pw1"] and ctx.apps is None
    # selective decoding: not selected -> not decoded, generic extraction unchanged
    probe_decoders["file"].clear()
    b = analyse(op, "contacts.bin", len(body), ti, AnalyseOptions(ocr=False, mobile_apps=["whatsapp"]))
    assert not probe_decoders["file"] and not [x for x in b.artifacts if x["type"] == "contact"]
    assert b.text.strip() == body.decode()


def test_plain_files_unchanged_without_file_decoders():
    body = b"just some text, nothing mobile"
    op = lambda: io.BytesIO(body)  # noqa: E731
    ti = sniff(body, "a.txt", op)
    a = analyse(op, "a.txt", len(body), ti, AnalyseOptions(ocr=False))
    b = analyse(op, "a.txt", len(body), ti, AnalyseOptions(ocr=False, logical_path="/a.txt", mobile_apps=[]))
    assert a.text == b.text and a.artifacts == b.artifacts and a.meta == b.meta


# ---------------------------------------------------------------- end to end (ingest)
def _probe_db(path, with_wal: bool):
    live = str(path) + ".live"
    c = sqlite3.connect(live)
    if with_wal:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE probe_tbl(id INTEGER PRIMARY KEY, v TEXT)")
    c.execute("INSERT INTO probe_tbl(v) VALUES ('a')")
    c.commit()
    if with_wal:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("INSERT INTO probe_tbl(v) VALUES ('wal row')")
        c.commit()
        c.execute("DELETE FROM probe_tbl WHERE v='a'")
        c.commit()
        shutil.copy(live + "-wal", str(path) + "-wal")
    shutil.copy(live, str(path))
    c.close()
    for x in (live, live + "-wal", live + "-shm"):
        if os.path.exists(x):
            os.remove(x)


def _ingest(tmp_path, src, options):
    from analyser.ingest import add_evidence, run_job
    case = Case.create(str(tmp_path / "ws"), "mobile plumbing")
    cp = case.path
    ev, job = add_evidence(case, str(src), "Phone", "R. Kumar", {"workers": 0, **options}, "tester")
    case.close()
    run_job(cp, job)
    return Case(cp)


def test_ingest_folder_and_zip_sidecars(tmp_path, probe_decoders):
    src = tmp_path / "phone"
    dbdir = src / "data" / "data" / "com.example.chat" / "databases"
    dbdir.mkdir(parents=True)
    _probe_db(dbdir / "chat.db", True)
    zdir = tmp_path / "z"
    zdir.mkdir()
    _probe_db(zdir / "chat.db", True)
    with zipfile.ZipFile(src / "extraction.zip", "w") as z:
        z.write(zdir / "chat.db", "data/data/com.example.chat/databases/chat.db")
        z.write(zdir / "chat.db-wal", "data/data/com.example.chat/databases/chat.db-wal")
    (src / "notes.bin").write_bytes(b"PROBEFILE Asha")
    case = _ingest(tmp_path, src, {"passwords": ["1234"]})
    try:
        con = case.db
        rows = con.execute("SELECT id, vpath, meta FROM items WHERE name='chat.db' ORDER BY vpath").fetchall()
        assert len(rows) == 2
        for iid, vpath, meta in rows:
            m = json.loads(meta)
            assert m["sqlite_sidecars"]["wal"]["applied"] is True, vpath
            assert m["sqlite_sidecars"]["wal"]["name"] == "chat.db-wal"
            assert m["tables"] == {"probe_tbl": 1}
            recs = con.execute("SELECT data FROM artifacts WHERE item_id=? AND type=?",
                               (iid, sc.RECOVERED_TYPE)).fetchall()
            assert [json.loads(r[0])["values"]["v"] for r in recs] == ["a"]
            assert json.loads(recs[0][0])["recovered"] == "wal"
        ctxs = {c.path: c for c in probe_decoders["sqlite"]}
        assert set(ctxs) == {"/data/data/com.example.chat/databases/chat.db",
                             "/extraction.zip!/data/data/com.example.chat/databases/chat.db"}
        for c in ctxs.values():
            assert c.passwords == ["1234"] and c.sidecars("-wal") is not None and c.sidecars("-journal") is None
        assert [c.path for c in probe_decoders["file"]] == ["/notes.bin"]
        # temporary sidecar copies are cleaned up
        tmpd = os.path.join(case.path, "tmp")
        left = [f for _, _, fs in os.walk(tmpd) for f in fs if f.startswith("sc-")] if os.path.isdir(tmpd) else []
        assert not left
    finally:
        case.close()


def test_ingest_selective_decoding_audited_and_reported(tmp_path, probe_decoders):
    src = tmp_path / "phone"
    src.mkdir()
    _probe_db(src / "chat.db", False)
    case = _ingest(tmp_path, src, {"mobile_apps": ["whatsapp"]})
    try:
        con = case.db
        assert not probe_decoders["sqlite"]
        n = con.execute("SELECT COUNT(*) FROM artifacts WHERE type='chat.message'").fetchone()[0]
        assert n == 0
        au = con.execute("SELECT detail FROM audit WHERE action='ingest.mobile_decoders_limited'").fetchall()
        assert au and json.loads(au[0][0])["text"] == "Decoders limited to: whatsapp"
        from analyser.features import exceptions as ex
        data = ex.dataset(case)
        assert data["summary"]["decoder_limits"][0]["text"] == "Decoders limited to: whatsapp"
        blocks = ex.summary_blocks(data, full_list=False, list_cap=10)
        assert any("Decoders limited to: whatsapp" in (b.get("text") or "") for b in blocks)
    finally:
        case.close()


def test_link_jobs_deterministic(tmp_path):
    def job(vp, **t):
        return {"task": {"name": vp.rsplit("/", 1)[-1], **t}, "meta": {"vpath": vp}}
    a = job("ev1:/d/x.db", path="/src/x.db")
    w = job("ev1:/d/x.db-wal", path="/src/x.db-wal")
    j = job("ev1:/d/x.db-journal", data=b"jj")
    other = job("ev1:/e/x.db-wal", path="/src/e")          # different folder: not a sibling of d/x.db
    for order in ([a, w, j, other], [other, j, w, a]):
        a["task"].pop("sidecars", None)
        assert sc.link_jobs(order, str(tmp_path)) == 2
        assert a["task"]["sidecars"] == {"-wal": {"name": "x.db-wal", "vpath": "ev1:/d/x.db-wal", "path": "/src/x.db-wal"},
                                         "-journal": {"name": "x.db-journal", "vpath": "ev1:/d/x.db-journal",
                                                      "data": b"jj"}}
    # temporary member files are linked/copied so they survive their own job's clean-up
    tf = tmp_path / "member.bin"
    tf.write_bytes(b"wal bytes")
    b = job("ev1:/z.zip!/y.db", data=b"db")
    bw = job("ev1:/z.zip!/y.db-wal", path=str(tf))
    bw["meta"]["tmp"] = str(tf)
    sc.link_jobs([b, bw], str(tmp_path / "t"))
    p = b["task"]["sidecars"]["-wal"]["path"]
    os.remove(tf)
    assert open(p, "rb").read() == b"wal bytes"
    sc.cleanup_job(b)
    assert not os.path.exists(p)


# ---------------------------------------------------------------- API
def test_api_decoders_and_defaults(tmp_path):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    with TestClient(create_app(str(tmp_path / "ws"))) as c:
        r = c.get("/api/process/mobile-decoders")
        assert r.status_code == 200
        names = [d["name"] for d in r.json()["decoders"]]
        assert names == sorted(set(names), key=names.index)       # one entry per app
        assert {d["name"] for d in mobile.decoders()} == set(names)
        d = c.get("/api/process/defaults").json()["options"]
        assert d["transcribe"] is False and d["translate"] is False and d["mobile_apps"] is None


def test_processing_report_shows_decoder_limit(tmp_path):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    from analyser.ingest import add_evidence, run_job
    src = tmp_path / "phone"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    ws = tmp_path / "ws"
    with TestClient(create_app(str(ws))) as c:
        case = Case.create(c.app.state.ca.workspace, "Limit Case")
        cp = case.path
        _ev, job = add_evidence(case, str(src), "Phone A", None, {"workers": 0, "mobile_apps": ["signal", "whatsapp"]},
                                "tester")
        case.close()
        run_job(cp, job)
        r = c.post("/api/cases/Limit-Case/process/report")
        assert r.status_code == 200, r.text
        html = open(r.json()["path"], encoding="utf-8").read()
        assert "Phone A: Decoders limited to: signal, whatsapp" in html
