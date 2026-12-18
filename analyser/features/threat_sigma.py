"""Native Sigma evaluator for Windows event logs (docs/validation/threat.md).

A deliberately small, dependency-free implementation of the COMMON SUBSET of the Sigma rule format
(https://sigmahq.io, specification 2.0) that is enough for most single-event Windows detections. pySigma (LGPL)
is not used: it converts rules to backend queries, which this tool does not need.

Supported
---------
* ``logsource``: ``product: windows`` with ``service`` (mapped to event-log channels, ``SERVICE_CHANNELS``) or
  ``category`` (mapped to Sysmon / Security / PowerShell event ids, ``CATEGORY_EVENTS``). A rule without
  product / service / category applies to every event.
* ``detection``: named search identifiers that are a map (AND of fields), a list of maps (OR), or a list of plain
  values (keywords - matched as case-insensitive "contains" against every field value of the event).
* field values: strings with ``*`` / ``?`` wildcards (``\\*`` escapes), numbers, ``null`` (field absent / empty),
  lists (any value; ``|all`` = every value).
* modifiers: ``contains``, ``startswith``, ``endswith``, ``all``, ``re`` (with ``i`` / ``m`` / ``s``), ``cased``,
  ``exists``, ``windash``, ``base64``, ``base64offset``, ``wide`` / ``utf16le`` / ``utf16be`` / ``utf16``,
  ``cidr``, ``gt`` / ``gte`` / ``lt`` / ``lte``, ``fieldref``.
* ``condition``: identifiers, ``and`` / ``or`` / ``not``, parentheses, ``1 of x*``, ``any of x*``, ``all of x*``,
  ``1 of them``, ``all of them``; a list of conditions (any).

Not supported (the rule is reported as unsupported and never evaluated - no silent partial evaluation)
------------------------------------------------------------------------------------------------------
aggregations / correlations (``| count() by ...``, ``near``, correlation rules), ``timeframe``, placeholder
expansion (``|expand``), multi-document rule collections (``action: global``), non-Windows log sources.

Comparisons are case-insensitive unless ``|cased`` or ``|re`` (regular expressions are case-sensitive, as in the
specification). Matching is a deterministic function of (rule text, event fields).
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import xml.etree.ElementTree as ET
from typing import Any, Callable

ENGINE = "case-analyser-sigma-subset/1"

#: logsource.service -> event-log channel(s) (lowercase compare).
SERVICE_CHANNELS: dict[str, tuple[str, ...]] = {
    "security": ("Security",), "system": ("System",), "application": ("Application",),
    "sysmon": ("Microsoft-Windows-Sysmon/Operational",),
    "powershell": ("Microsoft-Windows-PowerShell/Operational", "PowerShellCore/Operational"),
    "powershell-classic": ("Windows PowerShell",),
    "taskscheduler": ("Microsoft-Windows-TaskScheduler/Operational",),
    "windefend": ("Microsoft-Windows-Windows Defender/Operational",),
    "wmi": ("Microsoft-Windows-WMI-Activity/Operational",),
    "dns-server": ("DNS Server",),
    "dns-client": ("Microsoft-Windows-DNS Client Events/Operational",),
    "driver-framework": ("Microsoft-Windows-DriverFrameworks-UserMode/Operational",),
    "firewall-as": ("Microsoft-Windows-Windows Firewall With Advanced Security/Firewall",),
    "bits-client": ("Microsoft-Windows-Bits-Client/Operational",),
    "codeintegrity-operational": ("Microsoft-Windows-CodeIntegrity/Operational",),
    "terminalservices-localsessionmanager": ("Microsoft-Windows-TerminalServices-LocalSessionManager/Operational",),
    "ntlm": ("Microsoft-Windows-NTLM/Operational",),
    "printservice-admin": ("Microsoft-Windows-PrintService/Admin",),
    "printservice-operational": ("Microsoft-Windows-PrintService/Operational",),
    "smbclient-security": ("Microsoft-Windows-SmbClient/Security",),
    "security-mitigations": ("Microsoft-Windows-Security-Mitigations/Kernel Mode",
                             "Microsoft-Windows-Security-Mitigations/User Mode"),
    "applocker": ("Microsoft-Windows-AppLocker/MSI and Script", "Microsoft-Windows-AppLocker/EXE and DLL",
                  "Microsoft-Windows-AppLocker/Packaged app-Deployment",
                  "Microsoft-Windows-AppLocker/Packaged app-Execution"),
    "shell-core": ("Microsoft-Windows-Shell-Core/Operational",),
    "openssh": ("OpenSSH/Operational",),
    "diagnosis-scripted": ("Microsoft-Windows-Diagnosis-Scripted/Operational",),
    "msexchange-management": ("MSExchange Management",),
    "appxdeployment-server": ("Microsoft-Windows-AppXDeploymentServer/Operational",),
    "capi2": ("Microsoft-Windows-CAPI2/Operational",),
    "lsa-server": ("Microsoft-Windows-LSA/Operational",),
    "ldap_debug": ("Microsoft-Windows-LDAP-Client/Debug",),
    "vhdmp": ("Microsoft-Windows-VHDMP-Operational",),
}
SYSMON = "Microsoft-Windows-Sysmon/Operational"
PS_OP = ("Microsoft-Windows-PowerShell/Operational", "PowerShellCore/Operational")
#: logsource.category -> [(channel, event ids, field aliases {sigma field: event field})].
CATEGORY_EVENTS: dict[str, list[tuple[str, frozenset, dict]]] = {
    "process_creation": [(SYSMON, frozenset({1}), {}),
                         ("Security", frozenset({4688}), {"Image": "NewProcessName",
                                                          "ParentImage": "ParentProcessName",
                                                          "LogonId": "SubjectLogonId"})],
    "file_change": [(SYSMON, frozenset({2}), {})],
    "network_connection": [(SYSMON, frozenset({3}), {})],
    "sysmon_status": [(SYSMON, frozenset({4, 16}), {})],
    "process_termination": [(SYSMON, frozenset({5}), {})],
    "driver_load": [(SYSMON, frozenset({6}), {})],
    "image_load": [(SYSMON, frozenset({7}), {})],
    "create_remote_thread": [(SYSMON, frozenset({8}), {})],
    "raw_access_thread": [(SYSMON, frozenset({9}), {})],
    "process_access": [(SYSMON, frozenset({10}), {})],
    "file_event": [(SYSMON, frozenset({11}), {})],
    "registry_add": [(SYSMON, frozenset({12}), {})],
    "registry_delete": [(SYSMON, frozenset({12}), {})],
    "registry_set": [(SYSMON, frozenset({13}), {})],
    "registry_rename": [(SYSMON, frozenset({14}), {})],
    "registry_event": [(SYSMON, frozenset({12, 13, 14}), {})],
    "create_stream_hash": [(SYSMON, frozenset({15}), {})],
    "pipe_created": [(SYSMON, frozenset({17, 18}), {})],
    "wmi_event": [(SYSMON, frozenset({19, 20, 21}), {})],
    "dns_query": [(SYSMON, frozenset({22}), {})],
    "file_delete": [(SYSMON, frozenset({23, 26}), {})],
    "clipboard_capture": [(SYSMON, frozenset({24}), {})],
    "process_tampering": [(SYSMON, frozenset({25}), {})],
    "file_delete_detected": [(SYSMON, frozenset({26}), {})],
    "file_block_executable": [(SYSMON, frozenset({27}), {})],
    "file_block_shredding": [(SYSMON, frozenset({28}), {})],
    "file_executable_detected": [(SYSMON, frozenset({29}), {})],
    "sysmon_error": [(SYSMON, frozenset({255}), {})],
    "ps_script": [(c, frozenset({4104}), {}) for c in PS_OP],
    "ps_module": [(c, frozenset({4103}), {}) for c in PS_OP],
    "ps_classic_start": [("Windows PowerShell", frozenset({400}), {})],
    "ps_classic_provider_start": [("Windows PowerShell", frozenset({600}), {})],
    "ps_classic_script": [("Windows PowerShell", frozenset({800}), {})],
}
LEVELS = ("informational", "low", "medium", "high", "critical")
MAX_SHOWN_FIELDS = 12


class Unsupported(ValueError):
    """The rule uses a Sigma feature outside the supported subset."""


# ================================================================================================ value matching
def _wild_to_re(s: str) -> str:
    """Sigma wildcard string -> regex body (``*`` any, ``?`` one, ``\\`` escapes ``*`` ``?`` ``\\``)."""
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in "*?\\":
            out.append(re.escape(s[i + 1]))
            i += 2
            continue
        out.append(".*" if c == "*" else "." if c == "?" else re.escape(c))
        i += 1
    return "".join(out)


def _windash(v: str) -> list[str]:
    if not v.startswith(("-", "/")) and " -" not in v and " /" not in v:
        return [v]
    out = []
    for d in ("-", "/", "\u2013", "\u2014", "\u2015"):
        out.append(re.sub(r"(^|\s)[-/]", lambda m: m.group(1) + d, v))
    return list(dict.fromkeys(out))


def _encode(v: str, enc: str | None) -> bytes:
    if enc in ("wide", "utf16le"):
        return v.encode("utf-16-le")
    if enc == "utf16be":
        return v.encode("utf-16-be")
    if enc == "utf16":
        return b"\xff\xfe" + v.encode("utf-16-le")
    return v.encode("utf-8")


def _b64offsets(b: bytes) -> list[str]:
    """The three base64 forms of ``b`` at offsets 0/1/2 (the stable middle part, as in the Sigma spec)."""
    out = []
    for i in range(3):
        enc = base64.b64encode(b"\x00" * i + b).decode()
        start = (0, 2, 3)[i]
        end = len(enc) - ((0, 3, 2)[(len(b) + i) % 3])
        out.append(enc[start:end] if end > start else enc[start:])
    return list(dict.fromkeys(x for x in out if x))


class FieldTest:
    """One ``field|modifiers: value(s)`` entry of a selection -> callable(event fields) -> bool."""

    def __init__(self, key: str, value: Any):
        parts = key.split("|")
        self.field = parts[0] or None             # '' = keyword search over all fields
        mods = [m.strip().lower() for m in parts[1:]]
        self.mods = mods
        known = {"contains", "startswith", "endswith", "all", "re", "i", "m", "s", "cased", "exists", "windash",
                 "base64", "base64offset", "wide", "utf16le", "utf16be", "utf16", "cidr", "gt", "gte", "lt", "lte",
                 "fieldref"}
        bad = [m for m in mods if m not in known]
        if bad:
            raise Unsupported(f"modifier not supported: {', '.join(bad)}")
        self.all = "all" in mods
        vals = value if isinstance(value, list) else [value]
        self.kind = "str"
        self.preds: list[Callable[[Any], bool]] = []
        self.null = False
        self.exists: bool | None = None
        if "exists" in mods:
            self.exists = bool(vals[0]) if vals else True
            return
        if "fieldref" in mods:
            self.kind = "fieldref"
            self.refs = [str(v) for v in vals]
            return
        if "cidr" in mods:
            self.kind = "cidr"
            try:
                self.nets = [ipaddress.ip_network(str(v), strict=False) for v in vals]
            except ValueError as e:
                raise Unsupported(f"bad cidr value: {e}")
            return
        cmp = next((m for m in ("gt", "gte", "lt", "lte") if m in mods), None)
        if cmp:
            self.kind = "num"
            try:
                nums = [float(v) for v in vals]
            except (TypeError, ValueError):
                raise Unsupported("numeric modifier with a non-numeric value")
            op = {"gt": lambda a, b: a > b, "gte": lambda a, b: a >= b, "lt": lambda a, b: a < b,
                  "lte": lambda a, b: a <= b}[cmp]
            self.preds = [(lambda x, n=n: op(x, n)) for n in nums]
            return
        if "re" in mods:
            flags = (re.I if "i" in mods else 0) | (re.M if "m" in mods else 0) | (re.S if "s" in mods else 0)
            for v in vals:
                try:
                    rx = re.compile(str(v), flags)
                except re.error as e:
                    raise Unsupported(f"invalid regular expression: {e}")
                self.preds.append(lambda s, rx=rx: rx.search(s) is not None)
            return
        cased = "cased" in mods
        enc = next((m for m in ("wide", "utf16le", "utf16be", "utf16") if m in mods), None)
        for v in vals:
            if v is None:
                self.null = True
                continue
            if isinstance(v, bool):
                v = "true" if v else "false"
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                v = str(v)
            if not isinstance(v, str):
                raise Unsupported(f"unsupported value type {type(v).__name__}")
            variants = _windash(v) if "windash" in mods else [v]
            if "base64offset" in mods:
                variants = [x for w in variants for x in _b64offsets(_encode(w, enc))]
                if not any(m in mods for m in ("contains", "startswith", "endswith")):
                    mods.append("contains")
            elif "base64" in mods:
                variants = [base64.b64encode(_encode(w, enc)).decode() for w in variants]
            for w in variants:
                body = _wild_to_re(w)
                if self.field is None or "contains" in mods:
                    body = ".*" + body + ".*"
                elif "startswith" in mods:
                    body = body + ".*"
                elif "endswith" in mods:
                    body = ".*" + body
                rx = re.compile(r"\A" + body + r"\Z", re.S | (0 if cased else re.I))
                self.preds.append(lambda s, rx=rx: rx.match(s) is not None)

    @staticmethod
    def _get(ev: dict, name: str):
        if name in ev:
            return ev[name]
        low = ev.get("__lower__")
        if low is not None:
            k = low.get(name.lower())
            if k is not None:
                return ev[k]
        return None

    def __call__(self, ev: dict) -> bool:
        if self.field is None:                        # keywords: any value of the event
            vals = [v for k, v in ev.items() if not k.startswith("__") and v not in (None, "")]
            if not self.preds:
                return False
            res = [any(p(str(v)) for v in vals) for p in self.preds]
            return all(res) if self.all else any(res)
        v = self._get(ev, self.field)
        if self.exists is not None:
            return (v not in (None, "")) == self.exists
        if self.kind == "fieldref":
            if v in (None, ""):
                return False
            res = [str(v).lower() == str(self._get(ev, r) or "").lower() for r in self.refs]
            return all(res) if self.all else any(res)
        if v in (None, ""):
            return self.null
        if self.kind == "cidr":
            try:
                ip = ipaddress.ip_address(str(v).strip())
            except ValueError:
                return False
            return any(ip in n for n in self.nets)
        if self.kind == "num":
            try:
                x = float(v)
            except (TypeError, ValueError):
                return False
            res = [p(x) for p in self.preds]
            return all(res) if self.all else any(res)
        s = str(v)
        if not self.preds:
            return False
        res = [p(s) for p in self.preds]
        return all(res) if self.all else any(res)


def _selection(name: str, body: Any) -> tuple[Callable[[dict], bool], list[str]]:
    """Search identifier -> (predicate, referenced field names)."""
    if isinstance(body, dict):
        tests = [FieldTest(str(k), v) for k, v in body.items()]
        return (lambda ev: all(t(ev) for t in tests)), [t.field for t in tests if t.field]
    if isinstance(body, list):
        if body and all(isinstance(x, dict) for x in body):
            subs = [_selection(name, x) for x in body]
            return (lambda ev: any(s[0](ev) for s in subs)), [f for s in subs for f in s[1]]
        if all(not isinstance(x, (dict, list)) for x in body):
            t = FieldTest("", body)
            return t, []
        raise Unsupported(f"search identifier {name!r} mixes maps and values")
    if isinstance(body, (str, int, float)):
        t = FieldTest("", [body])
        return t, []
    raise Unsupported(f"search identifier {name!r} has an unsupported structure")


# ================================================================================================ condition
_TOK = re.compile(r"\s*(\(|\)|\||[A-Za-z0-9_*.\-]+)")


def _tokens(s: str) -> list[str]:
    out, i = [], 0
    s = s.strip()
    while i < len(s):
        m = _TOK.match(s, i)
        if not m:
            raise Unsupported(f"cannot parse condition near {s[i:i + 20]!r}")
        out.append(m.group(1))
        i = m.end()
    return out


def _compile_condition(cond: str, sels: dict[str, Callable]) -> Callable[[dict], bool]:
    if "|" in cond:
        raise Unsupported("aggregation conditions (| count() ...) are not supported")
    toks = _tokens(cond)
    if "|" in toks:
        raise Unsupported("aggregation conditions (| count() ...) are not supported")
    pos = 0

    def peek():
        return toks[pos].lower() if pos < len(toks) else None

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def names(pat: str) -> list[Callable]:
        if pat.lower() == "them":
            fs = [f for n, f in sels.items() if not n.startswith("_")]
        else:
            rx = re.compile(r"\A" + _wild_to_re(pat) + r"\Z")
            fs = [f for n, f in sels.items() if rx.match(n)]
        if not fs:
            raise Unsupported(f"condition references no search identifier: {pat!r}")
        return fs

    def primary():
        t = peek()
        if t is None:
            raise Unsupported("condition ends unexpectedly")
        if t == "(":
            take()
            e = expr()
            if peek() != ")":
                raise Unsupported("unbalanced parentheses in condition")
            take()
            return e
        if t == "not":
            take()
            e = primary()
            return lambda ev: not e(ev)
        if t in ("1", "any", "all") and pos + 1 < len(toks) and toks[pos + 1].lower() == "of":
            q = take().lower()
            take()
            if peek() is None:
                raise Unsupported("'of' without an identifier pattern")
            fs = names(take())
            if q == "all":
                return lambda ev: all(f(ev) for f in fs)
            return lambda ev: any(f(ev) for f in fs)
        if re.fullmatch(r"\d+", t) and pos + 1 < len(toks) and toks[pos + 1].lower() == "of":
            raise Unsupported("'N of' with N > 1 is not supported")
        name = take()
        if name in sels:
            return sels[name]
        raise Unsupported(f"condition references unknown search identifier {name!r}")

    def conj():
        left = primary()
        while peek() == "and":
            take()
            right = primary()
            left = (lambda a, b: lambda ev: a(ev) and b(ev))(left, right)
        return left

    def expr():
        left = conj()
        while peek() == "or":
            take()
            right = conj()
            left = (lambda a, b: lambda ev: a(ev) or b(ev))(left, right)
        return left

    e = expr()
    if pos != len(toks):
        raise Unsupported(f"unexpected token in condition: {toks[pos]!r}")
    return e


# ================================================================================================ rules
class Rule:
    def __init__(self, doc: dict, source: str = ""):
        if not isinstance(doc, dict):
            raise Unsupported("rule is not a YAML mapping")
        self.source = source
        self.title = str(doc.get("title") or "").strip() or "(untitled rule)"
        self.id = str(doc.get("id") or "").strip() or None
        self.status = doc.get("status")
        self.description = str(doc.get("description") or "")[:2000] or None
        lv = str(doc.get("level") or "").lower() or None
        self.level = lv if lv in LEVELS else None
        tags = doc.get("tags") or []
        self.tags = [str(t) for t in tags] if isinstance(tags, list) else [str(tags)]
        self.attack = sorted({t.split(".", 1)[1].upper() for t in self.tags
                              if t.lower().startswith("attack.t") and len(t) > 8})
        self.author = str(doc.get("author") or "")[:300] or None
        self.references = [str(r) for r in (doc.get("references") or [])][:10] \
            if isinstance(doc.get("references"), list) else []
        self.falsepositives = [str(r) for r in (doc.get("falsepositives") or [])][:10] \
            if isinstance(doc.get("falsepositives"), list) else []
        if doc.get("correlation") or doc.get("action"):
            raise Unsupported("correlation rules / rule collections (action) are not supported")
        ls = doc.get("logsource") or {}
        if not isinstance(ls, dict):
            raise Unsupported("logsource is not a mapping")
        self.logsource = {k: str(v).lower() for k, v in ls.items() if k in ("product", "service", "category")}
        self.targets = self._targets()
        det = doc.get("detection")
        if not isinstance(det, dict) or "condition" not in det:
            raise Unsupported("detection with a condition is required")
        if "timeframe" in det:
            raise Unsupported("timeframe (aggregation window) is not supported")
        sels: dict[str, Callable] = {}
        fields: list[str] = []
        for k, v in det.items():
            if k == "condition":
                continue
            f, fl = _selection(str(k), v)
            sels[str(k)] = f
            fields += fl
        self.fields = list(dict.fromkeys(fields))
        cond = det["condition"]
        conds = cond if isinstance(cond, list) else [cond]
        if not conds or not all(isinstance(c, str) for c in conds):
            raise Unsupported("condition must be a string or a list of strings")
        cs = [_compile_condition(c, sels) for c in conds]
        self.condition_text = " | ".join(conds)
        self._match = cs[0] if len(cs) == 1 else (lambda ev: any(c(ev) for c in cs))

    def _targets(self):
        """None = every event; else list of (channel lower, eids or None, aliases)."""
        p, s, c = (self.logsource.get(k) for k in ("product", "service", "category"))
        if p and p != "windows":
            raise Unsupported(f"logsource product {p!r} is not Windows")
        out: list[tuple[str, frozenset | None, dict]] | None = None
        if c:
            if c not in CATEGORY_EVENTS:
                raise Unsupported(f"logsource category {c!r} is not mapped")
            out = [(ch.lower(), eids, al) for ch, eids, al in CATEGORY_EVENTS[c]]
        if s:
            if s not in SERVICE_CHANNELS:
                raise Unsupported(f"logsource service {s!r} is not mapped")
            chans = {ch.lower() for ch in SERVICE_CHANNELS[s]}
            out = [t for t in out if t[0] in chans] if out is not None else [(ch, None, {}) for ch in chans]
            if not out:
                raise Unsupported(f"logsource service {s!r} and category {c!r} do not overlap")
        return out

    def applies(self, channel: str, eid: int | None):
        """Field aliases dict if the rule's log source covers this event, else None."""
        if self.targets is None:
            return {}
        ch = (channel or "").lower()
        for c, eids, al in self.targets:
            if c == ch and (eids is None or eid in eids):
                return al
        return None

    def match(self, ev: dict) -> bool:
        return bool(self._match(ev))

    def summary(self) -> dict:
        return {"title": self.title, "id": self.id, "level": self.level, "status": self.status, "tags": self.tags,
                "attack": self.attack, "logsource": self.logsource, "source": self.source,
                "description": self.description, "author": self.author, "references": self.references,
                "falsepositives": self.falsepositives, "condition": self.condition_text, "fields": self.fields}


def load_rules(files: dict[str, str]) -> tuple[list[Rule], list[dict]]:
    """{file name: YAML text} -> (rules, problems[{file, title, error}]). Deterministic (sorted by file name)."""
    import yaml
    rules, problems = [], []
    for name in sorted(files):
        try:
            docs = [d for d in yaml.safe_load_all(files[name]) if d is not None]
        except yaml.YAMLError as e:
            problems.append({"file": name, "title": None, "error": f"YAML error: {str(e)[:300]}"})
            continue
        if len(docs) != 1:
            problems.append({"file": name, "title": None,
                             "error": "multi-document rule files (rule collections) are not supported"
                             if docs else "empty file"})
            continue
        d = docs[0]
        title = d.get("title") if isinstance(d, dict) else None
        try:
            rules.append(Rule(d, name))
        except Unsupported as e:
            problems.append({"file": name, "title": title, "error": str(e)})
        except Exception as e:  # noqa: BLE001 - malformed rule
            problems.append({"file": name, "title": title, "error": f"{type(e).__name__}: {e}"[:300]})
    return rules, problems


# ================================================================================================ events
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def event_fields(xml: str) -> dict:
    """EVTX record XML -> flat Sigma field dict (EventID, Channel, Provider_Name, Computer, Level, ...,
    every named EventData / UserData field; unnamed EventData values joined as ``Data``)."""
    ev: dict[str, Any] = {}
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return _event_fields_re(xml)
    for el in root:
        tag = _local(el.tag)
        if tag == "System":
            for s in el:
                st = _local(s.tag)
                if st == "Provider":
                    ev["Provider_Name"] = s.get("Name")
                    if s.get("Guid"):
                        ev["Provider_Guid"] = s.get("Guid")
                elif st == "EventID":
                    ev["EventID"] = _int(s.text)
                elif st == "TimeCreated":
                    ev["TimeCreated"] = s.get("SystemTime")
                elif st == "Execution":
                    ev["ProcessID"], ev["ThreadID"] = s.get("ProcessID"), s.get("ThreadID")
                elif st == "Security":
                    if s.get("UserID"):
                        ev["SecurityUserID"] = s.get("UserID")
                elif st in ("Level", "Task", "Opcode", "Keywords", "EventRecordID", "Channel", "Computer",
                            "Version"):
                    ev[st] = (s.text or "").strip()
        elif tag == "EventData":
            unnamed = []
            for d in el:
                n = d.get("Name")
                v = "".join(d.itertext()).strip()
                if n:
                    ev[n] = v
                elif v:
                    unnamed.append(v)
            if unnamed:
                ev["Data"] = "\n".join(unnamed)
        elif tag == "UserData":
            for d in el.iter():
                if len(d) == 0 and d is not el and (d.text or "").strip():
                    ev.setdefault(_local(d.tag), d.text.strip())
    return ev


def _event_fields_re(xml: str) -> dict:
    ev: dict[str, Any] = {}
    m = re.search(r"<EventID[^>]*>(\d+)</EventID>", xml)
    if m:
        ev["EventID"] = int(m.group(1))
    for t in ("Channel", "Computer", "Level", "EventRecordID"):
        m = re.search(rf"<{t}>([^<]*)</{t}>", xml)
        if m:
            ev[t] = m.group(1)
    m = re.search(r'<Provider Name="([^"]*)"', xml)
    if m:
        ev["Provider_Name"] = m.group(1)
    for k, v in re.findall(r'<Data Name="([^"]+)"\s*(?:/>|>(.*?)</Data>)', xml, re.S):
        import html
        ev[k] = html.unescape((v or "").strip())
    return ev


def _int(s):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return s


def prepare(ev: dict, aliases: dict) -> dict:
    """Add Sigma aliases (e.g. Security 4688 NewProcessName -> Image) and a case-insensitive name index."""
    e = dict(ev)
    for sig, src in aliases.items():
        if sig not in e and src in e:
            e[sig] = e[src]
    e["__lower__"] = {k.lower(): k for k in e if not k.startswith("__")}
    return e


def shown_fields(rule: Rule, ev: dict) -> dict:
    """Fields to show with a hit: those the rule references (+ a few identifying ones), bounded."""
    out = {}
    for k in ["EventID", "Channel", "Provider_Name", "Computer", *rule.fields]:
        v = FieldTest._get(ev, k)
        if v not in (None, "") and k not in out:
            out[k] = str(v)[:1000]
        if len(out) >= MAX_SHOWN_FIELDS:
            break
    return out


def files_sha256(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for n in sorted(files):
        h.update(f"{n}\t{hashlib.sha256(files[n].encode('utf-8')).hexdigest()}\n".encode())
    return h.hexdigest()
