"""Recognise-and-guide: vendor mobile formats Case Analyser cannot read natively, with the exact export steps.

``identify_vendor_file(path_or_head, name)`` names the vendor and format of a file (or folder) and returns
``{vendor, format, supported: False, guidance, steps, detected_by, confidence}``, or None when it is none of these.
Detection uses content where a public description exists (magic bytes / member names), else the file name or
extension; ``detected_by`` says which. Formats and steps come from docs/research/vendor-mobile-formats.md; nothing
was checked against a real vendor sample, so the content signatures are marked "unverified" in ``confidence``.

Hooks:
* Add-evidence wizard: analyser/ingest/file_evidence.py ``vendor_guidance(path)`` calls
  ``identify_vendor_file(path, os.path.basename(path))`` and shows ``guidance`` / ``steps``.
* Processing: analyser/extract/sniff.py marks these files with container kind ``vendor_guide`` (the file type and its
  own analysis are kept); containers.expand -> ``expand_vendor_guide`` sets item status ``unsupported`` with the
  guidance, so the processing log, the problem list / exception report (bucket "unsupported:vendor") show it.

Deliberately NOT here: Oxygen .ofb / .ofbx (analyser/ingest/logical/oxygen.py) and Huawei HiSuite / KoBackup
(handled by their own importer).
"""
from __future__ import annotations

import os

BSA_NOTE = ("For the Bharatiya Sakshya Adhiniyam 2023 s.63 certificate: record the vendor tool name and version, the "
            "export settings used, and the hash (SHA-256) of every exported file, and keep the original vendor file "
            "unchanged beside the export.")

_STEPS = {
    "xry": [
        "Open the .xry / .xrycase in MSAB XAMN (Viewer, Spotlight or Horizon).",
        "File system: open the File tree (or Files) view, select the root, Export > Files with the option "
        "\"Reflect original path\" ticked. Add the exported folder here as evidence.",
        "Physical extraction: export the binary image from XAMN Elements (Examine in hex / Export binary) as raw "
        ".bin and add it as a disk image.",
        "Parsed data (messages, calls, contacts): export XML or Excel from XAMN (or XEC Export) and add those files.",
        "Note the XAMN version, export options and the SHA-256 of each exported file.",
    ],
    "ofbr": [
        "An .ofbr holds only the items marked important in Oxygen Forensic Detective, not the full extraction.",
        "Ask for the source extraction (.ofb / .ofbx) or, in Oxygen Forensic Detective, export the file system of the "
        "source extraction to an archive (ZIP / TAR) and add that here.",
        "Parsed records only: export from Oxygen as XLSX / XML / PDF.",
        "Note the Oxygen version, export options and the SHA-256 of each exported file.",
    ],
    "axiom": [
        "An AXIOM case (Case.mfdb, portable case) holds AXIOM's parsed results and selected attachments, not the "
        "device file system.",
        "Ask for the original evidence the case was built from (GrayKey / UFED / ACQUIRE output, images) and add that "
        "here instead.",
        "Parsed records only: in AXIOM Examine use File > Export (XML / CSV / load file) and add the export.",
        "Note the AXIOM version, export options and the SHA-256 of each exported file.",
    ],
    "mobiledit": [
        "In MOBILedit Forensic open the backup / package and use Export > Cellebrite CLBX (file system) or UFDR "
        "(report) - both are read natively here.",
        "If the package is encrypted, open it in MOBILedit with the operator password first.",
        "Note the MOBILedit version, export options and the SHA-256 of each exported file.",
    ],
    "smartswitch": [
        "Samsung Smart Switch backups are encrypted per category and the layout changes between versions; they are "
        "not read natively.",
        "Import the backup with its password in a forensic tool that supports it (Oxygen Forensic Detective 13.2+, "
        "MOBILedit Forensic for mobile .bk backups).",
        "Export the result as a file system (ZIP / TAR / CLBX) or UFDR and add that here.",
        "Note the tool name and version, the Smart Switch version that made the backup, and the SHA-256 of each "
        "exported file.",
    ],
    "oppo_vivo": [
        "Oppo / Realme / OnePlus (ColorOS Clone Phone, local backup) and Vivo (EasyShare) backups are undocumented "
        "and not read natively.",
        "Obtain a full file-system extraction or a UFDR of the handset from a forensic tool (UFED, Oxygen, MOBILedit, "
        "Magnet) and add that here.",
        "Note the tool name and version and the SHA-256 of each file received.",
    ],
    "belkasoft": [
        "Belkasoft case files are read with Belkasoft X / Evidence Reader.",
        "Add the source acquisitions instead (Belkasoft iOS .tar acquisitions are read natively here).",
        "Note the Belkasoft version and the SHA-256 of each file received.",
    ],
}


def _g(vendor: str, fmt: str, key: str, summary: str, detected_by: str, confidence: str) -> dict:
    steps = list(_STEPS[key])
    return {"vendor": vendor, "format": fmt, "supported": False, "guide": key,
            "guidance": f"{vendor} {fmt}: {summary} {steps[1] if len(steps) > 1 else ''} {BSA_NOTE}".replace("  ", " "),
            "steps": steps + [BSA_NOTE], "detected_by": detected_by, "confidence": confidence,
            "research": "docs/research/vendor-mobile-formats.md"}


def _ext(name: str) -> str:
    b = os.path.basename((name or "").replace("\\", "/")).lower()
    return b.rsplit(".", 1)[1] if "." in b.strip(".") else ""


def _identify_head(head: bytes, name: str, path_hint: str = "") -> dict | None:
    base = os.path.basename((name or "").replace("\\", "/")).lower()
    ext = _ext(base)
    hlow = head[:65536].lower()
    full = (path_hint or name or "").replace("\\", "/").lower()
    # ---- MSAB XRY / XAMN
    xry_magic = head[:3] == b"XRY" and b"SEC" in head[:4096]
    if ext in ("xry", "xrycase", "xrep") or xry_magic:
        fmt = {"xrycase": ".xrycase case", "xrep": ".xrep report"}.get(ext, ".xry extraction")
        return _g("MSAB XRY", fmt, "xry", "proprietary, encrypted container (cannot be read without MSAB software).",
                  "content (XRY section header; signature unverified)" if xry_magic else "extension",
                  "medium" if xry_magic else "extension only")
    # ---- Oxygen report backup (.ofb / .ofbx are handled by the Oxygen importer)
    if ext == "ofbr":
        return _g("Oxygen Forensics", ".ofbr report backup", "ofbr",
                  "a partial report backup (important items only), not a full extraction.", "extension",
                  "extension only")
    # ---- Magnet AXIOM case
    if ext == "mfdb":
        sq = head.startswith(b"SQLite format 3\x00")
        return _g("Magnet AXIOM", "case database (Case.mfdb)", "axiom",
                  "AXIOM's own case database of parsed results.",
                  "extension + SQLite header" if sq else "extension", "name" if not sq else "medium")
    # ---- MOBILedit
    if ext == "mobiledit":
        return _g("Compelson MOBILedit", ".mobiledit backup package", "mobiledit",
                  "MOBILedit's own (optionally encrypted) backup package.", "extension", "extension only")
    if base == "mobiledit_backup.xml" and (not head or b"<" in head[:1024]):
        content = b"mobiledit" in hlow
        return _g("Compelson MOBILedit", "backup (mobiledit_backup.xml + files folder)", "mobiledit",
                  "MOBILedit's native backup; the files beside it are indexed as ordinary files, without device "
                  "paths or app decoding.", "file name + content" if content else "file name",
                  "medium" if content else "name only")
    # ---- Samsung Smart Switch
    if ext == "spbm" or (ext == "bk" and ("smartswitch" in full or "smart switch" in full)):
        return _g("Samsung Smart Switch", f".{ext} backup file", "smartswitch",
                  "an encrypted Smart Switch backup file.", "extension" if ext == "spbm" else "extension + folder name",
                  "name only (unverified)")
    # ---- Belkasoft case
    if ext in ("bec", "belk", "belkx"):
        return _g("Belkasoft", f".{ext} case file", "belkasoft", "a Belkasoft case file (extension unconfirmed).",
                  "extension", "extension only (unverified)")
    # ---- Oppo / Vivo backups (path hints)
    if any(k in full for k in ("com.coloros.backuprestore", "com.oplus.backuprestore", "/clone phone/",
                               "/clonephone/")):
        return _g("Oppo / Realme / OnePlus (ColorOS)", "Clone Phone / local backup", "oppo_vivo",
                  "an undocumented ColorOS backup.", "folder name", "name only (unverified)")
    if "com.vivo.easyshare" in full or "/easyshare/" in full:
        return _g("Vivo", "EasyShare backup", "oppo_vivo", "an undocumented Vivo backup.", "folder name",
                  "name only (unverified)")
    return None


def _identify_folder(path: str) -> dict | None:
    try:
        names = os.listdir(path)
    except OSError:
        return None
    low = {n.lower(): n for n in names}
    if "case.mfdb" in low:
        portable = any(n.endswith(".exe") and "axiom" in n for n in low) or "portable case" in path.lower()
        return _g("Magnet AXIOM", "portable case folder" if portable else "case folder (Case.mfdb)", "axiom",
                  "AXIOM's own case of parsed results.", "folder layout (Case.mfdb)", "name")
    if "mobiledit_backup.xml" in low:
        return _g("Compelson MOBILedit", "backup folder", "mobiledit",
                  "MOBILedit's native backup; its files are indexed as ordinary files, without device paths.",
                  "folder layout (mobiledit_backup.xml)", "name")
    if any(n.endswith((".xry", ".xrycase")) for n in low):
        return _g("MSAB XRY", "extraction folder", "xry", "proprietary, encrypted container.",
                  "folder contains .xry", "extension only")
    if any(n.endswith(".spbm") for n in low) or "smartswitch" in path.lower().replace(" ", ""):
        return _g("Samsung Smart Switch", "PC / Mac backup folder", "smartswitch",
                  "an encrypted Smart Switch backup.", "folder layout / name", "name only (unverified)")
    r = _identify_head(b"", path.rstrip("/\\") + "/", path.rstrip("/\\") + "/")
    return r


def identify_vendor_file(path_or_head, name: str | None = None) -> dict | None:
    """Vendor + format + guidance for a file (path or its first bytes) or a folder; None if not a known vendor
    format that needs exporting."""
    try:
        if isinstance(path_or_head, (bytes, bytearray, memoryview)):
            return _identify_head(bytes(path_or_head), name or "")
        p = str(path_or_head)
        if os.path.isdir(p):
            return _identify_folder(p)
        head = b""
        if os.path.isfile(p):
            with open(p, "rb") as f:
                head = f.read(65536)
        return _identify_head(head, name or os.path.basename(p), p)
    except Exception:  # noqa: BLE001 - guidance must never break a probe
        return None


# kinds whose FILE is itself the vendor container (processing marks those unsupported; folder hints are not used
# during processing so ordinary files inside a backup folder do not all become problem items)
_FILE_GUIDES = {"xry", "ofbr", "axiom", "mobiledit", "smartswitch", "belkasoft"}


def sniff_hint(head: bytes, name: str) -> dict | None:
    """Cheap check used by analyser/extract/sniff.py: guidance for a vendor container file, else None."""
    base = os.path.basename((name or "").replace("\\", "/")).lower()
    ext = _ext(base)
    if not (ext in ("xry", "xrycase", "xrep", "ofbr", "mfdb", "mobiledit", "spbm", "bec", "belk", "belkx", "bk")
            or base == "mobiledit_backup.xml" or head[:3] == b"XRY"):
        return None
    g = _identify_head(head, name)
    return g if g and g.get("guide") in _FILE_GUIDES else None


def expand_vendor_guide(src, sink, outer_name: str = "") -> None:
    """containers.expand for kind 'vendor_guide': no children; status 'unsupported' with the guidance."""
    try:
        with src.open() as f:
            head = f.read(65536)
    except Exception:  # noqa: BLE001
        head = b""
    g = identify_vendor_file(head, outer_name) or {
        "vendor": "Vendor", "format": "mobile extraction", "guidance": "Export from the vendor tool. " + BSA_NOTE,
        "steps": [BSA_NOTE]}
    sink.item_meta["vendor_format"] = {k: g.get(k) for k in ("vendor", "format", "supported", "guidance", "steps",
                                                             "detected_by", "confidence")}
    sink.set_status("unsupported", f"Vendor mobile format - {g['vendor']} {g['format']}: not readable natively. "
                                   f"{g['guidance']}"[:1500])


__all__ = ["identify_vendor_file", "sniff_hint", "expand_vendor_guide", "BSA_NOTE"]
