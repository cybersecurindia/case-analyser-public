"""Best-effort Excel number-format rendering (display only; the raw value is always returned alongside)."""
from __future__ import annotations

import datetime as dt
import re

_BUILTIN_DATE = re.compile(r"(?i)(?<![\\\"])[ymdhs]")
_SECTION_SPLIT = re.compile(r';(?=(?:[^"]*"[^"]*")*[^"]*$)')


def _strip(fmt: str) -> str:
    fmt = re.sub(r"\[\$([^\]-]*)(?:-[^\]]*)?\]", lambda m: f'"{m.group(1)}"' if m.group(1) else "", fmt)  # [$£-809]
    fmt = re.sub(r"\[(?:[A-Za-z]+\d*|<[^\]]*|>[^\]]*|=[^\]]*)\]", "", fmt)  # [Red], [Color10], conditions
    fmt = fmt.replace("_)", "").replace("_(", "").replace("*", "")
    fmt = re.sub(r"_.", "", fmt)
    return fmt


def is_date_format(fmt: str | None) -> bool:
    if not fmt or fmt == "General":
        return False
    f = re.sub(r'"[^"]*"', "", _strip(fmt.split(";")[0]))
    f = re.sub(r"\\.", "", f)
    return bool(re.search(r"(?i)[dmyhs]", f)) and not re.search(r"[0#?]", f.replace("0.0", ""))


def format_datetime(v, fmt: str | None) -> str:
    if isinstance(v, dt.time):
        return v.strftime("%H:%M:%S")
    if isinstance(v, dt.timedelta):
        s = int(v.total_seconds())
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    if not isinstance(v, (dt.datetime, dt.date)):
        return str(v)
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        v = dt.datetime(v.year, v.month, v.day)
    f = _strip((fmt or "").split(";")[0]).lower()
    f = re.sub(r'"([^"]*)"', lambda m: m.group(1), f).replace("\\", "")
    if not f or f == "general" or not is_date_format(fmt):
        if v.hour or v.minute or v.second:
            return v.strftime("%Y-%m-%d %H:%M:%S")
        return v.strftime("%Y-%m-%d")
    ampm = "am/pm" in f or "a/p" in f
    tokens = re.findall(r"yyyy|yy|mmmmm|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|am/pm|a/p|\.0+|.", f)
    out: list[str] = []
    sig = [t for t in tokens if re.fullmatch(r"[a-z/]+", t)]
    pos = 0
    for t in tokens:
        if re.fullmatch(r"[a-z/]+", t):
            prev = sig[pos - 1] if pos > 0 else ""
            nxt = sig[pos + 1] if pos + 1 < len(sig) else ""
            pos += 1
        else:
            prev = nxt = ""
        prev_h = prev in ("h", "hh")
        if t == "yyyy":
            out.append(f"{v.year:04d}")
        elif t == "yy":
            out.append(f"{v.year % 100:02d}")
        elif t in ("mm", "m") and (prev_h or nxt in ("ss", "s")):
            out.append(f"{v.minute:02d}" if t == "mm" else str(v.minute))
        elif t == "mmmmm":
            out.append(v.strftime("%B")[0])
        elif t == "mmmm":
            out.append(v.strftime("%B"))
        elif t == "mmm":
            out.append(v.strftime("%b"))
        elif t == "mm":
            out.append(f"{v.month:02d}")
        elif t == "m":
            out.append(str(v.month))
        elif t == "dddd":
            out.append(v.strftime("%A"))
        elif t == "ddd":
            out.append(v.strftime("%a"))
        elif t == "dd":
            out.append(f"{v.day:02d}")
        elif t == "d":
            out.append(str(v.day))
        elif t in ("hh", "h"):
            h = v.hour % 12 or 12 if ampm else v.hour
            out.append(f"{h:02d}" if t == "hh" else str(h))
        elif t in ("ss", "s"):
            out.append(f"{v.second:02d}" if t == "ss" else str(v.second))
        elif t == "am/pm":
            out.append("AM" if v.hour < 12 else "PM")
        elif t == "a/p":
            out.append("A" if v.hour < 12 else "P")
        elif t.startswith(".0"):
            out.append("." + f"{v.microsecond:06d}"[: len(t) - 1])
        else:
            out.append(t)
    return "".join(out)


def _group(intpart: str) -> str:
    neg = intpart.startswith("-")
    s = intpart.lstrip("-")
    s = f"{int(s):,}" if s else "0"
    return ("-" if neg else "") + s


def format_number(v, fmt: str | None) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if not isinstance(v, (int, float)):
        return str(v)
    if fmt is None or fmt == "" or fmt.lower() == "general" or fmt == "@":
        if isinstance(v, float):
            if v.is_integer() and abs(v) < 1e15:
                return str(int(v))
            s = f"{v:.10g}"
            return s
        return str(v)
    sections = _SECTION_SPLIT.split(fmt)
    sec = sections[0]
    neg_explicit = False
    if v < 0 and len(sections) >= 2 and sections[1].strip():
        sec = sections[1]
        neg_explicit = True
        v = -v
    elif v == 0 and len(sections) >= 3 and sections[2].strip():
        sec = sections[2]
    sec = _strip(sec)
    # literal text pieces
    prefix_m = re.match(r'^((?:"[^"]*"|\\.|[^0#?.,%])*)', sec)
    prefix = prefix_m.group(1) if prefix_m else ""
    rest = sec[len(prefix):]
    num_m = re.match(r"^([0#?,]*)(\.([0#?]*))?(%?)([eE][+-]0+)?", rest)
    if not num_m or not (num_m.group(1) or num_m.group(2)):
        return f"{v:g}" if isinstance(v, float) else str(v)
    numpart = num_m.group(0)
    suffix = rest[len(numpart):]
    intfmt, decs, pct, sci = num_m.group(1) or "", num_m.group(3) or "", num_m.group(4), num_m.group(5)
    n = float(v) * (100 if pct else 1)
    ndec = len(decs)
    if sci:
        s = f"{n:.{ndec}E}"
    else:
        s = f"{n:.{ndec}f}"
        zeros = intfmt.replace(",", "").count("0")
        if zeros > 1:
            ip, dot, dp = s.partition(".")
            neg = ip.startswith("-")
            ip = ip.lstrip("-").zfill(zeros)
            s = ("-" if neg else "") + ip + dot + dp
        if "," in intfmt:
            ip, _, dp = s.partition(".")
            s = _group(ip) + (("." + dp) if dp else "")
        if not intfmt.replace(",", "").count("0") and s.startswith("0.") and intfmt:
            s = s[1:]
    def lit(x: str) -> str:
        return re.sub(r'"([^"]*)"|\\(.)', lambda m: m.group(1) if m.group(1) is not None else m.group(2), x)
    out = lit(prefix) + s + pct + lit(suffix)
    if neg_explicit:
        return out
    return out


def format_value(v, fmt: str | None) -> tuple[str, str]:
    """-> (display, type) with type in n|s|d|b|e|z (empty)."""
    if v is None:
        return "", "z"
    if isinstance(v, bool):
        return ("TRUE" if v else "FALSE"), "b"
    if isinstance(v, (dt.datetime, dt.date, dt.time, dt.timedelta)):
        return format_datetime(v, fmt), "d"
    if isinstance(v, (int, float)):
        try:
            return format_number(v, fmt), "n"
        except Exception:  # noqa: BLE001
            return str(v), "n"
    s = str(v)
    if s.startswith("#") and s.rstrip("!?0/").upper() in ("#N/A", "#REF", "#VALUE", "#DIV", "#NAME", "#NUM", "#NULL"):
        return s, "e"
    return s, "s"
