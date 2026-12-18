"""Indian identifiers (PII) with validation and context scoring. Offline, no third-party dependencies.

Every detector returns a confidence in [0, 1] and names the validation it applied; only hits with a
confidence >= THRESHOLD are emitted. A checksum is used wherever the identifier has one (Aadhaar / VID:
Verhoeff, GSTIN: mod-36, IMEI: Luhn). Identifiers without a checksum need supporting evidence: a tight
structural rule (PAN holder type, CIN, driving licence, vehicle state code), a bundled reference list
(IFSC bank codes, UPI handles) or context words next to the number / elsewhere in the document.

detect(text) -> [Hit]; Hit = (type, value, display, confidence, validation, start, end)
The stored `value` is always the full normalised identifier; `display` is masked for Aadhaar / VID.
"""
from __future__ import annotations

import re
import time
from functools import lru_cache
from importlib import resources
from typing import NamedTuple

THRESHOLD = 0.6
MAX_SCAN = 20_000_000

# type -> (label, sensitive, validation summary). `sensitive` = personal identity / financial identifier
# whose display should be treated with care (masked export, need-to-know).
TYPES: dict[str, tuple[str, bool, str]] = {
    "aadhaar": ("Aadhaar numbers", True, "12 digits, first digit 2-9, Verhoeff checksum; grouping or context"),
    "aadhaar_vid": ("Aadhaar virtual IDs", True, "16 digits, Verhoeff checksum, VID context"),
    "pan": ("PAN (income tax)", True, "AAAAA9999A, valid holder-type letter (4th character)"),
    "gstin": ("GSTIN", False, "state code, embedded PAN, 'Z', mod-36 check character"),
    "tan": ("TAN (tax deduction)", False, "AAAA99999A with TAN / TDS context"),
    "cin": ("Company CIN", False, "L/U, industry code, state, year, company type, 6-digit number"),
    "ifsc": ("IFSC codes", False, "AAAA0XXXXXX, bank code checked against bundled list or context"),
    "upi": ("UPI IDs", True, "name@handle, handle checked against bundled PSP list or context"),
    "bank_account": ("Bank account numbers", True, "9-18 digits with account context or next to an IFSC"),
    "passport": ("Passport numbers", True, "letter + 7 digits with passport context"),
    "voter_id": ("Voter IDs (EPIC)", True, "3 letters + 7 digits with voter / EPIC context"),
    "driving_licence": ("Driving licences", True, "state code, RTO, year of issue, 7 digits"),
    "vehicle": ("Vehicle registrations", False, "state code, RTO number, series, 4 digits (or BH series)"),
    "pincode": ("PIN codes", False, "6 digits, valid postal region, PIN / address context"),
    "imei": ("IMEI numbers", False, "15 digits, Luhn checksum, IMEI context"),
}
SENSITIVE = {t for t, v in TYPES.items() if v[1]} | {"card", "iban"}


class Hit(NamedTuple):
    type: str
    value: str
    display: str
    confidence: float
    validation: str
    start: int
    end: int


# ------------------------------------------------------------------ checksums
_VD = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
       (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
       (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
       (9, 8, 7, 6, 5, 4, 3, 2, 1, 0))
_VP = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
       (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
       (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8))
_VINV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_valid(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VD[c][_VP[i % 8][ord(ch) - 48]]
    return c == 0


def verhoeff_check_digit(body: str) -> str:
    """Check digit to append to `body` (used by tests to build synthetic, checksum-valid numbers)."""
    c = 0
    for i, ch in enumerate(reversed(body)):
        c = _VD[c][_VP[(i + 1) % 8][ord(ch) - 48]]
    return str(_VINV[c])


def luhn_valid(d: str) -> bool:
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


_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(body14: str) -> str:
    """Mod-36 check character of the first 14 GSTIN characters (weights 1,2,1,2,... from the left)."""
    total = 0
    for i, ch in enumerate(body14):
        p = _B36.index(ch) * (2 if i & 1 else 1)
        total += p // 36 + p % 36
    return _B36[(36 - total % 36) % 36]


# ------------------------------------------------------------------ reference data
# Vehicle-registration / driving-licence state codes (incl. superseded ones still found on documents).
STATE_CODES = frozenset("AN AP AR AS BR CG CH DD DL DN GA GJ HP HR JH JK KA KL LA LD MH ML MN MP MZ NL OD OR PB PY "
                        "RJ SK TG TN TR TS UK UA UP WB".split())
_CIN_STATES = STATE_CODES | {"UR"}
_CIN_KINDS = frozenset("PLC PTC FLC FTC GOI SGC NPL GAP GAT ULL ULT OPC".split())
GST_STATES = frozenset([f"{i:02d}" for i in range(1, 39)] + ["97", "99"])
_PAN_HOLDER = "ABCFGHJLPT"            # AOP, BOI, company, firm, government, HUF, juridical, local auth., person, trust
_BAD_PIN2 = frozenset("00 01 02 03 04 05 06 07 08 09 10 29 35 54 55 65 66 86 87 88 89".split())
_MONTHS = frozenset("JAN FEB MAR APR MAY JUN JUL AUG SEP SEPT OCT NOV DEC AM PM".split())
_YEAR_MAX = time.gmtime().tm_year


def _lines(name: str) -> list[str]:
    try:
        ref = resources.files("analyser.data").joinpath("gazetteers").joinpath(name)
        with ref.open("r", encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    except (OSError, ModuleNotFoundError):
        return []


@lru_cache(maxsize=1)
def ifsc_banks() -> dict[str, str]:
    """4-letter IFSC bank code -> bank name (razorpay/ifsc, MIT). Empty if the list is not bundled."""
    out = {}
    for ln in _lines("ifsc_banks.csv")[1:]:
        code, _, name = ln.partition(",")
        out[code] = name.strip('"')
    return out


@lru_cache(maxsize=1)
def upi_handles() -> frozenset:
    return frozenset(x.lower() for x in _lines("upi_handles.txt"))


# ------------------------------------------------------------------ patterns
_PAN_RE = re.compile(r"[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]")
_TAN_RE = re.compile(r"[A-Z]{4}\d{5}[A-Z]")
_EPIC_RE = re.compile(r"[A-Z]{3}\d{7}")
_PASSPORT_RE = re.compile(r"[A-PR-WY][1-9]\d{6}")
_IFSC_RE = re.compile(r"[A-Z]{4}0[A-Z0-9]{6}")
_GSTIN_RE = re.compile(r"\d{2}[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
_CIN_RE = re.compile(r"([LU])(\d{5})([A-Z]{2})(\d{4})([A-Z]{3})(\d{6})")
_DL_RE = re.compile(r"([A-Z]{2})(\d{2})((?:19|20)\d{2})(\d{7})")
_BH_RE = re.compile(r"(\d{2})BH(\d{4})([A-HJ-NP-Z]{1,2})")

_BH_SEP_RE = re.compile(r"(?<![A-Za-z0-9])(\d{2})[ -]?BH[ -]?(\d{4})[ -]?([A-HJ-NP-Z]{1,2})(?![A-Za-z0-9])")
_IMEI_RE = re.compile(r"(?<![\w.,/+-])(\d{2})([ -]?)(\d{6})\2(\d{6})\2(\d)(?![\w/]|[ -]?\d|[.,]\d)")
_ACCT_RE = re.compile(r"(?i)(?<![A-Za-z])(a/c|acc(?:oun)?t|खाता)(\.?\s*(?:(?:no|number|num|nbr)\b|#|संख्या|सं|क्रमांक))?"
                      r"\.?\s{0,3}[:#\-–.]?\s{0,3}(\d{9,18})(?![\w]|[.,]\d)")
_NOT_ACCT = re.compile(r"(?i)(?:order|ref|utr|rrn|txn|trans\w*|invoice|inv|bill|mob\w*|ph\w*|tel|pin|cif|id|no\.? of)"
                       r"[\s.:#-]*(?:no\.?|number)?[\s.:#-]*$")
_NEAR_NUM_RE = re.compile(r"(?<![\w.,/+-])\d{9,18}(?![\w/]|[.,-]\d)")

# One pass finds every upper-case / digit candidate: a contiguous token, a spaced vehicle number or a spaced DL.
_CAND_RE = re.compile(r"(?<![A-Za-z0-9])(?:(?P<t>[A-Z0-9]{8,21})|(?P<v>[A-Z]{2}[ -]?\d{1,2}[ -]?[A-Z]{1,3}[ -]?\d{4})"
                      r"|(?P<d>[A-Z]{2}[- ]?\d{2}[- /]?(?:19|20)\d{2}[- /]?\d{7}))(?![A-Za-z0-9])")
_VEH_FULL = re.compile(r"([A-Z]{2})([ -]?)(\d{1,2})([ -]?)([A-Z]{1,3})([ -]?)(\d{4})")
_DL_FULL = re.compile(r"([A-Z]{2})[- ]?(\d{2})[- /]?((?:19|20)\d{2})[- /]?(\d{7})")
# ... and one pass finds the digit-group candidates (Aadhaar / VID, PIN code).
_NUM_RE = re.compile(r"(?<![\w.,/+-])(?<!\d[ -])(?:(?P<a>[2-9]\d{3}(?P<sep>[ -]?)\d{4}(?P=sep)\d{4}(?:(?P=sep)\d{4})?)"
                     r"(?![\w/]|[ -]?\d|[.,]\d)|(?<!:)(?P<p>[1-9]\d{2} ?\d{3})(?![\w/:]|[ .,-]?\d))")
_UPI_TAIL = re.compile(r"@([A-Za-z][A-Za-z0-9]{1,63})(?![\w@]|[.-]\w)")
_UPI_HEAD = re.compile(r"(?<![\w.@+-])[A-Za-z0-9][A-Za-z0-9._-]{1,254}$")
# Lower-case literals that must be present for the context regex of the same key to match (cheap pre-filter).
_LIT = {
    "aadhaar": ("dha", "uid", "आधार"), "vid": ("vid", "virtual"), "pan": ("pan", "permanent", "income", "tds", "पैन"),
    "tan": ("tan", "deduct", "tds"), "ifsc": ("ifs", "rtgs", "neft", "imps", "branch"),
    "upi": ("upi", "vpa", "bhim", "pay", "phonepe"), "passport": ("passport", "पासपोर्ट"),
    "voter": ("voter", "epic", "elect", "मतदाता", "निर्वाचन"), "dl": ("dl", "d.l", "driving", "licen", "लाइसेंस"),
    "vehicle": ("veh", "regist", "regn", "rc", "car", "bike", "truck", "lorry", "scooter", "tempo", "plate", "gadi",
                "gaadi", "गाड़ी", "वाहन", "challan", "chassis"),
    "pin": ("pin", "postal", "zip", "पिन"), "imei": ("imei",),
}

_C = {
    "aadhaar": re.compile(r"(?i)a+dh+a+r|uidai|\buid\b|आधार"),
    "vid": re.compile(r"(?i)\bvid\b|virtual\s+id"),
    "pan": re.compile(r"(?i)\bpan\b|permanent\s+account|income[\s-]*tax|\btds\b|पैन"),
    "tan": re.compile(r"(?i)\btan\b|tax\s+deduction|deductor|\btds\b"),
    "ifsc": re.compile(r"(?i)ifsc|ifs\s+code|rtgs|neft|imps|branch"),
    "upi": re.compile(r"(?i)\bupi\b|\bvpa\b|\bbhim\b|g(?:oogle\s?)?pay|phonepe|paytm|pay\s+to|collect\s+request"),
    "passport": re.compile(r"(?i)passport|पासपोर्ट"),
    "voter": re.compile(r"(?i)voter|\bepic\b|election|elector|मतदाता|निर्वाचन"),
    "dl": re.compile(r"(?i)\bd\.?l\.?\b|driving|licen[cs]e|लाइसेंस"),
    "vehicle": re.compile(r"(?i)vehicle|\bveh\b|regist|regn|\brc\b|\bcar\b|bike|truck|lorry|scooter|tempo|number\s*plate|"
                          r"gaa?di|गाड़ी|वाहन|challan|chassis"),
    "pin": re.compile(r"(?i)pin\s*code|pincode|\bpin\b|postal|zip|पिन"),
    "imei": re.compile(r"(?i)imei"),
}


class _Scan:
    """One text being scanned: context helpers, claimed spans and the hit list."""

    def __init__(self, text: str):
        self.text = text
        self.hits: list[Hit] = []
        self._doc: dict[str, bool] = {}
        self._low: str | None = None

    @property
    def low(self) -> str:
        if self._low is None:
            self._low = self.text.lower()
        return self._low

    def near(self, key: str, s: int, e: int, before: int = 48, after: int = 0) -> bool:
        rx = _C[key]
        if rx.search(self.text, max(0, s - before), s):
            return True
        return bool(after and rx.search(self.text, e, e + after))

    def doc(self, key: str) -> bool:
        v = self._doc.get(key)
        if v is None:
            low = self.low
            v = self._doc[key] = any(w in low for w in _LIT[key]) and bool(_C[key].search(self.text))
        return v

    def add(self, t, value, display, conf, validation, s, e):
        if conf >= THRESHOLD:
            self.hits.append(Hit(t, value, display, round(conf, 2), validation, s, e))


def _tokens(sc: _Scan) -> None:
    text = sc.text
    banks = ifsc_banks()
    for m in _CAND_RE.finditer(text):
        t = m.group(0)
        if t.isdigit() or t.isalpha():
            continue
        n, s, e = len(t), m.start(), m.end()
        kind = m.lastgroup
        if kind == "d":
            _dl(sc, _DL_FULL.fullmatch(t).groups(), s, e, False)
            continue
        if kind == "v" or 7 <= n <= 11 and t[0].isalpha() and t[-4:].isdigit():
            v = _VEH_FULL.fullmatch(t)
            if v and _vehicle(sc, v, s, e):
                continue
            if kind == "v":
                continue
        if n == 10:
            if _PAN_RE.fullmatch(t):
                near = sc.near("pan", s, e)
                sc.add("pan", t, t, 0.95 if near else 0.8 if sc.doc("pan") else 0.7,
                       "pattern + holder type" + (" + context" if near else ""), s, e)
            elif _TAN_RE.fullmatch(t):
                if sc.near("tan", s, e):
                    sc.add("tan", t, t, 0.85, "pattern + context", s, e)
            elif _EPIC_RE.fullmatch(t):
                if sc.near("voter", s, e, 60):
                    sc.add("voter_id", t, t, 0.85, "pattern + context", s, e)
                elif sc.doc("voter"):
                    sc.add("voter_id", t, t, 0.65, "pattern + document context", s, e)
            elif (b := _BH_RE.fullmatch(t)) and 21 <= int(b.group(1)) <= _YEAR_MAX % 100:
                sc.add("vehicle", t, t, 0.85, "BH-series pattern", s, e)
        elif n == 8:
            if _PASSPORT_RE.fullmatch(t):
                if sc.near("passport", s, e, 60):
                    sc.add("passport", t, t, 0.85, "pattern + context", s, e)
                elif sc.doc("passport"):
                    sc.add("passport", t, t, 0.62, "pattern + document context", s, e)
        elif n == 11:
            if _IFSC_RE.fullmatch(t):
                known = t[:4] in banks
                near = sc.near("ifsc", s, e, 48, 24)
                if known:
                    sc.add("ifsc", t, t, 0.97 if near else 0.9, "pattern + known bank code" +
                           (" + context" if near else ""), s, e)
                elif near and (not banks or t[4:].isdigit()):
                    sc.add("ifsc", t, t, 0.7, "pattern + context", s, e)
        elif n == 15:
            if _GSTIN_RE.fullmatch(t):
                if t[:2] in GST_STATES and gstin_check_char(t[:14]) == t[14]:
                    sc.add("gstin", t, t, 0.98, "state code + mod-36 checksum", s, e)
                    sc.add("pan", t[2:12], t[2:12], 0.95, "embedded in a checksum-valid GSTIN", s + 2, s + 12)
            elif d := _DL_RE.fullmatch(t):
                _dl(sc, d.groups(), s, e, True)
        elif n == 21:
            c = _CIN_RE.fullmatch(t)
            if c and c.group(3) in _CIN_STATES and c.group(5) in _CIN_KINDS and 1850 <= int(c.group(4)) <= _YEAR_MAX:
                sc.add("cin", t, t, 0.96, "structure + state + year + company type", s, e)
        elif n == 9 and (b := _BH_RE.fullmatch(t)) and 21 <= int(b.group(1)) <= _YEAR_MAX % 100:
            sc.add("vehicle", t, t, 0.85, "BH-series pattern", s, e)


def _dl(sc: _Scan, g, s: int, e: int, contiguous: bool) -> None:
    st, rto, year, num = g
    if st not in STATE_CODES or not 1950 <= int(year) <= _YEAR_MAX or num == "0000000":
        return
    near = sc.near("dl", s, e, 60)
    v = st + rto + year + num
    sc.add("driving_licence", v, f"{st}{rto} {year}{num}", 0.95 if near else 0.78,
           "state code + year of issue" + (" + context" if near else ""), s, e)


def _vehicle(sc: _Scan, m, s: int, e: int) -> bool:
    st, s1, rto, s2, series, s3, num = m.groups()
    if st not in STATE_CODES or num == "0000" or int(rto) == 0:
        return False
    seps = s1 + s2 + s3
    near = sc.near("vehicle", s, e, 60, 30)
    if seps and not near and (series in _MONTHS or " " in seps and "-" in seps or not s3 or len(rto) == 1):
        return False        # "UP 12 MAY 2024", mixed separators, "MH 12 AB1234", "AS 1 X 1234": context needed
    v = f"{st}{int(rto):02d}{series}{num}"
    sc.add("vehicle", v, m.group(0), 0.95 if near else 0.8 if not seps else 0.72,
           "state code + registration format" + (" + context" if near else ""), s, e)
    return True


def _bh(sc: _Scan) -> None:
    text = sc.text
    if "BH" in text:
        for m in _BH_SEP_RE.finditer(text):
            if 21 <= int(m.group(1)) <= _YEAR_MAX % 100 and m.group(2) != "0000":
                v = f"{m.group(1)}BH{m.group(2)}{m.group(3)}"
                if not any(h.value == v and h.start == m.start() for h in sc.hits):
                    sc.add("vehicle", v, m.group(0), 0.85, "BH-series pattern", m.start(), m.end())


def _digits(sc: _Scan) -> None:
    text = sc.text
    pins = []
    for m in _NUM_RE.finditer(text):
        s, e = m.start(), m.end()
        if m.lastgroup == "p":
            pins.append(m)
            continue
        sep = m.group("sep")
        d = m.group("a").replace(sep, "") if sep else m.group("a")
        if len(d) == 16:                                    # Aadhaar virtual ID
            if verhoeff_valid(d) and len(set(d)) > 2 and sc.doc("vid") and sc.near("vid", s, e, 60):
                sc.add("aadhaar_vid", d, "XXXX XXXX XXXX " + d[12:], 0.95, "Verhoeff checksum + context", s, e)
            continue
        if len(set(d)) <= 2 or not verhoeff_valid(d):
            continue
        disp = "XXXX XXXX " + d[8:]
        if sc.near("aadhaar", s, e, 64, 24):
            sc.add("aadhaar", d, disp, 0.97, "Verhoeff checksum + context", s, e)
        elif sep:
            sc.add("aadhaar", d, disp, 0.85 if sc.doc("aadhaar") else 0.75,
                   "Verhoeff checksum + 4-4-4 grouping", s, e)
        elif sc.doc("aadhaar"):
            sc.add("aadhaar", d, disp, 0.8, "Verhoeff checksum + document context", s, e)
        # a bare 12-digit run with a valid checksum but no grouping and no context is not reported:
        # one in ten random 12-digit numbers (UPI reference numbers, 91-prefixed mobiles) passes Verhoeff.

    if sc.doc("imei"):
        for m in _IMEI_RE.finditer(text):
            d = m.group(1) + m.group(3) + m.group(4) + m.group(5)
            if len(set(d)) <= 2 or not luhn_valid(d):
                continue
            s, e = m.start(), m.end()
            near = sc.near("imei", s, e, 64)
            sc.add("imei", d, d, 0.95 if near else 0.7, "Luhn checksum + " + ("context" if near else "document context"),
                   s, e)

    spans = sorted((h.start, h.end) for h in sc.hits)

    def taken(s, e):
        return any(a < e and s < b for a, b in spans)

    ifsc = [h for h in sc.hits if h.type == "ifsc"]
    seen = set()
    low = sc.low
    for m in (_ACCT_RE.finditer(text) if "a/c" in low or "acc" in low or "खाता" in low else ()):
        kw, no, d = m.group(1), m.group(2), m.group(3)
        s, e = m.start(3), m.end(3)
        if len(set(d)) <= 1 or taken(s, e):
            continue
        by_ifsc = any(abs(h.start - s) <= 160 for h in ifsc)
        explicit = bool(no) or "/" in kw
        if not by_ifsc and not explicit and (len(d) == 10 and d[0] in "6789" or len(d) == 12 and d[:2] == "91"):
            continue                                        # "account 9876543210" is more often a phone number
        seen.add(s)
        sc.add("bank_account", d, d, 0.92 if by_ifsc else 0.85 if explicit else 0.7,
               "account keyword" + (" + IFSC nearby" if by_ifsc else ""), s, e)
    for h in ifsc:
        ls = text.rfind("\n", max(0, h.start - 120), h.start) + 1 or max(0, h.start - 120)
        le = text.find("\n", h.end, h.end + 120)
        le = h.end + 120 if le < 0 else le
        if any(ls <= x < le for x in seen):
            continue                                        # this IFSC already has its account number
        for m in _NEAR_NUM_RE.finditer(text, ls, le):       # same line / table row as the IFSC only
            d, s, e = m.group(0), m.start(), m.end()
            if s in seen or taken(s, e) or len(set(d)) <= 2 or _NOT_ACCT.search(text, max(0, s - 20), s):
                continue
            if len(d) == 10 and d[0] in "6789" or len(d) == 12 and (d[:2] == "91" or verhoeff_valid(d)):
                continue
            if len(d) == 15 and luhn_valid(d) or len(d) >= 13 and luhn_valid(d) and d[0] in "3456":
                continue                                    # IMEI / payment card shaped
            seen.add(s)
            sc.add("bank_account", d, d, 0.75, "9-18 digits next to a valid IFSC", s, e)


    _pins(sc, pins)


def _pins(sc: _Scan, cands) -> None:
    text = sc.text
    places = None
    claimed = None
    for m in cands:
        d = m.group("p").replace(" ", "")
        if d[:2] in _BAD_PIN2 or d[1:] == "00000":
            continue
        s, e = m.start(), m.end()
        if sc.doc("pin") and sc.near("pin", s, e, 16):
            conf, why = 0.85, "valid postal region + PIN context"
        else:
            pre = _PRE_WORDS.search(text, max(0, s - 44), s)
            if not pre:
                continue
            if places is None:
                from .names import india_places
                places = india_places()
            w = pre.group(1).lower().split()
            if not (w[-1] in places or len(w) > 1 and " ".join(w[-2:]) in places):
                continue
            conf, why = 0.8, "valid postal region + follows an Indian place name"
        if claimed is None:
            claimed = [(h.start, h.end) for h in sc.hits]
        if any(cs <= s < ce for cs, ce in claimed):
            continue
        sc.add("pincode", d, m.group(0), conf, why, s, e)


_PRE_WORDS = re.compile(r"([A-Za-z\u0900-\u097F]+(?:[ ]+[A-Za-z\u0900-\u097F]+)?)[ \t]*[,.:\-–(]{0,2}[ \t]*$")


def _upi(sc: _Scan) -> None:
    text = sc.text
    handles = upi_handles()
    at = text.find("@")
    while at >= 0:
        m = _UPI_TAIL.match(text, at)
        if m:
            handle = m.group(1).lower()
            known = handle in handles
            head = _UPI_HEAD.search(text, max(0, at - 256), at) if known or sc.doc("upi") else None
            if head:
                s, e = head.start(), m.end()
                conf = 0.0
                if known:
                    near = sc.near("upi", s, e, 48)
                    if len(handle) > 3 or near or sc.doc("upi") or handle in ("ybl", "ibl", "axl", "apl", "upi"):
                        conf, why = (0.97, "known PSP handle + context") if near else (0.9, "known PSP handle")
                    # very short handles (@sc, @pz) need UPI context
                elif sc.near("upi", s, e, 40):
                    conf, why = 0.72, "UPI context"
                if conf:
                    sc.add("upi", f"{head.group(0).lower()}@{handle}", text[s:e], conf, why, s, e)
        at = text.find("@", at + 1)


def detect(text: str) -> list[Hit]:
    """All Indian identifiers found in `text` with confidence >= THRESHOLD (document order within a detector)."""
    if not text:
        return []
    sc = _Scan(text[:MAX_SCAN] if len(text) > MAX_SCAN else text)
    _tokens(sc)
    _bh(sc)
    _digits(sc)
    _upi(sc)
    return sc.hits


def mask(etype: str, value: str) -> str:
    """UI-facing form of a stored value (Aadhaar / VID are masked to their last four digits)."""
    if etype == "aadhaar" and len(value) == 12:
        return "XXXX XXXX " + value[-4:]
    if etype == "aadhaar_vid" and len(value) == 16:
        return "XXXX XXXX XXXX " + value[-4:]
    return value
