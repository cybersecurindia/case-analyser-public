"""Formatting helpers shared by the report model and the three renderers.

All text that appears in a report is formatted here (or in model.py) exactly once, so HTML, PDF and DOCX
show identical strings. Renderers only lay the strings out.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

DASH = "\u2014"          # shown for unknown / empty values
NBSP = "\u00a0"

SIGNIFICANCE = {          # key -> (label, colour)
    "key": ("Key", "#b42318"),
    "supporting": ("Supporting", "#1d5fa8"),
    "review": ("For review", "#a15c00"),
}
SIG_ORDER = ["key", "supporting", "review"]

LINK_KINDS = ["family", "thread", "conversation", "participant", "identifier", "connected", "duplicate",
              "near_duplicate", "related"]
LINK_LABELS = {"family": "Family", "thread": "Email thread", "conversation": "Conversation",
               "participant": "Participant", "identifier": "Identifier", "connected": "Connected item",
               "duplicate": "Duplicate", "near_duplicate": "Near-duplicate", "related": "Related"}

HASH_CATEGORY_LABELS = {"known_bad": "Known bad", "alert": "Alert", "custom": "Custom", "known_good": "Known good"}
HASH_CATEGORY_ORDER = ["known_bad", "alert", "custom", "known_good"]

# Palette (also used by the PDF/DOCX renderers)
COLOR_PRIMARY = "#1b3a5c"
COLOR_ACCENT = "#2f6db5"
COLOR_TEXT = "#1d232c"
COLOR_MUTED = "#5d6776"
COLOR_RULE = "#c8d0db"
COLOR_HEAD_BG = "#eaf0f6"
COLOR_SHADE = "#f5f7fa"
COLOR_MARK = "#9b1c1c"


def s(v) -> str:
    """Display string for any value (None/'' -> em dash)."""
    if v is None:
        return DASH
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, int):
        return f"{v:,}"
    t = str(v)
    return t if t.strip() else DASH


def num(v) -> str:
    try:
        return f"{int(v or 0):,}"
    except (TypeError, ValueError):
        return DASH


def human_size(n) -> str:
    if n is None:
        return DASH
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def size_text(n) -> str:
    """'12,345 bytes (12.1 KB)'"""
    if n is None or n == "":
        return DASH
    try:
        n = int(n)
    except (TypeError, ValueError):
        return s(n)
    return f"{n:,} bytes" + (f" ({human_size(n)})" if n >= 1024 else "")


def to_epoch(t) -> float | None:
    """Epoch seconds from a number or an ISO-8601 string (naive = UTC)."""
    if t is None or t == "":
        return None
    if isinstance(t, (int, float)):
        return float(t)
    st = str(t).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", st):
        return float(st)
    try:
        dt = datetime.fromisoformat(st.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def fmt_utc(t, seconds: bool = True) -> str:
    """'2024-03-09 12:34:56 UTC' (or em dash)."""
    e = to_epoch(t)
    if e is None:
        return DASH
    try:
        dt = datetime.fromtimestamp(e, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return DASH
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC" if seconds else "%Y-%m-%d %H:%M UTC")


_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)


def resolve_tz(name: str | None):
    """(tzinfo, label) for an IANA zone name or a fixed offset ('+05:30', 'UTC+5:30'); (None, None) if unknown.
    IANA names need the OS zone database (or the 'tzdata' package on Windows)."""
    if not name:
        return None, None
    n = str(name).strip()
    if n.upper() in ("UTC", "GMT", "Z", "ETC/UTC", "UTC+00:00", "+00:00"):
        return timezone.utc, "UTC"
    m = _OFFSET_RE.match(n)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        h, mi = int(m.group(2)), int(m.group(3) or 0)
        if h > 14 or mi > 59:
            return None, None
        off = timedelta(hours=h, minutes=mi) * sign
        return timezone(off), f"UTC{m.group(1)}{h:02d}:{mi:02d}"
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(n), n
    except Exception:  # noqa: BLE001 - unknown zone / no tz database
        return None, None


def fmt_in_zone(t, tz, label: str) -> str:
    """'2026-12-18 03:20:00 UTC+05:30 (Asia/Kolkata)' for an epoch in the given zone."""
    e = to_epoch(t)
    if e is None or tz is None:
        return DASH
    dt = datetime.fromtimestamp(e, tz)
    off = dt.utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    offs = f"UTC{sign}{mins // 60:02d}:{mins % 60:02d}"
    out = dt.strftime("%Y-%m-%d %H:%M:%S ") + offs
    if label and label != offs and label != "UTC":
        out += f" ({label})"
    return out


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def zone_text(dt) -> str:
    """'UTC' or 'UTC+05:30' for an aware datetime (offsets are unambiguous, unlike zone abbreviations)."""
    mins = int((dt.utcoffset() or timedelta(0)).total_seconds() // 60)
    if mins == 0:
        return "UTC"
    return f"UTC{'+' if mins > 0 else '-'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def fmt_human(t, tz=None, date_only: bool = False) -> str:
    """'13 Mar 2024, 09:32 UTC' (main-body date format; the zone is always shown) or em dash."""
    e = to_epoch(t)
    if e is None:
        return DASH
    try:
        dt = datetime.fromtimestamp(e, tz or timezone.utc)
    except (ValueError, OverflowError, OSError):
        return DASH
    day = f"{dt.day} {MONTHS[dt.month - 1]} {dt.year}"
    return day if date_only else f"{day}, {dt:%H:%M} {zone_text(dt)}"


def short_hash(v) -> str:
    """'ab12cd34\u2026ef901234' for a hex digest (the full value is always given in an annex)."""
    v = "" if v is None else str(v)
    return f"{v[:8]}\u2026{v[-8:]}" if is_hash(v) else (v or DASH)


def finding_ref(n: int) -> str:
    return f"F-{int(n):03d}"


LINK_NOUNS = {"family": ("family member", "family members"), "thread": ("email in the thread", "emails in the thread"),
              "conversation": ("conversation message", "conversation messages"),
              "participant": ("participant", "participants"), "identifier": ("identifier", "identifiers"),
              "connected": ("connected item", "connected items"), "duplicate": ("duplicate", "duplicates"),
              "near_duplicate": ("near-duplicate", "near-duplicates"), "related": ("related item", "related items")}


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{int(n):,} {one if int(n) == 1 else (many or one + 's')}"


def first_sentence(text, limit: int = 170) -> str:
    """First sentence (or line) of a narrative, shortened at a word boundary with an ellipsis."""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    m = re.search(r"(?<=[.!?\u0964])\s+(?=[A-Z\u201c\"(\u0900-\u097f])", t[20:])
    if m and m.start() + 20 <= limit:
        return t[:m.start() + 20]
    if False:
        return t[:m.start()]
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(",;:\u2014-")
    return cut + "\u2026"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utf16_slice(text: str, start: int, end: int) -> str:
    """Slice by UTF-16 code-unit offsets (what the browser UI uses)."""
    b = text.encode("utf-16-le")
    return b[max(0, start) * 2:max(0, end) * 2].decode("utf-16-le", "replace")


def hexdump(data: bytes, base: int = 0, width: int = 16) -> list[dict]:
    out = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hx = " ".join(f"{b:02x}" for b in chunk)
        if width == 16 and len(chunk) > 8:
            hx = hx[:23] + " " + hx[23:]
        out.append({"offset": f"{base + i:08x}",
                    "hex": hx,
                    "ascii": "".join(chr(b) if 0x20 <= b < 0x7f else "." for b in chunk)})
    return out


def slug(title: str, maxlen: int = 50) -> str:
    x = re.sub(r"[^A-Za-z0-9]+", "-", title or "").strip("-").lower()
    return (x[:maxlen].strip("-")) or "report"


def report_code(report_id) -> str:
    try:
        return f"R-{int(report_id):04d}"
    except (TypeError, ValueError):
        return f"R-{report_id}"


def compact_json(v) -> str:
    import json
    if v is None or v == "":
        return ""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return v
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(", ", ": "))


def is_hash(v) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", v))


def hex_line(row: dict) -> str:
    """'00000000  48 65 6c 6c 6f 20 77 6f  72 6c 64 0a              |Hello world.|'"""
    return f"{row['offset']}  {row['hex']:<48}  |{row['ascii']}|"


def chat_line(line: dict) -> str:
    return f"[{line['ts']}] {line['sender']}: {line['text']}"


def safe_text(v) -> str:
    """Text safe for XML/PDF output: form feed / vertical tab -> line break; other control characters, lone
    surrogates and non-characters -> visible '[U+XXXX]' tokens (the model keeps the verbatim text)."""
    t = "" if v is None else str(v)
    if not any((ord(ch) < 0x20 and ch not in "\t\n\r") or 0x7F <= ord(ch) <= 0x9F or 0xD800 <= ord(ch) <= 0xDFFF
               or ord(ch) in (0xFFFE, 0xFFFF) for ch in t):
        return t
    out = []
    for ch in t:
        cp = ord(ch)
        if ch in "\x0b\x0c":
            out.append("\n")
        elif (cp < 0x20 and ch not in "\t\n\r") or 0x7F <= cp <= 0x9F or 0xD800 <= cp <= 0xDFFF \
                or cp in (0xFFFE, 0xFFFF):
            out.append(f"[U+{cp:04X}]")
        else:
            out.append(ch)
    return "".join(out)
