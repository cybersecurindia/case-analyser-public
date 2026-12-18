"""Offline AI assistant (analyser/extract/llm.py, analyser/features/assistant.py).

Most tests use a deterministic fake backend (no model, no llama-cpp) so retrieval, prompting, the sentence / citation
check, storage, audit and notes are tested without model files. `test_real_model_*` runs a real GGUF model when
llama-cpp-python and an installed model are available (env CA_LLM_TEST_MODELS = models dir) and is skipped otherwise.
All data is synthetic."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.extract import llm as L
from analyser.features import assistant as A
from analyser.features.conversations import make_key

T0 = 1_700_000_000
DOCS = {
    1: ("ledger.txt", "Cash ledger March: paid 45000 to Suresh Kumar for the Kanpur consignment on 12 March.", "Text"),
    2: ("ledger copy.txt", "Cash ledger March: paid 45000 to Suresh Kumar for the Kanpur consignment on 12 March.",
        "Text"),
    3: ("memo.txt", "Quarterly invoice memo about printer toner.", "Text"),
    4: ("hindi_note.txt", "सुरेश को कानपुर में पैसे देने हैं। माल गोदाम में है।", "Text"),
    5: ("chat.txt", "WhatsApp chat", "Chat"),
}
CHAT = [("+919800000001", "Bring the money to the Kanpur godown tomorrow"), ("Suresh", "OK, 45000 ready"),
        ("+919800000001", "Come at 10 am")]


class FakeBackend:
    """Answers from the sources it is given: one correct cited sentence, one invented cited sentence."""
    info = {"model_id": "qwen2.5-1.5b-instruct-q4_k_m", "model_name": "Fake model", "model_sha256": "e" * 64,
            "licence": "Apache-2.0", "engine": "fake 0", "threads": 1, "n_ctx": 8192, **L.DEFAULT_PARAMS}

    def __init__(self, script=None):
        self.script = script
        self.calls = []

    def chat(self, messages, max_tokens):
        self.calls.append(messages)
        user = messages[-1]["content"]
        if self.script:
            text = self.script(user)
        else:
            labs = re.findall(r"^\[(S\d+)\] item (\d+)", user, re.M)
            first = labs[0][0] if labs else "S1"
            text = (f"Suresh Kumar was paid 45000 for the Kanpur consignment [{first}]. "
                    f"He also received 99999 rupees in Mumbai [{first}].")
        return {"text": text, "prompt_tokens": len(user) // 4, "completion_tokens": len(text) // 4, "seconds": 0.5}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_LLM_MODELS", str(tmp_path / "llm"))
    fb = FakeBackend()
    L.set_backend_factory(lambda mid: fb)
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    case = Case.create(ws, "AI Case", "", "QA")
    db = case.db
    cust = case.custodian_id("Ravi")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) "
               "VALUES (1, 'Phone', '/x', ?, ?, 'done')", (cust, T0))
    for i, (name, text, cat) in DOCS.items():
        sha = hashlib.sha256(text.encode()).hexdigest() if i != 5 else "c" * 64
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, is_dir, category, size, mtime, "
                   "status, text_len, meta, lang, sha256, is_duplicate, dup_of) VALUES "
                   "(?,?,?,?,?,?,0,?,?,?,'ok',?,'{}','en',?,?,?)",
                   (i, 1, cust, f"ev1:/{name}", name, "txt", cat, len(text), T0 + i, len(text), sha,
                    1 if i == 2 else 0, 1 if i == 2 else None))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (i, name, text))
    for aid, (sender, text) in enumerate(CHAT, start=10):
        data = {"chat": "Suresh", "sender": sender, "text": text, "app": "WhatsApp"}
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?,5,'chat.message','Chat',?,?,?,?)", (aid, T0 + aid * 60, text[:40], json.dumps(data), f"l={aid}"))
        db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, text[:40], text))
        other = "Suresh" if sender != "Suresh" else "+919800000001"
        db.execute("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (5,?,?,?,?,?)",
                   (aid, "chat", sender, other, T0 + aid * 60))
    db.commit()
    path = case.path
    cid = os.path.basename(path).removesuffix(".case")
    case.close()
    yield {"ws": ws, "cid": cid, "path": path, "fake": fb}
    L.set_backend_factory(None)


def _wait(client, c, jid):
    for _ in range(400):
        j = client.get(f"/api/cases/{c}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------------ pure functions
def test_terms_english_and_hindi():
    assert A.terms("Who paid Suresh Kumar for the consignment?") == ["paid", "suresh", "kumar", "consignment"]
    t = A.terms("सुरेश को पैसे किसने दिए?")
    assert "सुरेश" in t and "पैसे" in t and "को" not in t
    assert A.is_hindi("सुरेश") and not A.is_hindi("Suresh")


def test_split_sentences_keeps_trailing_citations():
    s = A.split_sentences("He paid 45000. [S1] Then he left [S2].\n- Third point [S3]")
    assert s == ["He paid 45000. [S1]", "Then he left [S2].", "Third point [S3]"]
    labels, bare = A.citations_of("It happened [S1][S3] and [S2, S4].")
    assert labels == ["S1", "S3", "S2", "S4"] and "[" not in bare


def test_verify_flags_unsupported(env):
    con = Case(env["path"]).db
    src = [{"label": "S1", "item_id": 1, "artifact_ids": [], "text": DOCS[1][1]},
           {"label": "S2", "item_id": 5, "artifact_ids": [11], "text": "Suresh: OK, 45000 ready"}]
    ans = ("Suresh Kumar was paid 45000 for the Kanpur consignment [S1]. "
           "Suresh said \"45000 ready\" [S2]. "
           "Payment was made in Mumbai on 14 March [S1]. "
           "The ledger says \"paid in gold\" [S1]. "
           "This is a big gang [S7]. "
           "Nobody knows more. "
           "The sources do not answer this.")
    v = A.verify(con, ans, src)
    st = [(s["status"], s["problems"][:1]) for s in v["sentences"]]
    assert st[0][0] == "supported" and st[1][0] == "supported"
    assert st[2][0] == "unsupported" and "14" in st[2][1][0]                  # number not in source
    assert st[3][0] == "unsupported" and "quoted" in st[3][1][0]
    assert st[4][0] == "unsupported" and "not provided" in st[4][1][0]       # invented label
    assert st[5][0] == "unsupported" and st[5][1] == ["no source cited"]
    assert st[6][0] == "no_answer"
    assert v["sentences"][1]["citations"] == [{"label": "S2", "item_id": 5, "artifact_ids": [11]}]
    # a cited item that does not exist is flagged
    v2 = A.verify(con, "Suresh Kumar was paid [S1].", [{"label": "S1", "item_id": 999, "artifact_ids": [],
                                                       "text": "Suresh Kumar was paid"}])
    assert v2["sentences"][0]["status"] == "unsupported" and "no longer exists" in v2["sentences"][0]["problems"][0]


def test_verify_hindi_sentence(env):
    con = Case(env["path"]).db
    src = [{"label": "S1", "item_id": 4, "artifact_ids": [], "text": DOCS[4][1]}]
    v = A.verify(con, "सुरेश को कानपुर में पैसे देने हैं [S1]। माल दिल्ली भेजा गया [S1]।", src, "hi")
    assert [s["status"] for s in v["sentences"]][0] == "supported"
    assert v["sentences"][1]["status"] in ("unsupported", "weak")


def test_retrieve_collapses_duplicates_and_finds_chat(env):
    con = Case(env["path"]).db
    r = A.retrieve(con, "Who paid Suresh for the Kanpur consignment?")
    ids = [(s["item_id"], tuple(s["artifact_ids"])) for s in r["sources"]]
    assert (1, ()) in ids and (2, ()) not in ids                  # exact duplicate collapsed
    assert any(a for _i, a in ids)                                  # chat messages retrieved
    assert [s["label"] for s in r["sources"]] == [f"S{i + 1}" for i in range(len(r["sources"]))]
    assert all(len(s["text"]) <= A.PASSAGE_CHARS for s in r["sources"])
    r2 = A.retrieve(con, "सुरेश कानपुर")
    assert r2["sources"] and r2["sources"][0]["item_id"] == 4
    assert A.retrieve(con, "the of and")["sources"] == []


def test_best_window_prefers_dense_region():
    text = "x " * 2000 + "alpha beta gamma " + "y " * 2000
    s, e = A.best_window(text, ["alpha", "gamma"], 300)
    assert "alpha beta gamma" in text[s:e] and e - s <= 300


# ------------------------------------------------------------------ licence guard / install
def test_licence_guard(tmp_path, monkeypatch):
    for bad in ("qwen2.5-3b-instruct-q4_k_m", "llama-3.2-3b-instruct", "gemma-2-2b-it", "qwen-research-x", "unknown"):
        with pytest.raises(L.LicenceRefused):
            L.check_allowed(bad)
    for mid, e in L.CATALOG.items():
        assert L.check_allowed(mid)["licence"] in L.ALLOWED_LICENCES
        assert all(re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) and f["url"].startswith("https://huggingface.co/Qwen/")
                   and e["revision"] in f["url"] for f in e["files"])
    assert "3b" not in " ".join(L.CATALOG)          # the 3B model is under the Qwen research licence


def test_install_pinned_hash_and_tamper(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_LLM_MODELS", str(tmp_path / "llm"))
    good = tmp_path / "m.gguf"
    good.write_bytes(b"GGUF fake model bytes")
    sha = hashlib.sha256(good.read_bytes()).hexdigest()
    entry = dict(L.CATALOG["qwen2.5-0.5b-instruct-q4_k_m"])
    entry["files"] = [{"name": "m.gguf", "size": good.stat().st_size, "sha256": sha, "url": "https://x/m.gguf"}]
    monkeypatch.setitem(L.CATALOG, "qwen2.5-0.5b-instruct-q4_k_m", entry)
    bad = tmp_path / "other" / "m.gguf"
    bad.parent.mkdir()
    bad.write_bytes(b"tampered")
    with pytest.raises(L.LLMError, match="SHA-256 mismatch"):
        L.install_files("qwen2.5-0.5b-instruct-q4_k_m", {"m.gguf": str(bad)})
    rec = L.install_files("qwen2.5-0.5b-instruct-q4_k_m", {"m.gguf": str(good)}, "QA")
    assert rec["model_sha256"] == sha and L.installed_models() == ["qwen2.5-0.5b-instruct-q4_k_m"]
    assert L.verify_installed("qwen2.5-0.5b-instruct-q4_k_m")["files"] == {"m.gguf": sha}
    assert os.path.isfile(tmp_path / "llm" / "qwen2.5-0.5b-instruct-q4_k_m" / "ATTRIBUTION.txt")
    inst = tmp_path / "llm" / "qwen2.5-0.5b-instruct-q4_k_m" / "m.gguf"
    time.sleep(0.01)
    inst.write_bytes(b"GGUF fake model bytez")
    with pytest.raises(L.LicenceRefused, match="modified"):
        L.verify_installed("qwen2.5-0.5b-instruct-q4_k_m")


# ------------------------------------------------------------------ API
def test_api_disabled_without_model(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_LLM_MODELS", str(tmp_path / "none"))
    L.set_backend_factory(None)
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    case = Case.create(ws, "Empty", "", "QA")
    cid = os.path.basename(case.path).removesuffix(".case")
    case.close()
    with TestClient(create_app(ws)) as client:
        cap = client.get("/api/assistant/capabilities").json()
        assert cap["available"] is False and cap["hint"] and "not evidence" in cap["disclaimer"]
        assert {m["licence"] for m in cap["models"]} == {"Apache-2.0"}
        r = client.post(f"/api/cases/{cid}/assistant/ask", json={"question": "who paid?"})
        assert r.status_code == 409
        assert client.post("/api/assistant/models/qwen2.5-3b-instruct/install").status_code == 403


def test_api_ask_verify_audit_notes(env):
    with TestClient(create_app(env["ws"])) as client:
        c, h = env["cid"], {"X-Examiner": "QA"}
        assert client.get("/api/assistant/capabilities").json()["available"] is True
        prev = client.get(f"/api/cases/{c}/assistant/retrieve", params={"q": "Suresh Kanpur"}).json()
        assert prev["sources"]
        r = client.post(f"/api/cases/{c}/assistant/ask", json={"question": "Who was paid for the Kanpur consignment?"},
                        headers=h).json()
        assert "not evidence" in r["disclaimer"]
        j = _wait(client, c, r["job_id"])
        assert j["status"] == "done", j
        run = client.get(f"/api/cases/{c}/assistant/runs/{r['run_id']}").json()
        assert run["status"] == "done" and run["ai_generated"]
        assert run["model_sha256"] == "e" * 64 and run["params"]["temperature"] == 0.0 and run["params"]["seed"]
        assert run["prompt_sha256"] == hashlib.sha256(run["prompt"].encode()).hexdigest()
        assert "Who was paid" in run["prompt"] and "[S1]" in run["prompt"]
        sts = [s["status"] for s in run["sentences"]]
        assert sts == ["supported", "unsupported"] and run["supported"] == 1 and run["flagged"] == 1
        assert "99999" in run["sentences"][1]["problems"][0]
        assert all(s["sha256"] and s["text"] for s in run["sources"])
        lst = client.get(f"/api/cases/{c}/assistant/runs").json()
        assert lst["total"] == 1 and "prompt" not in lst["items"][0]
        # export
        ex = client.get(f"/api/cases/{c}/assistant/runs/{r['run_id']}/export", headers=h)
        assert ex.status_code == 200 and "AI-GENERATED" in ex.text and "FLAGGED" in ex.text and "e" * 64 in ex.text
        # save as note: only checked sentences, labelled
        n = client.post(f"/api/cases/{c}/assistant/notes", json={"run_id": r["run_id"]}, headers=h).json()
        assert n["label"] == "AI-generated summary" and "99999" not in n["text"] and len(n["excluded"]) == 1
        assert n["cited_items"] and "#" in n["text"]
        assert len(client.get(f"/api/cases/{c}/assistant/notes").json()["items"]) == 1
        assert client.delete(f"/api/cases/{c}/assistant/notes/{n['id']}", headers=h).json() == {"deleted": n["id"]}
    con = Case(env["path"]).db
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'assistant.%' ORDER BY id")]
    assert acts == ["assistant.request", "assistant.run", "assistant.export", "assistant.note.create",
                    "assistant.note.delete"]
    det = json.loads(con.execute("SELECT detail FROM audit WHERE action='assistant.run'").fetchone()[0])
    assert det["model_sha256"] == "e" * 64 and det["params"]["top_k"] == 1 and det["prompt_sha256"]
    # never tags or findings
    assert con.execute("SELECT COUNT(*) FROM item_tags").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 0


def test_api_summaries(env):
    with TestClient(create_app(env["ws"])) as client:
        c, h = env["cid"], {"X-Examiner": "QA"}
        key = make_key(5, "Suresh")
        for body in ({"target": "conversation", "conversation_key": key}, {"target": "items", "item_ids": [1, 4]},
                     {"target": "person", "identifier": "Suresh"}):
            r = client.post(f"/api/cases/{c}/assistant/summarise", json=body, headers=h)
            assert r.status_code == 200, r.text
            j = _wait(client, c, r.json()["job_id"])
            assert j["status"] == "done", j
            run = client.get(f"/api/cases/{c}/assistant/runs/{r.json()['run_id']}").json()
            assert run["kind"] == "summary_" + body["target"] and run["sources"]
            assert run["sentences"][0]["citations"]
        conv = client.get(f"/api/cases/{c}/assistant/runs").json()["items"][-1]
        assert conv["kind"] == "summary_conversation"
        assert client.post(f"/api/cases/{c}/assistant/summarise", json={"target": "items", "item_ids": [999]},
                           headers=h).status_code == 404
        assert client.post(f"/api/cases/{c}/assistant/summarise", json={"target": "person", "identifier": "nobody"},
                           headers=h).status_code == 404
        assert client.post(f"/api/cases/{c}/assistant/summarise", json={"target": "x"}, headers=h).status_code == 400
    prompts = [m[-1]["content"] for m in env["fake"].calls]
    assert any("Summarise this conversation" in p and "Come at 10 am" in p for p in prompts)


def test_hindi_question_requests_hindi_answer(env):
    with TestClient(create_app(env["ws"])) as client:
        c = env["cid"]
        r = client.post(f"/api/cases/{c}/assistant/ask", json={"question": "सुरेश को पैसे कहाँ देने हैं?"}).json()
        _wait(client, c, r["job_id"])
        run = client.get(f"/api/cases/{c}/assistant/runs/{r['run_id']}").json()
        assert run["lang"] == "hi" and "Hindi" in run["prompt"]
        assert any(s["item_id"] == 4 for s in run["sources"])


def test_nothing_retrieved_does_not_call_model(env):
    with TestClient(create_app(env["ws"])) as client:
        c = env["cid"]
        n0 = len(env["fake"].calls)
        r = client.post(f"/api/cases/{c}/assistant/ask", json={"question": "zebra xylophone quasar"}).json()
        _wait(client, c, r["job_id"])
        run = client.get(f"/api/cases/{c}/assistant/runs/{r['run_id']}").json()
        assert run["sentences"][0]["status"] == "no_answer" and len(env["fake"].calls) == n0


# ------------------------------------------------------------------ real model (optional)
def _real_models():
    d = os.environ.get("CA_LLM_TEST_MODELS")
    return d if d and os.path.isdir(d) else None


@pytest.mark.skipif(_real_models() is None or L.engine_info() is None,
                    reason="set CA_LLM_TEST_MODELS to a dir with an installed model and install llama-cpp-python")
def test_real_model_answer_is_checked_and_deterministic(env, monkeypatch):
    monkeypatch.setenv("ANALYSER_LLM_MODELS", _real_models())
    L.set_backend_factory(None)
    mid = L.installed_models()[0]
    con = Case(env["path"]).db
    be = L.load(mid, threads=1)
    ret = A.retrieve(con, "Who was paid 45000 for the Kanpur consignment?")
    msgs = A.build_prompt("ask", ret["sources"], "Who was paid 45000 for the Kanpur consignment?", "en")
    a = be.chat(msgs, 120)
    b = be.chat(msgs, 120)
    assert a["text"] == b["text"]                         # temperature 0, fixed seed
    v = A.verify(con, a["text"], ret["sources"])
    assert v["sentences"]


def test_summary_of_person_profile(env):
    con = Case(env["path"])
    if not A.persons_feature(con.db):
        con.close()
        pytest.skip("person profiles feature not installed")
    con.db.execute("INSERT INTO persons(id, name, status, created_at) VALUES (3, 'Suresh K', 'active', 0)")
    con.db.execute("INSERT INTO person_identifiers(person_id, kind, value, display, added_at) "
                   "VALUES (3, 'phone', '+919800000001', '+91 98000 00001', 0)")
    con.db.commit()
    con.close()
    with TestClient(create_app(env["ws"])) as client:
        c = env["cid"]
        r = client.post(f"/api/cases/{c}/assistant/summarise", json={"target": "person", "person_id": 3})
        assert r.status_code == 200, r.text
        _wait(client, c, r.json()["job_id"])
        run = client.get(f"/api/cases/{c}/assistant/runs/{r.json()['run_id']}").json()
        assert run["scope"]["person_id"] == 3 and "Suresh K" in run["prompt"] and run["sources"]
        assert client.post(f"/api/cases/{c}/assistant/summarise",
                           json={"target": "person", "person_id": 99}).status_code == 404


def test_dates_written_out_are_compared_as_dates(env):
    con = Case(env["path"]).db
    src = [{"label": "S1", "item_id": 5, "artifact_ids": [10], "text": "2024-03-09 16:10 UTC +919800000001: Bring the money"}]
    assert A.normalise_dates("on March 9, 2024 and 12th of March 2023") == "on 2024-03-09 and 2023-03-12"
    ok = A.verify(con, "The money was to be brought on March 9, 2024 [S1].", src)["sentences"][0]
    assert not any("number" in p for p in ok["problems"])
    bad = A.verify(con, "The money was to be brought on March 10, 2024 [S1].", src)["sentences"][0]
    assert bad["status"] == "unsupported" and "2024-03-10" in bad["problems"][0]
