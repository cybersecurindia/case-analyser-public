"""Android app decoders on SYNTHETIC fixtures: Telegram cache4.db (TL records built here), Instagram direct.db,
Messenger threads_db2 / msys, Truecaller tc.db, Gmail bigTopDataDB, Google Maps, PhonePe, Paytm, Google Pay."""
from __future__ import annotations

import io
import json
import sqlite3
import struct
import zlib

import pytest

from analyser.extract.parsers import mobile
from analyser.extract.parsers.mobile.android import telegram as TG
from analyser.extract.parsers.socials import protobuf as PB

T0 = 1710000000           # seconds


def _sql(tmp_path, name, script, inserts, **ctx):
    p = str(tmp_path / name)
    con = sqlite3.connect(p)
    con.executescript(script)
    for q, a in inserts:
        con.execute(q, a)
    con.commit()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    r = mobile.run_sqlite(con, tables, 100000, mobile.Ctx(name=name, **ctx))
    con.close()
    return r


def _by(arts, t):
    return [a for a in arts if a["type"] == t]


# ----------------------------------------------------------------------------- Telegram TL records
def tl_str(s: str) -> bytes:
    b = s.encode("utf-8")
    if len(b) < 254:
        out = bytes([len(b)]) + b
    else:
        out = b"\xfe" + len(b).to_bytes(3, "little") + b
    return out + b"\x00" * ((4 - len(out) % 4) % 4)


def peer_user(uid: int) -> bytes:
    return struct.pack("<Iq", 0x59511722, uid)


def peer_chat(cid: int) -> bytes:
    return struct.pack("<Iq", 0x36C6019A, cid)


def tl_message(mid: int, date: int, text: str, from_uid=None, peer=None, media: bytes = b"", path: str | None = None,
               constructor=0x38116EE0, flags2=False) -> bytes:
    flags = (1 << 8 if from_uid else 0) | (1 << 9 if media else 0)
    b = struct.pack("<II", constructor, flags) + (struct.pack("<I", 0) if flags2 else b"") + struct.pack("<i", mid)
    if from_uid:
        b += peer_user(from_uid)
    b += peer or peer_user(1)
    b += struct.pack("<i", date) + tl_str(text) + media
    if path:
        b += tl_str(path)
    return b


def geo_media(lat: float, lon: float) -> bytes:
    return struct.pack("<IIIddq", 0x56E0D474, 0xB2A2F663, 0, lon, lat, 0)


def test_tl_decoding_units():
    rec = tl_message(5, T0, "hello", from_uid=777, flags2=False)
    d = TG.decode_message(rec, T0)
    assert d["text"] == "hello" and d["from"] == ("user", 777)
    rec2 = tl_message(6, T0 + 1, "x" * 300, from_uid=777, constructor=0x7600B9D3, flags2=True)
    assert TG.decode_message(rec2, T0 + 1)["text"] == "x" * 300
    rec3 = tl_message(7, T0 + 2, "", media=geo_media(19.076, 72.8777), path="/storage/emulated/0/Telegram/a.jpg")
    d3 = TG.decode_message(rec3, T0 + 2)
    assert d3["media_type"] == "location" and d3["lat"] == pytest.approx(19.076)
    assert d3["media_path"] == "/storage/emulated/0/Telegram/a.jpg"
    svc = struct.pack("<III", 0x7A800E0A, 0, 9) + b"\x00" * 24
    assert TG.decode_message(svc, T0)["service"]
    assert TG.tl_string(b"\x03ab\xff", 0) is None      # invalid UTF-8 rejected


def test_telegram_cache4(tmp_path):
    script = """
    CREATE TABLE users (uid INTEGER PRIMARY KEY, name TEXT, status INTEGER, data BLOB);
    CREATE TABLE chats (uid INTEGER PRIMARY KEY, name TEXT, data BLOB);
    CREATE TABLE dialogs (did INTEGER PRIMARY KEY, date INTEGER, unread_count INTEGER, last_mid INTEGER);
    CREATE TABLE messages_v2 (mid INTEGER, uid INTEGER, read_state INTEGER, send_state INTEGER, date INTEGER,
                              data BLOB, out INTEGER, ttl INTEGER, media INTEGER, PRIMARY KEY (mid, uid));
    CREATE TABLE user_contacts_v7 (key TEXT PRIMARY KEY, uid INTEGER, fname TEXT, sname TEXT, imported INTEGER);
    CREATE TABLE user_phones_v7 (key TEXT, phone TEXT, sphone TEXT, deleted INTEGER);
    """
    ins = [("INSERT INTO users VALUES (777,'priya sharma;;;priya_s',0,NULL)", ()),
           ("INSERT INTO users VALUES (888,'arjun mehta;;;',0,NULL)", ()),
           ("INSERT INTO chats VALUES (4001,'college friends',NULL)", ()),
           ("INSERT INTO user_contacts_v7 VALUES ('k1',888,'Arjun','Mehta',1)", ()),
           ("INSERT INTO user_phones_v7 VALUES ('k1','919000000088','0088',0)", ()),
           ("INSERT INTO messages_v2 VALUES (1,777,1,0,?,?,0,0,0)", (T0, tl_message(1, T0, "Hi there", from_uid=777))),
           ("INSERT INTO messages_v2 VALUES (2,777,1,0,?,?,1,0,0)", (T0 + 60, tl_message(2, T0 + 60, "Hello Priya",
                                                                                         from_uid=999))),
           ("INSERT INTO messages_v2 VALUES (3,-4001,1,0,?,?,0,0,1)",
            (T0 + 120, tl_message(3, T0 + 120, "meet here", from_uid=888, peer=peer_chat(4001),
                                  media=geo_media(28.61, 77.21)))),
           ("INSERT INTO messages_v2 VALUES (4,777,1,0,?,?,0,0,0)", (T0 + 180, b"\x01\x02"))]
    arts, comms, meta = _sql(tmp_path, "cache4.db", script, ins)
    assert meta["app"] == "Telegram" and meta["schema"] == "messages_v2"
    msgs = _by(arts, "chat.message")
    assert msgs[0]["data"]["sender"] == "@priya_s" and msgs[0]["data"]["text"] == "Hi there"
    assert msgs[0]["data"]["chat_type"] == "personal_chat" and msgs[0]["data"]["direction"] == "in"
    assert msgs[1]["data"]["sender"] == "(device owner)" and msgs[1]["data"]["chat"] == "@priya_s"
    g = msgs[2]["data"]
    assert g["chat"] == "College Friends" and g["sender"] == "Arjun Mehta" and g["chat_type"] == "group"
    assert g["media_type"] == "location" and g["lat"] == pytest.approx(28.61)
    assert msgs[3]["data"]["decode_note"] and msgs[3]["data"]["text"] == ""
    assert len(_by(arts, "media.gps")) == 1
    arjun = [c for c in _by(arts, "contact") if c["data"].get("telegram_id") == 888][0]["data"]
    assert arjun["phones"] == ["+919000000088"]
    assert any(c["recipient"] == "group:College Friends" for c in comms)


# ----------------------------------------------------------------------------- Meta
def test_instagram_direct(tmp_path):
    info = {"thread_title": "", "users": [{"pk": 501, "username": "rohit.v", "full_name": "Rohit V"}]}
    arts, comms, meta = _sql(tmp_path, "direct.db", """
        CREATE TABLE session (user_id TEXT);
        CREATE TABLE threads (_id INTEGER PRIMARY KEY, thread_id TEXT, thread_info TEXT, last_activity_time INTEGER);
        CREATE TABLE messages (_id INTEGER PRIMARY KEY, user_id TEXT, thread_id TEXT, timestamp INTEGER,
                               message_type TEXT, text TEXT, message TEXT);""",
        [("INSERT INTO session VALUES ('100')", ()),
         ("INSERT INTO threads VALUES (1,'t1',?,0)", (json.dumps(info),)),
         ("INSERT INTO messages VALUES (1,'501','t1',?, 'text','hey',?)",
          (T0 * 1000000, json.dumps({"user_id": 501, "item_id": "i1"}))),
         ("INSERT INTO messages VALUES (2,'100','t1',?, 'media',NULL,?)",
          ((T0 + 5) * 1000000, json.dumps({"user_id": 100, "media": {"image_versions2": {"candidates": [
              {"url": "https://cdn.example/x.jpg"}]}}})))])
    assert meta["owner_id"] == "100"
    m = _by(arts, "chat.message")
    assert m[0]["data"]["sender"] == "rohit.v" and m[0]["data"]["direction"] == "in" and m[0]["ts"] == T0
    assert m[1]["data"]["direction"] == "out" and m[1]["data"]["media_url"] == "https://cdn.example/x.jpg"
    assert comms and comms[0]["recipient"] == "(device owner)"


def test_messenger_threads_db2_and_msys(tmp_path):
    arts, comms, meta = _sql(tmp_path, "threads_db2", """
        CREATE TABLE threads (thread_key TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE messages (msg_id TEXT, thread_key TEXT, timestamp_ms INTEGER, text TEXT, sender TEXT,
                               attachments TEXT, shares TEXT, msg_type INTEGER,
                               generic_admin_message_extensible_data TEXT);""",
        [("INSERT INTO threads VALUES ('ONE_TO_ONE:1:2','')", ()),
         ("INSERT INTO messages VALUES ('m1','ONE_TO_ONE:1:2',?,'namaste',?,'[{\"filename\":\"a.jpg\"}]',NULL,0,NULL)",
          (T0 * 1000, json.dumps({"user_key": "FACEBOOK:2", "name": "Kavya Rao"}))),
         ("INSERT INTO messages VALUES ('m2','ONE_TO_ONE:1:2',?,NULL,?,NULL,NULL,0,?)",
          ((T0 + 9) * 1000, json.dumps({"user_key": "FACEBOOK:2", "name": "Kavya Rao"}),
           json.dumps({"caller_id": "2", "call_duration": 42, "video": False})))])
    assert _by(arts, "chat.message")[0]["data"]["sender"] == "Kavya Rao"
    assert _by(arts, "chat.message")[0]["data"]["attachment"] == ["a.jpg"]
    assert _by(arts, "phone.call")[0]["data"]["duration_s"] == 42
    arts, comms, meta = _sql(tmp_path, "msys_database_100", """
        CREATE TABLE _user_info (facebook_user_id INTEGER);
        CREATE TABLE contacts (id INTEGER PRIMARY KEY, name TEXT, username TEXT);
        CREATE TABLE threads (thread_key INTEGER PRIMARY KEY, thread_name TEXT);
        CREATE TABLE participants (thread_key INTEGER, contact_id INTEGER);
        CREATE TABLE attachments (message_id TEXT, filename TEXT, playable_url TEXT, playable_url_mime_type TEXT,
                                  title_text TEXT);
        CREATE TABLE messages (message_id TEXT, thread_key INTEGER, timestamp_ms INTEGER, sender_id INTEGER, text TEXT,
                               is_admin_message INTEGER);""",
        [("INSERT INTO _user_info VALUES (100)", ()), ("INSERT INTO contacts VALUES (100,'Me',NULL)", ()),
         ("INSERT INTO contacts VALUES (2,'Kavya Rao','kavya')", ()), ("INSERT INTO threads VALUES (9,NULL)", ()),
         ("INSERT INTO participants VALUES (9,100)", ()), ("INSERT INTO participants VALUES (9,2)", ()),
         ("INSERT INTO attachments VALUES ('mm2','v.mp4','https://cdn.example/v','video/mp4',NULL)", ()),
         ("INSERT INTO messages VALUES ('mm1',9,?,2,'hi',0)", (T0 * 1000,)),
         ("INSERT INTO messages VALUES ('mm2',9,?,100,'',0)", ((T0 + 1) * 1000,))])
    m = _by(arts, "chat.message")
    assert m[0]["data"]["chat"] == "Kavya Rao" and m[0]["data"]["direction"] == "in"
    assert m[1]["data"]["direction"] == "out" and m[1]["data"]["attachment"] == ["v.mp4"]
    assert comms[1]["recipient"] == "Kavya Rao"
    assert [c["data"]["name"] for c in _by(arts, "contact")] == ["Kavya Rao"]


# ----------------------------------------------------------------------------- Truecaller / Gmail / Maps
def test_truecaller(tmp_path):
    arts, _, meta = _sql(tmp_path, "tc.db", """
        CREATE TABLE history (_id INTEGER PRIMARY KEY, timestamp INTEGER, duration INTEGER, normalized_number TEXT,
                              raw_number TEXT, cached_name TEXT, type INTEGER, action INTEGER);
        CREATE TABLE raw_contact (_id INTEGER PRIMARY KEY, contact_name TEXT, contact_default_number TEXT,
                                  contact_spam_score INTEGER, contact_spam_type TEXT, is_suspected_fraud INTEGER,
                                  contact_search_time INTEGER, insert_timestamp INTEGER);""",
        [("INSERT INTO history VALUES (1,?,30,'+919000000555','09000000555','Loan Offer Spam',1,0)", (T0 * 1000,)),
         ("INSERT INTO raw_contact VALUES (1,'Loan Offer Spam','+919000000555',87,'1',1,?,?)", (T0 * 1000, T0))])
    assert meta["calls"] == 1 and meta["caller_id_records"] == 1
    c = _by(arts, "contact")[0]
    assert c["data"]["spam_score"] == 87 and "[spam]" in c["title"] and c["data"]["suspected_fraud"]
    assert "direction" not in _by(arts, "phone.call")[0]["data"]


def test_gmail_bigtop(tmp_path):
    body = PB.field(6, PB.field(2, PB.field(3, PB.field(2, "<p>Invoice &amp; details</p><script>x()</script>"))))
    proto = (PB.field(1, PB.field(2, "me@example.com") + PB.field(3, "Me")) + PB.field(5, "Invoice 42") +
             PB.field(8, "<abc@example.com>") + PB.field(11, PB.field(15, "Vendor") + PB.field(17, "vendor@example.org"))
             + body + PB.field(17, T0 * 1000))
    blob = b"\x01" + zlib.compress(proto)
    arts, _, meta = _sql(tmp_path, "bigTopDataDB.12345", """
        CREATE TABLE item_messages (row_id INTEGER PRIMARY KEY, server_perm_id TEXT, items_row_id INTEGER,
                                    zipped_message_proto BLOB);""",
        [("INSERT INTO item_messages VALUES (1,'msg-f:1',1,?)", (blob,)),
         ("INSERT INTO item_messages VALUES (2,'msg-f:2',1,?)", (b"\x01garbage",))])
    d = arts[0]["data"]
    assert d["subject"] == "Invoice 42" and d["reply_to"] == "vendor@example.org" and arts[0]["ts"] == T0
    assert d["body"] == "Invoice & details" and d["message_id"] == "<abc@example.com>"
    assert meta["undecodable"] == 1 and arts[0]["category"] == "Email"


def test_google_maps(tmp_path):
    item = PB.field(6, PB.field(7, "Home") + PB.field(2, "12 MG Road, Bengaluru") + PB.field(6, "https://maps.example/x"))
    arts, _, _ = _sql(tmp_path, "gmm_myplaces.db", """
        CREATE TABLE sync_item (corpus INTEGER, key_string TEXT, timestamp INTEGER, latitude INTEGER,
                                longitude INTEGER, sync_item BLOB);""",
        [("INSERT INTO sync_item VALUES (1,'k1',?,12971599,77594566,?)", (T0 * 1000, item))])
    assert arts[0]["data"]["lat"] == pytest.approx(12.971599) and arts[0]["data"]["name"] == "Home"
    assert arts[0]["type"] == "maps.place"
    arts, _, _ = _sql(tmp_path, "gmm_storage.db", "CREATE TABLE gmm_storage_table (_key_pri INTEGER, _data BLOB);",
                      [("INSERT INTO gmm_storage_table VALUES (1, ?)",
                        (b"\x00\x12/dir/12.9716,77.5946/13.0827,80.2707/data=!4m2\x00",))])
    assert arts[0]["data"]["lat"] == pytest.approx(12.9716) and arts[0]["data"]["to_lat"] == pytest.approx(13.0827)
    entry = PB.field(2, T0 * 1000000) + PB.field(4, PB.field(1, "chai point") +
                                                 PB.field(5, PB.field(3, 12.97) + PB.field(4, 77.59)))
    data = b"\x00" * 8 + PB.field(1, entry)
    op = lambda: io.BytesIO(data)  # noqa: E731
    arts, _, _ = mobile.run_file(op, data, len(data), 1000, mobile.Ctx(
        name="new_recent_history_cache_search.cs",
        path="/data/data/com.google.android.apps.maps/files/new_recent_history_cache_search.cs"))
    assert arts[0]["data"]["query"] == "chai point" and arts[0]["ts"] == T0 and arts[0]["data"]["lat"] == 12.97


# ----------------------------------------------------------------------------- payments
def test_phonepe(tmp_path):
    tstore = {"amount": 25050, "to": [{"name": "Sharma General Store", "vpa": "sharmastore@ybl", "type": "MERCHANT"}],
              "context": {"message": "groceries", "transferMode": "PEER_TO_MERCHANT"}, "globalPaymentId": "G1"}
    rx = {"amount": 100000, "from": [{"name": "Anil", "fullVpa": "anil@okaxis", "phone": "+919000000123"}]}
    arts, _, meta = _sql(tmp_path, "phonepe_core", """
        CREATE TABLE accounts (_id INTEGER PRIMARY KEY, account_id TEXT, account_holder_name TEXT, account_no TEXT,
                               bank_id TEXT, account_ifsc TEXT, account_type TEXT, is_primary INTEGER, vpas TEXT);
        CREATE TABLE vpa_v2 (account_id TEXT, vpa TEXT, psp TEXT, created_at INTEGER);
        CREATE TABLE transaction_core (transaction_id TEXT, timestamp_created INTEGER, timestamp_updated INTEGER,
                                       type TEXT, state TEXT, tstore_data TEXT, instruments TEXT,
                                       payment_reference TEXT);""",
        [("INSERT INTO accounts VALUES (1,'A1','TEST USER','XXXXXX1234','SBIN','SBIN0000001','SAVINGS',1,NULL)", ()),
         ("INSERT INTO vpa_v2 VALUES ('A1','testuser','ybl',?)", (T0 * 1000,)),
         ("INSERT INTO transaction_core VALUES ('T1',?,?,'SENT_PAYMENT','COMPLETED',?,?,'R1')",
          (T0 * 1000, T0 * 1000, json.dumps(tstore),
           json.dumps([{"type": "ACCOUNT", "amount": 25050, "accountNumber": "XXXXXX1234", "utr": "406912345678"}]))),
         ("INSERT INTO transaction_core VALUES ('T2',?,?,'RECEIVED_PAYMENT','COMPLETED',?,'[]',NULL)",
          ((T0 + 60) * 1000, 0, json.dumps(rx)))])
    acc = _by(arts, "finance.account")[0]["data"]
    assert acc["vpas"] == ["testuser@ybl"] and acc["ifsc"] == "SBIN0000001"
    tx = _by(arts, "finance.transaction")
    assert tx[0]["data"]["amount"] == 250.5 and tx[0]["data"]["direction"] == "debit"
    assert tx[0]["data"]["vpa"] == "sharmastore@ybl" and tx[0]["data"]["utr"] == "406912345678"
    assert tx[1]["data"]["direction"] == "credit" and tx[1]["data"]["amount"] == 1000.0
    assert tx[1]["data"]["counterparty_phone"] == "+919000000123" and tx[0]["category"] == "Financial"


def test_paytm(tmp_path):
    arts, _, _ = _sql(tmp_path, "passbook.db", """
        CREATE TABLE UthListingEntity (id INTEGER PRIMARY KEY, txnDate INTEGER, amount TEXT, secondPartyInfo TEXT,
            txnType INTEGER, statusKey INTEGER, narration TEXT, txnId TEXT, searchableStrings TEXT, mobileNumber TEXT,
            countryCode TEXT);""",
        [("INSERT INTO UthListingEntity VALUES (1,?,'499.00',?,1,2,'rent share','X1','Ravi,406912340000,9000000001',"
          "'9000000001','91')", (T0 * 1000, json.dumps({"name": "Ravi", "identifier": "ravi@paytm"})))])
    d = arts[0]["data"]
    assert d["amount"] == 499.0 and d["direction"] == "debit" and d["upi_ref"] == "406912340000"
    assert d["counterparty_identifier"] == "ravi@paytm" and d["status"] == "completed"


def test_google_pay(tmp_path):
    money = PB.field(1, "INR") + PB.field(2, 350) + PB.field(3, 500000000)
    txn = PB.field(1, 987654) + PB.field(2, T0 * 1000) + PB.field(3, money) + PB.field(5, PB.field(1, 10)) + \
        PB.field(9, PB.field(8, PB.field(1, "Meena") + PB.field(5, PB.field(1, "meena@okhdfcbank"))))
    acct = lambda vpa, bank: PB.field(10000, PB.field(1, vpa) + PB.field(2, "XX99") + PB.field(6, bank))  # noqa: E731
    leg = PB.field(1, "406977770000") + PB.field(4, acct("me@okicici", "ICICI")) + \
        PB.field(5, acct("meena@okhdfcbank", "HDFC"))
    pay = PB.field(1, txn) + PB.field(2, PB.field(1, "tea")) + PB.field(7, PB.field(2, leg)) + PB.field(13, 2)
    card = PB.field(2, PB.field(50, pay))
    arts, _, meta = _sql(tmp_path, "data.db", """
        CREATE TABLE conversation_card (card_id TEXT, paisa_conversation_card BLOB, card_creation_timestamp INTEGER);""",
        [("INSERT INTO conversation_card VALUES ('c1',?,?)", (card, T0 * 1000)),
         ("INSERT INTO conversation_card VALUES ('c1:original_peer',?,?)", (card, T0 * 1000)),
         ("INSERT INTO conversation_card VALUES ('c2',?,?)", (PB.field(2, PB.field(3, "hello")), T0 * 1000))])
    assert meta["transactions"] == 1
    d = arts[0]["data"]
    assert d["amount"] == 350.5 and d["direction"] == "debit" and d["status"] == "completed"
    assert d["vpa"] == "meena@okhdfcbank" and d["own_vpa"] == "me@okicici" and d["upi_ref"] == "406977770000"
    assert d["card_id"] == "c1" and arts[0]["ts"] == T0
