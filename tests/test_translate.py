"""Offline machine translation (analyser/extract/translate.py, analyser/features/translations.py).

Most tests use a deterministic fake model (dictionary lookup) so segmentation, alignment, storage, search, disclaimers
and the licence guard are tested without model files. `test_real_model_*` use a real Argos Translate package when one
is available locally (env CA_MT_TEST_CACHE or ~/.cache/case-analyser/mt-test, file translate-hi_en-1_1.argosmodel)
and are skipped otherwise - nothing is downloaded by the test suite."""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.api.search import run_search
from analyser.core.case import Case
from analyser.extract import translate as T
from analyser.features import translations as TR

T0 = 1_700_000_000
HI_DOC = "मैं कल दिल्ली जाऊँगा। पैसे तैयार रखना!\nOk see you at the bank.\nkal subah 10 baje paise lekar aana bhai"
FAKE = {
    "मैं कल दिल्ली जाऊँगा।": "I will go to Delhi tomorrow.",
    "पैसे तैयार रखना!": "Keep the money ready!",
    "कल सुबह 10 बजे पैसे लेकर आना भाई": "Brother, bring the money at 10 tomorrow morning",
    "माल कहाँ है?": "Where is the consignment?",
}


class _FakeLM:
    def __init__(self, mid):
        self.id = mid
        self.entry = T.CATALOG[mid]

    def info(self):
        return {"id": self.id, "name": self.entry["name"], "version": self.entry["version"], "sha256": "f" * 64,
                "licence": self.entry["licence"], "from": self.entry["from"], "to": self.entry["to"]}


@pytest.fixture()
def fake_engine(monkeypatch, tmp_path):
    md = tmp_path / "models"
    (md / "argos-hi-en-1.1").mkdir(parents=True)
    (md / "argos-hi-en-1.1" / "install.json").write_text(json.dumps({"id": "argos-hi-en-1.1", "sha256": "f" * 64,
                                                                      "files": {}}))
    monkeypatch.setenv("ANALYSER_TRANSLATE_MODELS", str(md))
    monkeypatch.setattr(T, "engine_info", lambda: {"name": "ctranslate2", "version": "test", "sentencepiece": "test"})
    monkeypatch.setattr(T, "load_model", lambda mid, threads=None, verify=True: _FakeLM(mid))
    monkeypatch.setattr(T, "translate_sentences", lambda lm, xs, beam_size=4: [FAKE.get(x, f"EN<{x}>") for x in xs])
    return md


# ------------------------------------------------------------------ segmentation / language / transliteration
def test_segmentation_offsets_and_languages():
    spans = T.segment(HI_DOC)
    segs = [HI_DOC[s:e] for s, e in spans]
    assert segs == ["मैं कल दिल्ली जाऊँगा।", "पैसे तैयार रखना!", "Ok see you at the bank.",
                    "kal subah 10 baje paise lekar aana bhai"]
    assert [T.segment_lang(s) for s in segs] == ["hi", "hi", "en", "hi-Latn"]
    assert T.segment_lang("আমি কাল যাব") == "bn" and T.segment_lang("میں کل جاؤں گا") == "ur"
    assert T.segment_lang("நான் நாளை வருவேன்") == "ta" and T.segment_lang("मी उद्या येईन आणि पैसे देईन") == "mr"
    long = "word " * 300
    assert all(e - s <= T.MAX_SEGMENT_CHARS for s, e in T.segment(long))


def test_hinglish_transliteration():
    assert T.transliterate_hinglish("kal subah 10 baje paise lekar aana bhai") == "कल सुबह 10 बजे पैसे लेकर आना भाई"
    assert T.latin_to_deva_word("kitna") == "कितना" and T.latin_to_deva_word("pakka") == "पक्का"
    assert T.latin_to_deva_word("dost") == "दोस्त" and T.latin_to_deva_word("hindi") == "हिंदी"
    # common English words stay Latin inside a Hinglish sentence
    assert "bank" in T.transliterate_hinglish("paise bank mein hai")


# ------------------------------------------------------------------ alignment
def test_translate_text_alignment(fake_engine):
    tr = T.translate_text(HI_DOC, "en")
    assert tr.status == "ok" and tr.source_langs == ["en", "hi", "hi-Latn"]
    assert [s.status for s in tr.segments] == ["ok", "ok", "copied", "ok"]
    for sg in tr.segments:                       # source and translation offsets point at the aligned pair
        assert tr.text[sg.ts:sg.te] == sg.t
        assert HI_DOC[sg.s:sg.e]
    assert tr.segments[0].t == "I will go to Delhi tomorrow." and tr.segments[2].t == "Ok see you at the bank."
    assert tr.segments[3].via == "कल सुबह 10 बजे पैसे लेकर आना भाई"     # romanised Hindi -> Devanagari -> model
    assert tr.text.split("\n")[0] == "I will go to Delhi tomorrow. Keep the money ready!"
    assert tr.models and tr.models[0]["id"] == "argos-hi-en-1.1"


def test_no_model_marks_segments(fake_engine):
    tr = T.translate_text("আমি কাল যাব। মৈং কল জাউংগা", "en")
    assert tr.status == "none" and "bn" in tr.untranslated_langs
    assert "[untranslated: Bengali]" in tr.text


# ------------------------------------------------------------------ licence guard
def test_licence_guard_refuses_unlisted_and_noncommercial(tmp_path, monkeypatch):
    for bad in ("facebook-nllb-200-distilled-600M", "m2m100_418M", "seamless-m4t", "some-random-model"):
        with pytest.raises(T.LicenceRefused):
            T.check_allowed(bad)
        with pytest.raises(T.LicenceRefused):
            T.load_model(bad)
    monkeypatch.setitem(T.CATALOG, "x-nc", dict(T.CATALOG["argos-hi-en-1.1"], licence="CC-BY-NC-4.0"))
    with pytest.raises(T.LicenceRefused):
        T.check_allowed("x-nc")
    assert T.check_allowed("argos-hi-en-1.1")["licence"] in T.ALLOWED_LICENCES


def _fake_package(meta_name="translate-hi_en", evil=False) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("translate-hi_en-1_1/metadata.json", json.dumps({"package_name": meta_name, "from_code": "hi"}))
        z.writestr("translate-hi_en-1_1/sentencepiece.model", b"spm")
        z.writestr("translate-hi_en-1_1/model/model.bin", b"bin")
        if evil:
            z.writestr("../../evil.txt", b"x")
    return b.getvalue()


def test_install_pinned_hash_and_tamper_detection(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_TRANSLATE_MODELS", str(tmp_path / "m"))
    pkg = tmp_path / "p.argosmodel"
    pkg.write_bytes(_fake_package())
    sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
    monkeypatch.setitem(T.CATALOG, "argos-hi-en-1.1", dict(T.CATALOG["argos-hi-en-1.1"], sha256="0" * 64))
    with pytest.raises(T.TranslateError):                     # hash differs from the pin
        T.install_package("argos-hi-en-1.1", str(pkg))
    monkeypatch.setitem(T.CATALOG, "argos-hi-en-1.1", dict(T.CATALOG["argos-hi-en-1.1"], sha256=sha))
    rec = T.install_package("argos-hi-en-1.1", str(pkg), actor="QA")
    d = tmp_path / "m" / "argos-hi-en-1.1"
    assert rec["sha256"] == sha and (d / "model" / "model.bin").is_file() and (d / "ATTRIBUTION.txt").is_file()
    assert "not a certified translation" in (d / "ATTRIBUTION.txt").read_text(encoding="utf-8")
    assert T.model_for("hi") == "argos-hi-en-1.1" and T.model_for("hi-Latn") == "argos-hi-en-1.1"
    (d / "model" / "model.bin").write_bytes(b"tampered")
    with pytest.raises(T.LicenceRefused):
        T.load_model("argos-hi-en-1.1")
    # path traversal and non-commercial package names inside an allow-listed id are refused
    for data in (_fake_package(evil=True), _fake_package(meta_name="nllb-200")):
        pkg.write_bytes(data)
        monkeypatch.setitem(T.CATALOG, "argos-hi-en-1.1",
                            dict(T.CATALOG["argos-hi-en-1.1"], sha256=hashlib.sha256(data).hexdigest()))
        with pytest.raises(T.TranslateError):
            T.install_package("argos-hi-en-1.1", str(pkg))


# ------------------------------------------------------------------ case: storage, fts, API, disclaimers
@pytest.fixture()
def env(tmp_path, fake_engine):
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    case = Case.create(ws, "MT Case", "", "QA")
    db = case.db
    cust = case.custodian_id("Ravi")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) "
               "VALUES (1, 'Phone', '/x', ?, ?, 'done')", (cust, T0))
    docs = {1: ("note_hi.txt", HI_DOC, "hi", "Text"), 2: ("memo_en.txt", "Quarterly invoice memo.", "en", "Text"),
            3: ("chat.txt", "WhatsApp chat", "hi", "Chat")}
    for i, (name, text, lang, cat) in docs.items():
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, is_dir, category, size, mtime, "
                   "status, text_len, meta, lang, sha256) VALUES (?,?,?,?,?,?,0,?,?,?,'ok',?,'{}',?,?)",
                   (i, 1, cust, f"ev1:/{name}", name, "txt", cat, len(text), T0 + i, len(text), lang, "a" * 64))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (i, name, text))
    for aid, (sender, text) in enumerate([("Amit", "माल कहाँ है?"), ("Ravi", "kal subah 10 baje paise lekar aana bhai"),
                                          ("Amit", "OK done")], start=10):
        data = {"chat": "Amit", "sender": sender, "text": text, "app": "WhatsApp"}
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?,3,'chat.message','Chat',?,?,?,?)", (aid, T0 + aid, text[:40], json.dumps(data), f"line={aid}"))
        db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, text[:40], text))
    db.commit()
    path = case.path
    cid = os.path.basename(path).removesuffix(".case")
    case.close()
    return {"ws": ws, "cid": cid, "path": path}


def _wait(client, c, jid):
    for _ in range(200):
        j = client.get(f"/api/cases/{c}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_api_translate_items_search_and_disclaimers(env):
    with TestClient(create_app(env["ws"])) as client:
        c, h = env["cid"], {"X-Examiner": "QA"}
        cap = client.get("/api/translations/capabilities").json()
        assert cap["disclaimer"] == T.DISCLAIMER and cap["available"]
        assert all(m["licence"] in T.ALLOWED_LICENCES for m in cap["models"])
        r = client.post(f"/api/cases/{c}/translations/run", json={"item_ids": [1, 2, 3]}, headers=h).json()
        assert "not a certified translation" in r["disclaimer"]
        j = _wait(client, c, r["job_id"])
        assert j["status"] == "done", j
        res = j["result"] if isinstance(j["result"], dict) else json.loads(j["result"])
        # item 1 (content) + 3 chat messages (one English-only message has nothing to translate)
        assert res["translated"] == 3 and res["no_foreign_text"] == 2

        t = client.get(f"/api/cases/{c}/items/1/translation").json()
        tr = t["translation"]
        assert tr["disclaimer"] == T.DISCLAIMER and tr["derived"] and not tr["stale"]
        assert tr["models"][0]["id"] == "argos-hi-en-1.1" and tr["created_by"] == "QA"
        assert tr["source_lang"] == "hi" and set(tr["source_langs"]) == {"hi", "en", "hi-Latn"}
        for sg in tr["segments"]:
            assert tr["source"][sg["s"]:sg["e"]] and tr["text"][sg["ts"]:sg["te"]] == sg["t"]

        # English search finds the Hindi note through its translation; original index content unchanged
        hits = run_search(_db(env), {"q": "Delhi", "facets": False})
        assert [it["id"] for it in hits["items"]] == [1]
        assert _db(env).execute("SELECT content FROM fts_items WHERE rowid=1").fetchone()[0] == HI_DOC
        m = client.post(f"/api/cases/{c}/translations/matches", json={"q": "Delhi", "item_ids": [1, 2]}).json()
        assert list(m["items"]) == ["1"] and m["matched_in"] == "translation" and "<mark>" in m["items"]["1"]
        # chat messages: per-message translation, searchable in artifacts too
        msgs = client.get(f"/api/cases/{c}/items/3/translations/messages").json()["items"]
        assert msgs[0]["translation"]["text"] == "Where is the consignment?" and msgs[2]["translation"] is None
        assert msgs[1]["translation"]["segments"][0]["via"] == "कल सुबह 10 बजे पैसे लेकर आना भाई"
        assert [r[0] for r in _db(env).execute("SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH "
                                               "'consignment'")] == [10]
        assert run_search(_db(env), {"q": "consignment", "facets": False})["items"][0]["id"] == 3
        lst = client.get(f"/api/cases/{c}/translations", params={"q": "money"}).json()
        assert lst["total"] == 2 and lst["disclaimer"] == T.DISCLAIMER

        # export and report blocks carry the disclaimer
        txt = client.get(f"/api/cases/{c}/translations/{tr['id']}/export").text
        assert txt.startswith("*** Machine translation — not a certified translation") and "Delhi" in txt
        blocks = TR.report_blocks(_db(env), 1)
        assert "not a certified translation" in blocks[0]["text"] and "not a certified" in blocks[1]["caption"]

        # re-run is idempotent (current translations skipped); force creates a new version, old one superseded
        j = _wait(client, c, client.post(f"/api/cases/{c}/translations/run", json={"item_ids": [1]}, headers=h)
                  .json()["job_id"])
        assert (j["result"] if isinstance(j["result"], dict) else json.loads(j["result"]))["skipped_current"] == 1
        _wait(client, c, client.post(f"/api/cases/{c}/translations/run", json={"item_ids": [1], "force": True},
                                     headers=h).json()["job_id"])
        db = _db(env)
        assert tuple(db.execute("SELECT COUNT(*), SUM(superseded) FROM translations WHERE item_id=1 AND artifact_id IS NULL"
                          ).fetchone()) == (2, 1)
        assert db.execute("SELECT COUNT(*) FROM fts_translations WHERE fts_translations MATCH 'Delhi'").fetchone()[0] == 1
        acts = [r[0] for r in db.execute("SELECT action FROM audit WHERE action LIKE 'translation.%'")]
        assert acts.count("translation.run") == 3 and "translation.request" in acts and "translation.export" in acts

        # stale after the item's text changes (re-process); re-sync keeps the translation searchable
        db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (1, 'note_hi.txt', 'changed', '')")
        db.commit()
        assert client.get(f"/api/cases/{c}/items/1/translation").json()["translation"]["stale"] is True
        assert run_search(db, {"q": "Delhi", "facets": False})["total"] == 0
        case = Case(env["path"])
        assert TR.sync_fts(case.db) >= 1
        case.db.commit()
        case.close()
        assert run_search(_db(env), {"q": "Delhi", "facets": False})["total"] == 1

        # conversation translation endpoint + bad requests
        conv = client.get(f"/api/cases/{c}/conversations").json()["items"][0]
        ct = client.get(f"/api/cases/{c}/conversations/{conv['key']}/translations").json()
        assert ct["translated"] == 2 and ct["disclaimer"] == T.DISCLAIMER
        assert client.post(f"/api/cases/{c}/translations/run", json={}).status_code == 400
        assert client.post(f"/api/cases/{c}/translations/run", json={"item_ids": [1], "target_lang": "fr"}
                           ).status_code == 400
        assert client.post("/api/translations/models/nllb-200/install").status_code == 403


def test_translate_search_results_and_conversation(env):
    with TestClient(create_app(env["ws"])) as client:
        c = env["cid"]
        conv = client.get(f"/api/cases/{c}/conversations").json()["items"][0]
        j = _wait(client, c, client.post(f"/api/cases/{c}/translations/run",
                                         json={"conversation_key": conv["key"], "threads": 1}).json()["job_id"])
        assert j["status"] == "done"
        j = _wait(client, c, client.post(f"/api/cases/{c}/translations/run",
                                         json={"search": {"q": "दिल्ली"}}).json()["job_id"])
        res = j["result"] if isinstance(j["result"], dict) else json.loads(j["result"])
        assert res["targets"] == 1 and res["translated"] == 1


def test_ingest_hook_option_translate(env):
    case = Case(env["path"])
    try:
        assert TR.on_ingest_finalise(case, "proc") is None          # option off by default: nothing done
        case.db.execute("UPDATE evidence SET options=? WHERE id=1", (json.dumps({"translate": True}),))
        r = TR.on_ingest_finalise(case, "proc")
        case.db.commit()
        assert r["translated"] == 3 and r["trigger"] == "ingest"
    finally:
        case.close()


def test_run_refused_without_engine(env, monkeypatch):
    monkeypatch.setattr(T, "engine_info", lambda: None)
    with TestClient(create_app(env["ws"])) as client:
        r = client.post(f"/api/cases/{env['cid']}/translations/run", json={"item_ids": [1]})
        assert r.status_code == 409 and "engine" in r.json()["detail"]


def _db(env):
    c = Case(env["path"])
    return c.db


# ------------------------------------------------------------------ real model (optional)
def _real_pkg():
    d = os.environ.get("CA_MT_TEST_CACHE") or os.path.expanduser("~/.cache/case-analyser/mt-test")
    p = os.path.join(d, "translate-hi_en-1_1.argosmodel")
    return p if os.path.isfile(p) else None


@pytest.mark.skipif(_real_pkg() is None or T.engine_info() is None, reason="no local Argos hi-en package / engine")
def test_real_model_hindi_to_english(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_TRANSLATE_MODELS", str(tmp_path / "m"))
    T._LOADED.clear()
    T.install_package("argos-hi-en-1.1", _real_pkg(), actor="QA")
    tr = T.translate_text("मैं कल दिल्ली जाऊँगा। पैसे तैयार रखना।", "en", threads=2)
    low = tr.text.lower()
    assert tr.status == "ok" and len(tr.segments) == 2
    assert "delhi" in low and ("tomorrow" in low or "yesterday" in low) and "money" in low
    tr2 = T.translate_text("kal subah paise lekar aana", "en", threads=2)
    assert tr2.segments[0].lang == "hi-Latn" and tr2.segments[0].via and tr2.text
