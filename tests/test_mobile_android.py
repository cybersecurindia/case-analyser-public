"""Android app decoders (analyser/extract/parsers/mobile/android): WhatsApp, telephony providers, UPI SMS.

Every fixture is SYNTHETIC: SQLite databases are created here with the published schemas (AOSP providers, ALEAPP
schema notes for app databases), fictional names, numbers from unallocated ranges and made-up references.
"""
from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import struct
import zlib

import pytest

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers import mobile
from analyser.extract.parsers.mobile.android import _finance as FIN
from analyser.extract.parsers.mobile.android import whatsapp_backup as WB
from analyser.extract.parsers.socials import protobuf as PB

T0 = 1710000000000          # 2024-03-09T16:00:00Z in ms


def _db(tmp_path, name: str, script: str, rows: list[tuple[str, tuple]]) -> str:
    p = str(tmp_path / name)
    con = sqlite3.connect(p)
    con.executescript(script)
    for sql, args in rows:
        con.execute(sql, args)
    con.commit()
    con.close()
    return p


def _run(db_path: str, **ctx):
    con = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return mobile.run_sqlite(con, tables, 100000, mobile.Ctx(**ctx))
    finally:
        con.close()


def _by(arts, t):
    return [a for a in arts if a["type"] == t]


# ----------------------------------------------------------------------------- WhatsApp modern msgstore
WA_MODERN = """
CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT, agent INTEGER, device INTEGER, type INTEGER,
                  raw_string TEXT);
CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, hidden INTEGER, subject TEXT, created_timestamp INTEGER);
CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER, key_id TEXT,
                      sender_jid_row_id INTEGER, status INTEGER, timestamp INTEGER, received_timestamp INTEGER,
                      receipt_server_timestamp INTEGER, message_type INTEGER, text_data TEXT, starred INTEGER);
CREATE TABLE message_media (message_row_id INTEGER PRIMARY KEY, chat_row_id INTEGER, file_path TEXT,
                            file_size INTEGER, mime_type TEXT, media_name TEXT, media_duration INTEGER,
                            file_hash TEXT, message_url TEXT, width INTEGER, height INTEGER);
CREATE TABLE message_location (message_row_id INTEGER PRIMARY KEY, chat_row_id INTEGER, latitude REAL,
                               longitude REAL, place_name TEXT, place_address TEXT);
CREATE TABLE message_quoted (message_row_id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER,
                             sender_jid_row_id INTEGER, key_id TEXT, timestamp INTEGER, message_type INTEGER,
                             text_data TEXT);
CREATE TABLE message_revoked (message_row_id INTEGER PRIMARY KEY, revoked_key_id TEXT, admin_jid_row_id INTEGER,
                              revoke_timestamp INTEGER);
CREATE TABLE message_forwarded (message_row_id INTEGER PRIMARY KEY, forward_score INTEGER);
CREATE TABLE message_thumbnail (message_row_id INTEGER PRIMARY KEY, thumbnail BLOB);
CREATE TABLE message_system (message_row_id INTEGER PRIMARY KEY, action_type INTEGER);
CREATE TABLE message_add_on (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER, key_id TEXT,
                             sender_jid_row_id INTEGER, parent_message_row_id INTEGER, timestamp INTEGER);
CREATE TABLE message_add_on_reaction (message_add_on_row_id INTEGER PRIMARY KEY, reaction TEXT);
CREATE TABLE call_log (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, from_me INTEGER, call_id TEXT,
                       timestamp INTEGER, video_call INTEGER, duration INTEGER, call_result INTEGER,
                       bytes_transferred INTEGER, group_jid_row_id INTEGER);
CREATE TABLE group_participant_user (_id INTEGER PRIMARY KEY, group_jid_row_id INTEGER, user_jid_row_id INTEGER,
                                     rank INTEGER, pending INTEGER);
CREATE TABLE jid_map (lid_row_id INTEGER PRIMARY KEY, jid_row_id INTEGER);
"""


def wa_modern(tmp_path, name="msgstore.db"):
    r = [
        ("INSERT INTO jid VALUES (1,'919000000001','s.whatsapp.net',0,0,0,'919000000001@s.whatsapp.net')", ()),
        ("INSERT INTO jid VALUES (2,'120363000000000001','g.us',0,0,1,'120363000000000001@g.us')", ()),
        ("INSERT INTO jid VALUES (3,'919000000002','s.whatsapp.net',0,0,0,'919000000002@s.whatsapp.net')", ()),
        ("INSERT INTO jid VALUES (4,'555000111','lid',0,0,0,'555000111@lid')", ()),
        ("INSERT INTO jid VALUES (5,'919000000003','s.whatsapp.net',0,0,0,'919000000003@s.whatsapp.net')", ()),
        ("INSERT INTO jid_map VALUES (4, 5)", ()),
        ("INSERT INTO chat VALUES (1,1,0,NULL,?)", (T0 - 86400000,)),
        ("INSERT INTO chat VALUES (2,2,0,'Cricket Club',?)", (T0 - 3 * 86400000,)),
        # 1:1 chat
        ("INSERT INTO message VALUES (10,1,0,'K10',0,0,?,?,NULL,0,'Hello from Ravi',0)", (T0, T0 + 1000)),
        ("INSERT INTO message VALUES (11,1,1,'K11',0,13,?,0,NULL,0,'Hi Ravi',1)", (T0 + 60000,)),
        ("INSERT INTO message VALUES (12,1,0,'K12',0,0,?,0,NULL,1,'look at this',0)", (T0 + 120000,)),
        ("INSERT INTO message_media VALUES (12,1,'Media/WhatsApp Images/IMG-20240309-WA0001.jpg',2048,'image/jpeg',"
         "NULL,0,'q1w2e3r4==','https://mmg.example/x',640,480)", ()),
        ("INSERT INTO message_thumbnail VALUES (12, x'ffd8')", ()),
        ("INSERT INTO message VALUES (13,1,1,'K13',0,13,?,0,NULL,0,'replying',0)", (T0 + 180000,)),
        ("INSERT INTO message_quoted VALUES (13,1,0,0,'K10',?,0,'Hello from Ravi')", (T0,)),
        ("INSERT INTO message VALUES (14,1,0,'K14',0,0,?,0,NULL,15,NULL,0)", (T0 + 240000,)),
        ("INSERT INTO message_revoked VALUES (14,'K14',NULL,?)", (T0 + 250000,)),
        ("INSERT INTO message VALUES (15,1,0,'K15',0,0,?,0,NULL,5,NULL,0)", (T0 + 300000,)),
        ("INSERT INTO message_location VALUES (15,1,28.6139,77.2090,'India Gate','Rajpath, New Delhi')", ()),
        ("INSERT INTO message VALUES (16,1,1,'K16',0,13,?,0,NULL,0,'fwd text',0)", (T0 + 360000,)),
        ("INSERT INTO message_forwarded VALUES (16, 1)", ()),
        ("INSERT INTO message_add_on VALUES (1,1,0,'R1',0,11,?)", (T0 + 70000,)),
        ("INSERT INTO message_add_on_reaction VALUES (1,'👍')", ()),
        # group chat
        ("INSERT INTO message VALUES (20,2,0,'K20',3,0,?,0,NULL,0,'Match at 5?',0)", (T0 + 400000,)),
        ("INSERT INTO message VALUES (21,2,1,'K21',0,13,?,0,NULL,0,'Yes',0)", (T0 + 460000,)),
        ("INSERT INTO message VALUES (22,2,0,'K22',4,0,?,0,NULL,0,'Count me in',0)", (T0 + 520000,)),
        ("INSERT INTO message VALUES (23,2,0,'K23',3,0,?,0,NULL,7,NULL,0)", (T0 + 10,)),
        ("INSERT INTO message_system VALUES (23, 12)", ()),
        ("INSERT INTO group_participant_user VALUES (1,2,3,0,0)", ()),
        ("INSERT INTO group_participant_user VALUES (2,2,4,2,0)", ()),
        ("INSERT INTO group_participant_user VALUES (3,2,0,1,0)", ()),
        # calls
        ("INSERT INTO call_log VALUES (1,1,1,'C1',?,0,125,5,1000,NULL)", (T0 + 600000,)),
        ("INSERT INTO call_log VALUES (2,3,0,'C2',?,1,0,2,0,NULL)", (T0 + 700000,)),
    ]
    return _db(tmp_path, name, WA_MODERN, r)


def test_whatsapp_modern_messages(tmp_path):
    arts, comms, meta = _run(wa_modern(tmp_path))
    assert meta["app"] == "WhatsApp" and meta["schema"] == "msgstore (modern)"
    msgs = {a["locator"].rsplit(":", 1)[1]: a["data"] for a in _by(arts, "chat.message")}
    assert msgs["10"]["sender"] == "+919000000001" and msgs["10"]["direction"] == "in"
    assert msgs["10"]["chat"] == "+919000000001" and msgs["10"]["time_basis"] == "utc"
    assert msgs["10"]["ts_raw"] == str(T0)
    assert msgs["11"]["sender"] == "(device owner)" and msgs["11"]["direction"] == "out" and msgs["11"]["starred"]
    assert msgs["11"]["reactions"][0]["reaction"] == "👍"
    m12 = msgs["12"]
    assert m12["attachment"].endswith("IMG-20240309-WA0001.jpg") and m12["media_mime"] == "image/jpeg"
    assert m12["thumbnail_stored"] and m12["media_type"] == "image"
    assert msgs["13"]["reply_to"]["text"] == "Hello from Ravi" and msgs["13"]["reply_to"]["key_id"] == "K10"
    assert msgs["14"]["revoked"] and msgs["14"]["message_type_raw"] == 15
    assert msgs["15"]["lat"] == pytest.approx(28.6139) and msgs["15"]["place_name"] == "India Gate"
    assert msgs["16"]["forwarded"]
    # group: subject as chat, sender jid, LID mapped to the phone-number jid
    assert msgs["20"]["chat"] == "Cricket Club" and msgs["20"]["sender"] == "+919000000002"
    assert msgs["20"]["chat_type"] == "group"
    assert msgs["22"]["sender"] == "+919000000003" and msgs["22"]["sender_lid"] == "555000111@lid"
    assert msgs["23"]["sender"] == "(system)" and "direction" not in msgs["23"]
    assert msgs["23"]["action"] == "participant added"
    gps = _by(arts, "media.gps")
    assert len(gps) == 1 and gps[0]["data"]["lat"] == pytest.approx(28.6139)
    calls = _by(arts, "phone.call")
    assert len(calls) == 2
    c1 = calls[0]["data"]
    assert c1["direction"] == "out" and c1["duration_s"] == 125 and c1["status"] == "answered"
    assert calls[1]["data"]["video"] is True and calls[1]["data"]["number"] == "+919000000002"
    grp = _by(arts, "social.group")
    assert len(grp) == 1 and grp[0]["data"]["participant_count"] == 3
    assert any(p.get("admin") for p in grp[0]["data"]["participants"])
    # comms: owner -> 1:1 party, group messages -> group:<name>, calls
    assert {"channel": "chat", "sender": "(device owner)", "recipient": "+919000000001"}.items() <= \
        next(c for c in comms if c["sender"] == "(device owner)" and c["channel"] == "chat").items()
    assert any(c["recipient"] == "group:Cricket Club" for c in comms)
    assert any(c["channel"] == "call" for c in comms)
    for c in comms:
        assert arts[c["artifact_index"]]["type"] in ("chat.message", "phone.call")
    for a in arts:
        assert a["locator"].startswith("mobile:android:whatsapp:") and a["data"]["platform"] == "android"
    assert meta["revoked"] == 1 and meta["calls"] == 2


def test_whatsapp_business_label_and_schema_drift(tmp_path):
    p = _db(tmp_path, "msgstore.db", """
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, raw_string TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER);
        CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER, timestamp INTEGER);
    """, [("INSERT INTO jid VALUES (1,'919000000009@s.whatsapp.net')", ()), ("INSERT INTO chat VALUES (1,1)", ()),
          ("INSERT INTO message VALUES (1,1,0,?)", (T0,))])
    arts, comms, meta = _run(p, path="/data/data/com.whatsapp.w4b/databases/msgstore.db")
    assert meta["app"] == "WhatsApp Business"
    assert arts[0]["data"]["sender"] == "+919000000009" and arts[0]["data"]["text"] == ""


def test_whatsapp_legacy(tmp_path):
    p = _db(tmp_path, "msgstore.db", """
        CREATE TABLE messages (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, key_from_me INTEGER, key_id TEXT,
            status INTEGER, data TEXT, timestamp INTEGER, media_url TEXT, media_mime_type TEXT, media_wa_type TEXT,
            media_size INTEGER, media_name TEXT, media_caption TEXT, latitude REAL, longitude REAL,
            remote_resource TEXT, received_timestamp INTEGER, quoted_row_id INTEGER, starred INTEGER, forwarded INTEGER);
        CREATE TABLE messages_quotes (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, key_from_me INTEGER, key_id TEXT,
            data TEXT, remote_resource TEXT);
        CREATE TABLE chat_list (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, subject TEXT, creation INTEGER);
        CREATE TABLE group_participants (_id INTEGER PRIMARY KEY, gjid TEXT, jid TEXT, admin INTEGER, pending INTEGER);
    """, [
        ("INSERT INTO messages VALUES (1,'-1',0,'x',0,NULL,0,NULL,NULL,'0',0,NULL,NULL,0,0,NULL,0,0,0,0)", ()),
        ("INSERT INTO messages VALUES (2,'919000000001@s.whatsapp.net',0,'A',0,'old hi',?,NULL,NULL,'0',0,NULL,NULL,"
         "0,0,NULL,0,0,0,0)", (T0,)),
        ("INSERT INTO messages VALUES (3,'919000000001@s.whatsapp.net',1,'B',13,NULL,?,'https://mmg.example/y',"
         "'video/mp4','3',5000,'VID-1.mp4','clip',0,0,NULL,0,1,0,1)", (T0 + 1000,)),
        ("INSERT INTO messages_quotes VALUES (1,'919000000001@s.whatsapp.net',0,'A','old hi',NULL)", ()),
        ("INSERT INTO messages VALUES (4,'120363000000000002@g.us',0,'C',0,'grp msg',?,NULL,NULL,'0',0,NULL,NULL,"
         "19.07,72.87,'919000000002@s.whatsapp.net',0,0,0,0)", (T0 + 2000,)),
        ("INSERT INTO chat_list VALUES (1,'120363000000000002@g.us','Family',?)", (T0 - 1000,)),
        ("INSERT INTO group_participants VALUES (1,'120363000000000002@g.us','919000000002@s.whatsapp.net',1,0)", ()),
        ("INSERT INTO group_participants VALUES (2,'120363000000000002@g.us','',0,0)", ()),
    ])
    arts, comms, meta = _run(p)
    assert meta["schema"] == "msgstore (legacy)"
    msgs = _by(arts, "chat.message")
    assert len(msgs) == 3
    assert msgs[1]["data"]["text"] == "clip" and msgs[1]["data"]["attachment"] == "VID-1.mp4"
    assert msgs[1]["data"]["reply_to"]["text"] == "old hi" and msgs[1]["data"]["forwarded"]
    assert msgs[2]["data"]["chat"] == "Family" and msgs[2]["data"]["sender"] == "+919000000002"
    assert len(_by(arts, "media.gps")) == 1
    g = _by(arts, "social.group")[0]["data"]
    assert g["participant_count"] == 2 and g["participants"][1]["party"] == "(device owner)"


def test_wa_db_contacts(tmp_path):
    p = _db(tmp_path, "wa.db", """
        CREATE TABLE wa_contacts (_id INTEGER PRIMARY KEY, jid TEXT, is_whatsapp_user INTEGER, status TEXT,
            status_timestamp INTEGER, number TEXT, raw_contact_id INTEGER, display_name TEXT, given_name TEXT,
            family_name TEXT, wa_name TEXT);
        CREATE TABLE wa_vnames (_id INTEGER PRIMARY KEY, jid TEXT, verified_name TEXT);
    """, [("INSERT INTO wa_contacts VALUES (1,'919000000001@s.whatsapp.net',1,'Busy',?,'+91 90000 00001',7,"
           "'Ravi K','Ravi','Kumar','RK')", (T0,)),
          ("INSERT INTO wa_contacts VALUES (2,'status@broadcast',0,NULL,0,NULL,NULL,NULL,NULL,NULL,NULL)", ()),
          ("INSERT INTO wa_contacts VALUES (3,'919000000005@s.whatsapp.net',1,NULL,0,NULL,NULL,NULL,NULL,NULL,NULL)", ()),
          ("INSERT INTO wa_vnames VALUES (1,'919000000005@s.whatsapp.net','Sharma Traders')", ())])
    arts, _, meta = _run(p)
    assert meta["contacts"] == 2 and meta["skipped_channel_rows"] == 1
    c = arts[0]["data"]
    assert c["name"] == "Ravi Kumar" and "+919000000001" in c["phones"] and c["wa_name"] == "RK"
    assert arts[1]["data"]["business_name"] == "Sharma Traders"


# ----------------------------------------------------------------------------- crypt14 / crypt15 backups
def _plain_db(tmp_path) -> bytes:
    return open(wa_modern(tmp_path, "plain.db"), "rb").read()


def _gcm_encrypt(key: bytes, iv: bytes, data: bytes) -> tuple[bytes, bytes]:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    e = Cipher(algorithms.AES(key), modes.GCM(iv)).encryptor()
    ct = e.update(data) + e.finalize()
    return ct, e.tag


def _crypt15(plain: bytes, root: bytes, iv: bytes) -> bytes:
    key = WB.hkdf_backup_key(root)
    prefix = PB.field(1, 1) + PB.field(3, PB.field(1, iv)) + PB.field(4, PB.field(1, "2.24.5.76"))
    ct, tag = _gcm_encrypt(key, iv, zlib.compress(plain))
    body = bytes([len(prefix), 1]) + prefix + ct + tag
    return body + hashlib.md5(body).digest()


def _keyfile(aes_key: bytes) -> bytes:
    java = bytes.fromhex("aced0005757200025b42acf317f8060854e002000078700000008300")[:-1]
    payload = b"\x00\x01" + b"\x02" + os.urandom(32) + os.urandom(16) + os.urandom(32) + os.urandom(16) + aes_key
    assert len(payload) == 131
    return java + payload


def _crypt14(plain: bytes, aes_key: bytes, iv: bytes) -> bytes:
    c14 = PB.field(1, 1) + PB.field(2, b"\x02") + PB.field(3, os.urandom(32)) + PB.field(4, os.urandom(16)) + \
        PB.field(5, os.urandom(32)) + PB.field(6, iv)
    prefix = PB.field(1, 0) + PB.field(2, c14)
    ct, tag = _gcm_encrypt(aes_key, iv, zlib.compress(plain))
    body = bytes([len(prefix), 1]) + prefix + ct + tag
    return body + hashlib.md5(body).digest()


def _analyse_bytes(data: bytes, name: str, passwords=()):
    op = lambda: io.BytesIO(data)  # noqa: E731
    return analyse(op, name, len(data), sniff(data[:65536], name, op),
                   AnalyseOptions(passwords=list(passwords)))


def _run_file(data: bytes, name: str, passwords=()):
    op = lambda: io.BytesIO(data)  # noqa: E731
    return mobile.run_file(op, data[:65536], len(data), 100000, mobile.Ctx(name=name, passwords=list(passwords)))


def test_crypt15_decrypt_with_64_digit_key(tmp_path):
    root = bytes(range(32))
    blob = _crypt15(_plain_db(tmp_path), root, bytes(range(100, 116)))
    assert WB.parse_prefix(blob[:512])["version"] == 15
    arts, comms, meta = _run_file(blob, "msgstore.db.crypt15", ["wrong", root.hex()])
    assert meta["decrypted"] and meta["integrity"]["gcm_tag_verified"] and meta["integrity"]["md5_trailer_matches"]
    assert meta["key_source"].startswith("password list entry 2")
    assert len(_by(arts, "chat.message")) == 11 and arts[0]["data"]["source_container"].startswith("crypt15")
    assert len(meta["decrypted_sha256"]) == 64


def test_crypt14_decrypt_with_key_file_hex(tmp_path):
    aes = os.urandom(32)
    blob = _crypt14(_plain_db(tmp_path), aes, os.urandom(16))
    arts, comms, meta = _run_file(blob, "msgstore.db.crypt14", [_keyfile(aes).hex()])
    assert meta["decrypted"] and meta["backup_format"] == "crypt14"
    assert any(a["data"].get("text") == "Hello from Ravi" for a in arts)


def test_crypt_backup_without_key_reports_status(tmp_path):
    blob = _crypt15(_plain_db(tmp_path), os.urandom(32), os.urandom(16))
    arts, comms, meta = _run_file(blob, "msgstore.db.crypt15", [])
    assert arts == [] and "no key" in meta["status_note"]
    arts, comms, meta = _run_file(blob, "msgstore.db.crypt15", ["00" * 32])
    assert arts == [] and "none of the supplied keys" in meta["status_note"]


def test_crypt15_through_analyse(tmp_path):
    root = os.urandom(32)
    blob = _crypt15(_plain_db(tmp_path), root, os.urandom(16))
    a = _analyse_bytes(blob, "msgstore-2024-03-09.1.db.crypt15", [root.hex()])
    assert any(x["type"] == "chat.message" for x in a.artifacts), a.meta
    assert a.meta["mobile"]["decrypted"] is True


# ----------------------------------------------------------------------------- SMS / MMS + finance
SMS_SCHEMA = """
CREATE TABLE sms (_id INTEGER PRIMARY KEY, thread_id INTEGER, address TEXT, person INTEGER, date INTEGER,
                  date_sent INTEGER, protocol INTEGER, read INTEGER, status INTEGER, type INTEGER, subject TEXT,
                  body TEXT, service_center TEXT, locked INTEGER, sub_id INTEGER, error_code INTEGER, seen INTEGER);
CREATE TABLE pdu (_id INTEGER PRIMARY KEY, thread_id INTEGER, date INTEGER, date_sent INTEGER, msg_box INTEGER,
                  read INTEGER, m_id TEXT, sub TEXT, m_type INTEGER);
CREATE TABLE part (_id INTEGER PRIMARY KEY, mid INTEGER, seq INTEGER, ct TEXT, name TEXT, chset INTEGER, cl TEXT,
                   _data TEXT, text TEXT);
CREATE TABLE addr (_id INTEGER PRIMARY KEY, msg_id INTEGER, contact_id INTEGER, address TEXT, type INTEGER,
                   charset INTEGER);
"""

BANK_SMS = [
    # (sender, body, expected subset)
    ("VM-SBIUPI", "Dear UPI user A/C X4321 debited by 250.0 on date 09Mar24 trf to RAMESH STORES Refno 406912345678. "
                  "If not u? call 1800111109. -SBI",
     {"direction": "debit", "amount": 250.0, "account_last_digits": "4321", "upi_ref": "406912345678", "bank": "SBI"}),
    ("AD-HDFCBK", "Sent Rs.1,200.50\nFrom HDFC Bank A/C *5678\nTo ravi.k@okicici\nOn 09/03/24\nRef 406912340001\n"
                  "Not You?\nCall 18002586161/SMS BLOCK UPI to 7308080808",
     {"direction": "debit", "amount": 1200.5, "account_last_digits": "5678", "vpa": "ravi.k@okicici",
      "counterparty": "ravi.k@okicici", "upi_ref": "406912340001", "bank": "HDFC Bank", "mode": "UPI"}),
    ("JD-ICICIB", "ICICI Bank Acct XX987 debited for Rs 1,500.00 on 09-Mar-24; MEENA DEVI credited. UPI:406955556666. "
                  "Call 18002662 for dispute. SMS BLOCK 987 to 9215676766.",
     {"direction": "debit", "amount": 1500.0, "account_last_digits": "987", "counterparty": "MEENA DEVI",
      "upi_ref": "406955556666", "bank": "ICICI Bank"}),
    ("BZ-AXISBK", "INR 999.00 debited\nA/c no. XX2468\n09-03-24, 10:15:22\nUPI/P2M/406977778888/AMAZON PAY\n"
                  "Not you? SMS BLOCKUPI Cust ID to 919951860002\nAxis Bank",
     {"direction": "debit", "amount": 999.0, "account_last_digits": "2468", "upi_ref": "406977778888",
      "counterparty": "AMAZON PAY", "bank": "Axis Bank"}),
    ("VK-KOTAKB", "Rs.2,000.00 credited to your Kotak Bank a/c X1357 on 09-03-24 by UPI from sunita.r@ybl. "
                  "UPI Ref 406911112222. Avl Bal Rs.15,432.10",
     {"direction": "credit", "amount": 2000.0, "account_last_digits": "1357", "vpa": "sunita.r@ybl",
      "balance": 15432.1, "upi_ref": "406911112222"}),
    ("AX-HDFCBK", "Dear Customer, INR 45,000.00 credited to your A/c XX1234 on 01-03-2024 through NEFT with UTR "
                  "HDFCN52024030112345678 by ACME INDUSTRIES. Avl Bal INR 50,123.45",
     {"direction": "credit", "amount": 45000.0, "account_last_digits": "1234", "utr": "HDFCN52024030112345678",
      "mode": "NEFT", "balance": 50123.45}),
    ("VM-ICICIT", "INR 1,299.00 spent on ICICI Bank Card XX9876 on 09-Mar-24 at FLIPKART. Avl Lmt: INR 48,701.00. "
                  "To dispute, call 18002662.",
     {"direction": "debit", "amount": 1299.0, "card_last_digits": "9876", "counterparty": "FLIPKART",
      "balance": 48701.0}),
]
NOT_TRANSACTIONS = [
    ("VM-HDFCBK", "123456 is the OTP for your txn of Rs 500.00 at AMAZON on HDFC Bank Card XX1234. Do not share."),
    ("AD-SBIINB", "Rs 5,000 will be debited from A/c X4321 on 10-Mar-24 towards your SIP mandate."),
    ("JD-AXISBK", "Get a pre-approved personal loan up to Rs 5,00,000 credited to your A/c XX2468 instantly. Apply now"),
    ("VM-PAYTMB", "RAHUL has requested money of Rs 300 from you on Paytm. Pay to A/c linked UPI ID."),
    ("VK-HDFCBK", "Your credit card bill of Rs 12,345.00 is due on 15-Mar-24. Minimum amount due Rs 620.00."),
    ("+919000000777", "Rs 9,999.00 debited from A/c XX1111. Call this number to reverse."),
    ("VM-SBIINB", "Your A/c X4321 balance is Rs 10,000.00 as on 09-Mar-24."),
]


def test_bank_sms_parser_positive_formats():
    for sender, body, want in BANK_SMS:
        got = FIN.parse_sms(body, sender)
        assert got, (sender, body)
        for k, v in want.items():
            assert got.get(k) == v, (sender, k, got.get(k), v)
        assert got["currency"] == "INR" and "basis" in got


def test_bank_sms_parser_rejects_non_transactions():
    for sender, body in NOT_TRANSACTIONS:
        assert FIN.parse_sms(body, sender) is None, body


def test_mmssms_sms_mms_and_finance(tmp_path):
    r = [("INSERT INTO sms VALUES (1,1,'+91 90000 00001',NULL,?,?,0,1,-1,1,NULL,'Are you coming?',NULL,0,1,0,1)",
          (T0, T0 - 500)),
         ("INSERT INTO sms VALUES (2,1,'+919000000001',NULL,?,0,0,1,-1,2,NULL,'Yes, 10 min',NULL,0,1,0,1)", (T0 + 5000,)),
         ("INSERT INTO sms VALUES (3,2,'AX-HDFCBK',NULL,?,0,0,1,-1,3,NULL,'draft text',NULL,0,1,0,1)", (T0 + 6000,))]
    for i, (sender, body, _) in enumerate(BANK_SMS + [(s, b, None) for s, b in NOT_TRANSACTIONS]):
        r.append(("INSERT INTO sms VALUES (?,3,?,NULL,?,0,0,1,-1,1,NULL,?,NULL,0,1,0,1)",
                  (100 + i, sender, T0 + 10000 + i, body)))
    r += [("INSERT INTO pdu VALUES (1,4,?,0,1,1,'mid1','Photo',132)", (T0 // 1000 + 50,)),
          ("INSERT INTO part VALUES (1,1,-1,'application/smil','smil.xml',106,NULL,NULL,'<smil/>')", ()),
          ("INSERT INTO part VALUES (2,1,0,'image/jpeg','IMG_1.jpg',NULL,'IMG_1.jpg',"
           "'/data/user_de/0/com.android.providers.telephony/app_parts/PART_1',NULL)", ()),
          ("INSERT INTO part VALUES (3,1,1,'text/plain',NULL,106,'text_0.txt',NULL,'see pic')", ()),
          ("INSERT INTO addr VALUES (1,1,NULL,'+919000000002',137,106)", ()),
          ("INSERT INTO addr VALUES (2,1,NULL,'insert-address-token',151,106)", ())]
    p = _db(tmp_path, "mmssms.db", SMS_SCHEMA, r)
    arts, comms, meta = _run(p)
    assert meta["app"] == "SMS (Android)" and meta["mms"] == 1
    msgs = _by(arts, "chat.message")
    assert msgs[0]["data"]["chat"] == "+919000000001" and msgs[0]["data"]["direction"] == "in"
    assert msgs[1]["data"]["sender"] == "(device owner)" and msgs[1]["data"]["box"] == "sent"
    mms = [m for m in msgs if m["data"].get("kind") == "mms"][0]["data"]
    assert mms["text"] == "see pic" and mms["attachment"] == ["IMG_1.jpg"] and mms["sender"] == "+919000000002"
    assert mms["part_paths"][0].endswith("PART_1")
    assert not any(c["artifact_index"] == 2 for c in comms)      # draft not a communication
    fin = _by(arts, "finance.transaction")
    assert len(fin) == len(BANK_SMS)
    assert meta["finance_transactions"] == len(BANK_SMS) and meta["finance_alerts_from_numeric_senders"] == 1
    f0 = fin[0]["data"]
    assert f0["message_ref"].startswith("mobile:android:sms:mmssms:sms:") and f0["time_basis"] == "utc"
    assert fin[0]["category"] == "Financial"


# ----------------------------------------------------------------------------- contacts2.db / calllog.db
CONTACTS = """
CREATE TABLE accounts (_id INTEGER PRIMARY KEY, account_name TEXT, account_type TEXT);
CREATE TABLE contacts (_id INTEGER PRIMARY KEY, name_raw_contact_id INTEGER);
CREATE TABLE raw_contacts (_id INTEGER PRIMARY KEY, account_id INTEGER, contact_id INTEGER, deleted INTEGER,
                           display_name TEXT, times_contacted INTEGER, last_time_contacted INTEGER, starred INTEGER);
CREATE TABLE mimetypes (_id INTEGER PRIMARY KEY, mimetype TEXT);
CREATE TABLE data (_id INTEGER PRIMARY KEY, raw_contact_id INTEGER, mimetype_id INTEGER, data1 TEXT, data2 TEXT,
                   data3 TEXT, data4 TEXT, data5 TEXT);
"""


def test_contacts2(tmp_path):
    mt = ["name", "phone_v2", "email_v2", "organization", "vnd.com.whatsapp.profile"]
    r = [("INSERT INTO accounts VALUES (1,'user@example.com','com.google')", ()),
         ("INSERT INTO accounts VALUES (2,'WhatsApp','com.whatsapp')", ())]
    r += [("INSERT INTO mimetypes VALUES (?,?)", (i + 1, "vnd.android.cursor.item/" + m)) for i, m in enumerate(mt)]
    r += [("INSERT INTO raw_contacts VALUES (1,1,1,0,'Ravi Kumar',3,?,1)", (T0,)),
          ("INSERT INTO raw_contacts VALUES (2,2,1,0,'Ravi Kumar',0,0,0)", ()),
          ("INSERT INTO raw_contacts VALUES (3,1,2,1,'Old Friend',0,0,0)", ()),
          ("INSERT INTO data VALUES (1,1,1,'Ravi Kumar','Ravi','Kumar',NULL,NULL)", ()),
          ("INSERT INTO data VALUES (2,1,2,'+91 90000 00001','2',NULL,'+919000000001',NULL)", ()),
          ("INSERT INTO data VALUES (3,1,3,'Ravi@Example.com','1',NULL,NULL,NULL)", ()),
          ("INSERT INTO data VALUES (4,1,4,'Acme Industries',NULL,NULL,'Manager',NULL)", ()),
          ("INSERT INTO data VALUES (5,2,5,'919000000001@s.whatsapp.net','WhatsApp','Message +91 90000 00001',NULL,NULL)",
           ()),
          ("INSERT INTO data VALUES (6,3,2,'09000000099','2',NULL,NULL,NULL)", ())]
    p = _db(tmp_path, "contacts2.db", CONTACTS + """
        CREATE TABLE calls (_id INTEGER PRIMARY KEY, number TEXT, date INTEGER, duration INTEGER, type INTEGER,
                            name TEXT);""", r + [("INSERT INTO calls VALUES (1,'+919000000001',?,30,1,'Ravi Kumar')", (T0,))])
    arts, comms, meta = _run(p)
    cs = _by(arts, "contact")
    assert len(cs) == 2
    ravi = cs[0]["data"]
    assert ravi["name"] == "Ravi Kumar" and ravi["phones"] == ["+919000000001"]
    assert ravi["emails"] == ["ravi@example.com"] and ravi["org"] == "Acme Industries - Manager"
    assert ravi["linked_apps"][0]["app"] == "WhatsApp" and len(ravi["accounts"]) == 2
    assert cs[1]["data"]["deleted"] and cs[1]["title"].startswith("[Deleted]")
    assert len(_by(arts, "phone.call")) == 1 and meta["calls"] == 1


def test_calllog(tmp_path):
    p = _db(tmp_path, "calllog.db", """
        CREATE TABLE calls (_id INTEGER PRIMARY KEY, number TEXT, presentation INTEGER, date INTEGER, duration INTEGER,
            type INTEGER, features INTEGER, name TEXT, countryiso TEXT, geocoded_location TEXT,
            subscription_component_name TEXT, subscription_id TEXT, block_reason INTEGER, last_modified INTEGER);""",
            [("INSERT INTO calls VALUES (1,'+919000000001',1,?,75,2,0,'Ravi','IN','Delhi',"
              "'com.android.phone/com.android.services.telephony.TelephonyConnectionService','1',0,?)", (T0, T0)),
             ("INSERT INTO calls VALUES (2,'09000000002',1,?,0,3,0,NULL,'IN','Mumbai',NULL,'1',0,0)", (T0 + 1000,)),
             ("INSERT INTO calls VALUES (3,'+919000000003',1,?,12,1,1,NULL,'IN',NULL,"
              "'com.whatsapp/com.whatsapp.voipcalling.SelfManagedConnectionService','x',0,0)", (T0 + 2000,)),
             ("INSERT INTO calls VALUES (4,'+919000000004',1,?,0,6,0,NULL,'IN',NULL,NULL,'1',1,0)", (T0 + 3000,))])
    arts, comms, meta = _run(p)
    assert meta["calls"] == 4
    d = [a["data"] for a in arts]
    assert d[0]["direction"] == "out" and d[0]["duration_s"] == 75 and d[0]["geocoded_location"] == "Delhi"
    assert d[1]["direction"] == "missed" and d[1]["call_type"] == "missed"
    assert d[2]["video"] is True and d[2]["calling_app_package"] == "com.whatsapp"
    assert d[3]["call_type"] == "blocked" and "[blocked]" in arts[3]["title"]
    assert comms[0]["sender"] == "(device owner)" and comms[1]["recipient"] == "(device owner)"
    assert arts[0]["category"] == "Log"


def test_registry_names_and_analyse_hook(tmp_path):
    names = {d["name"] for d in mobile.decoders() if d["platform"] == "android"}
    assert {"whatsapp", "whatsapp_contacts", "whatsapp_backup", "android_sms", "android_contacts",
            "android_calllog"} <= names
    data = open(wa_modern(tmp_path), "rb").read()
    a = _analyse_bytes(data, "msgstore.db")
    assert sum(1 for x in a.artifacts if x["type"] == "chat.message") == 11
    assert a.meta.get("parser") == "WhatsApp"


def test_generic_calls_table_not_claimed(tmp_path):
    p = _db(tmp_path, "calllog.db", "CREATE TABLE calls (_id INTEGER PRIMARY KEY, number TEXT, date INTEGER, "
            "duration INTEGER, type INTEGER, name TEXT, geocoded_location TEXT)",
            [("INSERT INTO calls VALUES (1,'+919000000001',?,30,1,'X','IN')", (T0,))])
    r = _run(p)
    assert r is None or r[2].get("app") != "Phone"
