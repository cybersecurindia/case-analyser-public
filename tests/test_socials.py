"""Account data exports of social / messaging platforms (analyser/extract/parsers/socials, analyser/features/socials).

All fixtures are SYNTHETIC (tests/fixtures/socials/build_socials.py): fictional people, documentation IP ranges.
The Signal backup and Signal Desktop database are encrypted by an independent encryption side in the builder.
"""
from __future__ import annotations

import collections
import io
import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers import socials as SO
from analyser.extract.parsers.socials import _common as C
from analyser.extract.parsers.socials import protobuf as PB
from analyser.extract.parsers.socials import signal as SG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures", "socials"))
import build_socials as B  # noqa: E402

PW = [B.SIGNAL_PASSPHRASE, B.SIGNAL_DESKTOP_KEY]


def _an(path: str, passwords=None):
    data = open(path, "rb").read()
    name = os.path.basename(path)

    def op():
        return io.BytesIO(data)
    return analyse(op, name, len(data), sniff(data[:65536], name, op), AnalyseOptions(passwords=list(passwords or [])))


def _types(a) -> dict:
    return dict(collections.Counter(x["type"] for x in a.artifacts))


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    root = tmp_path_factory.mktemp("socials_src") / "exports"
    root.mkdir()
    facts = B.build(str(root))
    return str(root), facts


def P(root, *parts):
    return os.path.join(root, *parts)


FB = "facebook-ravikumar.demo-2024-05-01-Ab12Cd"
IG = "instagram-anil.demo-2024-04-20-Xy99"


# ------------------------------------------------------------------ unit
def test_mojibake_fix():
    s = "नमस्ते 🙂 Shärma"
    bad = s.encode("utf-8").decode("latin-1")
    assert bad != s and C.fix_mojibake(bad) == s
    assert C.fix_mojibake(s) == s                     # already-correct text is untouched
    assert C.fix_mojibake("café") == "café"           # Latin-1 text that is not UTF-8 stays as is
    assert C.fix_tree({bad: [bad, 1]}) == {s: [s, 1]}


def test_protobuf_roundtrip():
    buf = PB.field(1, b"\x00" * 3) + PB.field(2, 300) + PB.field(3, "hé") + PB.field(4, 1.5) + PB.field(5, -1)
    d = PB.as_dict(buf)
    assert d[1] == [b"\x00" * 3] and d[2] == [300] and d[3] == ["hé".encode()] and PB.double(d[4][0]) == 1.5
    assert d[5] == [(1 << 64) - 1]
    with pytest.raises(PB.ProtoError):
        PB.fields(b"\x0a\x05ab")


def test_signal_key_derivation_matches_independent_side():
    salt = bytes(range(32))
    ck, mk = SG.derive("123456789012345678901234567890", salt)
    ck2, mk2 = B._signal_keys("123456789012345678901234567890", salt)
    assert (ck, mk) == (ck2, mk2) and len(ck) == 32 and len(mk) == 32
    assert SG.norm_passphrase("12345 67890-12345 67890 12345 67890") == "123456789012345678901234567890"
    assert SG.norm_passphrase("1234") is None


# ------------------------------------------------------------------ parsers
def test_facebook_messages_json_mojibake_and_attachments(src):
    root, facts = src
    a = _an(P(root, FB, "your_activity_across_facebook", "messages", "inbox", "priyasharma_10158", "message_1.json"))
    assert a.meta["social_export"] == "meta_messages" and a.meta["social_platform"] == "Facebook"
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert len(msgs) == 3 and [m["ts"] for m in msgs] == sorted(m["ts"] for m in msgs)    # oldest first
    assert msgs[-1]["data"]["text"] == facts["fb_hindi"] and msgs[-1]["data"]["sender"] == "Priya Shärma"
    assert msgs[0]["data"]["chat"] == "Priya Shärma" and msgs[0]["data"]["reactions"] == ["Priya Shärma: ❤"]
    assert msgs[1]["data"]["attachments"] == [facts["fb_photo_rel"]]
    assert all(m["locator"].startswith("socials:facebook:") for m in msgs)
    assert {(c["sender"], c["recipient"]) for c in a.comms} == {("Ravi Kumar", "Priya Shärma"),
                                                                ("Priya Shärma", "Ravi Kumar")}
    assert "नमस्ते" in a.text


def test_facebook_records(src):
    root, _ = src
    pr = _an(P(root, FB, "personal_information", "profile_information", "profile_information.json"))
    acc = pr.artifacts[0]
    assert acc["type"] == "social.account" and acc["data"]["name"] == "Ravi Kumar"
    assert acc["data"]["emails"] == ["ravi.k.demo@example.com"] and acc["data"]["username"] == "ravikumar.demo"
    lg = _an(P(root, FB, "security_and_login_information", "account_activity.json"))
    ips = {x["data"]["ip"]: x["data"] for x in lg.artifacts}
    assert set(ips) == {"203.0.113.45", "198.51.100.7"}
    assert "Android 13" in ips["203.0.113.45"]["user_agent"] and ips["203.0.113.45"]["cookie"] == "dEmOcOoKiE1"
    assert _types(_an(P(root, FB, "connections", "friends", "your_friends.json"))) == {"social.connection": 2}
    s = _an(P(root, FB, "logged_information", "search", "your_search_history.json"))
    assert s.artifacts[0]["data"]["query"] == "cheap flights goa"
    c = _an(P(root, FB, "your_facebook_activity", "comments_and_reactions", "comments.json"))
    assert c.artifacts[0]["data"]["text"] == "See you there!"
    po = _an(P(root, FB, "your_facebook_activity", "posts", "your_posts__check_ins__photos_and_videos_1.json"))
    assert _types(po) == {"social.post": 1, "media.gps": 1}
    gps = [x for x in po.artifacts if x["type"] == "media.gps"][0]["data"]
    assert (gps["lat"], gps["lon"]) == (15.4909, 73.8278)
    loc = _an(P(root, FB, "logged_information", "location", "last_location.json"))
    assert loc.artifacts[0]["type"] == "media.gps" and loc.artifacts[0]["data"]["lat"] == 18.5204


def test_facebook_html_variants(src):
    root, _ = src
    m = _an(P(root, FB, "your_activity_across_facebook", "messages", "inbox", "sureshpatil_2201", "message_1.html"))
    msgs = [x for x in m.artifacts if x["type"] == "chat.message"]
    assert [x["data"]["sender"] for x in msgs] == ["Ravi Kumar", "Suresh Patil"]       # oldest first
    assert msgs[1]["data"]["text"] == "Payment done, check UPI" and msgs[0]["data"]["chat"] == "Suresh Patil"
    assert msgs[1]["ts"] - msgs[0]["ts"] == 300
    lg = _an(P(root, FB, "security_and_login_information", "logins_and_logouts.html"))
    assert lg.artifacts[0]["type"] == "account.login" and lg.artifacts[0]["data"]["ip"] == "192.0.2.10"


def test_instagram_localised_labels(src):
    root, _ = src
    m = _an(P(root, IG, "your_instagram_activity", "messages", "inbox", "meera_998877", "message_1.json"))
    assert m.meta["social_platform"] == "Instagram" and len(m.artifacts) == 2
    lg = _an(P(root, IG, "security_and_login_information", "login_and_profile_creation", "login_activity.json"))
    d = lg.artifacts[0]["data"]
    assert lg.artifacts[0]["type"] == "account.login" and d["ip"] == "203.0.113.99" and "Redmi" in d["user_agent"]
    assert lg.artifacts[0]["ts"] is not None
    pr = _an(P(root, IG, "personal_information", "personal_information", "personal_information.json"))
    d = pr.artifacts[0]["data"]
    assert d["email"] == "anil.demo@example.org" and d["username"] == "anil.demo" and d["phone"] == "+919812300000"
    f = _an(P(root, IG, "connections", "followers_and_following", "followers_1.json"))
    assert f.artifacts[0]["type"] == "social.connection" and f.artifacts[0]["data"]["name"] == "meera.demo"
    s = _an(P(root, IG, "logged_information", "recent_searches", "account_searches.json"))
    assert s.artifacts[0]["type"] == "social.search"


def test_whatsapp_reports(src):
    root, _ = src
    r = _an(P(root, "whatsapp_records", "records.html"))
    t = _types(r)
    assert t == {"social.account": 1, "account.login": 3, "social.group": 2, "contact": 3, "chat.message": 1}
    acc = [x for x in r.artifacts if x["type"] == "social.account"][0]["data"]
    assert acc["phone"] == "+919876543210" and acc["device_model"] == "SM-A515F"
    assert {x["data"]["ip"] for x in r.artifacts if x["type"] == "account.login"} == \
        {"203.0.113.20", "2001:db8::25", "198.51.100.40"}
    assert {x["data"]["subject"] for x in r.artifacts if x["type"] == "social.group"} == {"Goa Trip Plan", "Family"}
    rel = {x["data"]["phones"][0]: x["data"]["relation"] for x in r.artifacts if x["type"] == "contact"}
    assert rel["+919000011122"] == "asymmetric" and rel["+919123456780"] == "symmetric"
    msg = [x for x in r.artifacts if x["type"] == "chat.message"][0]["data"]
    assert msg["metadata_only"] and msg["chat"] == "+919123456780" and msg["sender_ip"] == "203.0.113.20"
    assert r.comms == [{"channel": "chat", "sender": "+919876543210", "recipient": "+919123456780",
                        "ts": msg["ts"],
                        "artifact_index": [x["type"] for x in r.artifacts].index("chat.message")}]
    j = _an(P(root, "whatsapp_account_info", "user_information.json"))
    assert _types(j)["contact"] == 2 and _types(j)["social.group"] == 1


def test_x_archive(src):
    root, _ = src
    d = P(root, "twitter-2024-05-03-abcdef", "data")
    dm = _an(P(d, "direct-messages.js"))
    msgs = dm.artifacts
    assert [m["data"]["sender"] for m in msgs] == ["x:1001", "x:2002"] and msgs[1]["data"]["attachments"]
    assert {(c["sender"], c["recipient"]) for c in dm.comms} == {("x:1001", "x:2002"), ("x:2002", "x:1001")}
    tw = _an(P(d, "tweets.js")).artifacts[0]
    assert tw["type"] == "social.post" and tw["data"]["mentions"] == ["@meera_demo"]
    assert tw["ts"] == B.U(2024, 3, 1, 10)
    assert _an(P(d, "ip-audit.js")).artifacts[0]["data"]["ip"] == "203.0.113.77"
    ac = _an(P(d, "account.js")).artifacts[0]["data"]
    assert ac["username"] == "ravi_demo" and ac["account_id"] == "1001"
    assert _an(P(d, "follower.js")).artifacts[0]["type"] == "social.connection"


def test_snapchat(src):
    root, _ = src
    d = P(root, "mydata~1714000000", "json")
    ch = _an(P(d, "chat_history.json"))
    assert [m["data"]["sender"] for m in ch.artifacts] == ["kiran_demo", "(account owner)"]
    assert ch.artifacts[0]["ts"] == B.U(2024, 4, 10, 14)
    sn = _an(P(d, "snap_history.json"))
    assert len(sn.artifacts) == 2 and all(x["data"]["snap"] for x in sn.artifacts)
    lo = _an(P(d, "location_history.json")).artifacts[0]["data"]
    assert (lo["lat"], lo["lon"], lo["accuracy_m"]) == (12.9716, 77.5946, 15.0)
    ac = _an(P(d, "account.json"))
    assert {x["data"].get("ip") for x in ac.artifacts if x["type"] == "account.login"} == {"198.51.100.88",
                                                                                        "203.0.113.5"}
    assert _an(P(d, "friends.json")).artifacts[0]["data"]["username"] == "kiran_demo"


def test_telegram_account_sections(src):
    root, _ = src
    a = _an(P(root, "Telegram Desktop", "DataExport_2024-05-04", "result.json"))
    t = _types(a)
    assert t == {"chat.message": 1, "social.account": 1, "contact": 1, "account.login": 1}
    s = [x for x in a.artifacts if x["type"] == "account.login"][0]["data"]
    assert s["ip"] == "203.0.113.150" and "Redmi" in s["device"]
    m = [x for x in a.artifacts if x["type"] == "chat.message"][0]
    assert m["locator"].startswith("socials:telegram:") and m["data"]["platform"] == "Telegram"


def test_imessage_chat_db(src):
    root, facts = src
    a = _an(P(root, "macbook", "Users", "ravi", "Library", "Messages", "chat.db"))
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert len(msgs) == 4 and a.meta["parser"].startswith("iMessage")
    by = {m["data"]["guid"]: m for m in msgs}
    assert by["G1"]["ts"] == B.U(2024, 2, 1, 9) and by["G1"]["data"]["read_ts"] == B.U(2024, 2, 1, 9, 1)
    assert by["G4"]["ts"] == B.U(2018, 1, 1, 12)                       # Cocoa seconds (older systems)
    assert by["G3"]["data"]["text"] == facts["imessage_ab_text"] and by["G3"]["data"]["chat"] == "Trip Group"
    assert by["G2"]["data"]["attachments"][0].endswith(facts["imessage_att"])
    assert by["G2"]["data"]["direction"] == "out"


def test_signal_backup_decrypts_with_passphrase(src):
    root, facts = src
    path = P(root, "phone_sd", "Signal", "Backups", "signal-2024-03-05-10-30-00.backup")
    enc = _an(path)
    assert enc.status == "encrypted" and "passphrase" in enc.status_detail
    assert enc.meta["support_level"] == "detected" and "30-digit" in enc.meta["support_note"]
    wrong = _an(path, ["111111111111111111111111111111"])
    assert wrong.status == "encrypted" and "none of the supplied" in wrong.status_detail
    a = _an(path, PW)
    assert a.status in (None, "ok") and a.meta["decrypted"] and a.meta["backup"]["skipped_statements"] == 1
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert [m["data"]["text"] for m in msgs] == ["Signal hello from Meera", "Reply with picture", "Group ride Sunday"]
    assert msgs[1]["data"]["direction"] == "out" and msgs[1]["data"]["sender"] == "+919876543210"
    assert msgs[1]["data"]["attachment_details"][0]["sha256"] == facts["attachment_sha256"]
    assert msgs[2]["data"]["chat"] == "Bike Club" and msgs[2]["data"]["chat_type"] == "group"
    assert not os.path.exists(os.path.join(os.getcwd(), "evil.db"))


def test_signal_backup_version0(tmp_path):
    p = str(tmp_path / "v0.backup")
    B.build_signal_backup(p, B.SIGNAL_PASSPHRASE, version=0)
    a = _an(p, PW)
    assert a.meta["backup"]["backup_version"] == 0 and len([x for x in a.artifacts if x["type"] == "chat.message"]) == 3


def test_signal_desktop(src):
    root, _ = src
    cfg = _an(P(root, "AppData", "Roaming", "Signal", "config.json"))
    assert cfg.artifacts[0]["data"]["key_in_clear"] is True
    db = P(root, "AppData", "Roaming", "Signal", "sql", "db.sqlite")
    enc = _an(db)
    assert enc.status == "encrypted" and "needs key" in enc.status_detail
    a = _an(db, PW)
    msgs = [x for x in a.artifacts if x["type"] == "chat.message"]
    assert [m["data"]["text"] for m in msgs] == ["Desktop hello", "Desktop reply"]
    assert msgs[0]["data"]["sender"] == "+919123456780" and msgs[1]["data"]["attachments"] == ["ab/abcdef0123"]
    os_cfg = tmp_path_cfg = P(root, "enc_config.json")
    with open(os_cfg, "w") as f:
        json.dump({"encryptedKey": "763130abcdef", "safeStorageBackend": "gnome_libsecret"}, f)
    e = _an(tmp_path_cfg)
    assert e.artifacts[0]["data"]["key_protected_by_os"] is True
    os.remove(os_cfg)


def test_plain_files_untouched(tmp_path):
    for name, body in (("data.json", json.dumps({"users": [{"name": "x", "messages": 3}]})),
                       ("config.json", json.dumps({"key": "a" * 64, "theme": "dark"})),
                       ("page.html", "<html><body><p>WhatsApp is an app.</p></body></html>"),
                       ("blob.bin", "\x00\x01 random")):
        p = tmp_path / name
        p.write_text(body)
        assert "social_export" not in _an(str(p)).meta, name


def test_detect_heads_only(src):
    root, _ = src
    assert SO.detect("anything.bin", open(P(root, "phone_sd", "Signal", "Backups",
                                            "signal-2024-03-05-10-30-00.backup"), "rb").read(4096)) == "signal_backup"
    assert SO.detect("renamed.txt", b"window.YTD.tweets.part0 = [") == "x:tweets"


# ------------------------------------------------------------------ ingest + API
@pytest.fixture(scope="module")
def so_case(src, tmp_path_factory):
    root, facts = src
    ws = tmp_path_factory.mktemp("socials_ws")

    def run(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = run("create-case", "--workspace", str(ws), "--name", "Socials Test").strip().splitlines()[-1]
    run("ingest", "--workspace", str(ws), "--case", cid, "--path", root, "--custodian", "Ravi Kumar", "--no-ocr",
        "--password", B.SIGNAL_PASSPHRASE, "--password", B.SIGNAL_DESKTOP_KEY)
    return str(ws), cid, facts


def test_api_accounts_records_profile(so_case):
    ws, cid, facts = so_case
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/socials/accounts")
        assert r.status_code == 200, r.text
        acc = {(a["platform"], a["root_name"]): a for a in r.json()["items"]}
        fb = acc[("Facebook", FB)]
        assert fb["export_date"] == "2024-05-01" and "folder name" in fb["export_date_basis"]
        assert fb["counts"]["messages"] == 5 and fb["counts"]["logins"] == 3 and fb["counts"]["locations"] == 2
        assert "ravikumar.demo" in fb["identifiers"]["username"]
        assert ("Instagram", IG) in acc and ("X", "twitter-2024-05-03-abcdef") in acc
        sn = acc[("Snapchat", "mydata~1714000000")]
        assert sn["export_date"] == "2024-04-24"
        assert any(a["platform"] == "Signal" and a["counts"]["messages"] == 3 for a in acc.values())
        assert any(a["platform"] == "iMessage" for a in acc.values())
        assert any(a["platform"] == "WhatsApp" and "+919876543210" in a["identifiers"].get("phone", [])
                   for a in acc.values())
        k = fb["key"]
        conv = cl.get(f"/api/cases/{cid}/socials/conversations", params={"account": k}).json()["items"]
        assert {c["chat"] for c in conv} == {"Priya Shärma", "Suresh Patil"}
        key = next(c["key"] for c in conv if c["chat"] == "Priya Shärma")
        th = cl.get(f"/api/cases/{cid}/conversations/{key}/messages")
        assert th.status_code == 200 and "नमस्ते" in th.text
        recs = cl.get(f"/api/cases/{cid}/socials/records", params={"account": k, "tab": "messages"}).json()
        att = [x for x in recs["items"] if x["data"].get("attachments")]
        assert att and att[0]["linked_items"] and att[0]["linked_items"][0]["name"] == "4410001.jpg"
        lg = cl.get(f"/api/cases/{cid}/socials/records", params={"account": k, "tab": "logins"}).json()
        assert {x["data"]["ip"] for x in lg["items"]} == {"203.0.113.45", "198.51.100.7", "192.0.2.10"}
        pr = cl.get(f"/api/cases/{cid}/socials/profile", params={"account": k}).json()
        g = {x["kind"]: [v["value"] for v in x["values"]] for x in pr["groups"]}
        assert pr["derived"] and "ravi.k.demo@example.com" in g["email"] and "203.0.113.45" in g["ip"]
        assert cl.get(f"/api/cases/{cid}/socials/records", params={"account": "nope|1|x"}).status_code == 404
        im = next(a for a in acc.values() if a["platform"] == "iMessage")
        ir = cl.get(f"/api/cases/{cid}/socials/records", params={"account": im["key"], "tab": "messages"}).json()
        linked = [x for x in ir["items"] if x.get("linked_items")]
        assert linked and linked[0]["linked_items"][0]["name"] == "IMG_0042.jpg"
        locs = cl.get(f"/api/cases/{cid}/locations").json()
        socials_locs = [x for x in locs["items"] if (x.get("locator") or "").startswith("socials:")]
        assert len(socials_locs) >= 3


def test_reparse_registered():
    from analyser.ingest import reprocess as rp
    assert "socials" in rp.CONTENT_PARSERS and rp.PARSERS["socials"]["version"] >= 7


def test_signal_passphrase_added_later_via_retry(tmp_path):
    """Encrypted at ingest (no passphrase) -> examiner adds it to the case password list -> retry decrypts."""
    import sqlite3

    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    from analyser.ingest.retry import create_retry_jobs
    src = tmp_path / "sd"
    B.build_signal_backup(str(src / "Signal" / "signal-2024-03-05-10-30-00.backup"), B.SIGNAL_PASSPHRASE)
    case = Case.create(str(tmp_path / "ws"), "Signal later", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, str(src), "SD card", "Ravi", {"workers": 0}, "tester")
    case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    st, = con.execute("SELECT status FROM items WHERE name LIKE 'signal-%'").fetchone()
    assert st == "encrypted"
    from analyser.features import socials as fs
    acc = fs.accounts(con)
    assert len(acc) == 1 and acc[0]["platform"] == "Signal" and acc[0]["encrypted"]
    assert "30-digit" in acc[0]["encrypted"][0]["note"]
    con.close()
    case = Case(cp)
    jobs = create_retry_jobs(case, ev, ["encrypted"], None, {"passwords": [B.SIGNAL_PASSPHRASE]}, "tester")
    case.close()
    for j in jobs:
        run_job(cp, j["job_id"])
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    iid, st = con.execute("SELECT id, status FROM items WHERE name LIKE 'signal-%'").fetchone()
    assert st == "ok"
    n = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=? AND type='chat.message'", (iid,)).fetchone()[0]
    assert n == 3
    assert con.execute("SELECT COUNT(*) FROM comms").fetchone()[0] == 3
    con.close()


def test_large_exports_stream(tmp_path):
    """Thread / archive files are streamed element by element (chunk boundaries inside records)."""
    n = 30000
    tw = tmp_path / "tweets-part1.js"
    with open(tw, "w", encoding="utf-8") as f:
        f.write("window.YTD.tweets.part1 = [\n")
        f.write(",\n".join(json.dumps({"tweet": {"id_str": str(i), "full_text": f"post {i} " + "x" * 200,
                                                 "created_at": "Fri Mar 01 10:00:00 +0000 2024"}}) for i in range(n)))
        f.write("\n]")
    a = _an(str(tw))
    assert len(a.artifacts) == n and a.artifacts[-1]["data"]["post_id"] == str(n - 1)
    th = tmp_path / "message_1.json"
    msgs = [{"sender_name": B.moji("Prïya") if i % 2 else "Ravi", "timestamp_ms": 1700000000000 + i * 1000,
             "content": B.moji(f"संदेश {i}")} for i in range(n)]
    th.write_text(json.dumps({"participants": [{"name": B.moji("Prïya")}, {"name": "Ravi"}], "messages": msgs[::-1],
                              "title": B.moji("Prïya"), "thread_path": "inbox/p_1"}))
    a = _an(str(th))
    assert len(a.artifacts) == n and a.artifacts[0]["data"]["text"] == "संदेश 0"
    assert a.artifacts[1]["data"]["sender"] == "Prïya" and len(a.comms) == n
