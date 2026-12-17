"""§5 Chat conversations (WhatsApp Android + iOS, Telegram, SMS) and e-mail threads - real ingest of synthetic
evidence plus the demo case."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from email.message import EmailMessage
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.features.conversations import snippet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=900)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


def demo_case(tmp_path_factory) -> tuple[str, str]:
    """Operation Silver Harbour demo data ingested with custodians (shared by the feature test modules)."""
    base = tmp_path_factory.getbasetemp()
    data, ws, marker = base / "shared_demo_data", base / "shared_demo_ws", base / "shared_demo_ws.ready"
    if marker.exists():
        return str(ws), marker.read_text().strip()
    if not (data / "README_DEMO.txt").exists():
        _run("demo-data", "--out", str(data))
    shutil.rmtree(ws, ignore_errors=True)
    cid = _run("create-case", "--workspace", str(ws), "--name", "Silver Harbour", "--examiner", "DC Test").strip()
    for folder, cust in (("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Custodian_A_Ravi_Mehta", "Ravi Mehta"),
                         ("Custodian_B_Laura_Finch", "Laura Finch"), ("Seized_USB_Drive", None)):
        args = ["ingest", "--workspace", str(ws), "--case", cid, "--path", str(data / folder), "--no-ocr",
                "--password", "Harbour2024!"]
        if cust:
            args += ["--custodian", cust]
        _run(*args)
    marker.write_text(cid)
    return str(ws), cid


# ------------------------------------------------------------------ synthetic evidence
CASH_SEQ = (5, 12, 20)


def _android(lines):
    return "\n".join(f"{d}, {t} - {rest}" for d, t, rest in lines) + "\n"


def make_phone(root):
    wa = root / "WhatsApp"
    wa.mkdir(parents=True)
    # Android export, 30 lines: seq 0 = encryption notice, odd = Ravi, even = Sam (the custodian)
    lines = [("01/03/2024", "09:00", "Messages and calls are end-to-end encrypted. No one outside of this chat, "
                                     "not even WhatsApp, can read or listen to them. Tap to learn more.")]
    for i in range(1, 30):
        who = "Ravi Mehta" if i % 2 else "Sam Okoro"
        text = f"msg {i:02d}" + (" cash ready" if i in CASH_SEQ else "")
        if i == 3:
            text += "\nsecond line of msg 03"
        if i == 8:
            text = "IMG-20240301-WA0008.jpg (file attached)"
        if i == 10:
            text = "location: https://maps.google.com/?q=51.9622,1.3062"
        lines.append(("01/03/2024", f"{9 + i // 60:02d}:{i % 60:02d}", f"{who}: {text}"))
    (wa / "WhatsApp Chat with Ravi Mehta.txt").write_text(_android(lines), encoding="utf-8")
    # one-to-one export where the owner's display name is not the custodian's
    (wa / "WhatsApp Chat with Marco.txt").write_text(_android([
        ("02/03/2024", "10:00", "Marco: Boat is late"),
        ("02/03/2024", "10:01", "Sammy: How late"),
        ("02/03/2024", "10:02", "Marco: Two days"),
    ]), encoding="utf-8")
    # group without the owner identifiable: everything stays 'in'
    (wa / "WhatsApp Chat with Cousins.txt").write_text(_android([
        ("03/03/2024", "11:00", "Ade: Lunch Sunday?"),
        ("03/03/2024", "11:01", "Bola: Yes"),
        ("03/03/2024", "11:02", "Chidi: I left early last time"),
    ]), encoding="utf-8")
    # special characters in the chat name (key encoding)
    (wa / "WhatsApp Chat with Ops #1 & 50% Co.txt").write_text(_android([
        ("04/03/2024", "12:00", "Ops Desk: Gate 3"),
        ("04/03/2024", "12:01", "Sam Okoro: ok"),
    ]), encoding="utf-8")
    # iOS group export: system lines are attributed to the group itself and start with U+200E
    ios = root / "Shared" / "WhatsApp Chat - Harbour Team"
    ios.mkdir(parents=True)
    (ios / "_chat.txt").write_text("\n".join([
        "[01/02/24, 09:00:00] Harbour Team: \u200eMessages and calls are end-to-end encrypted. No one outside of "
        "this chat, not even WhatsApp, can read or listen to them.",
        "[01/02/24, 09:00:01] Harbour Team: \u200eRavi Mehta created group \u201cHarbour Team\u201d",
        "[01/02/24, 09:00:02] Harbour Team: \u200eRavi Mehta added Sam Okoro",
        "[01/02/24, 09:01:00] Ravi Mehta: Welcome",
        "[01/02/24, 09:02:00] Laura Finch: I added the invoice to the shared folder",
        "[01/02/24, 09:03:00] Sam Okoro: Thanks",
        "\u200e[01/02/24, 09:04:00] Sam Okoro: \u200e<attached: 00000021-PHOTO-2024-02-01-09-04-00.jpg>",
        "[01/02/24, 09:05:00] Harbour Team: \u200eLaura Finch left",
    ]) + "\n", encoding="utf-8")
    # Telegram Desktop single-chat export (personal chat)
    tg = root / "Telegram" / "ChatExport_2024-06-02"
    tg.mkdir(parents=True)
    msgs = [{"id": 1000, "type": "service", "date": "2024-05-20T07:29:00", "date_unixtime": "1716190140",
             "actor": "Sam O", "actor_id": "user1", "action": "create_secret_chat", "text": "", "text_entities": []}]
    for i, (who, text) in enumerate([("Doc", "Saw the news"), ("Sam O", "Held. Dogs"),
                                     ("Doc", [{"type": "plain", "text": "Who "}, {"type": "bold", "text": "talked"}, "?"]),
                                     ("Sam O", "")], 1):
        m = {"id": 1000 + i, "type": "message", "date": f"2024-05-20T07:3{i}:00",
             "date_unixtime": str(1716190140 + 60 * i), "from": who, "from_id": "user" + who, "text": text}
        if i == 4:
            m["photo"] = "photos/photo_1@20-05-2024_07-34-00.jpg"
        msgs.append(m)
    (tg / "result.json").write_text(json.dumps({"name": "Doc", "type": "personal_chat", "id": 7700147,
                                                "messages": msgs}), encoding="utf-8")
    # Telegram full export with the account owner's personal information
    full = root / "TelegramFull"
    full.mkdir()
    (full / "result.json").write_text(json.dumps({
        "about": "Telegram export",
        "personal_information": {"user_id": 1, "first_name": "Samuel", "last_name": "Okoro",
                                 "phone_number": "+44 7700 900517"},
        "chats": {"about": "", "list": [{"name": "Night shift", "type": "private_group", "id": 55, "messages": [
            {"id": 1, "type": "service", "date": "2024-04-01T20:00:00", "date_unixtime": "1712001600",
             "actor": "Samuel Okoro", "actor_id": "user1", "action": "create_group", "title": "Night shift",
             "text": ""},
            {"id": 2, "type": "message", "date": "2024-04-01T20:01:00", "date_unixtime": "1712001660", "from": "G",
             "from_id": "user9", "text": "On duty tonight"},
            {"id": 3, "type": "message", "date": "2024-04-01T20:02:00", "date_unixtime": "1712001720",
             "from": "Samuel Okoro", "from_id": "user1", "text": "Good"},
            {"id": 4, "type": "message", "date": "2024-04-01T20:03:00", "date_unixtime": "1712001780",
             "from": "Raju", "from_id": "user7", "text": "Truck ready"}]}]}}), encoding="utf-8")
    # Android SMS database: direction recorded by the device (type 1 = inbox, 2 = sent)
    con = sqlite3.connect(root / "mmssms.db")
    con.execute("CREATE TABLE sms (_id INTEGER PRIMARY KEY, address TEXT, body TEXT, date INTEGER, type INTEGER)")
    con.executemany("INSERT INTO sms VALUES (?,?,?,?,?)", [(1, "+44 7700 900311", "Call me", 1709280000000, 1),
                                                         (2, "+44 7700 900311", "Can't now", 1709280060000, 2),
                                                         (3, "+44 7700 900311", "Ok", 1709280120000, 1)])
    con.commit()
    con.close()


def _eml(path, mid, frm, to, subject, date, body, irt=None, refs=None, cc=None, attach=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = frm, to, subject, date, mid
    if cc:
        m["Cc"] = cc
    if irt:
        m["In-Reply-To"] = irt
    if refs:
        m["References"] = refs
    m.set_content(body)
    if attach:
        m.add_attachment(attach[1].encode(), maintype="text", subtype="plain", filename=attach[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(m.as_bytes())


def make_mail(root):
    A, B, C = "Alice <alice@x.test>", "Bob <bob@x.test>", "Carol <carol@x.test>"
    d = "Fri, 01 Mar 2024 {}:00:00 +0000"
    _eml(root / "mail" / "a.eml", "<a@x.test>", A, B, "Shipment plan", d.format(10), "Plan: ship on Tuesday.")
    _eml(root / "mail" / "b.eml", "<b@x.test>", B, A, "RE: Shipment plan", d.format(11),
         "Agreed.\n\nOn Fri, 1 Mar 2024 at 10:00, Alice <alice@x.test> wrote:\n> Plan: ship on Tuesday.\n",
         irt="<a@x.test>", refs="<a@x.test>")
    _eml(root / "mail" / "c.eml", "<c@x.test>", A, B, "RE: RE: Shipment plan", d.format(12),
         "Great, see the plan.\n\n-----Original Message-----\nFrom: Bob\nSent: Friday\n\nAgreed.\n",
         irt="<b@x.test>", refs="<a@x.test> <b@x.test>", attach=("plan.txt", "load list"))
    _eml(root / "mail" / "d.eml", "<d@x.test>", C, A, "RE: Shipment plan", d.format(13), "I disagree.",
         irt="<a@x.test>", refs="<a@x.test>", cc=B)
    _eml(root / "mail" / "e.eml", "<e@x.test>", B, A, "RE: Shipment plan", d.format(14), "Following up.",
         irt="<missing@x.test>", refs="<a@x.test> <missing@x.test>")
    _eml(root / "mail" / "f.eml", "<f@x.test>", B, A, "Re: Shipment plan", d.format(15), "Any news?")
    (root / "mail_copy").mkdir()
    shutil.copy(root / "mail" / "b.eml", root / "mail_copy" / "b.eml")     # same message in a second mailbox


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    base = tmp_path_factory.mktemp("conv")
    ev = base / "phone"
    make_phone(ev)
    make_mail(ev)
    ws = base / "ws"
    cid = _run("create-case", "--workspace", str(ws), "--name", "Conv Test", "--examiner", "DC Test").strip()
    _run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(ev), "--custodian", "Sam Okoro", "--no-ocr")
    with TestClient(create_app(str(ws))) as cl:
        yield cl, cid


def _convs(cl, cid, **params):
    r = cl.get(f"/api/cases/{cid}/conversations", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _by_name(cl, cid):
    return {c["display_name"]: c for c in _convs(cl, cid, page_size=1000)["items"]}


def _msgs(cl, cid, key, **params):
    r = cl.get(f"/api/cases/{cid}/conversations/{key}/messages", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_conversation_list(synth):
    cl, cid = synth
    res = _convs(cl, cid)
    assert res["total"] == 8
    c = _by_name(cl, cid)
    assert set(c) == {"Ravi Mehta", "Marco", "Cousins", "Ops #1 & 50% Co", "Harbour Team", "Doc", "Night shift",
                      "+447700900311"}
    ravi = c["Ravi Mehta"]
    assert (ravi["platform"], ravi["app"], ravi["message_count"], ravi["custodian"]) == ("whatsapp", "WhatsApp", 30,
                                                                                         "Sam Okoro")
    assert ravi["participants"] == ["Ravi Mehta", "Sam Okoro"]   # 15 vs 14 messages, system notice excluded
    assert ravi["first_ts"] == "2024-03-01T09:00:00Z" and ravi["last_ts"] == "2024-03-01T09:29:00Z"
    assert ravi["key"] == quote(f"{ravi['source_item_id']}:Ravi Mehta", safe="")
    assert ravi["source_name"] == "WhatsApp Chat with Ravi Mehta.txt"
    team = c["Harbour Team"]
    assert team["chat"] == "_chat" and team["platform"] == "whatsapp"
    assert sorted(team["participants"]) == ["Laura Finch", "Ravi Mehta", "Sam Okoro"]   # group pseudo-sender dropped
    assert c["Doc"]["platform"] == "telegram" and c["Night shift"]["platform"] == "telegram"
    assert c["+447700900311"]["platform"] == "sms"
    # filters / sort
    assert _convs(cl, cid, platform="telegram")["total"] == 2
    assert _convs(cl, cid, custodian="Nobody")["total"] == 0
    assert [x["display_name"] for x in _convs(cl, cid, q="Marco")["items"]] == ["Marco"]
    assert {x["display_name"] for x in _convs(cl, cid, q="dogs")["items"]} == {"Doc"}   # message text
    assert _convs(cl, cid, sort="messages")["items"][0]["display_name"] == "Ravi Mehta"
    names = [x["display_name"] for x in _convs(cl, cid, sort="name", page_size=3, page=1)["items"]]
    assert names == sorted(names, key=str.lower)


@pytest.mark.parametrize("name,owner,basis", [
    ("Ravi Mehta", "Sam Okoro", "custodian"),
    ("Harbour Team", "Sam Okoro", "custodian"),
    ("Marco", "Sammy", "one_to_one_export"),
    ("Doc", "Sam O", "one_to_one_export"),
    ("Night shift", "Samuel Okoro", "export_owner"),
    ("+447700900311", "(device owner)", "device_record"),
    ("Cousins", None, None),
])
def test_owner_detection(synth, name, owner, basis):
    cl, cid = synth
    c = _by_name(cl, cid)[name]
    assert (c["owner"], c["owner_basis"]) == (owner, basis)
    m = _msgs(cl, cid, c["key"])
    assert (m["owner"], m["owner_basis"]) == (owner, basis)


def _dirs(cl, cid, name):
    c = _by_name(cl, cid)[name]
    return [(x["sender"], x["direction"]) for x in _msgs(cl, cid, c["key"], page_size=1000)["items"]]


def test_direction_whatsapp_android(synth):
    cl, cid = synth
    d = _dirs(cl, cid, "Ravi Mehta")
    assert d[0] == ("(system)", "system")
    assert all(dr == ("in" if s == "Ravi Mehta" else "out") for s, dr in d[1:])
    assert [x[1] for x in d].count("out") == 14 and [x[1] for x in d].count("in") == 15


def test_direction_whatsapp_ios_group(synth):
    cl, cid = synth
    assert _dirs(cl, cid, "Harbour Team") == [
        ("Harbour Team", "system"), ("Harbour Team", "system"), ("Harbour Team", "system"), ("Ravi Mehta", "in"),
        ("Laura Finch", "in"),          # "I added the invoice" is a user message, not a group event
        ("Sam Okoro", "out"), ("Sam Okoro", "out"), ("Harbour Team", "system")]


def test_direction_others(synth):
    cl, cid = synth
    assert _dirs(cl, cid, "Doc") == [("Sam O", "system"), ("Doc", "in"), ("Sam O", "out"), ("Doc", "in"),
                                     ("Sam O", "out")]
    assert _dirs(cl, cid, "Night shift") == [("Samuel Okoro", "system"), ("G", "in"), ("Samuel Okoro", "out"),
                                             ("Raju", "in")]
    assert _dirs(cl, cid, "Marco") == [("Marco", "in"), ("Sammy", "out"), ("Marco", "in")]
    assert _dirs(cl, cid, "Cousins") == [("Ade", "in"), ("Bola", "in"), ("Chidi", "in")]
    assert _dirs(cl, cid, "+447700900311") == [("+447700900311", "in"), ("(device owner)", "out"),
                                               ("+447700900311", "in")]


def test_message_fields(synth):
    cl, cid = synth
    c = _by_name(cl, cid)
    items = _msgs(cl, cid, c["Ravi Mehta"]["key"], page_size=1000)["items"]
    assert [x["seq"] for x in items] == list(range(30))
    assert items[0]["locator"] == "line=1" and items[3]["text"] == "msg 03\nsecond line of msg 03"
    assert items[1]["ts"] == "2024-03-01T09:01:00Z"
    assert items[8]["attachments"] == ["IMG-20240301-WA0008.jpg"]
    assert "attachments" not in items[7]
    doc = _msgs(cl, cid, c["Doc"]["key"])["items"]
    assert doc[3]["text"] == "Who talked?" and doc[4]["attachments"] == ["photos/photo_1@20-05-2024_07-34-00.jpg"]
    team = _msgs(cl, cid, c["Harbour Team"]["key"])["items"]
    assert team[6]["attachments"] == ["00000021-PHOTO-2024-02-01-09-04-00.jpg"]


def test_paging_and_windows(synth):
    cl, cid = synth
    key = _by_name(cl, cid)["Ravi Mehta"]["key"]
    allm = _msgs(cl, cid, key, page_size=1000)["items"]
    aid = {x["seq"]: x["artifact_id"] for x in allm}

    def seqs(**p):
        r = _msgs(cl, cid, key, **p)
        return [x["seq"] for x in r["items"]], r

    s, r = seqs(page=2, page_size=10)
    assert s == list(range(10, 20)) and r["total"] == 30 and r["offset"] == 10
    assert r["has_more_before"] and r["has_more_after"]
    assert seqs(around=aid[15], page_size=5)[0] == [13, 14, 15, 16, 17]
    assert seqs(around=aid[1], page_size=6)[0] == [0, 1, 2, 3, 4, 5]
    assert seqs(around=aid[29], page_size=6)[0] == [24, 25, 26, 27, 28, 29]
    s, r = seqs(before=aid[10], page_size=4)
    assert s == [6, 7, 8, 9] and r["offset"] == 6
    s, r = seqs(after=aid[25], page_size=10)
    assert s == [26, 27, 28, 29] and not r["has_more_after"] and r["has_more_before"]
    assert seqs(before=aid[0])[0] == []
    # search inside the conversation
    s, r = seqs(q="cash")
    assert s == list(CASH_SEQ) and r["total"] == 3 and r["hits"] == 3 and all(x["hit"] for x in r["items"])
    s, r = seqs(q="cash", around=aid[12], page_size=5)
    assert s == [10, 11, 12, 13, 14] and r["total"] == 30 and r["hits"] == 3
    assert [x["hit"] for x in r["items"]] == [False, False, True, False, False]
    s, r = seqs(q="name:ravi", page_size=100)
    assert s == list(range(1, 30, 2))              # sender scope
    s, r = seqs(q="ravi", page_size=100)
    assert s == []                                 # the chat/sender name alone is not message text
    s, r = seqs(q="-cash", page_size=100)
    assert len(s) == 27 and not set(CASH_SEQ) & set(s)
    s, r = seqs(q='"cash ready" OR "second line"', page_size=100)
    assert s == [3, 5, 12, 20]
    s, r = seqs(q="IMG*")
    assert s == [8]                                # attachment names are searchable
    # errors
    other = _by_name(cl, cid)["Marco"]
    oid = _msgs(cl, cid, other["key"])["items"][0]["artifact_id"]
    assert cl.get(f"/api/cases/{cid}/conversations/{key}/messages", params={"around": oid}).status_code == 404
    assert cl.get(f"/api/cases/{cid}/conversations/{key}/messages",
                  params={"around": aid[1], "after": aid[2]}).status_code == 400
    assert cl.get(f"/api/cases/{cid}/conversations/999999%3Anope/messages").status_code == 404
    # chat message -> its conversation (for "open in chat")
    r = cl.get(f"/api/cases/{cid}/artifacts/{aid[12]}/conversation").json()
    assert r["key"] == key and r["seq"] == 12


def test_key_encoding(synth):
    cl, cid = synth
    c = _by_name(cl, cid)["Ops #1 & 50% Co"]
    assert c["key"] == quote(f"{c['source_item_id']}:Ops #1 & 50% Co", safe="")
    direct = _msgs(cl, cid, c["key"])
    double = _msgs(cl, cid, quote(c["key"], safe=""))      # client encoded the already-encoded key again
    assert direct["total"] == double["total"] == 2
    assert [x["direction"] for x in direct["items"]] == ["in", "out"]


def test_chat_location_share_is_a_location(synth):
    cl, cid = synth
    res = cl.get(f"/api/cases/{cid}/locations", params={"source": "chat"}).json()
    assert res["total"] == 1
    loc = res["items"][0]
    assert (loc["lat"], loc["lon"], loc["sender"], loc["chat"]) == (51.9622, 1.3062, "Sam Okoro", "Ravi Mehta")
    assert loc["place"]["name"] == "Ipswich"


# ------------------------------------------------------------------ e-mail threads
def test_thread_reply_tree(synth):
    cl, cid = synth
    res = cl.post(f"/api/cases/{cid}/search", json={"q": "cat:email", "page_size": 100}).json()
    by = {}
    for it in res["items"]:
        by.setdefault(it["name"], []).append(it)
    assert sorted(by) == ["a.eml", "b.eml", "c.eml", "d.eml", "e.eml", "f.eml"] and len(by["b.eml"]) == 2
    a_id = by["a.eml"][0]["id"]
    t = cl.get(f"/api/cases/{cid}/items/{a_id}/thread").json()
    assert t["thread_id"] == min(x["id"] for v in by.values() for x in v)
    assert t["subject"] == "Shipment plan" and t["message_count"] == 6 and t["item_count"] == 7
    assert set(t["participants"]) == {"Alice <alice@x.test>", "Bob <bob@x.test>", "Carol <carol@x.test>"}
    rows = {(x["name"], x["is_duplicate"]): x for x in t["items"]}
    A, B, Bdup, C = rows[("a.eml", False)], rows[("b.eml", False)], rows[("b.eml", True)], rows[("c.eml", False)]
    D, E, F = rows[("d.eml", False)], rows[("e.eml", False)], rows[("f.eml", False)]
    assert [x["sent_at"] for x in t["items"]] == sorted(x["sent_at"] for x in t["items"])
    assert [(x["depth"]) for x in (A, B, Bdup, C, D, E, F)] == [0, 1, 1, 2, 1, 1, 0]
    assert [x["is_inclusive"] for x in (A, B, Bdup, C, D, E, F)] == [False, False, False, True, True, True, True]
    assert (B["in_reply_to_item"], C["in_reply_to_item"], D["in_reply_to_item"], E["in_reply_to_item"]) == \
        (A["item_id"], B["item_id"], A["item_id"], A["item_id"])        # replies point at the original copy
    assert Bdup["in_reply_to_item"] == A["item_id"] and Bdup["dup_of"] == B["item_id"]
    assert (B["reply_basis"], E["reply_basis"], F["reply_basis"], A["reply_basis"]) == \
        ("in_reply_to", "references", None, None)
    assert E["parent_missing"] and not B["parent_missing"] and not F["parent_missing"] and not A["parent_missing"]
    assert C["attachment_count"] == 1 and A["attachment_count"] == 0
    assert B["snippet"] == "Agreed." and C["snippet"] == "Great, see the plan." and A["snippet"] == "Plan: ship on Tuesday."
    assert (D["from"], D["from_name"], D["to"], D["cc"]) == ("carol@x.test", "Carol", ["alice@x.test"], ["bob@x.test"])
    assert D["custodian"] == "Sam Okoro" and C["message_id"] == "<c@x.test>"
    t2 = cl.get(f"/api/cases/{cid}/threads/{t['thread_id']}").json()
    assert t2["items"] == t["items"] and "item_id" not in t2
    assert cl.get(f"/api/cases/{cid}/threads/999999").status_code == 404
    chat_item = _by_name(cl, cid)["Ravi Mehta"]["source_item_id"]
    assert cl.get(f"/api/cases/{cid}/items/{chat_item}/thread").status_code == 404


def test_snippet_rules():
    text = ("From: A <a@x>\nTo: b@x\nDate: 2024-03-01T10:00:00Z\nSubject: s\nAttachments: x.pdf\n\n"
            "Hello Bob,\n> quoted line\nsee attached.\n\nOn Mon, 4 Mar 2024, Bob wrote:\n> older\n")
    assert snippet(text) == "Hello Bob, see attached."
    fwd = "From: a@x\nSubject: Fwd\n\nFYI below\n\n---------- Forwarded message ---------\nFrom: c@x\nSubject: s\n\nbody"
    assert snippet(fwd) == "FYI below"
    outlook = "From: a@x\nSubject: RE\n\nDone.\n\nFrom: Ravi Mehta <r@x>\nSent: Tuesday, 21 May 2024 08:15\nTo: L"
    assert snippet(outlook) == "Done."
    assert snippet("From: a@x\nSubject: s\n\n" + "word " * 200).endswith("…")
    assert len(snippet("From: a@x\nSubject: s\n\n" + "word " * 200)) == 240
    assert snippet(None) == "" and snippet("plain text without header") == "plain text without header"


# ------------------------------------------------------------------ demo case
@pytest.mark.slow
def test_demo_conversations_and_threads(tmp_path_factory):
    sys.path.insert(0, ROOT)
    from demo import story
    ws, cid = demo_case(tmp_path_factory)
    with TestClient(create_app(ws)) as cl:
        convs = {c["display_name"]: c for c in cl.get(f"/api/cases/{cid}/conversations").json()["items"]}
        assert set(convs) == {"Ravi Mehta", "Laura Finch", "Raju Driver", "Harbour Team", "Doc"}
        assert all(c["custodian"] == "Sam Okoro" for c in convs.values())
        assert {k: (c["owner"], c["owner_basis"]) for k, c in convs.items()} == {
            "Ravi Mehta": ("Sam Okoro", "custodian"), "Laura Finch": ("Sam Okoro", "custodian"),
            "Raju Driver": ("Sam Okoro", "custodian"), "Harbour Team": ("Sam Okoro", "custodian"),
            "Doc": ("Sam O", "one_to_one_export")}
        for name, lines in (("Ravi Mehta", story.WA_RAVI), ("Laura Finch", story.WA_LAURA),
                            ("Raju Driver", story.WA_RAJU), ("Harbour Team", story.WA_GROUP),
                            ("Doc", story.TELEGRAM_DOC)):
            m = cl.get(f"/api/cases/{cid}/conversations/{convs[name]['key']}/messages",
                       params={"page_size": 1000}).json()["items"]
            dirs = [x["direction"] for x in m]
            # every message the custodian (Sam) wrote in the story is 'out', everything else 'in'
            assert dirs.count("out") == sum(1 for _, who, _ in lines if who == "sam"), name
            assert dirs.count("in") == sum(1 for _, who, _ in lines if who != "sam"), name
            assert dirs.count("system") == len(m) - len(lines) == (0 if name == "Harbour Team" else 1), name
        # thread "Problem at the gate": 4 messages, 7 copies across mailboxes
        hit = cl.post(f"/api/cases/{cid}/search", json={"q": '"Problem at the gate" cat:email',
                                                        "page_size": 5}).json()
        t = cl.get(f"/api/cases/{cid}/items/{hit['items'][0]['id']}/thread").json()
        assert t["subject"] == "Problem at the gate" and t["message_count"] == 4
        originals = [x for x in t["items"] if not x["is_duplicate"]]
        assert [x["depth"] for x in originals] == [0, 1, 2, 3]
        assert [x["is_inclusive"] for x in originals] == [False, False, False, True]
        assert originals[0]["from"] == "sam.okoro@harbourline.test"
        assert originals[1]["snippet"].startswith("Delete the WhatsApp group now.")
        assert originals[3]["snippet"].startswith("Done. Secure ledger saved in Finance/Private.")
        assert "Original Message" not in originals[3]["snippet"]
