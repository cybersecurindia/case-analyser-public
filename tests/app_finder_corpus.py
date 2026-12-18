"""Synthetic "unknown app" SQLite corpus for App Finder (tests/test_app_finder.py, docs/validation/app-finder.md).

Every name, number, handle and message is FICTIONAL. ``build(dir)`` writes the databases and returns
``{file: {"vpath": logical path, "truth": {table: None | {"kind": k, "fields": {field: column | [alternatives]}}}}}``.
A truth of None means "no candidate should be proposed" (decoys: settings, analytics, caches, lookup tables).
Field keys may be "a|b" when either role is a correct reading (e.g. an SMS address is sender AND conversation).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import sqlite3

T0 = dt.datetime(2024, 3, 1, 9, 0, 0, tzinfo=dt.timezone.utc).timestamp()
COCOA = 978307200
WEBKIT = 11644473600

FIRST = ["Asha", "Ravi", "Meera", "Arjun", "Kavya", "Rohit", "Sana", "Vikram", "Neha", "Imran", "Pooja", "Karan",
         "Divya", "Farhan", "Lakshmi", "Suresh", "Anjali", "Deepak", "Fatima", "Gopal"]
LAST = ["Fict", "Sampleton", "Demo", "Testwala", "Exampur", "Mockrao", "Dummyji", "Placeholder"]
EN = ["Meet me near the station at 6", "Did you send the money yesterday?", "Call me when you reach home",
      "The parcel will come tomorrow morning", "Please share the account number again", "I will be late today",
      "Where are you right now?", "Ok done, check your phone", "Send the photos of the documents",
      "Tomorrow we go to Pune for the meeting"]
HINGLISH = ["kal milte hai station pe", "paisa bhej diya kya bhai", "abhi ghar pahunch gaya hu",
            "bhai jaldi call kar urgent hai", "kitne baje aana hai kal", "maal ready hai le jao",
            "theek hai main dekh leta hu", "aaj nahi ho payega yaar", "account number bhejo phir se",
            "sab set hai tension mat lo"]
HINDI = ["कल स्टेशन पर मिलते हैं", "पैसे भेज दिए क्या", "मैं घर पहुँच गया हूँ", "जल्दी फ़ोन करो ज़रूरी है",
         "कल कितने बजे आना है", "ठीक है मैं देख लेता हूँ"]
TAMIL = ["நாளை சந்திப்போம்", "பணம் அனுப்பினாயா", "வீட்டுக்கு வந்துவிட்டேன்"]
CHINESE = ["明天在车站见", "钱已经转了吗", "我到家了 ok", "快点给我打电话", "文件发给我看看"]
NOTES = ["Shopping list: rice, dal, oil and sugar", "Pay electricity bill before the 10th",
         "Meeting with the agent about the plot at Wakad", "Car service due next month at the garage",
         "Passwords moved to the other phone, do not keep here", "Call the lawyer about the hearing date"]


def _phone(r: random.Random) -> str:
    return "9" + "".join(str(r.randint(0, 9)) for _ in range(9))


def _name(r: random.Random) -> str:
    return f"{r.choice(FIRST)} {r.choice(LAST)}"


def _con(path):
    if os.path.exists(path):
        os.remove(path)
    return sqlite3.connect(path)


# ------------------------------------------------------------------ 1. Indian loan app
def loan_app(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE android_metadata (locale TEXT);
    CREATE TABLE users (id INTEGER PRIMARY KEY, full_name TEXT, mobile TEXT, pan_masked TEXT, kyc_status TEXT);
    CREATE TABLE loans (loan_id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), principal REAL,
                        tenure_days INTEGER, disbursed_at INTEGER, status TEXT);
    CREATE TABLE transactions (txn_id INTEGER PRIMARY KEY, loan_id INTEGER, amount REAL, txn_type TEXT,
                               created_at INTEGER, payee_vpa TEXT, utr TEXT);
    CREATE TABLE app_config (config_key TEXT PRIMARY KEY, config_value TEXT);
    CREATE TABLE analytics_events (id INTEGER PRIMARY KEY, event_name TEXT, event_ts INTEGER, params TEXT);
    """)
    c.execute("INSERT INTO android_metadata VALUES ('en_IN')")
    for i in range(1, 41):
        c.execute("INSERT INTO users VALUES (?,?,?,?,?)", (i, _name(r), "+91" + _phone(r), "ABCDE####F",
                                                           r.choice(["VERIFIED", "PENDING"])))
    for i in range(1, 81):
        c.execute("INSERT INTO loans VALUES (?,?,?,?,?,?)", (i, r.randint(1, 40), float(r.choice([3000, 5000, 7500,
                  10000])), r.choice([7, 14, 30]), int((T0 + i * 7200) * 1000), r.choice(["ACTIVE", "CLOSED",
                                                                                              "OVERDUE"])))
    for i in range(1, 301):
        c.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)",
                  (i, r.randint(1, 80), round(r.uniform(100, 9000), 2), r.choice(["DEBIT", "CREDIT"]),
                   int(T0 + i * 1800), f"{r.choice(FIRST).lower()}.fict{r.randint(1, 99)}@okaxis",
                   str(400000000000 + i)))
    for k, v in [("api_base", "https://api.fastrupee.example/v2/"), ("min_version", "41"), ("theme", "dark"),
                 ("support_phone", "+911800000000"), ("ab_bucket", "B")]:
        c.execute("INSERT INTO app_config VALUES (?,?)", (k, v))
    for i in range(1, 400):
        c.execute("INSERT INTO analytics_events(event_name, event_ts, params) VALUES (?,?,?)",
                  (r.choice(["screen_view", "btn_click", "loan_apply", "otp_sent"]), int((T0 + i * 60) * 1000),
                   json.dumps({"screen": r.choice(["home", "kyc", "repay"]), "v": 41})))
    c.commit()
    c.close()
    return {"users": {"kind": "contact", "fields": {"name": "full_name", "number": "mobile"}},
            "loans": {"kind": "transaction", "fields": {"amount": "principal", "ts": "disbursed_at"}},
            "transactions": {"kind": "transaction", "fields": {"amount": "amount", "ts": "created_at",
                                                               "counterparty": "payee_vpa"}},
            "app_config": None, "analytics_events": None}


# ------------------------------------------------------------------ 2. betting app with chat
def betting_chat(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE players (pid INTEGER PRIMARY KEY, nick TEXT, phone TEXT, coins INTEGER);
    CREATE TABLE rooms (room_id INTEGER PRIMARY KEY, room_name TEXT, boot_amount INTEGER);
    CREATE TABLE chat_msgs (id INTEGER PRIMARY KEY, room_id INTEGER, pid INTEGER, msg TEXT, sent_ts INTEGER);
    CREATE TABLE bets (bet_id INTEGER PRIMARY KEY, pid INTEGER, room_id INTEGER, stake INTEGER, payout INTEGER,
                       placed_at INTEGER, result TEXT);
    CREATE TABLE seq_counters (name TEXT, seq INTEGER);
    """)
    nicks = ["KingAsha", "RaviRoyal", "LuckyMeera", "ArjunAce", "KavyaQueen", "RohitRaja", "SanaStar", "VikiVegas"]
    for i, n in enumerate(nicks, 1):
        c.execute("INSERT INTO players VALUES (?,?,?,?)", (i, n, _phone(r), r.randint(100, 90000)))
    for i, n in enumerate(["Diamond Table", "Royal Flush", "High Rollers"], 1):
        c.execute("INSERT INTO rooms VALUES (?,?,?)", (i, n, r.choice([100, 500, 1000])))
    for i in range(1, 251):
        c.execute("INSERT INTO chat_msgs(room_id, pid, msg, sent_ts) VALUES (?,?,?,?)",
                  (r.randint(1, 3), r.randint(1, 8), r.choice(HINGLISH + EN), int(T0 + i * 97)))
    for i in range(1, 201):
        st = r.choice([100, 200, 500, 1000, 5000])
        c.execute("INSERT INTO bets(pid, room_id, stake, payout, placed_at, result) VALUES (?,?,?,?,?,?)",
                  (r.randint(1, 8), r.randint(1, 3), st, st * r.choice([0, 0, 2, 3]), int((T0 + i * 300) * 1000),
                   r.choice(["WIN", "LOSS"])))
    c.execute("INSERT INTO seq_counters VALUES ('bets', 200)")
    c.execute("INSERT INTO seq_counters VALUES ('chat_msgs', 250)")
    c.commit()
    c.close()
    return {"players": {"kind": "contact", "fields": {"name": "nick", "number": "phone"}},
            "rooms": None,
            "chat_msgs": {"kind": "chat", "fields": {"ts": "sent_ts", "text": "msg", "sender": "pid",
                                                     "conversation": "room_id"}},
            "bets": {"kind": "transaction", "fields": {"amount": ["stake", "payout"], "ts": "placed_at"}},
            "seq_counters": None}


# ------------------------------------------------------------------ 3. regional messenger (users/threads/messages)
def regional_messenger(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE users (_id INTEGER PRIMARY KEY, display_name TEXT, phone_e164 TEXT, is_self INTEGER DEFAULT 0,
                        avatar_url TEXT);
    CREATE TABLE threads (_id INTEGER PRIMARY KEY, title TEXT, peer_user_id INTEGER, created INTEGER, muted INTEGER);
    CREATE TABLE messages (_id INTEGER PRIMARY KEY, thread_id INTEGER, sender_id INTEGER, body TEXT,
                           created_at INTEGER, status INTEGER, media_path TEXT);
    CREATE TABLE stickers (id INTEGER PRIMARY KEY, pack TEXT, file TEXT);
    """)
    c.execute("INSERT INTO users VALUES (1, 'Me', '+919800000001', 1, NULL)")
    for i in range(2, 16):
        c.execute("INSERT INTO users VALUES (?,?,?,0,?)", (i, _name(r), "+91" + _phone(r),
                                                           f"https://cdn.example.org/a/{i}.jpg"))
    for i in range(1, 11):
        group = i > 7
        c.execute("INSERT INTO threads VALUES (?,?,?,?,0)", (i, f"Group {i}" if group else None,
                                                            None if group else i + 1, int((T0 - 86400) * 1000)))
    for i in range(1, 601):
        th = r.randint(1, 10)
        snd = 1 if r.random() < 0.4 else (th + 1 if th <= 7 else r.randint(2, 15))
        body = r.choice(HINDI + EN + TAMIL)
        media = f"/storage/emulated/0/RegionalChat/Media/IMG_{i:05d}.jpg" if i % 17 == 0 else None
        c.execute("INSERT INTO messages(thread_id, sender_id, body, created_at, status, media_path) "
                  "VALUES (?,?,?,?,?,?)", (th, snd, body, int((T0 + i * 61) * 1000) + r.randint(0, 999),
                                           r.choice([0, 1, 2]), media))
    for i in range(1, 30):
        c.execute("INSERT INTO stickers(pack, file) VALUES (?,?)", ("diwali", f"st_{i}.webp"))
    c.commit()
    c.close()
    return {"users": {"kind": "contact", "fields": {"name": "display_name", "number": "phone_e164"}},
            "threads": None,
            "messages": {"kind": "chat", "fields": {"ts": "created_at", "text": "body", "sender": "sender_id",
                                                    "conversation": "thread_id", "direction": "sender_id",
                                                    "media": "media_path"}},
            "stickers": None}


# ------------------------------------------------------------------ 4. Chinese-phone style notes + chat (Core Data)
def notes_chat_coredata(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR, Z_SUPER INTEGER, Z_MAX INTEGER);
    CREATE TABLE Z_METADATA (Z_VERSION INTEGER PRIMARY KEY, Z_UUID VARCHAR(255), Z_PLIST BLOB);
    CREATE TABLE ZNOTE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZTITLE VARCHAR, ZCONTENT VARCHAR,
                        ZCREATIONDATE TIMESTAMP, ZMODIFICATIONDATE TIMESTAMP);
    CREATE TABLE ZCHATSESSION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZNAME VARCHAR, ZPEERID VARCHAR);
    CREATE TABLE ZCHATMESSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZSESSION INTEGER, ZSENDERNAME VARCHAR,
                               ZTEXT VARCHAR, ZTIMESTAMP TIMESTAMP, ZISOUTGOING INTEGER);
    """)
    c.execute("INSERT INTO Z_PRIMARYKEY VALUES (1, 'Note', 0, 40)")
    c.execute("INSERT INTO Z_PRIMARYKEY VALUES (2, 'ChatMessage', 0, 300)")
    for i in range(1, 41):
        t = T0 - COCOA + i * 3600.5
        txt = r.choice(NOTES) + " " + r.choice(CHINESE)
        c.execute("INSERT INTO ZNOTE VALUES (?,?,?,?,?,?,?)", (i, 1, 1, txt.split(":")[0][:24], txt, t, t + 120.25))
    names = ["Wang Fict", "Li Sample", "Chen Demo", "Zhang Mock"]
    for i, n in enumerate(names, 1):
        c.execute("INSERT INTO ZCHATSESSION VALUES (?,?,?,?)", (i, 2, n, f"wx_{n.split()[0].lower()}_{i}"))
    for i in range(1, 301):
        s = r.randint(1, 4)
        out = r.random() < 0.5
        c.execute("INSERT INTO ZCHATMESSAGE VALUES (?,?,?,?,?,?,?)",
                  (i, 3, s, "Me" if out else names[s - 1], r.choice(CHINESE + EN), T0 - COCOA + i * 333.25,
                   1 if out else 0))
    c.commit()
    c.close()
    return {"Z_PRIMARYKEY": None, "Z_METADATA": None,
            "ZNOTE": {"kind": "other", "fields": {"text": "ZCONTENT", "ts": "ZCREATIONDATE", "title": "ZTITLE"}},
            "ZCHATSESSION": {"kind": "contact", "fields": {"name": "ZNAME"}},   # chat peers: name + peer id
            "ZCHATMESSAGE": {"kind": "chat", "fields": {"ts": "ZTIMESTAMP", "text": "ZTEXT", "sender": "ZSENDERNAME",
                                                        "conversation": "ZSESSION", "direction": "ZISOUTGOING"}}}


# ------------------------------------------------------------------ 5. VoIP call log
def voip_calls(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE call_history (id INTEGER PRIMARY KEY AUTOINCREMENT, peer_number TEXT, peer_name TEXT,
                               start_time INTEGER, duration_sec INTEGER, call_direction TEXT, is_video INTEGER);
    CREATE TABLE codec_stats (id INTEGER PRIMARY KEY, codec TEXT, bitrate INTEGER, jitter_ms REAL);
    """)
    for i in range(1, 181):
        d = r.choice(["incoming", "outgoing", "missed"])
        c.execute("INSERT INTO call_history(peer_number, peer_name, start_time, duration_sec, call_direction, is_video) "
                  "VALUES (?,?,?,?,?,?)", ("+91 " + _phone(r)[:5] + " " + _phone(r)[:5], r.choice([None, _name(r)]),
                                           int((T0 + i * 5000) * 1000), 0 if d == "missed" else r.randint(5, 1800), d,
                                           r.choice([0, 1])))
    for i in range(1, 60):
        c.execute("INSERT INTO codec_stats(codec, bitrate, jitter_ms) VALUES (?,?,?)",
                  (r.choice(["opus", "silk"]), r.choice([16000, 24000, 32000]), round(r.uniform(1, 40), 2)))
    c.commit()
    c.close()
    return {"call_history": {"kind": "call", "fields": {"ts": "start_time", "number": "peer_number",
                                                        "name": "peer_name", "duration": "duration_sec",
                                                        "direction": "call_direction"}},
            "codec_stats": None}


# ------------------------------------------------------------------ 6. location tracker (fixed-point coordinates)
def tracker(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE track_points (id INTEGER PRIMARY KEY, lat_e6 INTEGER, lng_e6 INTEGER, recorded_at INTEGER,
                               accuracy_m REAL, speed REAL, battery INTEGER);
    CREATE TABLE geofences (id INTEGER PRIMARY KEY, label TEXT, center_lat REAL, center_lon REAL, radius_m INTEGER);
    CREATE TABLE device_info (id INTEGER PRIMARY KEY, model TEXT, os_version TEXT, imei_masked TEXT);
    """)
    lat, lon = 18.5204, 73.8567
    for i in range(1, 501):
        lat += r.uniform(-0.001, 0.001)
        lon += r.uniform(-0.001, 0.001)
        c.execute("INSERT INTO track_points(lat_e6, lng_e6, recorded_at, accuracy_m, speed, battery) "
                  "VALUES (?,?,?,?,?,?)", (int(lat * 1e6), int(lon * 1e6), int(T0 + i * 120),
                                           round(r.uniform(3, 30), 1), round(r.uniform(0, 15), 2), r.randint(10, 100)))
    for i, (lb, la, lo) in enumerate([("Home", 18.520412, 73.856712), ("Office", 18.559101, 73.779334),
                                      ("Gym", 18.501234, 73.861122)], 1):
        c.execute("INSERT INTO geofences VALUES (?,?,?,?,?)", (i, lb, la, lo, 150))
    c.execute("INSERT INTO device_info VALUES (1, 'Fict Phone 9', '14', '35##########12')")
    c.execute("INSERT INTO device_info VALUES (2, 'Fict Tab 2', '13', '86##########34')")
    c.commit()
    c.close()
    return {"track_points": {"kind": "location", "fields": {"lat": "lat_e6", "lon": "lng_e6", "ts": "recorded_at"}},
            "geofences": {"kind": "location", "fields": {"lat": "center_lat", "lon": "center_lon"}},
            "device_info": None}


# ------------------------------------------------------------------ 7. browser-like history + network cache decoy
def browser_like(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE page_visits (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_time INTEGER, visit_count INTEGER);
    CREATE TABLE http_cache (cache_key TEXT PRIMARY KEY, request_url TEXT, response BLOB, expires_ms INTEGER);
    """)
    sites = [("https://news.example.in/article/{}", "Local news story {}"),
             ("https://shop.example.com/item/{}", "Buy phone cover model {}"),
             ("https://maps.example.org/place/{}", "Directions to place {}"),
             ("https://forum.example.net/t/{}", "How to transfer money abroad part {}")]
    for i in range(1, 241):
        u, t = r.choice(sites)
        c.execute("INSERT INTO page_visits(url, title, visit_time, visit_count) VALUES (?,?,?,?)",
                  (u.format(i), t.format(i), int((T0 + WEBKIT + i * 400) * 1e6), r.randint(1, 9)))
    for i in range(1, 120):
        c.execute("INSERT INTO http_cache VALUES (?,?,?,?)",
                  (f"k{i:04d}", f"https://cdn.example.com/static/js/chunk.{i}.js", bytes(r.randint(0, 255)
                                                                                         for _ in range(64)),
                   int((T0 + 86400 * 30) * 1000)))
    c.commit()
    c.close()
    return {"page_visits": {"kind": "web", "fields": {"url": "url", "title": "title", "ts": "visit_time"}},
            "http_cache": None}


# ------------------------------------------------------------------ 8. Hinglish chat with JIDs and ISO text times
def hinglish_chat(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE contacts (jid TEXT PRIMARY KEY, name TEXT, status_text TEXT);
    CREATE TABLE msgs (id INTEGER PRIMARY KEY, chat_jid TEXT, from_me INTEGER, text TEXT, ts TEXT, starred INTEGER);
    """)
    jids = []
    for i in range(12):
        j = f"91{_phone(r)}@s.whatsapp.net"
        jids.append(j)
        c.execute("INSERT INTO contacts VALUES (?,?,?)", (j, _name(r), r.choice(["Available", "Busy", "At work"])))
    for i in range(1, 401):
        t = dt.datetime.fromtimestamp(T0 + i * 211, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        c.execute("INSERT INTO msgs(chat_jid, from_me, text, ts, starred) VALUES (?,?,?,?,?)",
                  (r.choice(jids), r.choice([0, 1]), r.choice(HINGLISH), t, 0))
    c.commit()
    c.close()
    return {"contacts": {"kind": "contact", "fields": {"name": "name", "number": "jid"}},
            "msgs": {"kind": "chat", "fields": {"ts": "ts", "text": "text", "conversation|sender": "chat_jid",
                                                "direction": "from_me"}}}


# ------------------------------------------------------------------ 9. decoys: settings / key-value
def settings_decoy(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE prefs (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE kv_store (k TEXT PRIMARY KEY, v BLOB, updated INTEGER);
    CREATE TABLE feature_flags (name TEXT PRIMARY KEY, enabled INTEGER, rollout REAL);
    """)
    for i in range(60):
        c.execute("INSERT INTO prefs VALUES (?,?)", (f"pref_{i}", r.choice(["true", "false", str(r.randint(0, 9)),
                                                                            "dark", "Remember to update the app"])))
        c.execute("INSERT INTO kv_store VALUES (?,?,?)", (f"key{i}", json.dumps({"n": i}).encode(),
                                                          int((T0 + i) * 1000)))
        c.execute("INSERT INTO feature_flags VALUES (?,?,?)", (f"flag_{i}", r.choice([0, 1]), round(r.random(), 2)))
    c.commit()
    c.close()
    return {"prefs": None, "kv_store": None, "feature_flags": None}


# ------------------------------------------------------------------ 10. decoys: analytics + image cache
def analytics_cache(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE events (id INTEGER PRIMARY KEY, name TEXT, ts INTEGER, session_id TEXT, props TEXT);
    CREATE TABLE sessions (id TEXT PRIMARY KEY, started INTEGER, ended INTEGER, device TEXT);
    CREATE TABLE image_cache (url TEXT PRIMARY KEY, local_path TEXT, size INTEGER, last_access INTEGER);
    """)
    sess = [f"{r.getrandbits(64):016x}" for _ in range(20)]
    for s in sess:
        st = int((T0 + r.randint(0, 86400 * 5)) * 1000)
        c.execute("INSERT INTO sessions VALUES (?,?,?,?)", (s, st, st + 600000, "fict-device"))
    for i in range(1, 700):
        c.execute("INSERT INTO events(name, ts, session_id, props) VALUES (?,?,?,?)",
                  (r.choice(["app_open", "screen_view", "purchase_click", "ad_impression"]),
                   int((T0 + i * 33) * 1000), r.choice(sess), json.dumps({"screen": "home", "ab": "B"})))
    for i in range(1, 150):
        c.execute("INSERT INTO image_cache VALUES (?,?,?,?)",
                  (f"https://img.example.com/p/{i}.jpg", f"/data/data/com.fict.app/cache/img/{i}.0",
                   r.randint(1000, 90000), int((T0 + i * 77) * 1000)))
    c.commit()
    c.close()
    return {"events": None, "sessions": None, "image_cache": None}


# ------------------------------------------------------------------ 11. SMS-like backup app
def sms_backup(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE sms_backup (_id INTEGER PRIMARY KEY, address TEXT, body TEXT, date INTEGER, type INTEGER,
                             read INTEGER);
    """)
    nums = [_phone(r) for _ in range(9)]
    for i in range(1, 351):
        c.execute("INSERT INTO sms_backup(address, body, date, type, read) VALUES (?,?,?,?,?)",
                  (r.choice(nums), r.choice(EN + HINGLISH + ["Your OTP is 482913. Do not share it with anyone."]),
                   int((T0 + i * 97) * 1000), r.choice([1, 2]), 1))
    c.commit()
    c.close()
    return {"sms_backup": {"kind": "chat", "fields": {"ts": "date", "text": "body", "sender|conversation": "address",
                                                      "direction": "type"}}}


# ------------------------------------------------------------------ 12. dating app: JSON payload blobs + ISO Z
def dating_json(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE profiles (profile_id TEXT PRIMARY KEY, first_name TEXT, age INTEGER, city TEXT);
    CREATE TABLE matches (match_id TEXT PRIMARY KEY, profile_id TEXT, matched_on TEXT);
    CREATE TABLE message (msg_uuid TEXT PRIMARY KEY, match_id TEXT, author_id TEXT, payload BLOB, created TEXT)
                 WITHOUT ROWID;
    """)
    pids = []
    for i in range(12):
        p = f"p{r.getrandbits(48):012x}"
        pids.append(p)
        c.execute("INSERT INTO profiles VALUES (?,?,?,?)", (p, r.choice(FIRST), r.randint(21, 35),
                                                            r.choice(["Pune", "Indore", "Kochi"])))
    mids = []
    for i, p in enumerate(pids):
        m = f"m{r.getrandbits(48):012x}"
        mids.append((m, p))
        c.execute("INSERT INTO matches VALUES (?,?,?)", (m, p, "2024-02-2%dT10:00:00Z" % (i % 9)))
    for i in range(1, 301):
        m, p = r.choice(mids)
        author = p if r.random() < 0.5 else "self"
        c.execute("INSERT INTO message VALUES (?,?,?,?,?)",
                  (f"{r.getrandbits(128):032x}", m, author, json.dumps({"type": "text", "text": r.choice(EN + HINGLISH)})
                   .encode(), dt.datetime.fromtimestamp(T0 + i * 500, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    c.commit()
    c.close()
    return {"profiles": {"kind": "contact", "fields": {"name": "first_name"}},
            "matches": None,
            "message": {"kind": "chat", "fields": {"ts": "created", "text": "payload", "sender": "author_id",
                                                   "conversation": "match_id"}}}


CORPUS = [
    ("loan_app.db", "ev1:/dump/data/data/com.fastrupee.loan/databases/loan_app.db", loan_app),
    ("bet_chat.db", "ev1:/dump/data/data/com.teenpatti.fictroyal/databases/bet_chat.db", betting_chat),
    ("regional.db", "ev1:/dump/data/data/in.fict.regionalchat/databases/regional.db", regional_messenger),
    ("notes.sqlite", "ev1:/backup/AppDomain-com.fict.notesplus/Documents/notes.sqlite", notes_chat_coredata),
    ("voip.db", "ev1:/dump/data/data/com.fict.voipcall/databases/voip.db", voip_calls),
    ("tracker.db", "ev1:/dump/data/data/com.fict.familytrack/databases/tracker.db", tracker),
    ("browser.db", "ev1:/dump/data/data/com.fict.minibrowser/databases/browser.db", browser_like),
    ("hchat.db", "ev1:/dump/data/data/com.fict.hchat/databases/hchat.db", hinglish_chat),
    ("settings.db", "ev1:/dump/data/data/com.fict.app/databases/settings.db", settings_decoy),
    ("analytics.db", "ev1:/dump/data/data/com.fict.app/databases/analytics.db", analytics_cache),
    ("smsbak.db", "ev1:/sdcard/Android/data/com.fict.smsbackup/files/smsbak.db", sms_backup),
    ("dating.db", "ev1:/backup/AppDomain-com.fict.matchup/Library/dating.db", dating_json),
]


# ====================================================================== HOLD-OUT set
# Written AFTER the rules were tuned on CORPUS and evaluated once without changing the rules (numbers in
# docs/validation/app-finder.md). Truth may list "alt_kinds": a defensible second reading (counted as detected,
# fields not scored).
def tg_lite(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE peers (peer_id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT, username TEXT, phone TEXT);
    CREATE TABLE dialogs (dialog_id INTEGER PRIMARY KEY, peer_id INTEGER, unread_count INTEGER, top_message INTEGER,
                          pinned INTEGER);
    CREATE TABLE messages_v2 (mid INTEGER PRIMARY KEY, uid INTEGER, out INTEGER, date INTEGER, message TEXT,
                              media BLOB, read_state INTEGER);
    """)
    for i in range(1, 21):
        c.execute("INSERT INTO peers VALUES (?,?,?,?,?)", (1000 + i, r.choice(FIRST), r.choice(LAST),
                                                           f"user_{r.choice(FIRST).lower()}{i}", "91" + _phone(r)))
    for i in range(1, 16):
        c.execute("INSERT INTO dialogs VALUES (?,?,?,?,0)", (1000 + i, 1000 + i, r.randint(0, 9), r.randint(1, 900)))
    for i in range(1, 901):
        media = bytes([0x08, r.randint(1, 5), 0x12, 0x03]) + b"jpg" if i % 9 == 0 else None
        c.execute("INSERT INTO messages_v2 VALUES (?,?,?,?,?,?,1)", (i, 1000 + r.randint(1, 15), r.choice([0, 1]),
                                                                     int(T0 + i * 45), r.choice(EN + HINGLISH + HINDI),
                                                                     media))
    c.commit()
    c.close()
    return {"peers": {"kind": "contact", "fields": {"name": "first_name", "number": "phone"}},
            "dialogs": None,
            "messages_v2": {"kind": "chat", "fields": {"ts": "date", "text": "message", "conversation|sender": "uid",
                                                       "direction": "out"}}}


def ride_app(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE trips (trip_id TEXT PRIMARY KEY, pickup_lat REAL, pickup_lng REAL, drop_lat REAL, drop_lng REAL,
                        requested_at TEXT, fare_inr REAL, driver_name TEXT, driver_phone TEXT, status TEXT);
    CREATE TABLE saved_places (id INTEGER PRIMARY KEY, label TEXT, address TEXT, lat REAL, lng REAL);
    """)
    for i in range(1, 121):
        t = dt.datetime.fromtimestamp(T0 + i * 3000, dt.timezone(dt.timedelta(hours=5, minutes=30)))
        c.execute("INSERT INTO trips VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (f"{r.getrandbits(128):032x}", round(12.97 + r.uniform(-0.05, 0.05), 6),
                   round(77.59 + r.uniform(-0.05, 0.05), 6), round(12.97 + r.uniform(-0.05, 0.05), 6),
                   round(77.59 + r.uniform(-0.05, 0.05), 6), t.isoformat(timespec="seconds"),
                   round(r.uniform(80, 900), 2), _name(r), "+91" + _phone(r), r.choice(["COMPLETED", "CANCELLED"])))
    for i, (lb, ad) in enumerate([("Home", "12 Fict Layout, Bengaluru"), ("Work", "Sample Tech Park, Bengaluru"),
                                  ("Gym", "Demo Road, Bengaluru")], 1):
        c.execute("INSERT INTO saved_places VALUES (?,?,?,?,?)", (i, lb, ad, round(12.97 + i / 100, 6),
                                                                 round(77.59 + i / 100, 6)))
    c.commit()
    c.close()
    return {"trips": {"kind": "location", "alt_kinds": ["transaction"],
                      "fields": {"lat": ["pickup_lat", "drop_lat"], "lon": ["pickup_lng", "drop_lng"],
                                 "ts": "requested_at"}},
            "saved_places": {"kind": "location", "fields": {"lat": "lat", "lon": "lng"}}}


def facetime_recents(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE recents (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, handle TEXT, service TEXT, start_date REAL,
                          duration REAL, answered INTEGER, originated INTEGER);
    """)
    for i in range(1, 151):
        h = r.choice(["+91" + _phone(r), f"{r.choice(FIRST).lower()}.fict@example.com"])
        c.execute("INSERT INTO recents(handle, service, start_date, duration, answered, originated) VALUES "
                  "(?,?,?,?,?,?)", (h, r.choice(["audio", "video"]), T0 - COCOA + i * 4000.123,
                                    round(r.uniform(0, 900), 3), r.choice([0, 1]), r.choice([0, 1])))
    c.commit()
    c.close()
    return {"recents": {"kind": "call", "fields": {"ts": "start_date", "number": "handle", "duration": "duration",
                                                   "direction": "originated"}}}


def upi_wallet(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE txn_history (id INTEGER PRIMARY KEY, txn_ref TEXT, amount_paise INTEGER, currency TEXT,
                              payer_vpa TEXT, payee_vpa TEXT, txn_time INTEGER, txn_status TEXT, note TEXT);
    CREATE TABLE beneficiaries (id INTEGER PRIMARY KEY, nickname TEXT, vpa TEXT, mobile TEXT, added_on INTEGER);
    """)
    for i in range(1, 251):
        c.execute("INSERT INTO txn_history VALUES (?,?,?,?,?,?,?,?,?)",
                  (i, f"UPI{400000000000 + i}", r.randint(100, 500000) * 100, "INR", "me.fict@okicici",
                   f"{r.choice(FIRST).lower()}{r.randint(1, 50)}@ybl", int((T0 + i * 1234) * 1000),
                   r.choice(["SUCCESS", "FAILED", "PENDING"]), r.choice(["rent", "dinner", "", "loan repay", "petrol"])))
    for i in range(1, 26):
        c.execute("INSERT INTO beneficiaries VALUES (?,?,?,?,?)", (i, _name(r), f"{r.choice(FIRST).lower()}{i}@ybl",
                                                                   _phone(r), int((T0 - 86400 * i) * 1000)))
    c.commit()
    c.close()
    return {"txn_history": {"kind": "transaction", "fields": {"amount": "amount_paise", "ts": "txn_time",
                                                              "counterparty": ["payee_vpa", "payer_vpa"]}},
            "beneficiaries": {"kind": "contact", "fields": {"name": "nickname", "number": ["mobile", "vpa"]}}}


def diary_app(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE diary_entries (_id INTEGER PRIMARY KEY, entry_title TEXT, entry_body TEXT, mood INTEGER,
                                created INTEGER, updated INTEGER);
    CREATE TABLE tags (id INTEGER PRIMARY KEY, tag TEXT);
    """)
    for i in range(1, 61):
        body = " ".join(r.choice(NOTES + EN) + "." for _ in range(r.randint(2, 6)))
        c.execute("INSERT INTO diary_entries VALUES (?,?,?,?,?,?)", (i, f"Day {i}", body, r.randint(1, 5),
                                                                     int((T0 + i * 86400) * 1000),
                                                                     int((T0 + i * 86400 + 600) * 1000)))
    for i, t in enumerate(["family", "work", "money", "travel"], 1):
        c.execute("INSERT INTO tags VALUES (?,?)", (i, t))
    c.commit()
    c.close()
    return {"diary_entries": {"kind": "other", "fields": {"text": "entry_body", "ts": "created",
                                                          "title": "entry_title"}},
            "tags": None}


def media_store(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE media_store (_id INTEGER PRIMARY KEY, _data TEXT, date_taken INTEGER, latitude REAL,
                              longitude REAL, mime_type TEXT, _size INTEGER);
    """)
    for i in range(1, 201):
        geo = r.random() < 0.8
        c.execute("INSERT INTO media_store VALUES (?,?,?,?,?,?,?)",
                  (i, f"/storage/emulated/0/DCIM/Camera/IMG_2024030{1 + i % 9}_{i:04d}.jpg",
                   int((T0 + i * 700) * 1000), round(19.07 + r.uniform(-0.1, 0.1), 6) if geo else None,
                   round(72.87 + r.uniform(-0.1, 0.1), 6) if geo else None, "image/jpeg", r.randint(10 ** 5, 10 ** 7)))
    c.commit()
    c.close()
    return {"media_store": {"kind": "location", "fields": {"lat": "latitude", "lon": "longitude",
                                                           "ts": "date_taken"}}}


def forum_app(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE posts (post_id INTEGER PRIMARY KEY, title TEXT, url TEXT, created_utc REAL);
    CREATE TABLE comments (comment_id INTEGER PRIMARY KEY, post_id INTEGER, author_handle TEXT, content TEXT,
                           created_utc REAL, score INTEGER);
    """)
    for i in range(1, 31):
        c.execute("INSERT INTO posts VALUES (?,?,?,?)", (i, f"Discussion thread {i} about local elections",
                                                         f"https://forum.example.net/r/local/{i}", T0 + i * 1000.5))
    for i in range(1, 401):
        c.execute("INSERT INTO comments VALUES (?,?,?,?,?,?)",
                  (i, r.randint(1, 30), "@" + r.choice(FIRST).lower() + str(r.randint(1, 30)),
                   r.choice(EN + HINGLISH) + (" " + r.choice(EN) if r.random() < 0.5 else ""), T0 + i * 97.25,
                   r.randint(-5, 50)))
    c.commit()
    c.close()
    return {"posts": {"kind": "web", "alt_kinds": ["other"], "fields": {"url": "url", "title": "title",
                                                                       "ts": "created_utc"}},
            "comments": {"kind": "chat", "fields": {"text": "content", "sender": "author_handle",
                                                    "conversation": "post_id", "ts": "created_utc"}}}


def work_decoys(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE room_master_table (id INTEGER PRIMARY KEY, identity_hash TEXT);
    CREATE TABLE WorkSpec (id TEXT PRIMARY KEY, state INTEGER, worker_class_name TEXT, input BLOB,
                           period_start_time INTEGER, run_attempt_count INTEGER);
    CREATE TABLE Dependency (work_spec_id TEXT, prerequisite_id TEXT);
    CREATE TABLE ad_impressions (id INTEGER PRIMARY KEY, ad_unit TEXT, shown_at INTEGER, clicked INTEGER,
                                 revenue_micros INTEGER);
    CREATE TABLE crash_reports (id INTEGER PRIMARY KEY, stacktrace TEXT, ts INTEGER, app_version TEXT);
    """)
    c.execute("INSERT INTO room_master_table VALUES (42, 'abc123')")
    ids = [f"{r.getrandbits(128):032x}" for _ in range(40)]
    for i, w in enumerate(ids):
        c.execute("INSERT INTO WorkSpec VALUES (?,?,?,?,?,?)", (w, r.randint(0, 5),
                                                               r.choice(["com.fict.sync.SyncWorker",
                                                                         "com.fict.upload.UploadWorker"]),
                                                               b"\x00\x01" + bytes(8), int((T0 + i * 900) * 1000),
                                                               r.randint(0, 3)))
        if i:
            c.execute("INSERT INTO Dependency VALUES (?,?)", (w, ids[i - 1]))
    for i in range(1, 300):
        c.execute("INSERT INTO ad_impressions VALUES (?,?,?,?,?)", (i, r.choice(["banner_home", "interstitial_1"]),
                                                                    int((T0 + i * 50) * 1000), r.choice([0, 0, 1]),
                                                                    r.randint(0, 9000)))
    for i in range(1, 40):
        c.execute("INSERT INTO crash_reports VALUES (?,?,?,?)",
                  (i, f"java.lang.NullPointerException: Attempt to invoke virtual method on a null object reference\n"
                      f"\tat com.fict.ui.MainActivity.onResume(MainActivity.java:{100 + i})\n\tat android.app."
                      f"Activity.performResume(Activity.java:8000)", int(T0 + i * 3600), "4.1." + str(i % 3)))
    c.commit()
    c.close()
    return {"WorkSpec": None, "Dependency": None, "ad_impressions": None, "crash_reports": None}


def mail_client(path, r):
    c = _con(path)
    c.executescript("""
    CREATE TABLE mails (id INTEGER PRIMARY KEY, from_addr TEXT, to_addrs TEXT, subject TEXT, snippet TEXT,
                        date_ms INTEGER, folder TEXT, has_attachment INTEGER);
    """)
    for i in range(1, 201):
        out = r.random() < 0.4
        me, other = "me.fict@example.com", f"{r.choice(FIRST).lower()}.{r.choice(LAST).lower()}@example.org"
        c.execute("INSERT INTO mails VALUES (?,?,?,?,?,?,?,?)",
                  (i, me if out else other, other if out else me, f"Re: {r.choice(NOTES)[:30]}",
                   r.choice(EN) + " " + r.choice(EN), int((T0 + i * 1500) * 1000), "SENT" if out else "INBOX",
                   r.choice([0, 1])))
    c.commit()
    c.close()
    return {"mails": {"kind": "chat", "fields": {"sender": "from_addr", "recipient": "to_addrs", "text": "snippet",
                                                 "ts": "date_ms", "direction": "folder"}}}


HOLDOUT = [
    ("tg_lite.sqlite", "ev2:/data/data/org.fict.tglite/files/tg_lite.sqlite", tg_lite),
    ("ride.db", "ev2:/data/data/com.fict.rides/databases/ride.db", ride_app),
    ("recents.db", "ev2:/backup/AppDomain-com.fict.callrecents/Library/recents.db", facetime_recents),
    ("wallet.db", "ev2:/data/data/com.fict.upiwallet/databases/wallet.db", upi_wallet),
    ("diary.db", "ev2:/data/data/com.fict.diary/databases/diary.db", diary_app),
    ("media.db", "ev2:/data/data/com.fict.gallery/databases/media.db", media_store),
    ("forum.db", "ev2:/data/data/com.fict.forum/databases/forum.db", forum_app),
    ("work.db", "ev2:/data/data/com.fict.app2/databases/work.db", work_decoys),
    ("mail.db", "ev2:/data/data/com.fict.mail/databases/mail.db", mail_client),
]


def build_holdout(d: str, seed: int = 11) -> dict:
    return build(d, seed, HOLDOUT)


def build(d: str, seed: int = 7, corpus=None) -> dict:
    os.makedirs(d, exist_ok=True)
    out = {}
    for fname, vpath, fn in corpus or CORPUS:
        r = random.Random(f"{seed}:{fname}")
        p = os.path.join(d, fname)
        out[fname] = {"path": p, "vpath": vpath, "truth": fn(p, r)}
    return out


def evaluate(results: dict, corpus: dict) -> dict:
    """Kind detection precision / recall and field-mapping accuracy over the corpus.

    ``results`` = {file: detect_db() result}. Table-level: TP = proposed with the right kind; FP = proposed for a
    decoy or with the wrong kind; FN = a real table not proposed (or proposed with the wrong kind)."""
    tp = fp = fn = tn = 0
    f_ok = f_total = 0
    rows = []
    for fname, meta in corpus.items():
        cands = {c["table"]: c for c in results[fname]["candidates"]}
        for table, truth in meta["truth"].items():
            c = cands.get(table)
            got = c["kind"] if c else None
            want = truth["kind"] if truth else None
            ok_fields = tot_fields = 0
            misses = []
            if want and got == want and isinstance(truth["fields"].get("direction"), str):
                # a direction flag column must never be read as a party (sender / recipient / conversation ...)
                dcol = truth["fields"]["direction"]
                party_truth = {v for k, v in truth["fields"].items() if k != "direction" and isinstance(v, str)}
                for role in ("sender", "recipient", "conversation", "counterparty", "number"):
                    if c["mapping"]["fields"].get(role) == dcol and dcol not in party_truth:
                        tot_fields += 1
                        misses.append(f"{role}: direction flag {dcol} read as a party")
            if want and got != want and got in (truth.get("alt_kinds") or []):
                tp += 1                    # defensible second reading: detected, fields not scored
            elif want and got == want:
                tp += 1
                for fk, col in truth["fields"].items():
                    alts = col if isinstance(col, list) else [col]
                    keys = fk.split("|")
                    f = c["mapping"]["fields"]
                    vals = []
                    for k in keys:
                        v = f.get(k)
                        vals.append(v.get("column") if isinstance(v, dict) else v)
                    tot_fields += 1
                    if any(v in alts for v in vals):
                        ok_fields += 1
                    else:
                        misses.append(f"{fk}: want {col}, got {vals}")
            elif want and got != want:
                fn += 1
                if got:
                    fp += 1
            elif not want and got:
                fp += 1
            else:
                tn += 1
            f_ok += ok_fields
            f_total += tot_fields
            rows.append({"db": fname, "table": table, "want": want, "got": got,
                         "confidence": c["confidence"] if c else None, "fields_ok": ok_fields,
                         "fields_total": tot_fields, "misses": misses})
        for table in cands:
            if table not in meta["truth"]:
                fp += 1
                rows.append({"db": fname, "table": table, "want": "(not in truth)", "got": cands[table]["kind"]})
    prec = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 1.0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": round(prec, 3), "recall": round(rec, 3),
            "field_accuracy": round(f_ok / f_total, 3) if f_total else 1.0, "fields_ok": f_ok,
            "fields_total": f_total, "rows": rows}
