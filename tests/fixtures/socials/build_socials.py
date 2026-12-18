"""Builds SYNTHETIC account-data exports for tests/test_socials.py. Every person, number, address and message is
fictional; IP addresses are from the documentation ranges (RFC 5737 / RFC 3849).

The Signal backup and the Signal Desktop SQLCipher database are produced by an encryption side written here
independently of the parser (key derivation per the Signal-Android source, HKDF from `cryptography`), so the
decryption in analyser/extract/parsers/socials/signal.py is checked against it.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import sqlite3
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SIGNAL_PASSPHRASE = "12345 67890 12345 67890 12345 67890"
SIGNAL_DESKTOP_KEY = "a1" * 32
TINY_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f141d1a1f"
    "1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100ffc4001f0000"
    "010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000017d010203000411"
    "05122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445"
    "464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9"
    "aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100"
    "003f00fbd3ffd9")


def U(*a) -> float:
    return dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()


def moji(s: str) -> str:
    """How Meta writes text: each UTF-8 byte as its own code point (\\u00XX)."""
    return s.encode("utf-8").decode("latin-1")


def W(path: str, data) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as f:
        f.write(data)
    return path


def J(path: str, obj, ascii_only: bool = True) -> str:
    return W(path, json.dumps(obj, ensure_ascii=ascii_only, indent=1))


# ====================================================================== Meta
def build_facebook(root: str, facts: dict) -> None:
    fb = os.path.join(root, "facebook-ravikumar.demo-2024-05-01-Ab12Cd")
    act = os.path.join(fb, "your_activity_across_facebook")
    thread = "priyasharma_10158"
    photo_rel = f"your_activity_across_facebook/messages/inbox/{thread}/photos/4410001.jpg"
    W(os.path.join(fb, photo_rel), TINY_JPEG)
    hindi = "नमस्ते, कल मिलते हैं 🙂"
    t0 = U(2024, 3, 1, 10, 0)
    msgs = [
        {"sender_name": moji("Priya Shärma"), "timestamp_ms": int((t0 + 300) * 1000), "content": moji(hindi),
         "is_geoblocked_for_viewer": False},
        {"sender_name": "Ravi Kumar", "timestamp_ms": int((t0 + 120) * 1000), "photos": [
            {"uri": photo_rel, "creation_timestamp": int(t0 + 120)}], "is_geoblocked_for_viewer": False},
        {"sender_name": "Ravi Kumar", "timestamp_ms": int(t0 * 1000),
         "content": "Meet at the usual place https://maps.google.com/?q=19.0760,72.8777",
         "reactions": [{"reaction": moji("❤"), "actor": moji("Priya Shärma")}]},
    ]
    J(os.path.join(act, "messages", "inbox", thread, "message_1.json"),
      {"participants": [{"name": moji("Priya Shärma")}, {"name": "Ravi Kumar"}], "messages": msgs,
       "title": moji("Priya Shärma"), "is_still_participant": True, "thread_path": f"inbox/{thread}",
       "magic_words": []})
    facts["fb_hindi"] = hindi
    facts["fb_photo_rel"] = photo_rel
    J(os.path.join(fb, "personal_information", "profile_information", "profile_information.json"),
      {"profile_v2": {"name": {"full_name": "Ravi Kumar"}, "emails": {"emails": ["ravi.k.demo@example.com"],
                                                                    "previous_emails": []},
                      "phone_numbers": [{"phone_number": "+91 98765 43210"}], "username": "ravikumar.demo",
                      "registration_timestamp": int(U(2015, 6, 1)), "birthday": {"year": 1990, "month": 4, "day": 2},
                      "current_city": {"name": "Pune, Maharashtra"}}})
    J(os.path.join(fb, "security_and_login_information", "account_activity.json"),
      {"account_activity_v2": [
          {"action": "Login", "timestamp": int(U(2024, 2, 1, 9)), "ip_address": "203.0.113.45",
           "user_agent": "Mozilla/5.0 (Linux; Android 13; SM-A515F) AppleWebKit/537.36", "datr_cookie": "dEmOcOoKiE1",
           "city": "Pune", "region": "Maharashtra", "country": "IN", "site_name": "Facebook app"},
          {"action": "Session updated", "timestamp": int(U(2024, 2, 5, 9)), "ip_address": "198.51.100.7",
           "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "city": "Mumbai", "country": "IN"}]})
    J(os.path.join(fb, "connections", "friends", "your_friends.json"),
      {"friends_v2": [{"name": moji("Priya Shärma"), "timestamp": int(U(2016, 1, 1))},
                      {"name": "Suresh Patil", "timestamp": int(U(2017, 1, 1))}]})
    J(os.path.join(fb, "logged_information", "search", "your_search_history.json"),
      {"searches_v2": [{"timestamp": int(U(2024, 1, 10)), "data": [{"text": "cheap flights goa"}],
                        "title": "You searched Facebook"}]})
    J(os.path.join(fb, "your_facebook_activity", "comments_and_reactions", "comments.json"),
      {"comments_v2": [{"timestamp": int(U(2024, 1, 12)), "data": [{"comment": {
          "timestamp": int(U(2024, 1, 12)), "comment": "See you there!", "author": "Ravi Kumar"}}],
          "title": "Ravi Kumar commented on Suresh Patil's post."}]})
    J(os.path.join(fb, "your_facebook_activity", "posts", "your_posts__check_ins__photos_and_videos_1.json"),
      [{"timestamp": int(U(2024, 1, 15)), "data": [{"post": "Weekend trip!"}], "attachments": [{"data": [{"media": {
          "uri": "your_facebook_activity/posts/media/trip.jpg", "creation_timestamp": int(U(2024, 1, 15)),
          "media_metadata": {"photo_metadata": {"exif_data": [{"latitude": 15.4909, "longitude": 73.8278}]}}}}]}]}])
    J(os.path.join(fb, "logged_information", "location", "last_location.json"),
      {"last_location_v2": {"time": int(U(2024, 4, 30, 18)), "coordinate": {"latitude": 18.5204,
                                                                            "longitude": 73.8567}}})
    # HTML variant of another thread (2023 layout)
    html_msgs = "".join(
        f'<div class="pam _3-95 _2ph- _a6-g uiBoxWhite noborder"><div class="_3-95 _2pim _a6-h _a6-i">{s}</div>'
        f'<div class="_3-95 _a6-p"><div><div></div><div>{t}</div></div></div>'
        f'<div class="_3-94 _a6-o">{d}</div></div>'
        for s, t, d in [("Suresh Patil", "Payment done, check UPI", "Mar 02, 2024 9:15:00 pm"),
                        ("Ravi Kumar", "Received, thanks", "Mar 02, 2024 9:10:00 pm")])
    W(os.path.join(act, "messages", "inbox", "sureshpatil_2201", "message_1.html"),
      f"<html><head><title>Suresh Patil</title></head><body><div class=\"_a705\">{html_msgs}</div></body></html>")
    W(os.path.join(fb, "security_and_login_information", "logins_and_logouts.html"),
      '<html><head><title>Logins and logouts</title></head><body>'
      '<div class="pam _3-95 _2ph- _a6-g uiBoxWhite noborder"><div class="_3-95 _2pim _a6-h _a6-i">Login</div>'
      '<div class="_3-95 _a6-p"><table><tr><td>IP Address</td><td>192.0.2.10</td></tr></table></div>'
      '<div class="_3-94 _a6-o">Feb 10, 2024 8:00:00 am</div></div></body></html>')


def build_instagram(root: str, facts: dict) -> None:
    ig = os.path.join(root, "instagram-anil.demo-2024-04-20-Xy99")
    act = os.path.join(ig, "your_instagram_activity", "messages", "inbox", "meera_998877")
    J(os.path.join(act, "message_1.json"),
      {"participants": [{"name": "meera.demo"}, {"name": "anil.demo"}], "messages": [
          {"sender_name": "meera.demo", "timestamp_ms": int(U(2024, 4, 1, 12, 5) * 1000), "content": "kal 5 baje?",
           "is_geoblocked_for_viewer": False},
          {"sender_name": "anil.demo", "timestamp_ms": int(U(2024, 4, 1, 12) * 1000), "content": "Free tomorrow?",
           "share": {"link": "https://www.instagram.com/p/DEMO123/"}, "is_geoblocked_for_viewer": False}],
       "title": "meera.demo", "is_still_participant": True, "thread_path": "inbox/meera_998877"})
    # localised labels (Spanish) - values are classified by pattern, not by label
    J(os.path.join(ig, "security_and_login_information", "login_and_profile_creation", "login_activity.json"),
      {"account_history_login_history": [{"title": "2024-04-02T08:00:00+00:00", "media_map_data": {},
                                          "string_map_data": {
                                              "Nombre de la cookie": {"value": "cookieDEMO", "timestamp": 0},
                                              "Dirección IP": {"value": "203.0.113.99", "timestamp": 0},
                                              "Hora": {"value": "", "timestamp": int(U(2024, 4, 2, 8))},
                                              "Agente de usuario": {"value": "Instagram 300.0.0 Android (33/13; "
                                                                             "420dpi; Redmi Note 9)", "timestamp": 0}}}]})
    J(os.path.join(ig, "connections", "followers_and_following", "followers_1.json"),
      [{"title": "", "media_list_data": [], "string_list_data": [
          {"href": "https://www.instagram.com/meera.demo", "value": "meera.demo", "timestamp": int(U(2023, 5, 1))}]}])
    J(os.path.join(ig, "personal_information", "personal_information", "personal_information.json"),
      {"profile_user": [{"media_map_data": {}, "string_map_data": {
          "Email": {"href": "", "value": "anil.demo@example.org", "timestamp": 0},
          "Phone Number": {"href": "", "value": "+919812300000", "timestamp": 0},
          "Username": {"href": "", "value": "anil.demo", "timestamp": 0},
          "Name": {"href": "", "value": "Anil Demo", "timestamp": 0}}}]})
    J(os.path.join(ig, "logged_information", "recent_searches", "account_searches.json"),
      {"searches_user": [{"title": "", "media_map_data": {}, "string_map_data": {
          "Search": {"href": "", "value": "bike.parts.demo", "timestamp": 0},
          "Time": {"href": "", "value": "", "timestamp": int(U(2024, 3, 3))}}}]})


# ====================================================================== WhatsApp
def build_whatsapp(root: str, facts: dict) -> None:
    wa = os.path.join(root, "whatsapp_records")
    rows = [("Service", "WhatsApp"), ("Internal Ticket Number", "000000000000001"),
            ("Account Identifier", "+91 98765 43210"), ("Account Type", "WhatsApp"),
            ("Generated", "2024-05-02 10:00:00 UTC"),
            ("Ip Addresses", None), ("Time", "2024-04-20 06:30:00 UTC"), ("IP Address", "203.0.113.20"),
            ("Time", "2024-04-21 07:45:00 UTC"), ("IP Address", "2001:db8::25"),
            ("Connection Info", None), ("Device Id", "0"), ("App Version", "2.24.8.85"),
            ("OS Version", "13"), ("Device Manufacturer", "samsung"), ("Device Model", "SM-A515F"),
            ("Last seen", "2024-05-01 22:10:00 UTC"), ("Last Ip", "198.51.100.40"), ("Push Name", "Ravi K"),
            ("Groups Info", None), ("Id", "120363000000000001"), ("Creation", "2023-01-05 10:00:00 UTC"),
            ("Size", "12"), ("Subject", "Goa Trip Plan"), ("Id", "120363000000000002"),
            ("Creation", "2022-03-01 09:00:00 UTC"), ("Size", "4"), ("Subject", "Family"),
            ("Address Book Info", None), ("Symmetric contacts", None), ("+91 91234 56780", None),
            ("+91 99887 76655", None), ("Asymmetric contacts", None), ("+91 90000 11122", None),
            ("Message Log", None), ("Timestamp", "2024-04-20 06:31:00 UTC"), ("Message Id", "3EB0DEMO01"),
            ("Sender", "+91 98765 43210"), ("Recipients", "+91 91234 56780"), ("Sender Ip", "203.0.113.20"),
            ("Sender Port", "40123"), ("Sender Device", "android"), ("Type", "text"),
            ("Message Style", "individual"), ("Message Size", "120")]
    body = []
    for k, v in rows:
        if v is None:
            body.append(f'<div class="section"><h3>{k}</h3></div>')
        else:
            body.append(f'<div class="row"><div class="label">{k}</div><div class="value">{v}</div></div>')
    W(os.path.join(wa, "records.html"), "<html><head><title>Records</title></head><body>" + "".join(body) +
      "</body></html>")
    J(os.path.join(root, "whatsapp_account_info", "user_information.json"),
      {"wa_user_info": {"phone_number": "+919876543210", "push_name": "Ravi K", "about": "Busy"},
       "wa_groups": [{"subject": "Cricket Club", "creation": "2021-07-01T10:00:00Z", "participants": 20}],
       "wa_contacts": [{"phone": "+91 91234 56780"}, {"phone": "+91 99887 76655"}],
       "wa_connection_info": {"last_ip": "198.51.100.41"}})


# ====================================================================== X / Twitter
def build_x(root: str, facts: dict) -> None:
    d = os.path.join(root, "twitter-2024-05-03-abcdef", "data")
    W(os.path.join(d, "account.js"), "window.YTD.account.part0 = " + json.dumps([{"account": {
        "email": "ravi.x.demo@example.com", "createdVia": "android", "username": "ravi_demo", "accountId": "1001",
        "createdAt": "2014-02-01T10:00:00.000Z", "accountDisplayName": "Ravi Demo"}}], indent=2))
    W(os.path.join(d, "tweets.js"), "window.YTD.tweets.part0 = " + json.dumps([{"tweet": {
        "id_str": "1700000000000000001", "full_text": "Off to Goa @meera_demo", "created_at":
            "Fri Mar 01 10:00:00 +0000 2024", "entities": {"user_mentions": [{"screen_name": "meera_demo"}],
                                                          "urls": []}, "source": "<a href=\"x\">Twitter for Android</a>"}}]))
    W(os.path.join(d, "direct-messages.js"), "window.YTD.direct_messages.part0 = " + json.dumps([{"dmConversation": {
        "conversationId": "1001-2002", "messages": [
            {"messageCreate": {"recipientId": "2002", "senderId": "1001", "text": "Did you send it?",
                               "createdAt": "2024-03-02T08:00:00.000Z", "id": "9001", "mediaUrls": [], "urls": []}},
            {"messageCreate": {"recipientId": "1001", "senderId": "2002", "text": "Yes, check",
                               "createdAt": "2024-03-02T08:05:00.000Z", "id": "9002",
                               "mediaUrls": ["https://ton.twitter.com/dm/9002/demo.jpg"], "urls": []}}]}}]))
    W(os.path.join(d, "follower.js"), "window.YTD.follower.part0 = " + json.dumps(
        [{"follower": {"accountId": "2002", "userLink": "https://twitter.com/intent/user?user_id=2002"}}]))
    W(os.path.join(d, "ip-audit.js"), "window.YTD.ip_audit.part0 = " + json.dumps(
        [{"ipAudit": {"accountId": "1001", "createdAt": "2024-03-01T09:59:00.000Z", "loginIp": "203.0.113.77"}}]))


# ====================================================================== Snapchat
def build_snapchat(root: str, facts: dict) -> None:
    d = os.path.join(root, "mydata~1714000000", "json")
    J(os.path.join(d, "chat_history.json"), {"kiran_demo": [
        {"From": "kiran_demo", "Media Type": "TEXT", "Created": "2024-04-10 14:00:00 UTC", "Content": "where r u",
         "Conversation Title": None, "IsSender": False, "Created(microseconds)": int(U(2024, 4, 10, 14) * 1e6)},
        {"From": "ravi_snap", "Media Type": "TEXT", "Created": "2024-04-10 14:01:00 UTC", "Content": "station",
         "Conversation Title": None, "IsSender": True, "Created(microseconds)": int(U(2024, 4, 10, 14, 1) * 1e6)}]})
    J(os.path.join(d, "snap_history.json"), {
        "Received Snap History": [{"From": "kiran_demo", "Media Type": "IMAGE", "Created": "2024-04-11 09:00:00 UTC"}],
        "Sent Snap History": [{"To": "kiran_demo", "Media Type": "VIDEO", "Created": "2024-04-11 09:02:00 UTC"}]})
    J(os.path.join(d, "friends.json"), {"Friends": [{"Username": "kiran_demo", "Display Name": "Kiran",
                                                     "Creation Timestamp": "2022-01-01 00:00:00 UTC",
                                                     "Last Modified Timestamp": "2023-01-01 00:00:00 UTC",
                                                     "Source": "Added by username"}], "Blocked Users": []})
    J(os.path.join(d, "location_history.json"), {"Location History": [
        {"Time": "2024/04/10 13:55:00 UTC", "Latitude, Longitude": "12.9716 ± 15.0 meters, 77.5946 ± 15.0 meters"}]})
    J(os.path.join(d, "account.json"), {"Basic Information": {"Username": "ravi_snap", "Name": "Ravi",
                                                              "Creation Date": "2019-05-05 10:00:00 UTC",
                                                              "Registration IP": "198.51.100.88", "Country": "IN"},
                                        "Login History": [{"IP": "203.0.113.5", "Country": "IN",
                                                           "Created": "2024-04-09 07:00:00 UTC", "Status": "success",
                                                           "Device": "Android SM-A515F"}]})


# ====================================================================== Telegram
def build_telegram(root: str, facts: dict) -> None:
    J(os.path.join(root, "Telegram Desktop", "DataExport_2024-05-04", "result.json"), {
        "about": "Here is the data you requested.",
        "personal_information": {"user_id": 5550001, "first_name": "Ravi", "last_name": "Kumar",
                                 "phone_number": "+91 98765 43210", "username": "@ravi_tg_demo", "bio": ""},
        "contacts": {"about": "contacts", "list": [{"user_id": 5550002, "first_name": "Meera", "last_name": "",
                                                    "phone_number": "+91 91234 56780", "date": "2023-01-01T10:00:00",
                                                    "date_unixtime": str(int(U(2023, 1, 1, 10)))}]},
        "sessions": {"about": "sessions", "list": [{"last_active": "2024-05-03T20:00:00",
                                                    "last_active_unixtime": str(int(U(2024, 5, 3, 20))),
                                                    "last_ip": "203.0.113.150", "last_country": "India",
                                                    "last_region": "Maharashtra", "application_name": "Telegram Android",
                                                    "application_version": "10.12", "device_model": "Redmi Note 9",
                                                    "platform": "Android", "system_version": "13",
                                                    "created": "2023-06-01T10:00:00"}]},
        "chats": {"about": "chats", "list": [{"name": "Meera", "type": "personal_chat", "id": 5550002, "messages": [
            {"id": 1, "type": "message", "date": "2024-05-01T10:00:00", "date_unixtime": str(int(U(2024, 5, 1, 4, 30))),
             "from": "Meera", "from_id": "user5550002", "text": "Parcel reached"}]}]}}, ascii_only=False)


# ====================================================================== Apple Messages
def build_imessage(root: str, facts: dict) -> None:
    base = os.path.join(root, "macbook", "Users", "ravi", "Library", "Messages")
    att_rel = "Attachments/ab/11/0F0E-DEMO/IMG_0042.jpg"
    W(os.path.join(base, att_rel), TINY_JPEG)
    p = os.path.join(base, "chat.db")
    if os.path.exists(p):
        os.remove(p)
    c = sqlite3.connect(p)
    c.executescript("""
    CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, service TEXT);
    CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, guid TEXT, chat_identifier TEXT, display_name TEXT, style INTEGER);
    CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
    CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER, message_date INTEGER);
    CREATE TABLE message (ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB, handle_id INTEGER,
        service TEXT, date INTEGER, date_read INTEGER, date_delivered INTEGER, is_from_me INTEGER,
        associated_message_type INTEGER DEFAULT 0, associated_message_guid TEXT, cache_has_attachments INTEGER,
        item_type INTEGER DEFAULT 0, destination_caller_id TEXT);
    CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, guid TEXT, filename TEXT, mime_type TEXT, transfer_name TEXT,
        total_bytes INTEGER);
    CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
    """)
    c.executemany("INSERT INTO handle VALUES (?,?,?)", [(1, "+919123456780", "iMessage"),
                                                        (2, "meera.demo@example.com", "iMessage")])
    c.executemany("INSERT INTO chat VALUES (?,?,?,?,?)", [(1, "iMessage;-;+919123456780", "+919123456780", "", 45),
                                                          (2, "iMessage;+;chat99", "chat99", "Trip Group", 43)])
    c.executemany("INSERT INTO chat_handle_join VALUES (?,?)", [(1, 1), (2, 1), (2, 2)])
    ns = lambda *a: int((U(*a) - 978307200) * 1e9)  # noqa: E731
    text_ab = "Hidden in attributedBody"
    ab = (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00"
          b"\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + bytes([len(text_ab)]) + text_ab.encode() + b"\x86")
    c.executemany("INSERT INTO message (ROWID, guid, text, attributedBody, handle_id, service, date, date_read, "
                  "is_from_me, cache_has_attachments, destination_caller_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
                      (1, "G1", "Are you coming?", None, 1, "iMessage", ns(2024, 2, 1, 9), ns(2024, 2, 1, 9, 1), 0, 0,
                       "ravi.demo@icloud.example"),
                      (2, "G2", "Yes, sending photo", None, 1, "iMessage", ns(2024, 2, 1, 9, 2), 0, 1, 1,
                       "ravi.demo@icloud.example"),
                      (3, "G3", None, ab, 2, "iMessage", ns(2024, 2, 2, 18), 0, 0, 0, "ravi.demo@icloud.example"),
                      (4, "G4", "SMS reply", None, 1, "SMS", int(U(2018, 1, 1, 12) - 978307200), 0, 1, 0, None)])
    c.executemany("INSERT INTO chat_message_join VALUES (?,?,?)", [(1, 1, 0), (1, 2, 0), (2, 3, 0), (1, 4, 0)])
    c.execute("INSERT INTO attachment VALUES (1, 'A1', ?, 'image/jpeg', 'IMG_0042.jpg', ?)",
              ("~/Library/Messages/" + att_rel, len(TINY_JPEG)))
    c.execute("INSERT INTO message_attachment_join VALUES (2, 1)")
    c.commit()
    c.close()
    facts["imessage_ab_text"] = text_ab
    facts["imessage_att"] = att_rel


# ====================================================================== Signal (encryption side, independent)
def _pb_varint(v: int) -> bytes:
    out = bytearray()
    v &= (1 << 64) - 1
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def _pb(fn: int, v) -> bytes:
    if isinstance(v, bool) or isinstance(v, int):
        return _pb_varint(fn << 3) + _pb_varint(int(v))
    if isinstance(v, float):
        return _pb_varint(fn << 3 | 1) + struct.pack("<d", v)
    if isinstance(v, str):
        v = v.encode()
    return _pb_varint(fn << 3 | 2) + _pb_varint(len(v)) + v


def _signal_keys(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    # Signal-Android FullBackupBase.getBackupKey: digest.update(salt); repeat: digest.update(hash); hash = digest.digest(input)
    inp = passphrase.replace(" ", "").encode()
    md = hashlib.sha512()
    md.update(salt)
    h = inp
    for _ in range(250000):
        md.update(h)
        md.update(inp)
        h = md.digest()
        md = hashlib.sha512()
    okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=None, info=b"Backup Export").derive(h[:32])
    return okm[:32], okm[32:]


def build_signal_backup(path: str, passphrase: str, version: int = 1) -> dict:
    iv = bytes(range(0x10, 0x20))
    salt = bytes(range(0x40, 0x60))
    ck, mk = _signal_keys(passphrase, salt)
    hdr = _pb(1, _pb(1, iv) + _pb(2, salt) + _pb(3, version))
    out = bytearray(len(hdr).to_bytes(4, "big") + hdr)
    ctr = [int.from_bytes(iv[:4], "big")]

    def next_iv():
        v = (ctr[0] & 0xFFFFFFFF).to_bytes(4, "big") + iv[4:]
        ctr[0] += 1
        return v

    def frame(body: bytes):
        enc = Cipher(algorithms.AES(ck), modes.CTR(next_iv())).encryptor()
        mac = hmac.new(mk, digestmod=hashlib.sha256)
        if version >= 1:
            el = enc.update((len(body) + 10).to_bytes(4, "big"))
            mac.update(el)
            out.extend(el)
        else:
            out.extend((len(body) + 10).to_bytes(4, "big"))
        ct = enc.update(body) + enc.finalize()
        mac.update(ct)
        out.extend(ct + mac.digest()[:10])

    def blob(data: bytes):
        v = next_iv()
        enc = Cipher(algorithms.AES(ck), modes.CTR(v)).encryptor()
        ct = enc.update(data) + enc.finalize()
        out.extend(ct + hmac.new(mk, v + ct, hashlib.sha256).digest()[:10])

    def stmt(sql: str, *params):
        ps = b""
        for p in params:
            if p is None:
                ps += _pb(2, _pb(5, True))
            elif isinstance(p, str):
                ps += _pb(2, _pb(1, p))
            elif isinstance(p, int):
                ps += _pb(2, _pb(2, p))
            elif isinstance(p, bytes):
                ps += _pb(2, _pb(4, p))
        frame(_pb(2, _pb(1, sql) + ps))

    frame(_pb(5, _pb(1, 200)))
    stmt("CREATE TABLE recipient (_id INTEGER PRIMARY KEY, e164 TEXT, aci TEXT, system_joined_name TEXT, "
         "profile_joined_name TEXT, group_id TEXT)")
    stmt("CREATE TABLE thread (_id INTEGER PRIMARY KEY, recipient_id INTEGER)")
    stmt("CREATE TABLE groups (_id INTEGER PRIMARY KEY, group_id TEXT, recipient_id INTEGER, title TEXT)")
    stmt("CREATE TABLE message (_id INTEGER PRIMARY KEY, thread_id INTEGER, from_recipient_id INTEGER, "
         "to_recipient_id INTEGER, date_sent INTEGER, date_received INTEGER, type INTEGER, body TEXT)")
    stmt("CREATE TABLE attachment (_id INTEGER PRIMARY KEY, message_id INTEGER, content_type TEXT, file_name TEXT, "
         "data_size INTEGER)")
    stmt("ATTACH DATABASE 'evil.db' AS evil")                        # must be refused by the replay
    stmt("INSERT INTO recipient VALUES (?,?,?,?,?,?)", 1, "+919876543210", "aci-self", None, "Ravi", None)
    stmt("INSERT INTO recipient VALUES (?,?,?,?,?,?)", 2, "+919123456780", "aci-meera", "Meera (contact)", None, None)
    stmt("INSERT INTO recipient VALUES (?,?,?,?,?,?)", 3, None, None, None, None, "__signal_group__demo")
    stmt("INSERT INTO groups VALUES (?,?,?,?)", 1, "__signal_group__demo", 3, "Bike Club")
    stmt("INSERT INTO thread VALUES (?,?)", 1, 2)
    stmt("INSERT INTO thread VALUES (?,?)", 2, 3)
    t = int(U(2024, 3, 5, 10) * 1000)
    stmt("INSERT INTO message VALUES (?,?,?,?,?,?,?,?)", 1, 1, 2, 1, t, t + 500, 10485780, "Signal hello from Meera")
    stmt("INSERT INTO message VALUES (?,?,?,?,?,?,?,?)", 2, 1, 1, 2, t + 60000, t + 60500, 10485783,
         "Reply with picture")
    stmt("INSERT INTO message VALUES (?,?,?,?,?,?,?,?)", 3, 2, 2, 3, t + 120000, t + 120500, 10485780,
         "Group ride Sunday")
    stmt("INSERT INTO attachment VALUES (?,?,?,?,?)", 7, 2, "image/jpeg", "ride.jpg", len(TINY_JPEG))
    frame(_pb(9, _pb(1, "account.e164") + _pb(7, "+919876543210")))
    frame(_pb(4, _pb(1, 7) + _pb(2, 0) + _pb(3, len(TINY_JPEG))))
    blob(TINY_JPEG)
    frame(_pb(6, True))
    W(path, bytes(out))
    return {"attachment_sha256": hashlib.sha256(TINY_JPEG).hexdigest()}


def _sqlite_with_reserve(path: str) -> None:
    page = bytearray(4096)
    page[0:16] = b"SQLite format 3\x00"
    struct.pack_into(">H", page, 16, 4096)
    page[18], page[19], page[20], page[21], page[22], page[23] = 1, 1, 80, 64, 32, 32
    struct.pack_into(">I", page, 24, 1)
    struct.pack_into(">I", page, 28, 1)
    struct.pack_into(">I", page, 44, 4)
    struct.pack_into(">I", page, 56, 1)
    struct.pack_into(">I", page, 92, 1)
    struct.pack_into(">I", page, 96, 3045000)
    page[100] = 0x0D
    struct.pack_into(">H", page, 105, 4016)
    with open(path, "wb") as f:
        f.write(page)


def build_signal_desktop(root: str) -> None:
    d = os.path.join(root, "AppData", "Roaming", "Signal")
    os.makedirs(os.path.join(d, "sql"), exist_ok=True)
    J(os.path.join(d, "config.json"), {"key": SIGNAL_DESKTOP_KEY})
    plain = os.path.join(d, "sql", "plain.tmp")
    _sqlite_with_reserve(plain)
    c = sqlite3.connect(plain)
    c.executescript("""
    CREATE TABLE conversations (id STRING PRIMARY KEY, json TEXT, active_at INTEGER, type STRING, members TEXT,
        name TEXT, profileName TEXT, profileFamilyName TEXT, profileFullName TEXT, e164 TEXT, serviceId TEXT);
    CREATE TABLE messages (rowid INTEGER PRIMARY KEY ASC, id STRING UNIQUE, json TEXT, readStatus INTEGER,
        expires_at INTEGER, sent_at INTEGER, schemaVersion INTEGER, conversationId STRING, received_at INTEGER,
        source STRING, hasAttachments INTEGER, type STRING, body TEXT, sourceServiceId TEXT);
    """)
    c.execute("INSERT INTO conversations (id, json, type, name, e164, serviceId) VALUES (?,?,?,?,?,?)",
              ("conv-1", json.dumps({"e164": "+919123456780", "serviceId": "sid-meera"}), "private", "Meera D",
               "+919123456780", "sid-meera"))
    t = int(U(2024, 3, 6, 11) * 1000)
    c.execute("INSERT INTO messages (id, json, sent_at, conversationId, received_at, source, type, body, "
              "sourceServiceId, hasAttachments) VALUES (?,?,?,?,?,?,?,?,?,?)",
              ("m1", json.dumps({"attachments": []}), t, "conv-1", t + 10, "+919123456780", "incoming",
               "Desktop hello", "sid-meera", 0))
    c.execute("INSERT INTO messages (id, json, sent_at, conversationId, received_at, type, body, hasAttachments) "
              "VALUES (?,?,?,?,?,?,?,?)",
              ("m2", json.dumps({"attachments": [{"path": "ab/abcdef0123", "contentType": "image/jpeg",
                                                  "fileName": "doc.jpg", "size": 10}]}), t + 5000, "conv-1",
               t + 5010, "outgoing", "Desktop reply", 1))
    c.commit()
    c.close()
    data = open(plain, "rb").read()
    os.remove(plain)
    key = bytes.fromhex(SIGNAL_DESKTOP_KEY)
    salt = bytes(range(0xA0, 0xB0))
    hkey = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3A for b in salt), 2, 32)
    out = bytearray()
    for i in range(0, len(data), 4096):
        pg = data[i:i + 4096]
        pgno = i // 4096 + 1
        body = pg[16:4096 - 80] if pgno == 1 else pg[:4096 - 80]
        iv = hashlib.md5(b"iv%d" % pgno).digest()
        ct = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor().update(body)
        mac = hmac.new(hkey, ct + iv + pgno.to_bytes(4, "little"), hashlib.sha512).digest()
        out += (salt if pgno == 1 else b"") + ct + iv + mac
    W(os.path.join(d, "sql", "db.sqlite"), bytes(out))


# ====================================================================== all
def build(root: str) -> dict:
    facts: dict = {}
    build_facebook(root, facts)
    build_instagram(root, facts)
    build_whatsapp(root, facts)
    build_x(root, facts)
    build_snapchat(root, facts)
    build_telegram(root, facts)
    build_imessage(root, facts)
    facts.update(build_signal_backup(os.path.join(root, "phone_sd", "Signal", "Backups",
                                                  "signal-2024-03-05-10-30-00.backup"), SIGNAL_PASSPHRASE))
    build_signal_desktop(root)
    return facts


if __name__ == "__main__":
    import sys
    print(json.dumps(build(sys.argv[1]), indent=1))
