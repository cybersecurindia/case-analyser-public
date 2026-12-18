"""Entity extraction: emails, phones, urls, domains, IPv4, IBAN, cards, BTC, ETH, Indian identifiers
(pii_in.py: Aadhaar, PAN, GSTIN, IFSC, UPI, ...) and person / organisation / place names (names.py).

Conservative by design: every candidate is validated (mod-97, Luhn, Verhoeff, base58check,
bech32 checksum, octet ranges, phone structure, context) to keep false positives low.

Indian mobile numbers are stored once, as +91XXXXXXXXXX, however they were written
(9876543210, 98765 43210, 09876543210, 919876543210, +91-98765-43210).
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Iterable, Optional
from urllib.parse import urlsplit

from . import names, pii_in

MAX_SCAN = 20_000_000

# ------------------------------------------------------------------ email / url
EMAIL_RE = re.compile(r"(?<![\w.%+-])([A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}"
                      r"[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.[A-Za-z]{2,24})(?![\w-])")
_BAD_TLD = {"png", "jpg", "jpeg", "gif", "svg", "webp", "bmp", "css", "js", "ico", "tif", "tiff", "heic"}

URL_RE = re.compile(r"(?i)\b(?:(?:https?|ftp)://|www\.)[^\s<>\"'`{}|\\^\[\]]{2,2048}")
_URL_TRAIL = ".,;:!?)]}'\">"

# ------------------------------------------------------------------ ip
IP_RE = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?!\.?\d)(?![\w])")
_VER_CTX = re.compile(r"(?i)(?:version|ver\.?|v|build|release|rev\.?|firmware|fw)\s*$")

# ------------------------------------------------------------------ iban
IBAN_LEN = {
    "AL": 28, "AD": 24, "AT": 20, "AZ": 28, "BH": 22, "BE": 16, "BA": 20, "BR": 29, "BG": 22, "CR": 22, "HR": 21,
    "CY": 28, "CZ": 24, "DK": 18, "DO": 28, "EE": 20, "FO": 18, "FI": 18, "FR": 27, "GE": 22, "DE": 22, "GI": 23,
    "GR": 27, "GL": 18, "GT": 28, "HU": 28, "IS": 26, "IE": 22, "IL": 23, "IT": 27, "JO": 30, "KZ": 20, "XK": 20,
    "KW": 30, "LV": 21, "LB": 28, "LI": 21, "LT": 20, "LU": 20, "MK": 19, "MT": 31, "MR": 27, "MU": 30, "MD": 24,
    "MC": 27, "ME": 22, "NL": 18, "NO": 15, "PK": 24, "PS": 29, "PL": 28, "PT": 25, "QA": 29, "RO": 24, "SM": 27,
    "SA": 24, "RS": 22, "SK": 24, "SI": 19, "ES": 24, "SE": 24, "CH": 21, "TN": 24, "TR": 26, "AE": 23, "GB": 22,
    "VG": 24, "UA": 29, "EG": 29, "IQ": 23, "LC": 32, "SC": 31, "ST": 25, "SV": 28, "TL": 23, "BY": 28, "VA": 22,
}
IBAN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2}\d{2}(?: ?[A-Z0-9]){10,32})(?![A-Za-z0-9])")

# ------------------------------------------------------------------ cards
CARD_RE = re.compile(r"(?<![\w.,/-])(?:\d{4}([ -]?)\d{4}\1\d{4}\1\d{1,7}|\d{4}([ -]?)\d{6}\2\d{4,5}|\d{13,19})"
                     r"(?![\w/-]|[.,]\d)")

# ------------------------------------------------------------------ crypto
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58IDX = {c: i for i, c in enumerate(B58)}
BTC_RE = re.compile(r"(?<![A-Za-z0-9])([13][1-9A-HJ-NP-Za-km-z]{25,34})(?![A-Za-z0-9])")
BECH_RE = re.compile(r"(?<![A-Za-z0-9])(bc1[ac-hj-np-z02-9]{11,71}|BC1[AC-HJ-NP-Z02-9]{11,71})(?![A-Za-z0-9])")
ETH_RE = re.compile(r"(?<![A-Za-z0-9])(0x[a-fA-F0-9]{40})(?![A-Za-z0-9])")

# ------------------------------------------------------------------ phone
PHONE_RE = re.compile(r"(?<![\w+/.:=#-])((?:\+|00)?\(?\d[\d \t().\-\u00a0]{7,22}\d)(?![\w/]|[.,:-]\d)")


def _luhn(d: str) -> bool:
    s, alt = 0, False
    for ch in reversed(d):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        s += n
        alt = not alt
    return s % 10 == 0


def _card_brand(d: str) -> Optional[str]:
    n = len(d)
    p2, p4 = int(d[:2]), int(d[:4])
    if d[0] == "4" and n in (13, 16, 19):
        return "visa"
    if 51 <= p2 <= 55 and n == 16:
        return "mastercard"
    if 2221 <= p4 <= 2720 and n == 16:
        return "mastercard"
    if p2 in (34, 37) and n == 15:
        return "amex"
    if p2 in (36, 38, 30) and n == 14:
        return "diners"
    if 3528 <= p4 <= 3589 and 16 <= n <= 19:
        return "jcb"
    if (d.startswith("6011") or d.startswith("65") or 644 <= int(d[:3]) <= 649) and 16 <= n <= 19:
        return "discover"
    if d.startswith("62") and 16 <= n <= 19:
        return "unionpay"
    if (d.startswith("60") or d.startswith("508") or d.startswith("81") or d.startswith("82")) and n == 16:
        return "rupay"
    if d[:2] in ("50", "56", "57", "58", "63", "67") and 12 <= n <= 19:
        return "maestro"
    return None


def valid_card(raw: str) -> Optional[str]:
    d = re.sub(r"[ -]", "", raw)
    if not d.isdigit() or not 13 <= len(d) <= 19:
        return None
    if len(set(d)) == 1:
        return None
    if not _card_brand(d) or not _luhn(d):
        return None
    return d


def valid_iban(raw: str) -> Optional[str]:
    s = raw.replace(" ", "").upper()
    cc = s[:2]
    ln = IBAN_LEN.get(cc)
    if not ln or len(s) < ln:
        return None
    s = s[:ln]
    if not s[2:4].isdigit():
        return None
    r = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in r)
    try:
        return s if int(num) % 97 == 1 else None
    except ValueError:
        return None


def _b58decode(s: str) -> Optional[bytes]:
    n = 0
    for c in s:
        i = _B58IDX.get(c)
        if i is None:
            return None
        n = n * 58 + i
    full = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + full


def valid_btc(s: str) -> bool:
    b = _b58decode(s)
    if not b or len(b) != 25:
        return False
    if b[0] not in (0x00, 0x05):
        return False
    chk = hashlib.sha256(hashlib.sha256(b[:-4]).digest()).digest()[:4]
    return chk == b[-4:]


_BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech_polymod(values) -> int:
    gen = (0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1ffffff) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def valid_bech32(s: str) -> bool:
    s = s.lower()
    hrp, _, data = s.rpartition("1")
    if hrp != "bc" or len(data) < 6:
        return False
    try:
        vals = [_BECH.index(c) for c in data]
    except ValueError:
        return False
    exp = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    pm = _bech_polymod(exp + vals)
    return pm in (1, 0x2bc830a3)


def norm_phone(raw: str) -> Optional[str]:
    """Normalise a phone candidate; None if it doesn't look like a phone number."""
    s = raw.strip().replace("\u00a0", " ")
    if s.count("(") != s.count(")") or s.count("(") > 1:
        return None
    if re.search(r"[ \t.\-()]{3,}", s) or "\t" in s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) < 10 or len(digits) > 15:
        return None
    if len(set(digits)) <= 2 or digits in ("0123456789", "1234567890"):
        return None
    groups = [g for g in re.split(r"[ .\-()]+", s.lstrip("+")) if g]
    if "." in s:
        # 1.2.3.4-like / decimal numbers / dotted dates are not phones
        if len(groups) >= 4 and all(len(g) <= 3 for g in groups):
            return None
        if not re.fullmatch(r"\+?[\d ]*\(?\d+\)?(?:\.\d{2,5}){2,4}", s):
            return None
    # dates like 2023-01-15 12:30 or 15-01-2023
    if re.fullmatch(r"\d{4}[-.]\d{2}[-.]\d{2}.*", s) or re.fullmatch(r"\d{2}[-.]\d{2}[-.]\d{4}.*", s):
        return None
    if s.startswith("+"):
        if digits[0] == "0":
            return None
        return "+" + digits
    if s.startswith("00"):
        if len(groups) == 1:
            return None  # contiguous 00... is far more often an account/reference number
        d = digits[2:]
        if 10 <= len(d) <= 15 and d[0] != "0":
            return "+" + d
        return None
    # national formats: be conservative
    contiguous = len(groups) == 1
    if contiguous:
        if len(digits) == 10 and digits[0] in "6789":           # Indian mobile
            return "+91" + digits
        if len(digits) == 11 and digits[0] == "0" and digits[1] in "69":         # IN mobile with trunk 0
            return "+91" + digits[1:]                             # (07... / 08... stay: UK mobiles / freephone)
        if len(digits) == 11 and digits[0] == "0" and digits[1] in "123456789":  # UK / IN with trunk 0
            return digits
        if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            return "+" + digits
        return None
    if len(digits) == 10:
        if re.fullmatch(r"\(?\d{3}\)?[ .\-]?\d{3}[ .\-]\d{4}", s) and digits[0] in "23456789":
            return digits                                         # US/CA
        if re.fullmatch(r"\d{5}[ \-]\d{5}", s) and digits[0] in "6789":
            return "+91" + digits                                 # IN 98765 43210
        if re.fullmatch(r"\d{3,4}[ \-]\d{3,4}[ \-]\d{3,4}", s) and digits[0] in "6789":
            return digits
        if re.fullmatch(r"0\d{2,4}[ \-]\d{6,8}", s):
            return digits
        return None
    if len(digits) == 11 and digits[0] == "0":
        if re.fullmatch(r"\(?0\d{2,4}\)?[ \-]?\d{3,4}[ \-]?\d{3,4}", s):
            return digits                                         # UK 020 7946 0958 / 07700 900123
        return None
    if len(digits) == 11 and digits[0] == "1":
        if re.fullmatch(r"1[ \-.]\(?\d{3}\)?[ \-.]\d{3}[ \-.]\d{4}", s):
            return "+" + digits
    return None


def norm_url(u: str) -> Optional[str]:
    u = u.rstrip(_URL_TRAIL)
    if u.count("(") < u.count(")"):
        u = u.rstrip(")")
    if len(u) < 8:
        return None
    if u.lower().startswith("www."):
        u = "http://" + u
    try:
        p = urlsplit(u)
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    if not host or "." not in host:
        return None
    netloc = host + (f":{p.port}" if p.port else "") if not p.username else p.netloc.lower()
    out = f"{p.scheme.lower()}://{netloc}{p.path or ''}"
    if p.query:
        out += "?" + p.query
    if p.fragment:
        out += "#" + p.fragment
    return out[:2048]


def host_of(url: str) -> Optional[str]:
    try:
        h = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if h.startswith("www."):
        h = h[4:]
    if not h or re.fullmatch(r"[\d.]+", h) or "." not in h:
        return None
    return h


def extract_entities(text: str, extra: Iterable[tuple[str, str, str]] = (), limit: int = 500,
                     want: Optional[set] = None) -> list[dict]:
    """Return [{type, value, display, count}] (at most `limit` distinct entities).

    Indian identifiers and names additionally carry `confidence` (0-1), `validation` (the rule / checksum that
    accepted them) and, for personal or financial identifiers, `sensitive: True`. `value` is always the full
    normalised identifier; `display` is masked for Aadhaar numbers and virtual IDs (XXXX XXXX 1234)."""
    counts: Counter = Counter()
    display: dict = {}
    meta: dict = {}

    def add(t, v, d):
        if want is not None and t not in want:
            return
        key = (t, v)
        if key not in counts and len(counts) >= limit:
            return
        counts[key] += 1
        display.setdefault(key, d)

    for t, v, d in extra:
        add(t, v, d)
    if not text:
        return _out(counts, display, meta)
    text = text[:MAX_SCAN]

    # Indian identifiers first: they are the scarce, high-value entities and must not be crowded out by `limit`.
    pii_spans = []
    for h in pii_in.detect(text):
        add(h.type, h.value, h.display)
        key = (h.type, h.value)
        if key in counts and (key not in meta or meta[key][0] < h.confidence):
            meta[key] = (h.confidence, h.validation)
        if h.type in _NUMERIC_PII:
            pii_spans.append((h.start, h.end))

    for m in EMAIL_RE.finditer(text):
        e = m.group(1).rstrip(".")
        local, _, dom = e.partition("@")
        if dom.rsplit(".", 1)[-1].lower() in _BAD_TLD or local.endswith(".") or ".." in e:
            continue
        add("email", e.lower(), e)
        add("domain", dom.lower(), dom.lower())

    for m in URL_RE.finditer(text):
        u = norm_url(m.group(0))
        if u:
            add("url", u, m.group(0).rstrip(_URL_TRAIL))
            h = host_of(u)
            if h:
                add("domain", h, h)

    for m in IP_RE.finditer(text):
        octs = [int(x) for x in m.groups()]
        raw = m.group(0)
        if any(o > 255 for o in octs) or any(len(x) > 1 and x[0] == "0" for x in m.groups()):
            continue
        if raw in ("0.0.0.0", "255.255.255.255") or octs[0] == 0:
            continue
        if _VER_CTX.search(text[max(0, m.start() - 12):m.start()]):
            continue
        add("ip", raw, raw)

    iban_spans = []
    for m in IBAN_RE.finditer(text):
        v = valid_iban(m.group(1))
        if v:
            add("iban", v, " ".join(v[i:i + 4] for i in range(0, len(v), 4)))
            a, need, j = m.start(1), len(v), m.start(1)
            while j < m.end(1) and need:      # span of exactly the validated IBAN characters
                if text[j] != " ":
                    need -= 1
                j += 1
            iban_spans.append((a, j))
    # digits inside an IBAN / Aadhaar / account number / IMEI must never become cards/phones:
    # blank those spans out (same length)
    num_text = text
    if pii_spans:
        iban_spans = _merge(iban_spans + pii_spans)
    if iban_spans:
        parts, last = [], 0
        for a, b in iban_spans:
            parts.append(text[last:a])
            parts.append(" " * (b - a))
            last = b
        parts.append(text[last:])
        num_text = "".join(parts)

    for m in CARD_RE.finditer(num_text):
        v = valid_card(m.group(0))
        if v:
            add("card", v, m.group(0))

    for m in BTC_RE.finditer(text):
        if valid_btc(m.group(1)):
            add("btc", m.group(1), m.group(1))
    for m in BECH_RE.finditer(text):
        if valid_bech32(m.group(1)):
            add("btc", m.group(1).lower(), m.group(1))
    for m in ETH_RE.finditer(text):
        v = m.group(1).lower()
        if v != "0x" + "0" * 40:
            add("eth", v, m.group(1))

    cards = {v for (t, v) in counts if t == "card"}
    trunk0 = []
    for m in PHONE_RE.finditer(num_text):
        raw = m.group(1)
        v = norm_phone(raw)
        if v and v.lstrip("+") not in cards:
            if len(v) == 11 and v[0] == "0" and v[1] in "78" and raw.strip().isdigit():
                trunk0.append((v, raw.strip()))             # 0 + ten digits: Indian or UK mobile? decide below
            else:
                add("phone", v, raw.strip())
    if trunk0:
        # 07.../08... + 9 digits is an Indian mobile with trunk 0 when the document is otherwise Indian
        # (+91 numbers or Indian identifiers present, no +44 number); else it keeps its national form.
        indian = (pii_spans or meta or any(t == "phone" and v.startswith("+91") for t, v in counts)) and \
            not any(t == "phone" and v.startswith("+44") for t, v in counts)
        for v, raw in trunk0:
            add("phone", "+91" + v[1:] if indian else v, raw)

    if want is None or want & _NAME_TYPES:
        for t, v, d, conf, rule, n in names.extract_names(text):
            if conf < pii_in.THRESHOLD:
                continue
            key = (t, v)
            add(t, v, d)
            if key in counts:
                counts[key] += n - 1
                if key not in meta or meta[key][0] < conf:
                    meta[key] = (conf, rule)

    return _out(counts, display, meta)


_NUMERIC_PII = {"aadhaar", "aadhaar_vid", "bank_account", "imei", "pincode", "driving_licence"}
_NAME_TYPES = {"person", "org", "place"}


def _merge(spans: list) -> list:
    out: list = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _out(counts, display, meta=None) -> list[dict]:
    res = []
    for (t, v), c in counts.items():
        d = {"type": t, "value": v, "display": display[(t, v)], "count": c}
        m = meta.get((t, v)) if meta else None
        if m:
            d["confidence"], d["validation"] = m
        if t in pii_in.SENSITIVE:
            d["sensitive"] = True
        res.append(d)
    return res
