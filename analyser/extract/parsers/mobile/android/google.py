"""Truecaller, Gmail app and Google Maps on Android (metadata level, best effort). Schema reference: ALEAPP
truecaller.py, gmailEmails.py, googleMapsGmm.py, googleMapsSearches.py (MIT).

Truecaller (com.truecaller) tc.db
  history      timestamp (ms), duration, ringing_duration, normalized_number, raw_number, cached_name,
               country_code, number_type, type, action, feature, filter_source, call_log_id  -> phone.call
               (type / action are Truecaller's own codes: kept as stored, direction not inferred)
  raw_contact  contact_name, contact_default_number, contact_spam_score, contact_spam_type, spam_categories,
               is_suspected_fraud, contact_search_time (ms), insert_timestamp (s), contact_badges, tc_id
               -> contact (caller-ID / spam name records; the name is Truecaller's crowd-sourced name, not the
               device owner's phone book)
Gmail (com.google.android.gm) bigTopDataDB.<id>
  item_messages.zipped_message_proto: 1 byte + zlib(protobuf). Fields (positions not documented by Google; as
  ALEAPP reads them): 17 time (ms), 5 subject, 1 {2 address, 3 name} (role not established), 2 / 4 address
  lists, 11 headers {8 mailed-by, 9 signed-by, 15 reply-to name, 17 reply-to}, 8 Message-ID, 9 In-Reply-To,
  6.2[].3.2 HTML body -> phone.email (metadata; body text with tags stripped, truncated)
Google Maps (com.google.android.apps.maps)
  gmm_myplaces.db sync_item(key_string, latitude / longitude x1e6, timestamp ms, sync_item protobuf 6.7 label,
  6.2 address, 6.6 url) -> maps.place;  gmm_storage.db gmm_storage_table blobs: "/dir/..." directions URLs ->
  maps.place (kind directions);  files/new_recent_history_cache_search.cs (8-byte header + protobuf: 1[] {2 time
  µs, 4.1 query / place, 4.5 {3 lat, 4 lon}, 11 url}) -> web.search
"""
from __future__ import annotations

import re
import struct
import zlib

from .. import file_decoder, sqlite_decoder
from ...socials import protobuf as pb
from ._common import PLATFORM, cols, iso, mk, ms, party, path_has, pick, result, rows, text, unix, utc_keys


# ============================================================================ Truecaller
def _match_tc(tables: set, conn, ctx) -> bool:
    return ("history" in tables and {"normalized_number", "timestamp", "type"} <= cols(conn, "history")) or \
        ("raw_contact" in tables and {"contact_name", "contact_spam_score"} <= cols(conn, "raw_contact"))


@sqlite_decoder("truecaller", PLATFORM, _match_tc)
def parse_truecaller(conn, tables, limit, ctx):
    app = "Truecaller"
    arts = []
    if "history" in tables:
        hc = cols(conn, "history")
        want = ["duration", "ringing_duration", "normalized_number", "raw_number", "cached_name", "country_code",
                "number_type", "type", "action", "feature", "filter_source", "call_log_id", "tc_id"]
        q = f"SELECT rowid, timestamp, {', '.join(pick(hc, '', w) for w in want)} FROM history ORDER BY timestamp"
        for r in rows(conn, q):
            if len(arts) >= limit:
                break
            rid, tsv = r[:2]
            e = dict(zip(want, r[2:]))
            ts = ms(tsv)
            num = party(e["normalized_number"]) or text(e["raw_number"])
            d = {"number": num, "number_raw": text(e["raw_number"]), "name": text(e["cached_name"]),
                 "duration_s": e["duration"], "ringing_duration": e["ringing_duration"],
                 "country_code": text(e["country_code"]), "number_type_raw": e["number_type"],
                 "type_raw": e["type"], "action_raw": e["action"], "feature_raw": e["feature"],
                 "filter_source_raw": e["filter_source"], "call_log_id": e["call_log_id"], "truecaller_id": e["tc_id"],
                 "direction_note": "Truecaller type / action codes kept as stored; direction not inferred",
                 **utc_keys(tsv, ts)}
            arts.append(mk("phone.call", ts, f"Truecaller call record {text(e['cached_name']) or num or ''}".strip(),
                           d, app, f"tc.db:history:{rid}", "truecaller"))
    n_calls = len(arts)
    if "raw_contact" in tables:
        rc = cols(conn, "raw_contact")
        want = ["contact_default_number", "contact_alt_name", "contact_company", "contact_job_title", "contact_about",
                "contact_gender", "contact_spam_score", "contact_spam_type", "spam_categories", "is_suspected_fraud",
                "contact_badges", "contact_search_time", "insert_timestamp", "contact_image_url", "search_query",
                "tc_id", "contact_source", "contact_phonebook_id"]
        q = f"SELECT rowid, contact_name, {', '.join(pick(rc, '', w) for w in want)} FROM raw_contact ORDER BY rowid"
        for r in rows(conn, q):
            if len(arts) >= limit:
                break
            rid, name = r[:2]
            e = dict(zip(want, r[2:]))
            num = party(e["contact_default_number"]) or text(e["contact_default_number"])
            st = ms(e["contact_search_time"])
            spam = (e["contact_spam_score"] or 0) > 0 or bool(e["is_suspected_fraud"])
            d = {"name": text(name), "phones": [num] if num else [], "alt_name": text(e["contact_alt_name"]),
                 "org": text(e["contact_company"]), "job_title": text(e["contact_job_title"]),
                 "about": text(e["contact_about"]), "gender_raw": text(e["contact_gender"]),
                 "spam_score": e["contact_spam_score"], "spam_type_raw": e["contact_spam_type"],
                 "spam_categories": text(e["spam_categories"]), "suspected_fraud": bool(e["is_suspected_fraud"]) or None,
                 "badges_raw": e["contact_badges"], "searched_at": iso(st),
                 "inserted_at": iso(unix(e["insert_timestamp"])), "image_url": text(e["contact_image_url"]),
                 "search_query": text(e["search_query"]), "truecaller_id": text(e["tc_id"]),
                 "source_raw": e["contact_source"], "phonebook_id": e["contact_phonebook_id"],
                 "kind": "caller-ID record (Truecaller crowd-sourced name)",
                 **(utc_keys(e["contact_search_time"], st) if st else {})}
            arts.append(mk("contact", st, f"{text(name) or num or '(no name)'} · Truecaller" +
                           (" [spam]" if spam else ""), d, app, f"tc.db:raw_contact:{rid}", "truecaller"))
    return result(arts, [], app, calls=n_calls, caller_id_records=len(arts) - n_calls)


# ============================================================================ Gmail
def _match_gmail(tables: set, conn, ctx) -> bool:
    return "item_messages" in tables and "zipped_message_proto" in cols(conn, "item_messages")


def _pd(b) -> dict:
    try:
        return pb.as_dict(b) if isinstance(b, (bytes, bytearray)) else {}
    except pb.ProtoError:
        return {}


def _s(v) -> str | None:
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


def _addr(raw) -> str | None:
    m = _pd(raw)
    a, n = _s(m.get(2, [None])[0]), _s(m.get(3, [None])[0])
    if a and n and n != a:
        return f"{n} <{a}>"
    return a or n


_TAG = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.S | re.I)


def gmail_message(blob) -> dict | None:
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 3:
        return None
    try:
        raw = zlib.decompress(bytes(blob)[1:])
    except zlib.error:
        return None
    m = _pd(raw)
    if not m:
        return None
    hdr = _pd(m.get(11, [None])[0])
    html = []
    for part in _pd(m.get(6, [None])[0]).get(2, []):
        h = _s(_pd(_pd(part).get(3, [None])[0]).get(2, [None])[0])
        if h:
            html.append(h)
    body = re.sub(r"\s+", " ", _TAG.sub(" ", "".join(html))).strip() if html else None
    import html as _h
    return {"time_ms": m.get(17, [None])[0] if isinstance(m.get(17, [None])[0], int) else None,
            "subject": _s(m.get(5, [None])[0]), "field1_address": _addr(m.get(1, [None])[0]),
            "field2_addresses": [a for a in (_addr(x) for x in m.get(2, [])) if a] or None,
            "field4_addresses": [a for a in (_addr(x) for x in m.get(4, [])) if a] or None,
            "reply_to": _s(hdr.get(17, [None])[0]), "reply_to_name": _s(hdr.get(15, [None])[0]),
            "mailed_by": _s(hdr.get(8, [None])[0]), "signed_by": _s(hdr.get(9, [None])[0]),
            "message_id": _s(m.get(8, [None])[0]), "in_reply_to": _s(m.get(9, [None])[0]),
            "body": _h.unescape(body)[:20000] if body else None}


@sqlite_decoder("gmail", PLATFORM, _match_gmail)
def parse_gmail(conn, tables, limit, ctx):
    app = "Gmail"
    ic = cols(conn, "item_messages")
    q = (f"SELECT rowid, {pick(ic, '', 'server_perm_id')}, zipped_message_proto FROM item_messages ORDER BY rowid")
    arts = []
    bad = 0
    for rid, sid, blob in rows(conn, q):
        if len(arts) >= limit:
            break
        d = gmail_message(blob)
        if d is None:
            bad += 1
            continue
        raw = d.pop("time_ms")
        ts = ms(raw)
        d.update(server_id=text(sid), field_note="protobuf field positions as read by ALEAPP; roles of field 1/2/4 "
                                                 "addresses are not established", **utc_keys(raw, ts))
        arts.append(mk("phone.email", ts, f"{d.get('reply_to_name') or d.get('reply_to') or '?'}: "
                                          f"{d.get('subject') or '(no subject)'}", d, app,
                       f"bigTopDataDB:item_messages:{rid}", "gmail"))
    return result(arts, [], app, emails=len(arts), undecodable=bad or None)


# ============================================================================ Google Maps
def _match_myplaces(tables: set, conn, ctx) -> bool:
    return "sync_item" in tables and {"key_string", "latitude", "longitude", "sync_item"} <= cols(conn, "sync_item")


@sqlite_decoder("google_maps", PLATFORM, _match_myplaces)
def parse_myplaces(conn, tables, limit, ctx):
    app = "Google Maps"
    sc = cols(conn, "sync_item")
    arts = []
    for rid, key, lat, lon, blob, tsv in rows(conn, f"SELECT rowid, key_string, latitude, longitude, sync_item, "
                                                    f"{pick(sc, '', 'timestamp')} FROM sync_item"):
        if len(arts) >= limit:
            break
        six = _pd(_pd(blob).get(6, [None])[0])
        try:
            la, lo = round(int(lat) * 1e-6, 6), round(int(lon) * 1e-6, 6)
        except (TypeError, ValueError):
            la = lo = None
        ts = ms(tsv)
        label = _s(six.get(7, [None])[0])
        d = {"name": label, "address": _s(six.get(2, [None])[0]), "url": _s(six.get(6, [None])[0]), "lat": la,
             "lon": lo, "key": text(key), "kind": "saved / starred place", **utc_keys(tsv, ts)}
        arts.append(mk("maps.place", ts, f"Google Maps saved place {label or text(key) or ''}".strip(), d, app,
                       f"gmm_myplaces:sync_item:{rid}", "google_maps"))
    return result(arts, [], app, places=len(arts))


def _match_gmm_storage(tables: set, conn, ctx) -> bool:
    return "gmm_storage_table" in tables and "_data" in cols(conn, "gmm_storage_table")


_DIR = re.compile(rb"/dir/[\x21-\x7e]{3,800}")


@sqlite_decoder("google_maps_storage", PLATFORM, _match_gmm_storage)
def parse_gmm_storage(conn, tables, limit, ctx):
    app = "Google Maps"
    gc = cols(conn, "gmm_storage_table")
    arts, seen = [], set()
    for rid, data, key in rows(conn, f"SELECT rowid, _data, {pick(gc, '', '_key_pri')} FROM gmm_storage_table"):
        if not isinstance(data, (bytes, bytearray)):
            continue
        for m in _DIR.finditer(bytes(data)):
            if len(arts) >= limit:
                break
            url = m.group(0).decode("ascii")
            if url in seen:
                continue
            seen.add(url)
            pts = re.findall(r"(-?\d{1,2}\.\d{3,}),(-?\d{1,3}\.\d{3,})", url)
            d = {"url": "https://www.google.com/maps" + url, "kind": "directions", "row_key_raw": text(key)}
            if pts:
                d.update(lat=float(pts[0][0]), lon=float(pts[0][1]))
                if len(pts) > 1:
                    d.update(to_lat=float(pts[-1][0]), to_lon=float(pts[-1][1]))
            arts.append(mk("maps.place", None, f"Google Maps directions {url[5:80]}", d, app,
                           f"gmm_storage:{rid}:{len(arts)}", "google_maps"))
    return result(arts, [], app, directions=len(arts))


def _match_maps_search(head: bytes, ctx) -> bool:
    return path_has(ctx, "new_recent_history_cache_search") and len(head) > 10


@file_decoder("google_maps_searches", PLATFORM, _match_maps_search)
def parse_maps_searches(opener, size, limit, ctx):
    app = "Google Maps"
    with opener() as f:
        data = f.read(min(size or (8 << 20), 8 << 20))
    top = _pd(data[8:])
    arts = []
    for raw in top.get(1, []):
        if len(arts) >= limit:
            break
        e = _pd(raw)
        if not e:
            continue
        t = e.get(2, [None])[0]
        ts = unix(t) if isinstance(t, int) else None
        place = _pd(e.get(4, [None])[0])
        q = _s(place.get(1, [None])[0])
        lat = lon = None
        coords = _pd(place.get(5, [None])[0])
        for k_lat, k_lon in ((3, 4),):
            a, b = coords.get(k_lat, [None])[0], coords.get(k_lon, [None])[0]
            if isinstance(a, bytes) and isinstance(b, bytes) and len(a) == len(b) == 8:
                la, lo = struct.unpack("<d", a)[0], struct.unpack("<d", b)[0]
                if -90 <= la <= 90 and -180 <= lo <= 180:
                    lat, lon = la, lo
        d = {"query": q, "url": _s(e.get(11, [None])[0]), "lat": lat, "lon": lon,
             **(utc_keys(t, ts) if ts else {})}
        arts.append(mk("web.search", ts, f"Google Maps search: {q or '?'}", d, app, f"maps_search:{len(arts)}",
                       "google_maps"))
    return result(arts, [], app, searches=len(arts))
