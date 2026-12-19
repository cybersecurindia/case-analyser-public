"""Document artifacts (docs/validation/document-artifacts.md): Sticky Notes, Notepad / Notepad++ unsaved buffers,
Office owner / AutoRecover / UnsavedFiles / upload cache, LibreOffice and registry recent lists, Google Docs offline
and Drive for desktop, Office metadata, HWP / HWPX / iWork text, Apple Notes on macOS. Synthetic data only."""
from __future__ import annotations

import gzip
import io
import sqlite3
import struct
import zipfile
import zlib

from analyser.extract import analyse, sniff
from analyser.extract.formats import cfb
from analyser.extract.model import AnalyseOptions
from tests import doc_artifacts_synth as S
from tests.test_os_artifacts_windows import hb

STICKY = "C:/Users/ravi/AppData/Local/Packages/Microsoft.MicrosoftStickyNotes_8wekyb3d8bbwe/LocalState/plum.sqlite"
NOTEPAD = "C:/Users/ravi/AppData/Local/Packages/Microsoft.WindowsNotepad_8wekyb3d8bbwe/LocalState"
GUID = "0f3b4c5d-1111-4222-8333-944455556666"


def run(name: str, b: bytes, path: str | None = None, **kw):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    return analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions(logical_path=path, **kw))


def typ(a, t):
    return [x for x in a.artifacts if x["type"] == t]


# ------------------------------------------------------------------ Sticky Notes
def test_sticky_notes_plum(tmp_path):
    a = run("plum.sqlite", S.plum_sqlite(tmp_path / "plum.sqlite"), STICKY)
    notes = typ(a, "document.note")
    assert len(notes) == 2, a.meta
    n1 = [n for n in notes if n["data"]["note_id"] == "note-1"][0]
    assert n1["data"]["text"] == "Meet contact at Gate 3 at 6pm\nAccount 50100012345678"
    assert "\\id=" not in n1["data"]["text"] and "\\b" not in n1["data"]["text"]
    assert n1["ts"] == S.ts("2024-03-05 10:00:00") and n1["data"]["modified"] == "2024-03-05T11:30:00Z"
    n2 = [n for n in notes if n["data"]["note_id"] == "note-2"][0]
    assert n2["data"]["deleted"] is True and "[deleted]" in n2["title"]
    assert "Account 50100012345678" in a.text and "DELETED" in a.text
    assert any(x["type"] == "db.table" for x in a.artifacts) or "Note" in a.text   # generic SQLite kept


def test_sticky_notes_snt():
    a = run("StickyNotes.snt", S.sticky_snt(), "C:/Users/ravi/AppData/Roaming/Microsoft/Sticky Notes/StickyNotes.snt")
    notes = typ(a, "document.note")
    assert len(notes) == 1 and "Old sticky note text" in notes[0]["data"]["text"]
    assert "second line" in a.text


# ------------------------------------------------------------------ Windows 11 Notepad
def test_notepad_unsaved_untitled_tab_with_edit_chunks():
    b = S.tabstate("Hello wrld", chunks=[(7, 0, "o"), (11, 0, " - bank OTP 482913")])
    a = run(f"{GUID}.bin", b, f"{NOTEPAD}/TabState/{GUID}.bin")
    u = typ(a, "document.unsaved")
    assert len(u) == 1, a.meta
    d = u[0]["data"]
    assert d["text"] == "Hello world - bank OTP 482913" and d["unsaved"] is True and d["label"] == "UNSAVED BUFFER"
    assert d["edit_chunks"] == 2 and d["crc_ok"] is True and "edit_chunks_crc_bad" not in d
    assert "UNSAVED BUFFER" in a.text and "482913" in a.text and a.meta["support_level"] == "full"


def test_notepad_saved_file_tab_with_unsaved_edit():
    b = S.tabstate("line one", path="C:\\Users\\ravi\\Desktop\\todo.txt", chunks=[(8, 0, " + secret")],
                   mtime="2024-03-04 08:00:00")
    a = run(f"{GUID}.bin", b, f"{NOTEPAD}/TabState/{GUID}.bin")
    d = typ(a, "document.unsaved")[0]["data"]
    assert d["file_path"] == "C:\\Users\\ravi\\Desktop\\todo.txt" and d["text"] == "line one + secret"
    assert d["text_at_last_save"] == "line one" and d["file_modified"] == "2024-03-04T08:00:00Z"
    assert d["encoding"] == "UTF-8" and d["line_ending"] == "CRLF"


def test_notepad_loose_file_and_state_and_windowstate():
    # a TabState file exported without its folder is still recognised by name + signature
    a = run(f"{GUID}.bin", S.tabstate("loose", unsaved=True))
    assert typ(a, "document.unsaved")[0]["data"]["text"] == "loose"
    st = b"NP" + S.uleb(3) + S.uleb(9) + b"\x00" * 12
    a = run(f"{GUID}.0.bin", st, f"{NOTEPAD}/TabState/{GUID}.0.bin")
    r = typ(a, "document.recent")
    assert r and r[0]["data"]["kind"] == "notepad_tab_state"
    ws = S.windowstate([GUID, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"], active=1)
    a = run(f"{GUID}.0.bin", ws, f"{NOTEPAD}/WindowState/{GUID}.0.bin")
    d = typ(a, "document.recent")[0]["data"]
    assert d["open_tabs"] == [GUID, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"] and d["active_tab"] == 1


def test_notepad_garbage_falls_back():
    a = run(f"{GUID}.bin", b"NP\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff", f"{NOTEPAD}/TabState/{GUID}.bin")
    assert not typ(a, "document.unsaved")


# ------------------------------------------------------------------ Notepad++
def test_notepadpp_session_backup_config():
    base = "C:/Users/ravi/AppData/Roaming/Notepad++"
    a = run("session.xml", S.npp_session(), f"{base}/session.xml")
    tabs = typ(a, "document.recent")
    assert [t["data"]["path"] for t in tabs] == ["C:\\Users\\ravi\\Desktop\\plan.txt", "new 1"]
    assert tabs[0]["ts"] == S.ts("2024-03-04 18:00:00") and tabs[1]["data"]["has_unsaved_backup"] is True
    a = run("new 1@2024-03-05_101010", b"draft: transfer 5 lakh to account 1234", f"{base}/backup/new 1@2024-03-05_101010")
    u = typ(a, "document.unsaved")[0]
    assert u["data"]["backup_time_local"] == "2024-03-05 10:10:10" and u["data"]["untitled_tab"] is True
    assert "transfer 5 lakh" in a.text and u["ts"] is None
    a = run("config.xml", S.NPP_CONFIG, f"{base}/config.xml")
    assert [x["data"]["path"] for x in typ(a, "document.recent")] == ["C:\\Users\\ravi\\Documents\\ledger.csv",
                                                                       "D:\\cases\\notes.txt"]


# ------------------------------------------------------------------ Office files
def test_office_owner_file():
    a = run("~$port.docx", S.owner_file("Ravi Kumar"), "C:/Users/ravi/Documents/~$port.docx")
    o = typ(a, "document.owner_file")[0]
    assert o["data"]["user_name"] == "Ravi Kumar" and "Ravi Kumar" in a.text


def test_office_autorecover_and_unsavedfiles():
    data = S.docx("Recovered draft about the consignment")
    a = run("AutoRecovery save of Report.asd", data,
            "C:/Users/ravi/AppData/Roaming/Microsoft/Word/AutoRecovery save of Report.asd")
    u = typ(a, "document.unsaved")[0]
    assert u["data"]["kind"] == "word_autorecover" and u["data"]["content_type"] == "docx"
    assert "consignment" in a.text and a.meta.get("author") == "Author A" and "RECOVERED" in a.text
    a = run("Book1 ((Unsaved-308121334214498291)).docx", data,
            "C:/Users/ravi/AppData/Local/Microsoft/Office/UnsavedFiles/Book1 ((Unsaved-308121334214498291)).docx")
    assert typ(a, "document.unsaved")[0]["data"]["kind"] == "unsaved_files" and "consignment" in a.text
    # a macOS .xar archive (not Office) is left to the normal extraction
    a = run("pkg.xar", b"xar!\x00\x1c\x00\x01" + b"\x00" * 40, "/Users/mac/Downloads/pkg.xar")
    assert not typ(a, "document.unsaved")
    # an ordinary document elsewhere is untouched
    a = run("Report.docx", data, "C:/Users/ravi/Documents/Report.docx")
    assert not typ(a, "document.unsaved") and "consignment" in a.text


def test_office_metadata_core_and_app_properties():
    a = run("m.docx", S.docx("x", extra_app="<Lines>3</Lines><Paragraphs>1</Paragraphs>",
                             extra_core="<cp:contentStatus>Final</cp:contentStatus>"))
    m = a.meta
    assert m["author"] == "Author A" and m["last_modified_by"] == "Editor B" and m["revision"] == "7"
    assert m["template"] == "Normal.dotm" and m["company"] == "Acme Traders" and m["totaltime"] == 42
    assert m["total_edit_time_minutes"] == 42 and m["contentStatus"] == "Final" and m["lines"] == 3


def test_office_file_cache():
    blob = b"FSD\x00" + "https://d.docs.live.net/abc123/Documents/Quarterly.xlsx".encode("utf-16-le") + b"\x00" * 40
    a = run("C4A1F00D.FSD", blob, "C:/Users/ravi/AppData/Local/Microsoft/Office/16.0/OfficeFileCache/C4A1F00D.FSD")
    c = typ(a, "document.cloud")
    assert c and c[0]["data"]["document_name"].endswith("Quarterly.xlsx") and a.meta["support_level"] == "partial"


def test_libreoffice_picklist():
    a = run("registrymodifications.xcu", S.XCU, "C:/Users/ravi/AppData/Roaming/LibreOffice/4/user/"
                                                "registrymodifications.xcu")
    r = typ(a, "document.recent")
    assert [x["data"]["path"] for x in r] == ["D:\\letters\\notice.odt", "C:\\Users\\ravi\\Documents\\Budget 2024.ods"]
    assert r[1]["data"]["pinned"] is True and r[1]["data"]["title"] == "Budget 2024"


# ------------------------------------------------------------------ registry recent lists
def ntuser_docs() -> bytes:
    K = hb.K
    ft = hb.ft(S.ts("2024-03-05 09:00:00"))
    applets = K("Applets", subkeys=[
        K("Wordpad", subkeys=[K("Recent File List", [hb.sz("File1", "C:\\Users\\ravi\\Documents\\letter.rtf"),
                                                     hb.sz("File2", "C:\\old.rtf")], lw=S.ts("2024-03-05 08:00:00"))]),
        K("Paint", subkeys=[K("Recent File List", [hb.sz("File1", "C:\\Users\\ravi\\Pictures\\map.png")])])])
    office = K("Office", subkeys=[K("16.0", subkeys=[
        K("Word", subkeys=[
            K("Reading Locations", subkeys=[K("Document 0", [hb.sz("File Path", "C:\\Users\\ravi\\deal.docx"),
                                                             hb.sz("Datetime", "2024-03-05T14:22"),
                                                             hb.sz("Position", "0 1234")])]),
            K("File MRU", [hb.sz("Item 1", f"[F00000000][T{ft:016X}][O00000000]*C:\\Users\\ravi\\deal.docx"),
                           hb.sz("Item 2", "C:\\Users\\ravi\\old2007.doc")])])])])
    adobe = K("Adobe", subkeys=[K("Acrobat Reader", subkeys=[K("DC", subkeys=[K("AVGeneral", subkeys=[
        K("cRecentFiles", subkeys=[
            K("c1", [hb.binary("sDI", b"/C/Users/ravi/Downloads/invoice.pdf"), hb.sz("tFileName", "invoice.pdf"),
                     hb.binary("sDate", b"D:20240305101010+05'30'"), hb.dword("uFileSize", 2048)]),
            K("c2", [hb.sz("tDIText", "C:\\Users\\ravi\\statement.pdf"), hb.binary("sDate", b"D:20240301090000")])]),
        K("cRecentFolders", subkeys=[K("c1", [hb.sz("tDIText", "C:\\Users\\ravi\\Downloads")])])])])])])
    foxit = K("Foxit Software", subkeys=[K("Foxit PDF Reader", subkeys=[K("MRU", subkeys=[K("File MRU", [
        hb.sz("Item 1", f"[F00000000][T{ft:016X}]*D:\\scans\\passport.pdf")])])])])
    sw = K("Software", subkeys=[K("Microsoft", subkeys=[K("Windows", subkeys=[K("CurrentVersion", subkeys=[applets])]),
                                                        office]), adobe, foxit])
    return hb.build(K("ROOT", subkeys=[sw, K("Control Panel"), K("Environment")]), "\\??\\C:\\Users\\ravi\\ntuser.dat")


def test_registry_document_lists():
    a = run("NTUSER.DAT", ntuser_docs())
    r = typ(a, "document.recent")
    by = {}
    for x in r:
        by.setdefault(x["data"]["kind"], []).append(x)
    wp = by["wordpad_recent"]
    assert [x["data"]["path"] for x in wp] == ["C:\\Users\\ravi\\Documents\\letter.rtf", "C:\\old.rtf"]
    assert wp[0]["ts"] == S.ts("2024-03-05 08:00:00") and wp[1]["ts"] is None
    assert by["paint_recent"][0]["data"]["path"].endswith("map.png")
    rl = by["office_reading_location"][0]["data"]
    assert rl["last_read_local"] == "2024-03-05T14:22" and rl["position"] == "0 1234"
    assert by["office_mru_untimed"][0]["data"]["path"] == "C:\\Users\\ravi\\old2007.doc"
    ac = by["acrobat_recent_file"]
    assert ac[0]["data"]["path"] == "C:\\Users\\ravi\\Downloads\\invoice.pdf"
    assert ac[0]["ts"] == S.ts("2024-03-05 04:40:10")          # 10:10:10 +05:30 -> UTC
    assert ac[1]["data"]["date_recorded"] == "2024-03-01 09:00:00"
    assert by["acrobat_recent_folder"][0]["data"]["path"] == "C:\\Users\\ravi\\Downloads"
    fx = by["foxit_recent"][0]
    assert fx["data"]["path"] == "D:\\scans\\passport.pdf" and fx["ts"] == S.ts("2024-03-05 09:00:00")
    # the existing Office MRU (with time) is still produced by regextra
    assert any(x["data"].get("kind") == "OfficeMRU" for x in typ(a, "win.mru"))


# ------------------------------------------------------------------ Google Docs / Drive
def test_google_docs_offline_indexeddb():
    p = ("C:/Users/ravi/AppData/Local/Google/Chrome/User Data/Default/IndexedDB/"
         "https_docs.google.com_0.indexeddb.leveldb/000003.log")
    a = run("000003.log", S.gdocs_log(), p)
    c = typ(a, "document.cloud")
    assert len(c) == 1, a.meta
    d = c[0]["data"]
    assert d["title"] == "Shipment schedule" and d["document_type"] == "Google Docs"
    assert d["recovered_text"] == "Container MSKU1234567 arrives Friday"
    assert c[0]["ts"] == 1709632800.0 and a.meta["support_level"] == "partial"


def test_leveldb_table_reader():
    from analyser.extract.parsers.documents import leveldb_min as L
    # one data block (uncompressed), index block, footer
    def entry(k, v):
        return S.uleb(0) + S.uleb(len(k)) + S.uleb(len(v)) + k + v
    ik = b"key1" + struct.pack("<Q", (5 << 8) | 1)
    data_block = entry(ik, b"value1") + struct.pack("<II", 0, 1)
    blob = data_block + b"\x00" + b"\x00" * 4
    handle = S.uleb(0) + S.uleb(len(data_block))
    index_block = entry(b"key1~", handle) + struct.pack("<II", 0, 1)
    ioff = len(blob)
    blob += index_block + b"\x00" + b"\x00" * 4
    foot = S.uleb(0) + S.uleb(0) + S.uleb(ioff) + S.uleb(len(index_block))
    blob += foot.ljust(40, b"\x00") + struct.pack("<Q", L.MAGIC)
    assert list(L.table_records(blob)) == [(5, b"key1", b"value1")]


def test_drivefs_documents(tmp_path):
    db = S.drivefs_db(tmp_path / "metadata_sqlite_db")
    a = run("metadata_sqlite_db", db, "C:/Users/ravi/AppData/Local/Google/DriveFS/1234567890/metadata_sqlite_db")
    c = typ(a, "document.cloud")
    assert sorted(x["data"]["title"] for x in c) == ["Board minutes", "Payments"]
    pay = [x for x in c if x["data"]["title"] == "Payments"][0]
    assert pay["data"]["trashed"] is True and pay["data"]["document_type"] == "Google Sheets"


# ------------------------------------------------------------------ HWP / HWPX / iWork / Apple Notes
def test_hwp5_compressed_bodytext_and_hwpx():
    def rec(tag, body):
        return struct.pack("<I", tag | (len(body) << 20)) + body
    sec = rec(66, b"\x00" * 22) + rec(67, "한글 문서 본문 HWP test".encode("utf-16-le") + struct.pack("<H", 13))
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    fh = b"HWP Document File".ljust(32, b"\x00") + struct.pack("<II", 0x05000300, 1) + b"\x00" * 216
    a = run("r.hwp", cfb.write({"FileHeader": fh, "BodyText/Section0": co.compress(sec) + co.flush(),
                                "DocInfo": b"\x00" * 16}))
    assert "한글 문서 본문" in a.text and a.meta["support_level"] == "full"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml", '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
                   'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:p><hp:run><hp:t>HWPX 본문</hp:t>'
                   '</hp:run></hp:p></hs:sec>')
        z.writestr("Contents/content.hpf", "<opf:package xmlns:opf='http://www.idpf.org/2007/opf/'/>")
    a = run("r.hwpx", buf.getvalue())
    assert "HWPX 본문" in a.text


def test_iwork_pages_and_numbers_text():
    a = run("memo.pages", S.pages_doc(["Hi", "Meeting at 5", "42"]))
    assert a.text.startswith("Hi\nMeeting at 5\n42"), a.text[:200]
    assert a.meta["iwa_text_storages"] == 1
    a = run("sheet.numbers", S.numbers_doc(["Rs", "12500", "Supplier X"]))
    assert all(s in a.text for s in ("Rs", "12500", "Supplier X"))


def _notestore(path) -> bytes:
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, ZTITLE1 TEXT, ZSNIPPET TEXT, "
                      "ZCREATIONDATE1 REAL, ZCREATIONDATE3 REAL, ZMODIFICATIONDATE1 REAL, ZFOLDER INTEGER, ZTITLE2 TEXT, "
                      "ZISPASSWORDPROTECTED INTEGER, ZMARKEDFORDELETION INTEGER);"
                      "CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, ZNOTE INTEGER, ZDATA BLOB);")

    def pb(f, b):
        return S.uleb((f << 3) | 2) + S.uleb(len(b)) + b
    blob = gzip.compress(pb(2, pb(3, pb(2, "Mac note: locker code 7781".encode()))))
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES (1, 'Locker', 'locker', NULL, 731000000, 731000100, NULL, NULL, 0, 0)")
    con.execute("INSERT INTO ZICNOTEDATA VALUES (1, 1, ?)", (blob,))
    con.commit()
    con.close()
    return path.read_bytes()


def test_apple_notes_macos_path(tmp_path):
    from analyser.ingest.system_paths import classify
    p = "/Users/mac/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"
    assert classify(p) == "artifact"
    a = run("NoteStore.sqlite", _notestore(tmp_path / "NoteStore.sqlite"), p)
    notes = [x for x in a.artifacts if x["type"] == "note"]
    assert notes and notes[0]["data"]["text"] == "Mac note: locker code 7781"
