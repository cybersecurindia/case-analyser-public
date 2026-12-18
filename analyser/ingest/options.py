"""Ingest options (see docs/ARCHITECTURE.md "Ingest options") and small shared helpers."""
from __future__ import annotations

import os
import re

DEFAULTS = {
    "expand_archives": True,
    "store_natives": True,
    "max_depth": 12,
    "max_members": 100_000,
    "max_members_mobile": 3_000_000,   # member cap for mobile extraction containers (CLBX, iOS/ADB backups)
    "max_expand_bytes": 20 * 1024 ** 3,
    "max_ratio": 200,
    "ratio_min_bytes": 256 * 1024 * 1024,  # ratio check applies only above this expanded size (= MIN_RATIO_ALLOWANCE)
    "passwords": [],
    "workers": None,            # None -> os.cpu_count(); 0 -> process in the ingest process (debug)
    "extract_entities": True,
    "thumbnails": True,
    "skip_hashsets": None,      # reserved
    "two_phase": False,         # first results fast: OCR / huge-text / speech / carving deferred to phase 2 (ingest/deep.py)
    "mode": "all",              # all | new_only (skip files whose SHA-256 is already in the case: incremental exports)
    "use_external_tools": True,  # 7-Zip / UnRAR / unar / bsdtar / readpst for RAR, CAB, ISO, ... (archivetools.py)
    # OCR (analyser/extract/ocr.py) — passed through to AnalyseOptions
    "ocr": True,                # OCR scanned PDF pages and multipage/bilevel TIFF scans
    "ocr_images": False,        # OCR pictures that look like screenshots/scans
    "ocr_max_pages": 200,       # per document
    "ocr_timeout": 60,          # seconds per page
    "ocr_langs": "eng+hin",     # Tesseract language packs ('+'-separated; filtered to installed)
    "ocr_engine": "auto",       # auto | tesseract | rapidocr
    # disk images (docs/IMAGES.md; analyser/ingest/image_ingest.py) - ignored for folder evidence
    "image_profile": "user_first",       # triage | user_first | full | full_carve
    "hash_system_files": False,          # also hash listed-only (OS/program) files
    "verify_image": False,               # re-hash the full media and compare with the stored acquisition hash
    "include_vss": False,                # add Volume Shadow Copies as extra volumes
    "bitlocker_keys": [],                # recovery keys / passwords for BitLocker (and LUKS) volumes
    "store_natives_profile": "user",     # all | user (processed items) | none (image remains the source)
    "volumes": None,                     # ids of the volumes to process ('p1', 'vss2' ...); None = all
    # mobile extractions (analyser/extract/parsers/mobile)
    "mobile_apps": None,        # selective decoding: names of the mobile app decoders to run; None = all decoders
    "include_secrets": False,   # keychain exports: store secret values in artifacts (default: masked + SHA-256);
                                # audited via the options in the ingest.start entry (logical/vendor_dumps.py)
    # finalise-step features (read from the stored evidence options by their ingest hooks)
    "transcribe": False,        # offline speech-to-text of audio/video (analyser/features/transcripts.py)
    "translate": False,         # offline machine translation of foreign-language text (analyser/features/translations.py)
}

INGEST_MODES = ("all", "new_only")
IMAGE_PROFILES = ("triage", "user_first", "full", "full_carve")
STORE_NATIVES_PROFILES = ("all", "user", "none")

# Container kinds (TypeInfo.container) that are "plain" containers: they never start a family.
ARCHIVE_KINDS = {"zip", "7z", "rar", "tar", "gzip", "bzip2", "xz", "zstd", "cab", "iso", "arj", "lzh", "wim",
                 "dmg", "xar", "cpio", "ar", "rpm", "z", "split", "ufdr"}
ARCHIVE_KINDS |= {"ad1", "ewf_logical"}   # logical evidence containers (analyser/ingest/logical/)
MOBILE_CONTAINER_KINDS = {"clbx", "ufd", "itunes_backup", "itunes_manifest", "adb_backup", "oxygen_backup"}
ARCHIVE_KINDS |= MOBILE_CONTAINER_KINDS   # mobile extraction containers
ARCHIVE_KINDS |= {"keychain"}   # iOS keychain exports: credential artifacts only, never text-indexed (vendor_dumps.py)
STORE_KINDS = {"mbox", "pst", "olm", "dbx", "oe4", "nsf", "edb", "groupwise", "foxmail"}  # + mail agent stores
# Containers whose children are attachments/embedded objects of a document.
DOC_CONTAINER_KINDS = {"eml", "msg", "office", "tnef", "p7m"}

INLINE_MAX = 32 * 1024 * 1024         # child bytes returned inline up to this size
INLINE_TOTAL_MAX = 64 * 1024 * 1024   # per result; beyond -> spill to temp files
MIN_RATIO_ALLOWANCE = 256 * 1024 * 1024   # default: members expanding to < 256 MiB are never ratio-limited
#   (highly compressible logs/databases are legitimate; real zip bombs expand to GiB and are still stopped,
#    and max_expand_bytes / max_depth remain as overall backstops)


def normalise_options(options: dict | None) -> dict:
    o = dict(DEFAULTS)
    for k, v in (options or {}).items():
        if v is not None or k in ("workers",):
            o[k] = v
    o["passwords"] = [str(p) for p in (o.get("passwords") or []) if p is not None and str(p) != ""]
    for k in ("max_depth", "max_members", "max_expand_bytes"):
        o[k] = int(o[k])
    o["max_ratio"] = float(o["max_ratio"])
    o["ratio_min_bytes"] = max(0, int(o.get("ratio_min_bytes", MIN_RATIO_ALLOWANCE)))
    for k in ("expand_archives", "store_natives", "extract_entities", "thumbnails", "ocr", "ocr_images",
              "use_external_tools", "two_phase"):
        o[k] = bool(o[k])
    o["ocr_max_pages"] = max(0, int(o["ocr_max_pages"]))
    o["ocr_timeout"] = max(5, int(o["ocr_timeout"]))
    o["ocr_langs"] = str(o.get("ocr_langs") or "eng+hin").strip() or "eng+hin"
    o["ocr_engine"] = str(o.get("ocr_engine") or "auto").lower()
    if o["ocr_engine"] not in ("auto", "tesseract", "rapidocr"):
        o["ocr_engine"] = "auto"
    if o.get("mode") not in INGEST_MODES:
        o["mode"] = "all"
    if o.get("image_profile") not in IMAGE_PROFILES:
        o["image_profile"] = "user_first"
    if o.get("store_natives_profile") not in STORE_NATIVES_PROFILES:
        o["store_natives_profile"] = "user"
    for k in ("hash_system_files", "verify_image", "include_vss", "include_secrets"):
        o[k] = bool(o.get(k))
    v = o.get("volumes")
    if isinstance(v, str):
        v = [x for x in v.replace(";", ",").split(",")]
    o["volumes"] = [str(x).strip() for x in v if x is not None and str(x).strip()] if isinstance(v, (list, tuple)) \
        else None
    o["mobile_apps"] = normalise_apps(o.get("mobile_apps"))
    o["transcribe"] = bool(o.get("transcribe"))
    o["translate"] = bool(o.get("translate"))
    o["bitlocker_keys"] = [str(p) for p in (o.get("bitlocker_keys") or []) if p is not None and str(p) != ""]
    w = o.get("workers")
    o["workers"] = (os.cpu_count() or 2) if w is None else max(0, int(w))
    if os.name == "nt":
        o["workers"] = min(o["workers"], 61)  # ProcessPoolExecutor limit on Windows
    return o


def normalise_apps(v) -> list | None:
    """mobile_apps option: None (all decoders) or a sorted, de-duplicated list of decoder names."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.replace(";", ",").split(",")
    if not isinstance(v, (list, tuple, set)):
        return None
    return sorted({str(x).strip() for x in v if x is not None and str(x).strip()})


def decoders_limited_text(options: dict | None) -> str | None:
    """'Decoders limited to: a, b' for reports / audit when the mobile_apps option restricted decoding, else None."""
    o = options if isinstance(options, dict) else {}
    apps = normalise_apps(o.get("mobile_apps"))
    if apps is None:
        return None
    return ("Decoders limited to: " + ", ".join(apps)) if apps else "Decoders limited to: none (no mobile app decoded)"


def fs_path(p: str) -> str:
    """Return a path usable for file-system calls (Windows long-path prefix)."""
    if os.name == "nt":
        p = os.path.abspath(p)
        if p.startswith("\\\\?\\"):
            return p
        if p.startswith("\\\\"):
            return "\\\\?\\UNC\\" + p[2:]
        return "\\\\?\\" + p
    return p


_BAD = re.compile(r'[\x00-\x1f\\/:*?"<>|]+')


def safe_name(name: str, maxlen: int = 120) -> str:
    """Sanitise one path component (no separators, no control chars)."""
    s = _BAD.sub("-", name or "").strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    if len(s) > maxlen:
        root, dot, ext = s.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            s = root[: maxlen - len(ext) - 1].rstrip() + "." + ext
        else:
            s = s[:maxlen].rstrip()
    return s or "unnamed"


def clean_member_path(p: str) -> str:
    """Normalise an archive member path: '/' separators, no '..', no leading '/', sanitised parts."""
    p = (p or "").replace("\\", "/")
    parts = [x for x in p.split("/") if x not in ("", ".", "..")]
    parts = [safe_name(x, 200) for x in parts]
    return "/".join(parts)


def file_ext(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    if "." not in base.strip("."):
        return ""
    ext = base.rsplit(".", 1)[-1].lower()
    return ext if 0 < len(ext) <= 12 and " " not in ext else ""
