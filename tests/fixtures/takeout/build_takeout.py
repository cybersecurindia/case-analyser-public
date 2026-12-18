"""Synthetic Google Takeout export for tests and demos. ALL values are fictional.

build(root) writes a Takeout tree (with some localised Hindi folder names) under ``root`` and returns a dict of
expected facts used by tests/test_takeout.py. big_records(path, mb) writes a large Records.json for streaming tests.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random

WEBKIT = 11644473600
UTC = dt.timezone.utc

PERSON = {"name": "Arjun Verma", "first": "Arjun", "last": "Verma", "email": "arjun.verma.demo@example.com",
          "alt_email": "av.traveller@example.net", "phone": "+91 98100 12345", "upi": "arjunv@okaxis",
          "gstin": "07ABCPV1234F1ZW", "address": "14 Lotus Lane, Sector 9", "city": "New Delhi", "pin": "110075",
          "username": "arjun_v_88"}


def t(y, mo, d, h=0, mi=0, s=0) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, s, tzinfo=UTC)


def wk(d: dt.datetime) -> int:
    return int((d.timestamp() + WEBKIT) * 1_000_000)


def _w(root, rel, content, mode="w"):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if mode == "wb":
        with open(p, "wb") as f:
            f.write(content)
    else:
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    return p


def autofill_doc() -> dict:
    A = []

    def add(name, value, *times):
        A.append({"usage_timestamp": [wk(x) for x in times], "name": name, "value": value})

    # identity / contact / account / payment / address
    add("firstName", PERSON["first"], t(2025, 11, 2, 9, 0), t(2026, 3, 1, 8, 0))
    add("lastName", PERSON["last"], t(2025, 11, 2, 9, 0, 10))
    add("email", PERSON["email"], t(2025, 10, 1, 7, 0), t(2026, 4, 1, 12, 0))
    add("loginfmt", PERSON["alt_email"], t(2026, 1, 5, 6, 30))
    add("mobile-number", PERSON["phone"], t(2025, 12, 12, 14, 0))
    add("username", PERSON["username"], t(2025, 9, 9, 9, 9))
    add("upiVpa", PERSON["upi"], t(2026, 2, 14, 19, 45), t(2026, 4, 3, 10, 0))
    add("_gstname", PERSON["gstin"], t(2026, 1, 20, 11, 0))
    add("address-ui-widgets-enterAddressCity", PERSON["city"], t(2025, 8, 8, 8, 8))
    add("txtDOB", "12/07/1990", t(2025, 7, 1, 10, 0))
    add("trackInput", "EZ123456789IN", t(2026, 3, 25, 16, 0))
    add("_subject", "Invoice query for order 7781", t(2026, 2, 2, 9, 30))
    add("q", "cheap hotels near firozpur", t(2026, 3, 20, 9, 50))
    add("security_answer", "blue lotus", t(2025, 6, 6, 6, 6))
    # journey 1: train NDLS -> FZR booked 2026-03-20 10:00 UTC
    add("fromCity", "NDLS, New Delhi", t(2026, 3, 20, 10, 0, 5))
    add("toCity", "FZR, Firozpur Cantt", t(2026, 3, 20, 10, 0, 30))
    add("departure", "Wednesday, 8 Apr 2026", t(2026, 3, 20, 10, 1, 0))
    add("travellers", "1 Adult, 0 Child, 0 Infant", t(2026, 3, 20, 10, 2, 0))
    add("train_number", "14625", t(2026, 3, 20, 10, 6, 0))
    add("pnr-booking-ref", "4521873690", t(2026, 3, 20, 10, 9, 0))
    # journey 2: flight DEL -> BOM booked 2026-04-02 18:30 UTC
    add("fromCity", "DEL, Delhi", t(2026, 4, 2, 18, 30, 0))
    add("toCity", "BOM, Mumbai", t(2026, 4, 2, 18, 30, 20))
    add("departure", "Friday, 17 Apr 2026", t(2026, 4, 2, 18, 31, 0))
    add("flightNumber", "2131", t(2026, 4, 2, 18, 40, 0))
    add("pnrDetails", "QX7P2M", t(2026, 4, 2, 18, 44, 0))
    contact = {
        "name_full": {"value": PERSON["name"], "metadata": {"status": "USER_VERIFIED", "value_hash": 1}},
        "name_first": {"value": PERSON["first"], "metadata": {"status": "PARSED"}},
        "name_last": {"value": PERSON["last"], "metadata": {"status": "PARSED"}},
        "email_address": {"value": PERSON["email"], "metadata": {"status": "OBSERVED"}},
        "phone_home_whole_number": {"value": PERSON["phone"], "metadata": {"status": "OBSERVED"}},
        "address_street_address": {"value": PERSON["address"], "metadata": {"status": "USER_VERIFIED"}},
        "address_city": {"value": PERSON["city"], "metadata": {"status": "OBSERVED"}},
        "address_zip": {"value": PERSON["pin"], "metadata": {"status": "OBSERVED"}},
        "address_country": {"value": "IN", "metadata": {"status": "OBSERVED"}},
        "address_floor": {"value": "", "metadata": {"status": "VERIFICATION_STATUS_UNSPECIFIED"}},
        "use_count": 17, "use_date_unix_epoch_seconds": int(t(2026, 4, 1).timestamp()),
        "date_modified_unix_epoch_seconds": int(t(2026, 1, 1).timestamp()), "guid": "guid-0001",
    }
    return {"Autofill": A, "Autofill Profile": [], "Contact Info": [contact],
            "Credit Cards": [{"name_on_card": PERSON["name"], "card_number": "4111111111111111",
                              "expiration_month": 9, "expiration_year": 2029, "use_count": 3,
                              "use_date": int(t(2026, 2, 1).timestamp())}]}


def activity_json() -> list:
    return [
        {"header": "Search", "title": "Searched for train ticket new delhi to firozpur",
         "titleUrl": "https://www.google.com/search?q=train+ticket+new+delhi+to+firozpur",
         "time": "2026-03-20T09:55:00.123Z", "products": ["Search"],
         "locationInfos": [{"name": "At this general area",
                            "url": "https://www.google.com/maps/@?api=1&map_action=map&center=28.613900,77.209000&zoom=12",
                            "source": "From your device"}]},
        {"header": "Maps", "title": "Viewed area around Firozpur Cantt", "time": "2026-04-08T14:02:00Z",
         "products": ["Maps"]},
        {"header": "YouTube", "title": "Watched Railway journey vlog", "titleUrl": "https://www.youtube.com/watch?v=abc123",
         "subtitles": [{"name": "Demo Travel Channel", "url": "https://www.youtube.com/channel/UC000"}],
         "time": "2026-04-05T20:00:00Z", "products": ["YouTube"]},
        {"header": "Google Pay", "title": "Paid ₹1,250.00 to Lotus Travels using Bank Account XXXXXX4321",
         "time": "2026-03-20T10:12:00Z", "products": ["Google Pay"]},
        {"header": "Takeout", "title": "Used Takeout", "time": "2026-04-20T08:00:00Z", "products": ["Takeout"]},
    ]


ACT_HTML_BLOCK = ('<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp"><div class="mdl-grid">'
                  '<div class="header-cell mdl-cell mdl-cell--12-col"><p class="mdl-typography--title">{header}<br></p></div>'
                  '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">{body}<br>{when}</div>'
                  '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 mdl-typography--text-right"></div>'
                  '<div class="content-cell mdl-cell mdl-cell--12-col mdl-typography--caption"><b>Products:</b><br>'
                  '&emsp;{header}<br>{loc}</div></div></div>')


def activity_html() -> str:
    blocks = [
        ACT_HTML_BLOCK.format(header="YouTube", body='Watched&nbsp;<a href="https://www.youtube.com/watch?v=xyz789">'
                              'Firozpur border ceremony</a><br><a href="https://www.youtube.com/channel/UC1">Demo News</a>',
                              when="8 Apr 2026, 19:30:12 IST", loc=""),
        ACT_HTML_BLOCK.format(header="YouTube", body='Searched for&nbsp;<a href="https://www.youtube.com/results?search_query=ferozepur+hotels">'
                              'ferozepur hotels</a>', when="Apr 7, 2026, 9:15:00 PM IST",
                              loc='<b>Locations:</b><br>&emsp;At this general area: <a href="https://www.google.com/maps/@?api=1&amp;map_action=map&amp;center=30.925000,74.613000&amp;zoom=12">From your places (Home)</a><br>'),
    ]
    return ("<html><head><title>My Activity</title></head><body><div class=\"mdl-grid\">" + "".join(blocks) +
            "</div></body></html>")


def records_doc() -> dict:
    locs = []
    base = t(2026, 4, 8, 3, 0).timestamp()
    pts = [(28.6430, 77.2190), (28.6431, 77.2191), (29.3900, 76.9700), (30.2100, 75.8500), (30.9250, 74.6130)]
    for i, (la, lo) in enumerate(pts):
        rec = {"latitudeE7": int(la * 1e7), "longitudeE7": int(lo * 1e7), "accuracy": 20, "source": "WIFI",
               "deviceTag": 1234567}
        ts = base + (300 if i == 1 else i * 3600)      # fix 1 = stationary repeat of fix 0
        if i % 2:
            rec["timestampMs"] = str(int(ts * 1000))                                  # old format
        else:
            rec["timestamp"] = dt.datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")  # new format
        if i == 2:
            rec["activity"] = [{"activity": [{"type": "IN_RAIL_VEHICLE", "confidence": 80},
                                             {"type": "STILL", "confidence": 10}],
                                "timestamp": "2026-04-08T05:00:00Z"}]
        locs.append(rec)
    return {"locations": locs}


def semantic_doc() -> dict:
    return {"timelineObjects": [
        {"activitySegment": {"startLocation": {"latitudeE7": 286430000, "longitudeE7": 772190000},
                             "endLocation": {"latitudeE7": 309250000, "longitudeE7": 746130000},
                             "duration": {"startTimestamp": "2026-04-08T03:00:00Z", "endTimestamp": "2026-04-08T09:30:00Z"},
                             "distance": 382000, "activityType": "IN_TRAIN", "confidence": "HIGH"}},
        {"placeVisit": {"location": {"latitudeE7": 309250000, "longitudeE7": 746130000, "placeId": "ChIJdemo1",
                                     "address": "Cantonment Road, Firozpur Cantt", "name": "Firozpur Cantt Railway Station",
                                     "semanticType": "TYPE_UNKNOWN"},
                        "duration": {"startTimestampMs": str(int(t(2026, 4, 8, 9, 30).timestamp() * 1000)),
                                     "endTimestampMs": str(int(t(2026, 4, 8, 10, 15).timestamp() * 1000))},
                        "placeConfidence": "HIGH_CONFIDENCE"}},
    ]}


def timeline_doc() -> dict:
    return {"semanticSegments": [
        {"startTime": "2026-04-09T10:00:00.000+05:30", "endTime": "2026-04-09T12:00:00.000+05:30",
         "startTimeTimezoneUtcOffsetMinutes": 330,
         "visit": {"hierarchyLevel": 0, "probability": 0.9,
                   "topCandidate": {"placeId": "ChIJdemo2", "semanticType": "UNKNOWN", "probability": 0.8,
                                    "placeLocation": {"latLng": "30.9331°, 74.6225°"}}}},
        {"startTime": "2026-04-09T12:00:00.000+05:30", "endTime": "2026-04-09T12:40:00.000+05:30",
         "activity": {"start": {"latLng": "30.9331°, 74.6225°"}, "end": {"latLng": "30.9800°, 74.6000°"},
                      "distanceMeters": 6100.5, "topCandidate": {"type": "IN_PASSENGER_VEHICLE", "probability": 0.7}}},
        {"startTime": "2026-04-09T12:00:00.000+05:30", "endTime": "2026-04-09T14:00:00.000+05:30",
         "timelinePath": [{"point": "30.9331°, 74.6225°", "time": "2026-04-09T12:00:00.000+05:30"},
                          {"point": "30.9800°, 74.6000°", "time": "2026-04-09T12:40:00.000+05:30"}]},
    ], "rawSignals": [{"position": {"LatLng": "30.9331°, 74.6225°", "accuracyMeters": 13, "source": "WIFI",
                                    "timestamp": "2026-04-09T10:05:00.000+05:30"}}],
        "userLocationProfile": {"frequentPlaces": [{"placeId": "ChIJhome", "placeLocation": "28.6430°, 77.2190°",
                                                    "label": "HOME"}]}}


def timeline_ios() -> list:
    return [{"startTime": "2026-04-10T08:00:00.000+05:30", "endTime": "2026-04-10T09:00:00.000+05:30",
             "visit": {"hierarchyLevel": "0", "topCandidate": {"probability": "0.9", "semanticType": "Unknown",
                                                               "placeID": "ChIJios", "placeLocation": "geo:30.925000,74.613000"},
                       "probability": "0.8"}},
            {"startTime": "2026-04-10T09:00:00.000+05:30", "endTime": "2026-04-10T10:00:00.000+05:30",
             "activity": {"start": "geo:30.925000,74.613000", "end": "geo:28.643000,77.219000",
                          "topCandidate": {"type": "in train", "probability": "0.6"}, "distanceMeters": "381000"}}]


def build(root: str) -> dict:
    T = "Takeout"
    _w(root, f"{T}/archive_browser.html",
       "<html><head><title>Google Takeout</title></head><body><h1>Your Google data archive</h1>"
       f"<p>Archive for {PERSON['email']}</p><h2>Chrome</h2><h2>My Activity</h2><h2>Location History (Timeline)</h2>"
       "<h2>Google Pay</h2><h2>Keep</h2><h2>YouTube and YouTube Music</h2></body></html>")
    _w(root, f"{T}/Chrome/Addresses and more.json", json.dumps(autofill_doc(), indent=2))
    _w(root, f"{T}/Chrome/History.json", json.dumps({"Browser History": [
        {"favicon_url": "", "page_transition": "TYPED", "title": "IRCTC Next Generation eTicketing",
         "url": "https://www.irctc.co.in/nget/train-search", "client_id": "c1", "time_usec": int(t(2026, 3, 20, 9, 58).timestamp() * 1e6)},
        {"page_transition": "LINK", "title": "Booking confirmation", "url": "https://www.irctc.co.in/nget/booking/confirm",
         "time_usec": int(t(2026, 3, 20, 10, 10).timestamp() * 1e6)}]}, indent=1))
    _w(root, f"{T}/Chrome/Bookmarks.html",
       "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1><DL><p>\n"
       "<DT><H3 ADD_DATE=\"1700000000\">Travel</H3>\n<DL><p>\n"
       "<DT><A HREF=\"https://www.irctc.co.in/\" ADD_DATE=\"1772000000\">IRCTC</A>\n</DL><p>\n"
       "<DT><A HREF=\"https://example.org/news\" ADD_DATE=\"1772100000\">News</A>\n</DL><p>\n")
    _w(root, f"{T}/Chrome/Extensions.json", json.dumps({"Extensions": [{"name": "Demo VPN", "id": "abcd", "version": "1.2",
                                                                         "enabled": True, "incognito_enabled": True}]}))
    _w(root, f"{T}/Chrome/Device Information.json", json.dumps({"Device Info": [
        {"cache_guid": "g1", "client_name": "Arjun's Pixel", "device_type": "TYPE_PHONE", "os_type": "OS_TYPE_ANDROID",
         "chrome_version": "124.0", "manufacturer": "Google", "model": "Pixel 7",
         "last_updated_timestamp": int(t(2026, 4, 9).timestamp() * 1000)}]}))
    _w(root, f"{T}/Chrome/Dictionary.json", json.dumps({"Dictionary": ["Firozpur", "NDLS"]}))
    # localised (Hindi) folder names for My Activity
    _w(root, f"{T}/मेरी गतिविधि/खोज/MyActivity.json", json.dumps(activity_json(), ensure_ascii=False, indent=1))
    _w(root, f"{T}/मेरी गतिविधि/YouTube/MyActivity.html", activity_html())
    _w(root, f"{T}/स्थान इतिहास (टाइमलाइन)/Records.json", json.dumps(records_doc(), indent=1))
    _w(root, f"{T}/स्थान इतिहास (टाइमलाइन)/Semantic Location History/2026/2026_अप्रैल.json", json.dumps(semantic_doc()))
    _w(root, f"{T}/Location History (Timeline)/Timeline.json", json.dumps(timeline_doc(), ensure_ascii=False))
    _w(root, f"{T}/location-history.json", json.dumps(timeline_ios()))
    _w(root, f"{T}/Google Pay/Google transactions/transactions_123456.csv",
       "Time,Transaction ID,Description,Product,Payment method,Status,Amount\n"
       "\"20 Mar 2026, 10:12\",TXN-0001,Lotus Travels,Google Pay,UPI: arjunv@okaxis,Complete,\"INR 1,250.00\"\n")
    _w(root, f"{T}/Google Account/{PERSON['email']}.SubscriberInfo.html",
       "<html><body><ul><li>Name: Arjun Verma</li><li>Email: " + PERSON["email"] + "</li>"
       "<li>Created on: 2019-05-04 10:11:12 UTC</li><li>Terms of Service IP: 203.0.113.45, on 2019-05-04</li>"
       "<li>Account Recovery Contact Email: " + PERSON["alt_email"] + "</li><li>Account Recovery SMS: +91 98100 12345</li>"
       "</ul></body></html>")
    _w(root, f"{T}/Access Log Activity/Activities - A list of Google services accessed by your devices.csv",
       "Gaia ID,Activity Timestamp,IP Address,Activity Country,Activity Region,Activity City,User Agent String,Product Name,Activity Type\n"
       "111,2026-04-08 09:31:00 UTC,198.51.100.23,IN,Punjab,Firozpur,\"Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UP1A) Chrome/124\",Gmail,Login\n"
       "111,2026-03-20 09:50:00 UTC,203.0.113.45,IN,Delhi,New Delhi,\"Mozilla/5.0 (Windows NT 10.0; Win64; x64)\",Google Account,Login\n")
    _w(root, f"{T}/Keep/Trip checklist.json", json.dumps({
        "color": "DEFAULT", "isTrashed": False, "isPinned": True, "isArchived": False, "title": "Trip checklist",
        "textContent": "Meet R. at Firozpur Cantt platform 2", "labels": [{"name": "travel"}],
        "listContent": [{"text": "Carry ID", "isChecked": True}],
        "userEditedTimestampUsec": int(t(2026, 4, 6, 8).timestamp() * 1e6),
        "createdTimestampUsec": int(t(2026, 4, 5, 8).timestamp() * 1e6)}))
    _w(root, f"{T}/Maps (your places)/Saved Places.json", json.dumps({"type": "FeatureCollection", "features": [
        {"geometry": {"coordinates": [74.613, 30.925], "type": "Point"},
         "properties": {"date": "2026-04-01T10:00:00Z", "google_maps_url": "http://maps.google.com/?cid=1",
                        "location": {"address": "Cantonment Road, Firozpur", "name": "Lotus Guest House",
                                     "country_code": "IN"}}, "type": "Feature"}]}))
    _w(root, f"{T}/YouTube and YouTube Music/comments/comments.csv",
       "Comment ID,Channel ID,Comment create timestamp,Price,Parent comment ID,Video ID,Comment text\n"
       "Ugx1,UC000,2026-04-05T20:10:00+00:00,,,abc123,\"{\"\"text\"\":\"\"Great vlog\"\"}\"\n")
    _w(root, f"{T}/YouTube and YouTube Music/subscriptions/subscriptions.csv",
       "Channel Id,Channel Url,Channel Title\nUC000,http://www.youtube.com/channel/UC000,Demo Travel Channel\n")
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (120, 160, 200)).save(buf, "JPEG")
    _w(root, f"{T}/Google Photos/Photos from 2026/IMG_20260408_101500.jpg", buf.getvalue(), "wb")
    _w(root, f"{T}/Google Photos/Photos from 2026/IMG_20260408_101500.jpg.supplemental-metadata.json", json.dumps({
        "title": "IMG_20260408_101500.jpg", "description": "", "imageViews": "3",
        "creationTime": {"timestamp": str(int(t(2026, 4, 8, 6).timestamp())), "formatted": "8 Apr 2026, 06:00:00 UTC"},
        "photoTakenTime": {"timestamp": str(int(t(2026, 4, 8, 4, 45).timestamp())), "formatted": "8 Apr 2026, 04:45:00 UTC"},
        "geoData": {"latitude": 30.925, "longitude": 74.613, "altitude": 180.0},
        "people": [{"name": "Ravi"}], "url": "https://photos.google.com/photo/demo"}))
    _w(root, f"{T}/Drive/Plans/route.txt", "Delhi to Firozpur on 8 April\n")
    _w(root, f"{T}/Drive/Plans/route.txt-info.json", json.dumps({
        "title": "route.txt", "owners": [{"emailAddress": PERSON["email"], "displayName": "Arjun Verma"}],
        "permissions": [{"type": "user", "role": "reader", "emailAddress": "partner.demo@example.org"}],
        "modifiedTime": "2026-04-01T12:00:00Z", "createdTime": "2026-03-30T12:00:00Z", "mimeType": "text/plain"}))
    _w(root, f"{T}/Hangouts/Hangouts.json", json.dumps({"conversations": [{"conversation": {"conversation": {
        "id": {"id": "conv1"}, "type": "STICKY_ONE_TO_ONE",
        "participant_data": [{"id": {"gaia_id": "111", "chat_id": "111"}, "fallback_name": "Arjun Verma"},
                             {"id": {"gaia_id": "222", "chat_id": "222"}, "fallback_name": "Ravi Demo"}]}},
        "events": [{"sender_id": {"gaia_id": "222"}, "timestamp": str(int(t(2021, 5, 1, 10).timestamp() * 1e6)),
                    "chat_message": {"message_content": {"segment": [{"type": "TEXT", "text": "Old hangouts hello"}]}}},
                   {"sender_id": {"gaia_id": "111"}, "timestamp": str(int(t(2021, 5, 1, 10, 5).timestamp() * 1e6)),
                    "chat_message": {"message_content": {"segment": [{"type": "TEXT", "text": "Hi Ravi"}]}}}]}]}))
    _w(root, f"{T}/Google Chat/Groups/DM abc/messages.json", json.dumps({"messages": [
        {"creator": {"name": "Ravi Demo", "email": "ravi.demo@example.org", "user_type": "Human"},
         "created_date": "Wednesday, 8 April 2026 at 04:00:00 UTC", "text": "Reached FZR?", "topic_id": "t1",
         "message_id": "m1"},
        {"creator": {"name": "Arjun Verma", "email": PERSON["email"], "user_type": "Human"},
         "created_date": "Wednesday, 8 April 2026 at 04:05:00 UTC", "text": "Yes, platform 2", "topic_id": "t1",
         "message_id": "m2"}]}))
    _w(root, f"{T}/Contacts/All Contacts/All Contacts.vcf",
       "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ravi Demo\r\nTEL;TYPE=CELL:+91 98200 54321\r\nEMAIL:ravi.demo@example.org\r\nEND:VCARD\r\n")
    _w(root, f"{T}/Calendar/{PERSON['email']}.ics",
       "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1@example.com\r\nDTSTART:20260408T040000Z\r\n"
       "DTEND:20260408T050000Z\r\nSUMMARY:Meet R at FZR\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    _w(root, f"{T}/Mail/All mail Including Spam and Trash.mbox",
       "From 1234@xxx Wed Apr 08 04:00:00 +0000 2026\nX-GM-THRID: 1\nX-Gmail-Labels: Inbox,Travel,Opened\n"
       f"From: Lotus Travels <bookings@lotus-travels.example>\nTo: {PERSON['email']}\n"
       "Subject: Your ticket\nDate: Wed, 08 Apr 2026 04:00:00 +0000\nMessage-ID: <m1@example>\n\nPNR 4521873690 confirmed.\n\n")
    _w(root, f"{T}/Fit/Daily activity metrics/Daily activity metrics.csv",
       "Date,Move Minutes count,Calories (kcal),Distance (m),Step count\n2026-04-08,45,2100,8200,10500\n")
    return {"person": PERSON, "journeys": 2}


def big_records(path: str, mb: int = 50, seed: int = 7) -> int:
    """Write a Records.json of about ``mb`` MiB (pretty-printed like real exports). Returns the number of fixes."""
    rnd = random.Random(seed)
    target = mb * 1024 * 1024
    n = 0
    ts = t(2020, 1, 1).timestamp()
    la, lo = 28.6, 77.2
    with open(path, "w", encoding="utf-8") as f:
        f.write('{\n  "locations": [')
        size = 20
        while size < target:
            la += rnd.uniform(-0.002, 0.002)
            lo += rnd.uniform(-0.002, 0.002)
            ts += rnd.choice((60, 120, 300, 900))
            rec = ('%s{\n    "latitudeE7": %d,\n    "longitudeE7": %d,\n    "accuracy": %d,\n    "source": "WIFI",\n'
                   '    "deviceTag": 1234567,\n    "platformType": "ANDROID",\n    "timestamp": "%s"\n  }'
                   % ("" if n == 0 else ", ", int(la * 1e7), int(lo * 1e7), rnd.randint(5, 60),
                      dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")))
            f.write(rec)
            size += len(rec)
            n += 1
        f.write("]\n}\n")
    return n
