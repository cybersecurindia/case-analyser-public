"""Small helpers shared by the API modules (time conversion, JSON, sizes)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from fastapi import HTTPException


def iso(t) -> str | None:
    """Unix epoch seconds -> ISO-8601 UTC string with 'Z' (or None)."""
    if t is None or t == "":
        return None
    try:
        return datetime.fromtimestamp(float(t), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError, TypeError):
        return None


_DATE_ONLY = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def parse_time(value, end_of_period: bool = False) -> float | None:
    """Accept ISO date ('2024', '2024-03', '2024-03-04'), ISO datetime (with Z/offset or naive=UTC)
    or a number (epoch seconds). With end_of_period=True a date-only value resolves to the *end*
    of that year/month/day (inclusive upper bound). Raises ValueError on garbage."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", s) and len(s) > 6:
        return float(s)
    if _DATE_ONLY.match(s):
        parts = [int(p) for p in s.split("-")]
        y = parts[0]
        m = parts[1] if len(parts) > 1 else 1
        d = parts[2] if len(parts) > 2 else 1
        start = datetime(y, m, d, tzinfo=timezone.utc)
        if not end_of_period:
            return start.timestamp()
        if len(parts) == 1:
            nxt = datetime(y + 1, 1, 1, tzinfo=timezone.utc)
        elif len(parts) == 2:
            nxt = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=timezone.utc)
        else:
            nxt = datetime.fromtimestamp(start.timestamp() + 86400, timezone.utc)
        return nxt.timestamp() - 0.000001
    s2 = s.replace("Z", "+00:00").replace("z", "+00:00")
    if " " in s2 and "T" not in s2:
        s2 = s2.replace(" ", "T", 1)
    dt = datetime.fromisoformat(s2)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def time_param(value, name: str, end: bool = False) -> float | None:
    try:
        return parse_time(value, end)
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(400, f"Invalid date for {name}: {value!r}")


def jloads(s, default=None):
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return default


_UNITS = {"": 1, "b": 1, "k": 1024, "kb": 1024, "m": 1024 ** 2, "mb": 1024 ** 2,
          "g": 1024 ** 3, "gb": 1024 ** 3, "t": 1024 ** 4, "tb": 1024 ** 4}


def parse_size(num: str, unit: str) -> int:
    return int(float(num) * _UNITS[(unit or "").lower()])


def human_size(n) -> str:
    if n is None:
        return ""
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def chunks(seq, n: int = 900):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def qmarks(n: int) -> str:
    return ",".join("?" * n)


def int_list(v) -> list[int]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple)):
        v = [v]
    out = []
    for x in v:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            raise HTTPException(400, f"Expected integer, got {x!r}")
    return out


def str_list(v) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple)):
        v = [v]
    return [str(x) for x in v if x is not None and str(x) != ""]
