"""Synthetic fixtures for the document-artifact tests (tests/test_document_artifacts*.py). Everything is generated in
code from public format notes; no real user data."""
from __future__ import annotations

import datetime as dt
import io
import pathlib
import sqlite3
import struct
import zipfile
import zlib

from analyser.extract.formats import cfb

DOTNET = 621355968000000000


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def ticks(s: str) -> int:
    return int(ts(s) * 10_000_000) + DOTNET


def ft(s: str) -> int:
    return int((ts(s) + 11644473600) * 10_000_000)


def uleb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


# ------------------------------------------------------------------ Sticky Notes
def plum_sqlite(path: pathlib.Path) -> bytes:
    con = sqlite3.connect(path)
    con.executescript(
        'CREATE TABLE "User" ("Id" varchar primary key, "LastSyncedAt" integer);'
        'CREATE TABLE "Media" ("Id" varchar primary key, "ParentId" varchar);'
        'CREATE TABLE "Note" ("Text" varchar, "WindowPosition" varchar, "IsOpen" integer, "IsAlwaysOnTop" integer, '
        '"CreationNoteIdAnchor" varchar, "Theme" varchar, "IsFutureNote" integer, "RemoteId" varchar, '
        '"ChangeKey" varchar, "LastServerVersion" varchar, "RemoteSchemaVersion" integer, '
        '"IsRemoteDataInvalid" integer, "PendingInsightsScan" integer, "Type" varchar, "Id" varchar primary key, '
        '"ParentId" varchar, "CreatedAt" bigint, "DeletedAt" bigint, "UpdatedAt" bigint);')
    con.execute('INSERT INTO "Note" ("Text","Theme","IsOpen","Id","ParentId","CreatedAt","DeletedAt","UpdatedAt") '
                'VALUES (?,?,?,?,?,?,?,?)',
                ("\\id=1a2b3c4d-0000-4000-8000-000000000001 Meet contact at \\b Gate 3\\b0  at 6pm\n"
                 "\\id=1a2b3c4d-0000-4000-8000-000000000002 Account 50100012345678", "Yellow", 1, "note-1", "user-1",
                 ticks("2024-03-05 10:00:00"), None, ticks("2024-03-05 11:30:00")))
    con.execute('INSERT INTO "Note" ("Text","Theme","IsOpen","Id","ParentId","CreatedAt","DeletedAt","UpdatedAt") '
                'VALUES (?,?,?,?,?,?,?,?)',
                ("\\id=1a2b3c4d-0000-4000-8000-000000000003 delete this later", "Pink", 0, "note-2", "user-1",
                 ticks("2024-03-06 09:00:00"), ticks("2024-03-07 08:00:00"), ticks("2024-03-06 09:05:00")))
    con.commit()
    con.close()
    return path.read_bytes()


def sticky_snt() -> bytes:
    rtf = rb"{\rtf1\ansi\deff0{\fonttbl{\f0 Segoe Print;}}\f0\fs22 Old sticky note text\par second line\par}"
    return cfb.write({"Metafile": b"\x00" * 16, "Version": b"\x03\x00\x00\x00",
                      "a1b2c3d4/0": rtf, "a1b2c3d4/1": b"\x00" * 8,
                      "a1b2c3d4/3": "Old sticky note text".encode("utf-16-le")})


# ------------------------------------------------------------------ Windows 11 Notepad TabState
def _crc(b: bytes) -> bytes:
    return struct.pack(">I", zlib.crc32(b) & 0xFFFFFFFF)


def tabstate(content: str, path: str | None = None, chunks=(), unsaved: bool = True, mtime: str | None = None) -> bytes:
    body = bytearray(uleb(7))                               # sequence
    if path is None:
        body += uleb(0) + b"\x01"
    else:
        body += uleb(1) + uleb(len(path)) + path.encode("utf-16-le") + uleb(len(content)) + bytes([5, 1])
        body += uleb(ft(mtime or "2024-03-05 09:00:00")) + bytes(32) + b"\x00\x01"
    body += uleb(len(content)) + uleb(len(content))         # selection start / end
    body += bytes([1, 0, 0]) + uleb(1) + b"\x00"            # word wrap, rtl, show unicode, 1 option byte
    body += uleb(len(content)) + content.encode("utf-16-le") + bytes([1 if unsaved else 0])
    out = bytearray(b"NP") + body + _crc(bytes(body))
    for pos, dele, add in chunks:
        ch = uleb(pos) + uleb(dele) + uleb(len(add)) + add.encode("utf-16-le")
        out += ch + _crc(ch)
    return bytes(out)


def windowstate(guids: list[str], active: int = 0) -> bytes:
    import uuid
    body = uleb(3) + uleb(0) + b"\x00" + uleb(len(guids)) + b"".join(uuid.UUID(g).bytes_le for g in guids)
    body += uleb(active) + uleb(10) + uleb(10) + uleb(800) + uleb(600)
    return b"NP" + body + _crc(body)


# ------------------------------------------------------------------ Notepad++
NPP_SESSION = """<?xml version="1.0" encoding="UTF-8" ?>
<NotepadPlus>
  <Session activeView="0">
    <mainView activeIndex="1">
      <File firstVisibleLine="0" lang="Normal text" encoding="-1" filename="C:\\Users\\ravi\\Desktop\\plan.txt"
            backupFilePath="" originalFileLastModifTimestamp="{lo}" originalFileLastModifTimestampHigh="{hi}" />
      <File firstVisibleLine="0" lang="None (Normal Text)" encoding="-1" filename="new 1"
            backupFilePath="C:\\Users\\ravi\\AppData\\Roaming\\Notepad++\\backup\\new 1@2024-03-05_101010"
            originalFileLastModifTimestamp="0" originalFileLastModifTimestampHigh="0" />
    </mainView>
    <subView activeIndex="0" />
  </Session>
</NotepadPlus>"""


def npp_session() -> bytes:
    v = ft("2024-03-04 18:00:00")
    return NPP_SESSION.format(lo=v & 0xFFFFFFFF, hi=v >> 32).encode()


NPP_CONFIG = b"""<?xml version="1.0" encoding="UTF-8" ?>
<NotepadPlus><History nbMaxFile="10" inSubMenu="no" customLength="-1">
<File filename="C:\\Users\\ravi\\Documents\\ledger.csv" /><File filename="D:\\cases\\notes.txt" /></History>
<GUIConfigs /></NotepadPlus>"""


# ------------------------------------------------------------------ Office files
def owner_file(user: str = "Ravi Kumar") -> bytes:
    b = bytearray(162)
    b[0] = len(user)
    b[1:1 + len(user)] = user.encode("cp1252")
    struct.pack_into("<H", b, 54, len(user))
    u = user.encode("utf-16-le")
    b[56:56 + len(u)] = u
    return bytes(b)


def docx(text: str, extra_app: str = "", extra_core: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/'
                   'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
                   f'2006/main"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
        z.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/'
                   '2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms='
                   '"http://purl.org/dc/terms/"><dc:creator>Author A</dc:creator><cp:lastModifiedBy>Editor B'
                   '</cp:lastModifiedBy><cp:revision>7</cp:revision><dcterms:created>2024-03-01T10:00:00Z'
                   f'</dcterms:created>{extra_core}</cp:coreProperties>')
        z.writestr("docProps/app.xml", '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
                   'extended-properties"><Template>Normal.dotm</Template><TotalTime>42</TotalTime><Company>Acme '
                   f'Traders</Company><Application>Microsoft Office Word</Application>{extra_app}</Properties>')
    return buf.getvalue()


XCU = b"""<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Histories/Histories/org.openoffice.Office.Histories:HistoryInfo['PickList']/ItemList"><node oor:name="file:///C:/Users/ravi/Documents/Budget%202024.ods" oor:op="replace"><prop oor:name="Filter" oor:op="fuse"><value>calc8</value></prop><prop oor:name="Title" oor:op="fuse"><value>Budget 2024</value></prop><prop oor:name="Pinned" oor:op="fuse"><value>true</value></prop></node></item>
<item oor:path="/org.openoffice.Office.Histories/Histories/org.openoffice.Office.Histories:HistoryInfo['PickList']/ItemList"><node oor:name="file:///D:/letters/notice.odt" oor:op="replace"><prop oor:name="Title" oor:op="fuse"><value>notice</value></prop></node></item>
<item oor:path="/org.openoffice.Office.Histories/Histories/org.openoffice.Office.Histories:HistoryInfo['PickList']/OrderList"><node oor:name="0" oor:op="replace"><prop oor:name="HistoryItemRef" oor:op="fuse"><value>file:///D:/letters/notice.odt</value></prop></node></item>
<item oor:path="/org.openoffice.Office.Histories/Histories/org.openoffice.Office.Histories:HistoryInfo['PickList']/OrderList"><node oor:name="1" oor:op="replace"><prop oor:name="HistoryItemRef" oor:op="fuse"><value>file:///C:/Users/ravi/Documents/Budget%202024.ods</value></prop></node></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop></item>
</oor:items>"""


# ------------------------------------------------------------------ Google Docs offline (LevelDB log + V8 values)
def v8_str(s: str) -> bytes:
    b = s.encode("latin-1", "ignore") if all(ord(c) < 256 for c in s) else None
    if b is not None:
        return b'"' + uleb(len(b)) + b
    u = s.encode("utf-16-le")
    return b"c" + uleb(len(u)) + u


def v8_obj(d: dict) -> bytes:
    out = bytearray(b"o")
    for k, v in d.items():
        out += v8_str(k)
        if isinstance(v, str):
            out += v8_str(v)
        elif isinstance(v, bool):
            out += b"T" if v else b"F"
        elif isinstance(v, int):
            out += b"N" + struct.pack("<d", float(v))
        elif isinstance(v, list):
            out += b"A" + uleb(len(v)) + b"".join(v8_obj(x) for x in v) + b"$" + uleb(0) + uleb(len(v))
        elif isinstance(v, dict):
            out += v8_obj(v)
    return bytes(out) + b"{" + uleb(len(d))


def v8_value(d: dict) -> bytes:
    return b"\x02" + b"\xff\x11" + b"\xff\x0f" + v8_obj(d)


def leveldb_log(kvs: list[tuple[bytes, bytes]]) -> bytes:
    batch = struct.pack("<QI", 100, len(kvs))
    for k, v in kvs:
        batch += b"\x01" + uleb(len(k)) + k + uleb(len(v)) + v
    return struct.pack("<IHB", 0, len(batch), 1) + batch


def gdocs_log() -> bytes:
    doc = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
    meta = v8_value({"id": doc, "title": "Shipment schedule", "documentType": "kix",
                     "lastModifiedServerTimestamp": 1709632800000})
    cmds = v8_value({"docId": doc, "revision": 5, "commands": [{"ty": "is", "ibi": 1, "s": "Container MSKU1234567 "},
                                                               {"ty": "is", "ibi": 23, "s": "arrives Friday"}]})
    return leveldb_log([(b"\x00\x01\x01\x01doc", meta), (b"\x00\x01\x02\x01cmd", cmds)])


def drivefs_db(path: pathlib.Path) -> bytes:
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE items (stable_id INTEGER PRIMARY KEY, id TEXT, trashed INTEGER, is_owner INTEGER, "
                      "is_folder INTEGER, local_title TEXT, file_size INTEGER, modified_date INTEGER, "
                      "viewed_by_me_date INTEGER, mime_type TEXT);")
    rows = [(1, "1DocIdAAAAAAAAAAAAAAAAAAAAAAAA", 0, 1, 0, "Board minutes", 0, 1709632800000, 1709719200000,
             "application/vnd.google-apps.document"),
            (2, "1SheetBBBBBBBBBBBBBBBBBBBBBBBBB", 1, 1, 0, "Payments", 0, 1709546400000, None,
             "application/vnd.google-apps.spreadsheet"),
            (3, "1FolderCCCCCCCCCCCCCCCCCCCCCCCC", 0, 1, 1, "Work", 0, 1709546400000, None,
             "application/vnd.google-apps.folder"),
            (4, "1PhotoDDDDDDDDDDDDDDDDDDDDDDDDD", 0, 1, 0, "IMG_0001.jpg", 1234, 1709546400000, None, "image/jpeg")]
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path.read_bytes()


# ------------------------------------------------------------------ iWork (IWA: snappy-framed protobuf)
def _pb_varint(field: int, v: int) -> bytes:
    return uleb(field << 3) + uleb(v)


def _pb_bytes(field: int, b: bytes) -> bytes:
    return uleb((field << 3) | 2) + uleb(len(b)) + b


def snappy_literal(data: bytes) -> bytes:
    out = bytearray(uleb(len(data)))
    p = 0
    while p < len(data):
        chunk = data[p:p + 60]
        out.append((len(chunk) - 1) << 2)
        out += chunk
        p += 60
    return bytes(out)


def iwa(messages: list[tuple[int, bytes]]) -> bytes:
    stream = bytearray()
    for ident, (typ, msg) in enumerate(messages, 1):
        info = _pb_varint(1, ident) + _pb_bytes(2, _pb_varint(1, typ) + _pb_varint(3, len(msg)))
        stream += uleb(len(info)) + info + msg
    comp = snappy_literal(bytes(stream))
    return b"\x00" + len(comp).to_bytes(3, "little") + comp


def pages_doc(paragraphs: list[str]) -> bytes:
    storage = _pb_varint(1, 0) + b"".join(_pb_bytes(3, p.encode()) for p in ["\u2029".join(paragraphs)])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Index/Document.iwa", iwa([(1, _pb_varint(1, 1)), (2001, storage)]))
        z.writestr("Metadata/Properties.plist", b"")
    return buf.getvalue()


def numbers_doc(cells: list[str]) -> bytes:
    entries = b"".join(_pb_bytes(3, _pb_varint(1, i + 1) + _pb_varint(2, 1) + _pb_bytes(3, s.encode()))
                       for i, s in enumerate(cells))
    tdl = _pb_varint(1, 1) + _pb_varint(2, 1) + entries
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Index/Document.iwa", iwa([(1, _pb_varint(1, 1))]))
        z.writestr("Index/Tables/DataList.iwa", iwa([(6005, tdl)]))
        z.writestr("Index/CalculationEngine.iwa", iwa([(1, _pb_varint(1, 1))]))
    return buf.getvalue()
