"""Synthetic Cellebrite UFDR builder (tests only; ALL DATA FICTIONAL).

Follows the public structure of a UFED Physical Analyzer / Reader report.xml (namespace
http://pa.cellebrite.com/report/2.0): project / sourceExtractions / caseInformation / metadata sections /
taggedFiles / decodedData/modelType/model with field, multiField, modelField, multiModelField and jumptargets.
Names are invented; phone numbers come from ranges reserved for drama/fiction (UK +44 7700 900xxx,
US +1 202-555-01xx). Validation limit: built from public descriptions of the format, not from a real
Cellebrite export - real (non-sensitive) sample UFDRs are needed to confirm field coverage across PA versions.

    python tests/fixtures/ufdr/make_ufdr.py out.ufdr        # small realistic package
"""
from __future__ import annotations

import hashlib
import io
import sys
import zipfile
from xml.sax.saxutils import escape

NS = "http://pa.cellebrite.com/report/2.0"
OWNER = "+447700900123"
OWNER_NAME = "Ravi Kestrel"


def _jpeg(color=(200, 80, 40), size=(64, 48)) -> bytes:
    try:
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", size, color).save(b, "JPEG")
        return b.getvalue()
    except Exception:  # noqa: BLE001
        return b"\xff\xd8\xff\xe0" + bytes(200) + b"\xff\xd9"


def _sqlite() -> bytes:
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE raw_contacts (_id INTEGER PRIMARY KEY, display_name TEXT)")
    con.executemany("INSERT INTO raw_contacts(display_name) VALUES (?)", [("Tilly Ashdown",), ("Bram Okonkwo-Hale",)])
    con.commit()
    return con.serialize()


FILES = {
    # local path in zip -> (device path, bytes, deleted, record hash: 'ok' | 'bad' | None)
    "files/Image/IMG-20240305-WA0001.jpg": ("/data/media/0/WhatsApp/Media/WhatsApp Images/IMG-20240305-WA0001.jpg",
                                            _jpeg((30, 120, 200)), "Intact", "ok"),
    "files/Image/IMG-20240306-WA0002.jpg": ("/data/media/0/WhatsApp/Media/WhatsApp Images/IMG-20240306-WA0002.jpg",
                                            _jpeg((220, 200, 40)), "Deleted", "ok"),
    "files/Image/photo_0007.jpg": ("/data/media/0/Telegram/Telegram Images/photo_0007.jpg", _jpeg((10, 160, 60)),
                                   "Intact", "bad"),
    "files/Text/notes_backup.txt": ("/data/media/0/Documents/notes_backup.txt",
                                    b"Meet at the canal bridge, bring the parcel.\n", "Intact", None),
    "files/Database/contacts2.db": ("/data/data/com.android.providers.contacts/databases/contacts2.db",
                                    _sqlite(), "Intact", "ok"),
}
FILE_IDS = {lp: f"f{i:03d}-0000-4000-8000-00000000000{i}" for i, lp in enumerate(FILES, 1)}


def _v(name, value, typ="String"):
    if value is None:
        return f'<field name="{name}" type="{typ}"><empty /></field>'
    return f'<field name="{name}" type="{typ}"><value type="{typ}"><![CDATA[{value}]]></value></field>'


def party(ident, name=None, role=None, owner=False, pid="p"):
    return (f'<model type="Party" id="{pid}" deleted_state="Intact" decoding_confidence="High" isrelated="False">'
            + _v("Identifier", ident) + _v("Name", name) + _v("Role", role)
            + _v("IsPhoneOwner", "True" if owner else "False", "Boolean") + "</model>")


def model(typ, mid, fields: list[str], deleted="Intact", inner: str = "", jump: list[str] | None = None,
          extraction="0"):
    j = ""
    if jump:
        j = "<jumptargets>" + "".join(f'<targetid ismodel="false">{x}</targetid>' for x in jump) + "</jumptargets>"
    return (f'<model type="{typ}" id="{mid}" deleted_state="{deleted}" decoding_confidence="High" isrelated="False" '
            f'source_index="0" extractionId="{extraction}">' + "".join(fields) + inner + j + "</model>")


def _mmf(name, typ, models: list[str]):
    return f'<multiModelField name="{name}" type="{typ}">' + "".join(models) + "</multiModelField>"


def _mf(name, typ, m: str):
    return f'<modelField name="{name}" type="{typ}">{m}</modelField>'


def _coord(lat, lon, elev=None):
    return _mf("Position", "Coordinate", model("Coordinate", f"c{lat}{lon}", [
        _v("Latitude", lat, "Double"), _v("Longitude", lon, "Double"), _v("Elevation", elev, "Double")]))


def tagged_files(hash_override: dict | None = None) -> str:
    out = ["<taggedFiles>"]
    for lp, (dev, data, deleted, rec) in FILES.items():
        md5, sha = hashlib.md5(data).hexdigest(), hashlib.sha256(data).hexdigest()
        if rec == "bad":
            sha = hashlib.sha256(data + b"tampered").hexdigest()
        items = [f'<item name="Local Path"><![CDATA[{lp.replace("/", chr(92))}]]></item>',
                 '<item name="Tags"><![CDATA[Image]]></item>']
        if rec:
            items += [f'<item name="SHA256"><![CDATA[{sha}]]></item>', f'<item name="MD5"><![CDATA[{md5}]]></item>']
        out.append(
            f'<file fs="Samsung GSM_SM-A515F Galaxy A51.zip/Root" fsid="fs1" path="{escape(dev)}" size="{len(data)}" '
            f'id="{FILE_IDS[lp]}" extractionId="1" deleted="{deleted}" embedded="false" isrelated="False">'
            '<accessInfo><timestamp name="CreationTime">2024-03-05T09:14:02.000+05:30</timestamp>'
            '<timestamp name="ModifyTime">2024-03-05T09:15:10.000+05:30</timestamp>'
            '<timestamp name="AccessTime">2024-03-07T18:00:00.000+05:30</timestamp></accessInfo>'
            '<metadata section="File">' + "".join(items) + '</metadata>'
            '<metadata section="MetaData"><item name="Width"><![CDATA[64]]></item></metadata></file>')
    out.append("</taggedFiles>")
    return "".join(out)


def header() -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<project id="b2c3d4e5-0000-4000-8000-0000000000aa" '
            f'name="Kestrel phone - Galaxy A51" reportVersion="7.60.0.88" licenseID="000000" containsGarbage="False" '
            f'NodeCount="512" ModelCount="64" extractionType="Logical" xmlns="{NS}">'
            '<sourceExtractions>'
            '<extractionInfo id="0" name="Logical" isCustomName="False" type="Logical" deviceName="SM-A515F" '
            'fullName="Samsung GSM SM-A515F Galaxy A51" index="0" IsPartialData="False" />'
            '<extractionInfo id="1" name="File System" isCustomName="False" type="FileSystem" deviceName="SM-A515F" '
            'fullName="Samsung GSM SM-A515F Galaxy A51" index="1" IsPartialData="False" />'
            '</sourceExtractions>'
            '<caseInformation>' + _v("Case Number", "CR-0099/2024") + _v("Examiner Name", "SI A. Marlow")
            + _v("Evidence Number", "EXH-AM-3") + '</caseInformation>'
            '<metadata section="Additional Fields">'
            '<item name="UFED_PA_Version"><![CDATA[7.60.0.88]]></item>'
            '<item name="DeviceInfoCreationTime"><![CDATA[2024-03-12T10:00:00.000+05:30]]></item>'
            '</metadata>'
            '<metadata section="Extraction Data">'
            '<item name="DeviceInfoExtractionStartDateTime" sourceExtraction="0"><![CDATA[2024-03-10T14:22:05.000+05:30]]></item>'
            '<item name="DeviceInfoExtractionEndDateTime" sourceExtraction="0"><![CDATA[2024-03-10T15:01:44.000+05:30]]></item>'
            '<item name="DeviceInfoUnitIdentifier" sourceExtraction="0"><![CDATA[UFED 4PC]]></item>'
            '<item name="DeviceInfoUnitVersion" sourceExtraction="0"><![CDATA[7.60.0.120]]></item>'
            '<item name="DeviceInfoSelectedManufacturer" sourceExtraction="0"><![CDATA[Samsung GSM]]></item>'
            '<item name="DeviceInfoSelectedDeviceName" sourceExtraction="0"><![CDATA[SM-A515F Galaxy A51]]></item>'
            '<item name="DeviceInfoConnectionType" sourceExtraction="0"><![CDATA[Cable No. 100 or USB Cable]]></item>'
            '</metadata>'
            '<metadata section="Device Info">'
            '<item id="d1" name="IMEI" sourceExtraction="0"><![CDATA[356938035643809]]></item>'
            '<item id="d2" name="IMEI" sourceExtraction="1"><![CDATA[356938035643817]]></item>'
            '<item id="d3" name="IMSI" sourceExtraction="0"><![CDATA[234150999999999]]></item>'
            '<item id="d4" name="ICCID" sourceExtraction="0"><![CDATA[8944000000000000001]]></item>'
            f'<item id="d5" name="MSISDN" sourceExtraction="0"><![CDATA[{OWNER}]]></item>'
            '<item id="d6" name="Model" sourceExtraction="0"><![CDATA[SM-A515F]]></item>'
            '<item id="d7" name="Vendor" sourceExtraction="0"><![CDATA[Samsung]]></item>'
            '<item id="d8" name="OS Version" sourceExtraction="0"><![CDATA[Android 12]]></item>'
            '<item id="d9" name="Android ID" sourceExtraction="0"><![CDATA[a1b2c3d4e5f60718]]></item>'
            '<item id="d10" name="Time Zone" sourceExtraction="0"><![CDATA[Asia/Kolkata]]></item>'
            '</metadata>')


def decoded() -> str:
    wa_img, wa_del, tg_img = (FILE_IDS["files/Image/IMG-20240305-WA0001.jpg"],
                              FILE_IDS["files/Image/IMG-20240306-WA0002.jpg"], FILE_IDS["files/Image/photo_0007.jpg"])
    me = lambda pid: party(OWNER, OWNER_NAME, "From", True, pid)  # noqa: E731
    contacts = [
        model("Contact", "ct1", [_v("Source", "Phone"), _v("Name", "Tilly Ashdown"),
                                 _v("TimeContacted", "2024-03-05T08:00:00.000+05:30", "TimeStamp")],
              inner=_mmf("Entries", "ContactEntry", [
                  model("PhoneNumber", "ce1", [_v("Category", "Mobile"), _v("Value", "+44 7700 900456")]),
                  model("EmailAddress", "ce2", [_v("Category", "Home"), _v("Value", "tilly.ashdown@example.org")])])),
        model("Contact", "ct2", [_v("Source", "WhatsApp"), _v("Name", "Bram Okonkwo-Hale")],
              inner=_mmf("Entries", "ContactEntry", [
                  model("PhoneNumber", "ce3", [_v("Category", "Mobile"), _v("Value", "+1 202-555-0147")])])),
        model("Contact", "ct3", [_v("Source", "Phone"), _v("Name", "Deleted Dave")], deleted="Deleted",
              inner=_mmf("Entries", "ContactEntry", [
                  model("PhoneNumber", "ce4", [_v("Value", "+44 7700 900789")])])),
    ]
    calls = [
        model("Call", "call1", [_v("Source", "Phone"), _v("Direction", "Outgoing"), _v("Status", "Established"),
                                _v("TimeStamp", "2024-03-05T10:00:00.000+05:30", "TimeStamp"),
                                _v("Duration", "00:03:25", "TimeSpan"), _v("VideoCall", "False", "Boolean")],
              inner=_mmf("Parties", "Party", [party(OWNER, OWNER_NAME, "From", True, "cp1"),
                                              party("+447700900456", "Tilly Ashdown", "To", False, "cp2")])),
        model("Call", "call2", [_v("Source", "WhatsApp"), _v("Direction", "Incoming"), _v("Status", "Established"),
                                _v("TimeStamp", "2024-03-06T21:30:00.000+05:30", "TimeStamp"),
                                _v("Duration", "00:00:47", "TimeSpan"), _v("VideoCall", "True", "Boolean")],
              inner=_mmf("Parties", "Party", [party("12025550147@s.whatsapp.net", "Bram Okonkwo-Hale", "From",
                                                    False, "cp3"), party(OWNER, None, "To", True, "cp4")])),
        model("Call", "call3", [_v("Source", "Phone"), _v("Type", "Missed"),
                                _v("TimeStamp", "2024-03-07T07:05:00.000+05:30", "TimeStamp"),
                                _v("Duration", "00:00:00", "TimeSpan")], deleted="Deleted",
              inner=_mmf("Parties", "Party", [party("+447700900456", "Tilly Ashdown", "From", False, "cp5")])),
    ]
    sms = [
        model("SMS", "sms1", [_v("Source", "SMS"), _v("Folder", "Inbox"), _v("Status", "Read"),
                              _v("Body", "Parcel is at the depot, collect before 6"),
                              _v("TimeStamp", "2024-03-05T09:00:00.000+05:30", "TimeStamp")],
              inner=_mmf("Parties", "Party", [party("+447700900456", "Tilly Ashdown", "From", False, "sp1")])),
        model("SMS", "sms2", [_v("Source", "SMS"), _v("Folder", "Sent"), _v("Status", "Sent"),
                              _v("Body", "On my way, 20 min"),
                              _v("TimeStamp", "2024-03-05T09:05:00.000+05:30", "TimeStamp")],
              inner=_mmf("Parties", "Party", [party("+447700900456", "Tilly Ashdown", "To", False, "sp2")])),
        model("SMS", "sms3", [_v("Source", "SMS"), _v("Folder", "Inbox"),
                              _v("Body", "Delete this after reading"),
                              _v("TimeStamp", "2024-03-06T23:59:00.000+05:30", "TimeStamp")], deleted="Deleted",
              inner=_mmf("Parties", "Party", [party("+447700900789", None, "From", False, "sp3")])),
    ]
    att = lambda aid, fn, fid, lp: model("Attachment", aid, [  # noqa: E731
        _v("Filename", fn), _v("ContentType", "image/jpeg"), _v("attachment_extracted_path", lp)], jump=[fid])
    wa_msgs = [
        model("InstantMessage", "wm1", [_v("Source", "WhatsApp"), _v("Body", "Got the photos?"),
                                        _v("TimeStamp", "2024-03-05T11:00:00.000+05:30", "TimeStamp"),
                                        _v("FromIsOwner", "False", "Boolean")],
              inner=_mf("From", "Party", party("12025550147@s.whatsapp.net", "Bram Okonkwo-Hale", "From", False,
                                               "wp1"))),
        model("InstantMessage", "wm2", [_v("Source", "WhatsApp"), _v("Body", "Sending now"),
                                        _v("TimeStamp", "2024-03-05T11:02:00.000+05:30", "TimeStamp"),
                                        _v("FromIsOwner", "True", "Boolean")],
              inner=_mf("From", "Party", me("wp2")) + _mmf("Attachments", "Attachment", [
                  att("wa1", "IMG-20240305-WA0001.jpg", wa_img, "files\\Image\\IMG-20240305-WA0001.jpg")])),
        model("InstantMessage", "wm3", [_v("Source", "WhatsApp"), _v("Body", "this one too"),
                                        _v("TimeStamp", "2024-03-06T08:10:00.000+05:30", "TimeStamp"),
                                        _v("FromIsOwner", "True", "Boolean")], deleted="Deleted",
              inner=_mf("From", "Party", me("wp3")) + _mmf("Attachments", "Attachment", [
                  att("wa2", "IMG-20240306-WA0002.jpg", wa_del, "files\\Image\\IMG-20240306-WA0002.jpg")])),
    ]
    wa_chat = model("Chat", "chat-wa-1", [_v("Source", "WhatsApp"), _v("Id", "12025550147@s.whatsapp.net"),
                                          _v("Name", "Bram Okonkwo-Hale"), _v("ChatType", "OneOnOne"),
                                          _v("StartTime", "2024-03-05T11:00:00.000+05:30", "TimeStamp")],
                    inner=_mmf("Participants", "Party", [
                        party("12025550147@s.whatsapp.net", "Bram Okonkwo-Hale", None, False, "wpp1"),
                        party(OWNER, OWNER_NAME, None, True, "wpp2")]) + _mmf("Messages", "InstantMessage", wa_msgs))
    tg_msgs = [
        model("InstantMessage", "tm1", [_v("Source", "Telegram"), _v("Body", "Who is driving on Friday?"),
                                        _v("TimeStamp", "2024-03-07T19:00:00.000+05:30", "TimeStamp")],
              inner=_mf("From", "Party", party("tg:5550001", "Tilly Ashdown", "From", False, "tp1"))),
        model("InstantMessage", "tm2", [_v("Source", "Telegram"), _v("Body", "I will. Meet point https://maps.google.com/?q=51.5033,-0.1196"),
                                        _v("TimeStamp", "2024-03-07T19:03:00.000+05:30", "TimeStamp"),
                                        _v("FromIsOwner", "True", "Boolean")],
              inner=_mf("From", "Party", party("tg:5550000", OWNER_NAME, "From", True, "tp2"))),
        model("InstantMessage", "tm3", [_v("Source", "Telegram"), _v("Body", ""),
                                        _v("TimeStamp", "2024-03-07T19:05:00.000+05:30", "TimeStamp")],
              inner=_mf("From", "Party", party("tg:5550002", "Quentin Vale", "From", False, "tp3"))
              + _mmf("Attachments", "Attachment", [att("ta1", "photo_0007.jpg", tg_img, "files\\Image\\photo_0007.jpg")])),
    ]
    tg_chat = model("Chat", "chat-tg-1", [_v("Source", "Telegram"), _v("Id", "-100555000"), _v("Name", "Friday run"),
                                          _v("ChatType", "Group")],
                    inner=_mmf("Participants", "Party", [
                        party("tg:5550000", OWNER_NAME, None, True, "tpp0"),
                        party("tg:5550001", "Tilly Ashdown", None, False, "tpp1"),
                        party("tg:5550002", "Quentin Vale", None, False, "tpp2")]) + _mmf("Messages", "InstantMessage", tg_msgs))
    emails = [model("Email", "em1", [_v("Source", "Gmail"), _v("Subject", "Invoice 2291"),
                                     _v("Body", "Please find the invoice attached."), _v("Folder", "Inbox"),
                                     _v("TimeStamp", "2024-03-04T16:00:00.000+05:30", "TimeStamp")],
                    inner=_mf("From", "Party", party("billing@example.com", "Example Billing", "From", False, "ep1"))
                    + _mmf("To", "Party", [party("ravi.kestrel@example.net", OWNER_NAME, "To", True, "ep2")]))]
    cal = [model("CalendarEntry", "cal1", [_v("Source", "Calendar"), _v("Subject", "Depot pickup"),
                                           _v("StartDate", "2024-03-05T17:00:00.000+05:30", "TimeStamp"),
                                           _v("EndDate", "2024-03-05T17:30:00.000+05:30", "TimeStamp"),
                                           _v("Location", "Canal Street depot")])]
    locs = [
        model("Location", "loc1", [_v("Source", "Google Maps"), _v("Name", "Canal Street depot"),
                                   _v("TimeStamp", "2024-03-05T17:05:00.000+05:30", "TimeStamp"),
                                   _v("Type", "Visit")], inner=_coord("28.6139", "77.2090", "216")),
        model("Location", "loc2", [_v("Source", "Photos"), _v("Description", "Geotag"),
                                   _v("TimeStamp", "2024-03-06T12:00:00Z", "TimeStamp")],
              deleted="Deleted", inner=_coord("19.0760", "72.8777")),
    ]
    web = [model("VisitedPage", "vp1", [_v("Source", "Chrome"), _v("Url", "https://example.com/tracking/123"),
                                        _v("Title", "Parcel tracking"),
                                        _v("LastVisited", "2024-03-05T08:55:00.000+05:30", "TimeStamp"),
                                        _v("VisitCount", "3", "Int32")])]
    bms = [model("WebBookmark", "bm1", [_v("Source", "Chrome"), _v("Url", "https://example.org/timetable"),
                                        _v("Title", "Bus timetable"), _v("Path", "Mobile bookmarks")])]
    srch = [model("SearchedItem", "si1", [_v("Source", "Chrome"), _v("Value", "canal street depot opening hours"),
                                          _v("TimeStamp", "2024-03-05T08:50:00.000+05:30", "TimeStamp")])]
    cookies = [model("Cookie", "ck1", [_v("Source", "Chrome"), _v("Name", "sid"), _v("Value", "abc123"),
                                       _v("Domain", ".example.com"), _v("Path", "/"),
                                       _v("CreationTime", "2024-03-01T10:00:00.000+05:30", "TimeStamp")])]
    apps = [
        model("InstalledApplication", "app1", [_v("Name", "WhatsApp"), _v("Identifier", "com.whatsapp"),
                                               _v("Version", "2.24.5.76"),
                                               _v("PurchaseDate", "2023-11-02T10:00:00.000+05:30", "TimeStamp")]),
        model("InstalledApplication", "app2", [_v("Name", "Telegram"), _v("Identifier", "org.telegram.messenger"),
                                               _v("Version", "10.8.1")]),
    ]
    wifi = [model("WirelessNetwork", "wf1", [_v("SSId", "CanalCafe_Guest"), _v("BSSId", "02:00:5e:10:00:01"),
                                             _v("SecurityMode", "WPA2-PSK"),
                                             _v("LastConnection", "2024-03-05T17:10:00.000+05:30", "TimeStamp")])]
    accts = [model("UserAccount", "ua1", [_v("Source", "Google"), _v("Name", OWNER_NAME),
                                          _v("Username", "ravi.kestrel@example.net"), _v("ServiceType", "com.google")])]
    notes = [model("Note", "n1", [_v("Source", "Samsung Notes"), _v("Title", "List"), _v("Body", "tape, gloves, bag"),
                                  _v("Creation", "2024-03-03T12:00:00.000+05:30", "TimeStamp")])]
    evs = [model("DeviceEvent", "dev1", [_v("EventType", "Screen unlocked"), _v("Value", "Face"),
                                         _v("StartTime", "2024-03-05T08:45:00.000+05:30", "TimeStamp")])]
    other = [model("Autofill", "af1", [_v("Source", "Chrome"), _v("Key", "postcode"), _v("Value", "ZZ1 1ZZ"),
                                       _v("TimeStamp", "2024-03-02T10:00:00.000+05:30", "TimeStamp")])]
    sim = [model("SIMData", "sim1", [_v("Name", "ICCID"), _v("Value", "8944000000000000001")])]

    def mt(t, ms):
        return f'<modelType type="{t}">' + "".join(ms) + "</modelType>"
    return ("<decodedData>" + mt("Contact", contacts) + mt("Call", calls) + mt("SMS", sms)
            + mt("Chat", [wa_chat, tg_chat]) + mt("Email", emails) + mt("CalendarEntry", cal) + mt("Location", locs)
            + mt("VisitedPage", web) + mt("WebBookmark", bms) + mt("SearchedItem", srch) + mt("Cookie", cookies)
            + mt("InstalledApplication", apps) + mt("WirelessNetwork", wifi) + mt("UserAccount", accts)
            + mt("Note", notes) + mt("DeviceEvent", evs) + mt("Autofill", other) + mt("SIMData", sim)
            + "</decodedData>")


def report_xml() -> str:
    return header() + tagged_files() + decoded() + "</project>"


def build(path: str) -> str:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.xml", report_xml())
        for lp, (_dev, data, _d, _r) in FILES.items():
            z.writestr(lp, data)
        z.writestr("Samsung GSM_SM-A515F Galaxy A51.ufd",
                   "[General]\r\nDevice=SM-A515F\r\nVendor=Samsung GSM\r\nExtractionType=Logical\r\n")
        z.writestr("files/Image/thumb_unlisted.jpg", _jpeg((90, 90, 90), (16, 16)))
    return path


def write_big_report(path: str, target_bytes: int, per_chat: int = 50_000) -> int:
    """A report.xml of about target_bytes: device header + many chats of InstantMessages (streamed to disk)."""
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write(header() + tagged_files() + '<decodedData><modelType type="Chat">')
        chat = 0
        while f.tell() < target_bytes:
            chat += 1
            f.write(model("Chat", f"bigchat{chat}", [_v("Source", "WhatsApp"), _v("Name", f"Chat {chat}")])[:-8])
            f.write(_mmf("Participants", "Party", [party(f"+44770090{chat % 1000:04d}", f"Person {chat}", None,
                                                         False, f"bp{chat}")])[:-len("</multiModelField>")]
                    + '</multiModelField><multiModelField name="Messages" type="InstantMessage">')
            for i in range(per_chat):
                n += 1
                f.write(model("InstantMessage", f"m{chat}-{i}", [
                    _v("Source", "WhatsApp"), _v("Body", f"message number {i} in chat {chat} " + "lorem ipsum " * 8),
                    _v("TimeStamp", "2024-03-05T11:00:00.000+05:30", "TimeStamp"),
                    _v("FromIsOwner", "True" if i % 2 else "False", "Boolean")]))
                if f.tell() >= target_bytes:
                    break
            f.write("</multiModelField></model>")
        f.write("</modelType></decodedData></project>")
    return n


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else "sample.ufdr"))
