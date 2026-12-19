"""Windows 11 Notepad tab state and Notepad++ sessions / backups: UNSAVED text buffers.

Windows 11 Notepad (Microsoft.WindowsNotepad_8wekyb3d8bbwe\\LocalState):
  TabState\\<GUID>.bin  one file per open tab, layout per public research (J. Hammond 2024, ogmini "Notepad
  TabState" notes, Arsenal / ArtiFast write-ups):
    'NP' | uleb seq | uleb type (0 = unsaved tab, 1 = tab backed by a file)
    type 1: uleb path_len | UTF-16LE path | uleb saved_len | u8 encoding | u8 line-ending | uleb FILETIME (file last
            write when opened) | 32 B SHA-256 of the file | 2 B (00 01)
    type 0: 1 B (01)
    uleb sel_start | uleb sel_end | u8 word_wrap | u8 rtl | u8 show_unicode | uleb n_options | n_options B |
    uleb content_len | UTF-16LE content | u8 unsaved | CRC32 (4 B)
    then zero or more edit chunks: uleb cursor | uleb deleted | uleb added | UTF-16LE added | CRC32 (4 B)
  The recovered buffer = content with the chunks applied in order. <GUID>.0.bin / <GUID>.1.bin are small state files
  (no text). WindowState\\*.bin: 'NP' | uleb seq | uleb bytes_to_crc | u8 | uleb n_tabs | n_tabs x GUID | uleb
  active tab | ... -> the open tab list (best effort).
  The format is undocumented by Microsoft and has changed between Notepad releases: CRC checks are reported per file
  (crc_ok) so a parse can be verified; unknown layouts fall back to the readable strings.

Notepad++ (%APPDATA%\\Notepad++): session.xml (open tabs: filename, backupFilePath, originalFileLastModifTimestamp
low/high = FILETIME) and config.xml <History> (recent files); backup\\<name>@<yyyy-mm-dd_hhmmss> = the unsaved
buffer of a tab ('new 1' tabs that were never saved, or unsaved edits of a file) - the time in the name is LOCAL.
"""
from __future__ import annotations

import re
import struct
import zlib
from typing import Optional

from ._common import art, clip, filetime, iso, result, uleb, user_of

GUID_BIN = re.compile(r"^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?(\.\d+)?\.bin$", re.I)
ENCODINGS = {1: "ANSI", 2: "UTF-16LE", 3: "UTF-16BE", 4: "UTF-8 with BOM", 5: "UTF-8"}
LINE_ENDINGS = {1: "CRLF", 2: "CR", 3: "LF"}
APP = "Windows Notepad (Windows 11)"


def is_tabstate(low: str, plow: str, head: bytes) -> bool:
    return head[:2] == b"NP" and (GUID_BIN.match(low) is not None or "/tabstate/" in plow or "/windowstate/" in plow)


def _crc_ok(data: bytes, start: int, end: int, stored: bytes) -> Optional[bool]:
    if len(stored) != 4:
        return None
    c = zlib.crc32(data[start:end]) & 0xFFFFFFFF
    return c in (struct.unpack(">I", stored)[0], struct.unpack("<I", stored)[0])


def parse_tab(data: bytes) -> dict:
    """Decode one TabState file. Raises (IndexError/ValueError) on layouts this decoder does not know."""
    if data[:2] != b"NP":
        raise ValueError("no NP signature")
    p = 2
    seq, p = uleb(data, p)
    typ, p = uleb(data, p)
    out: dict = {"sequence": seq, "type": typ}
    if typ not in (0, 1):
        out["state_only"] = True
        return out
    if typ == 1:
        n, p = uleb(data, p)
        out["path"] = data[p:p + 2 * n].decode("utf-16-le", "replace")
        p += 2 * n
        out["saved_length"], p = uleb(data, p)
        out["encoding"] = ENCODINGS.get(data[p], data[p])
        out["line_ending"] = LINE_ENDINGS.get(data[p + 1], data[p + 1])
        p += 2
        ft, p = uleb(data, p)
        out["file_modified"] = filetime(ft)
        out["file_sha256"] = data[p:p + 32].hex()
        p += 32 + 2
    else:
        p += 1
    out["selection_start"], p = uleb(data, p)
    out["selection_end"], p = uleb(data, p)
    out["word_wrap"], out["right_to_left"], out["show_unicode"] = bool(data[p]), bool(data[p + 1]), bool(data[p + 2])
    p += 3
    nopt, p = uleb(data, p)
    if nopt > 64:
        raise ValueError("implausible option count")
    p += nopt
    clen, p = uleb(data, p)
    if p + 2 * clen > len(data):
        raise ValueError("content length beyond end of file")
    content = data[p:p + 2 * clen].decode("utf-16-le", "replace")
    p += 2 * clen
    out["unsaved_flag"] = bool(data[p])
    p += 1
    out["crc_ok"] = _crc_ok(data, 2, p, data[p:p + 4]) or _crc_ok(data, 3, p, data[p:p + 4])
    p += 4
    out["content_at_save"] = content
    text = content
    chunks, bad = 0, 0
    while p < len(data):
        q = p
        try:
            pos, p = uleb(data, p)
            dl, p = uleb(data, p)
            al, p = uleb(data, p)
        except IndexError:
            break
        if pos > len(text) or p + 2 * al + 4 > len(data):
            break
        added = data[p:p + 2 * al].decode("utf-16-le", "replace")
        p += 2 * al
        if not _crc_ok(data, q, p, data[p:p + 4]):
            bad += 1
        p += 4
        text = text[:pos] + added + text[pos + dl:]
        chunks += 1
    out["edit_chunks"] = chunks
    out["edit_chunks_crc_bad"] = bad or None
    out["text"] = text
    return out


def parse_windowstate(data: bytes) -> dict:
    p = 2
    seq, p = uleb(data, p)
    _btc, p = uleb(data, p)
    p += 1
    n, p = uleb(data, p)
    if n > 1000 or p + 16 * n > len(data):
        raise ValueError("implausible tab count")
    import uuid
    tabs = [str(uuid.UUID(bytes_le=data[p + 16 * i:p + 16 * i + 16])) for i in range(n)]
    p += 16 * n
    active, p = uleb(data, p)
    return {"sequence": seq, "tabs": tabs, "active_tab": active if active < n else None}


def tabstate(data: bytes, name: str, path: str) -> dict:
    low = name.lower()
    user = user_of(path)
    if "/windowstate/" in path.lower():
        w = parse_windowstate(data)
        a = art("document.recent", None, f"Notepad window state: {len(w['tabs'])} open tab(s)",
                {"application": APP, "kind": "notepad_window_state", "open_tabs": w["tabs"],
                 "active_tab": w["active_tab"], "sequence": w["sequence"], "user": user},
                f"notepad:window:{name}", "notepad")
        return result([a], "Notepad window state\nOpen tabs: " + ", ".join(w["tabs"]),
                      {"document_artifact": "notepad_windowstate"}, "partial",
                      "Windows 11 Notepad WindowState (best effort): open tab GUIDs (= TabState file names).")
    t = parse_tab(data)
    guid = re.sub(r"(\.\d+)?\.bin$", "", name, flags=re.I).strip("{}")
    if t.get("state_only"):
        a = art("document.recent", None, f"Notepad tab state file (no text): {guid}",
                {"application": APP, "kind": "notepad_tab_state", "tab": guid, "sequence": t["sequence"],
                 "state_type": t["type"], "user": user}, f"notepad:state:{name}", "notepad")
        return result([a], "", {"document_artifact": "notepad_tabstate"}, "partial",
                      "Windows 11 Notepad tab state companion file: holds selection / view state only, no text.")
    text = t.pop("text")
    at_save = t.pop("content_at_save")
    unsaved = t["type"] == 0 or t["unsaved_flag"] or t["edit_chunks"] > 0 or text != at_save
    fpath = t.get("path")
    label = "unsaved buffer" if unsaved else "cached content"
    first = (text.strip().split("\n", 1)[0] or "(empty)")[:100]
    title = (f"Notepad {label}: {fpath}" if fpath else f"Notepad {label} (untitled tab): {first}")
    data_ = {"application": APP, "kind": "notepad_tab", "label": label.upper() if unsaved else label,
             "unsaved": unsaved, "tab": guid, "file_path": fpath, "text": clip(text),
             "text_at_last_save": clip(at_save) if (fpath and at_save != text) else None,
             "file_modified": iso(t.get("file_modified")), "user": user,
             **{k: v for k, v in t.items() if k not in ("path", "file_modified")},
             "ts_basis": "last write time of the backing file recorded by Notepad (UTC)" if t.get("file_modified")
             else None}
    a = art("document.unsaved" if unsaved else "document.recent", t.get("file_modified"), title, data_,
            f"notepad:tab:{name}", "notepad")
    head = f"--- Notepad {label.upper() if unsaved else label} (recovered from TabState) ---"
    return result([a], f"{head}\n{('File: ' + fpath + chr(10)) if fpath else ''}{text}",
                  {"document_artifact": "notepad_tabstate", "unsaved_buffer": unsaved or None,
                   "tabstate_crc_ok": t.get("crc_ok")},
                  "full" if t.get("crc_ok") else "partial",
                  "Windows 11 Notepad TabState decoded per public research (undocumented format)"
                  + ("" if t.get("crc_ok") else "; header CRC did not verify - check against the raw file") + ".")


# ------------------------------------------------------------------ Notepad++
def is_npp(low: str, plow: str) -> Optional[str]:
    if "/notepad++/" not in plow:
        return None
    if low == "session.xml" or (low.endswith(".xml") and "/sessions/" in plow):
        return "session"
    if low == "config.xml":
        return "config"
    if "/notepad++/backup/" in plow:
        return "backup"
    return None


def _xml(data: bytes):
    from ...formats.common import safe_xml
    return safe_xml(data)


def npp_session(data: bytes, name: str, path: str, kind: str) -> Optional[dict]:
    root = _xml(data)
    user = user_of(path)
    arts, lines = [], []
    if kind == "session":
        for view in root.iter():
            if view.tag not in ("mainView", "subView"):
                continue
            for f in view.iter("File"):
                fn = f.get("filename") or ""
                bk = f.get("backupFilePath") or None
                lo, hi = f.get("originalFileLastModifTimestamp"), f.get("originalFileLastModifTimestampHigh")
                ts = None
                try:
                    if lo is not None and hi is not None:
                        ts = filetime(((int(hi) & 0xFFFFFFFF) << 32) | (int(lo) & 0xFFFFFFFF))
                except ValueError:
                    ts = None
                unsaved = bool(bk)
                arts.append(art("document.recent", ts, f"Notepad++ open tab: {fn}" + (" [has unsaved backup]"
                                                                                       if unsaved else ""),
                                {"application": "Notepad++", "kind": "npp_session_tab", "path": fn,
                                 "backup_file": bk, "has_unsaved_backup": unsaved or None, "view": view.tag,
                                 "language": f.get("lang"), "encoding": f.get("encoding"), "user": user,
                                 "file_modified": iso(ts),
                                 "ts_basis": "originalFileLastModifTimestamp (FILETIME, UTC)" if ts else None},
                                f"npp:session:{name}:{fn}", "notepad++"))
                lines.append(f"{fn}" + (f"  (unsaved backup: {bk})" if bk else ""))
        title = "Notepad++ session (open tabs)"
    else:
        for f in (x for h in root.iter("History") for x in h.iter("File")):
            fn = f.get("filename")
            if fn:
                arts.append(art("document.recent", None, f"Notepad++ recent file: {fn}",
                                {"application": "Notepad++", "kind": "npp_recent", "path": fn, "user": user},
                                f"npp:history:{name}:{fn}", "notepad++"))
                lines.append(fn)
        title = "Notepad++ recent files (config.xml History)"
    if not arts:
        return None
    return result(arts, title + "\n" + "\n".join(lines), {"document_artifact": f"notepadpp_{kind}"},
                  note=f"{title}: decoded.")


_NPP_BK = re.compile(r"^(?P<n>.+)@(?P<d>\d{4}-\d{2}-\d{2})_(?P<t>\d{6})$")


def npp_backup(data: bytes, name: str, path: str) -> dict:
    from ..os_common import text_of
    text = text_of(data)
    m = _NPP_BK.match(name)
    local = None
    orig = name
    if m:
        orig = m.group("n")
        t = m.group("t")
        local = f"{m.group('d')} {t[:2]}:{t[2:4]}:{t[4:]}"
    untitled = re.fullmatch(r"new \d+", orig) is not None
    a = art("document.unsaved", None, f"Notepad++ unsaved buffer: {orig}",
            {"application": "Notepad++", "kind": "npp_backup", "label": "UNSAVED BUFFER", "unsaved": True,
             "original_name": orig, "untitled_tab": untitled or None, "text": clip(text),
             "backup_time_local": local, "user": user_of(path),
             "ts_basis": "time in the backup file name is LOCAL time (not converted)" if local else None},
            f"npp:backup:{name}", "notepad++")
    return result([a], f"--- Notepad++ UNSAVED BUFFER ({orig}) ---\n{text}",
                  {"document_artifact": "notepadpp_backup", "unsaved_buffer": True},
                  note="Notepad++ backup of an unsaved tab (text as last auto-backed-up).")
