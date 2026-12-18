"""IOC lists: parsing (CSV / TXT / STIX 2.1 JSON bundles), normalisation and case matching
(docs/validation/threat.md).

Indicator types: ``ipv4``, ``ipv6``, ``domain``, ``url``, ``email``, ``md5``, ``sha1``, ``sha256``.

Normalisation: values are trimmed, "defanged" notation is undone (``hxxp``, ``[.]``, ``(.)``, ``[at]``, ``[:]``),
domains / e-mail addresses / hashes are lower-cased, a trailing dot is dropped from domains, IP addresses are
written in canonical form. TXT import detects the type of each line; CSV needs a ``value`` column (``type`` optional,
detected when missing; ``description`` / ``context`` / ``comment`` kept as context).

STIX 2.1: ``indicator`` objects with ``pattern_type: stix`` whose pattern is a disjunction (``OR``) of equality
comparisons (``=`` or ``IN (...)``) on ``ipv4-addr:value``, ``ipv6-addr:value``, ``domain-name:value``,
``url:value``, ``email-addr:value`` or ``file:hashes.'MD5' / 'SHA-1' / 'SHA-256'``. An ``AND`` of file-hash
comparisons (different hashes of one file) is taken as those hashes. Any other pattern (other operators,
``LIKE`` / ``MATCHES``, other object types, ``AND`` across objects, qualifiers such as ``WITHIN``) is skipped and
counted - never approximated. Cyber-observable objects of the same types in the bundle are imported too.

Matching (``match_case``) - every hit says where it was found:
* hashes -> ``items.md5 / sha1 / sha256`` (zero-byte items never match);
* IPs, domains, URLs, e-mail addresses -> extracted entities (``entities`` / ``entity_hits``; a domain also matches
  its sub-domains and URLs on it), parsed records (``artifacts.data``: URLs, hosts, IPs, addresses in browser
  history, network / connection records, e-mails, chats ...) and the full-text indexes of items and artifacts
  (phrase search, the same engine as Search / watch lists).
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit

TYPES = {"ipv4": "IPv4 address", "ipv6": "IPv6 address", "domain": "Domain", "url": "URL", "email": "E-mail address",
         "md5": "MD5", "sha1": "SHA-1", "sha256": "SHA-256"}
HASH_TYPES = ("md5", "sha1", "sha256")
NET_TYPES = ("ipv4", "ipv6", "domain", "url", "email")
MAX_INDICATORS = 200_000
ART_BUDGET_S = 120.0
FTS_MAX = 5000                   # indicators looked up in the full-text indexes per run
MAX_IDS = 5000                   # item / artifact ids kept per hit

_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)([a-z0-9_-]{1,63}\.)+[a-z][a-z0-9-]{1,62}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@([a-z0-9_-]+\.)+[a-z]{2,63}$")


# ================================================================================================ normalisation
def refang(v: str) -> str:
    s = (v or "").strip().strip("\"'")
    s = re.sub(r"^hxxp", "http", s, flags=re.I)
    s = re.sub(r"^fxp", "ftp", s, flags=re.I)
    s = re.sub(r"\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\)", ".", s, flags=re.I)
    s = re.sub(r"\[@\]|\[at\]|\(at\)", "@", s, flags=re.I)
    s = s.replace("[:]", ":").replace("[://]", "://")
    return s.strip()


def detect(v: str) -> str | None:
    s = refang(v)
    if not s:
        return None
    low = s.lower()
    if re.fullmatch(r"[0-9a-f]{64}", low):
        return "sha256"
    if re.fullmatch(r"[0-9a-f]{40}", low):
        return "sha1"
    if re.fullmatch(r"[0-9a-f]{32}", low):
        return "md5"
    try:
        ip = ipaddress.ip_address(s)
        return "ipv4" if ip.version == 4 else "ipv6"
    except ValueError:
        pass
    if re.match(r"^[a-z][a-z0-9+.-]*://", low):
        return "url"
    if _EMAIL_RE.match(low):
        return "email"
    if _DOMAIN_RE.match(low.rstrip(".")):
        return "domain"
    return None


def normalise(typ: str, v: str) -> str:
    """Normalised match value; raises ValueError when invalid for the type."""
    s = refang(v)
    if not s:
        raise ValueError("empty value")
    if typ in HASH_TYPES:
        s = s.lower()
        if not re.fullmatch(r"[0-9a-f]{%d}" % {"md5": 32, "sha1": 40, "sha256": 64}[typ], s):
            raise ValueError(f"not a valid {TYPES[typ]}")
        return s
    if typ in ("ipv4", "ipv6"):
        try:
            ip = ipaddress.ip_address(s)
        except ValueError:
            raise ValueError("not an IP address")
        if (ip.version == 4) != (typ == "ipv4"):
            raise ValueError(f"not an {TYPES[typ]}")
        return str(ip)
    if typ == "domain":
        s = s.lower().rstrip(".")
        if s.startswith("*."):
            s = s[2:]
        if not _DOMAIN_RE.match(s):
            raise ValueError("not a domain name")
        return s
    if typ == "email":
        s = s.lower()
        if not _EMAIL_RE.match(s):
            raise ValueError("not an e-mail address")
        return s
    if typ == "url":
        if not re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
            s = "http://" + s
        p = urlsplit(s)
        if not p.netloc:
            raise ValueError("not a URL")
        host = (p.hostname or "").lower()
        rest = s[s.find(p.netloc) + len(p.netloc):]
        port = f":{p.port}" if p.port else ""
        out = f"{p.scheme.lower()}://{host}{port}{rest}"
        return out.rstrip("/") if rest in ("", "/") else out
    raise ValueError(f"unknown indicator type {typ!r}")


def url_host(u: str) -> str | None:
    try:
        return (urlsplit(u if "://" in u else "http://" + u).hostname or "").lower() or None
    except ValueError:
        return None


# ================================================================================================ parsing
def parse_text(text: str) -> tuple[list[dict], list[dict]]:
    """One indicator per line (``#`` comments, blank lines ignored; ``value  # comment`` keeps the comment)."""
    out, bad = [], []
    for n, line in enumerate((text or "").lstrip("\ufeff").splitlines(), 1):
        raw = line.strip()
        if not raw or raw.startswith(("#", "//", ";")):
            continue
        ctx = None
        if " #" in raw:
            raw, ctx = (x.strip() for x in raw.split(" #", 1))
        val = raw.split()[0] if raw.split() else raw
        t = detect(val)
        if not t:
            bad.append({"row": n, "value": val[:200], "error": "type not recognised"})
            continue
        out.append({"type": t, "value": val, "context": ctx, "_row": n})
    return out, bad


def parse_csv(text: str) -> tuple[list[dict], list[dict]]:
    text = (text or "").lstrip("\ufeff")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rd = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = {(f or "").strip().lower(): f for f in (rd.fieldnames or [])}
    vcol = next((cols[c] for c in ("value", "indicator", "ioc", "observable") if c in cols), None)
    if vcol is None:
        raise ValueError("CSV needs a header row with a 'value' (or 'indicator') column")
    tcol = next((cols[c] for c in ("type", "kind", "indicator_type") if c in cols), None)
    ccol = next((cols[c] for c in ("context", "description", "comment", "note", "threat") if c in cols), None)
    out, bad = [], []
    for n, row in enumerate(rd, 2):
        v = (row.get(vcol) or "").strip()
        if not v:
            continue
        t = (row.get(tcol) or "").strip().lower() if tcol else ""
        t = {"ip": None, "ip-dst": None, "ip-src": None, "hostname": "domain", "domain-name": "domain",
             "sha-256": "sha256", "sha-1": "sha1", "email-addr": "email", "email-src": "email",
             "ipv4-addr": "ipv4", "ipv6-addr": "ipv6", "uri": "url", "link": "url"}.get(t, t) or detect(v)
        if t not in TYPES:
            bad.append({"row": n, "value": v[:200], "error": f"unknown type {t!r}" if t else "type not recognised"})
            continue
        out.append({"type": t, "value": v, "context": (row.get(ccol) or "").strip()[:500] or None if ccol else None,
                    "_row": n})
    return out, bad


_STIX_OBJ = {"ipv4-addr": "ipv4", "ipv6-addr": "ipv6", "domain-name": "domain", "url": "url", "email-addr": "email"}
_STIX_HASH = {"md5": "md5", "sha-1": "sha1", "sha1": "sha1", "sha-256": "sha256", "sha256": "sha256"}
_CMP = re.compile(r"^\s*([a-z0-9-]+):([A-Za-z0-9_.'\-]+)\s+(=|IN)\s+(.+?)\s*$", re.S)


def _stix_strings(s: str) -> list[str] | None:
    s = s.strip()
    if s.startswith("(") and s.endswith(")"):
        parts = re.findall(r"'((?:[^'\\]|\\.)*)'", s)
        return [p.replace("\\'", "'").replace("\\\\", "\\") for p in parts] or None
    m = re.fullmatch(r"'((?:[^'\\]|\\.)*)'", s)
    return [m.group(1).replace("\\'", "'").replace("\\\\", "\\")] if m else None


def _split_top(s: str, word: str) -> list[str]:
    """Split on a boolean keyword outside quotes."""
    out, cur, q, i = [], [], False, 0
    w = f" {word} "
    while i < len(s):
        c = s[i]
        if c == "'" and (i == 0 or s[i - 1] != "\\"):
            q = not q
        if not q and s[i:i + len(w)].upper() == w:
            out.append("".join(cur))
            cur = []
            i += len(w)
            continue
        cur.append(c)
        i += 1
    out.append("".join(cur))
    return [x.strip() for x in out]


def stix_pattern(p: str) -> list[tuple[str, str]] | None:
    """STIX pattern -> [(type, value)] or None when outside the supported subset."""
    p = (p or "").strip()
    if re.search(r"\b(WITHIN|REPEATS|START|STOP|FOLLOWEDBY)\b", p):
        return None
    out: list[tuple[str, str]] = []
    for obs in _split_top(p, "OR"):
        obs = obs.strip()
        if not (obs.startswith("[") and obs.endswith("]")):
            return None
        inner = obs[1:-1].strip()
        for disj in _split_top(inner, "OR"):
            conj = _split_top(disj, "AND")
            got = []
            for c in conj:
                m = _CMP.match(c)
                if not m:
                    return None
                obj, path, op, rhs = m.groups()
                vals = _stix_strings(rhs)
                if vals is None or (op == "=" and len(vals) != 1):
                    return None
                if obj == "file":
                    hm = re.fullmatch(r"hashes\.'?([A-Za-z0-9-]+)'?", path)
                    t = _STIX_HASH.get(hm.group(1).lower()) if hm else None
                elif obj in _STIX_OBJ and path == "value":
                    t = _STIX_OBJ[obj]
                else:
                    t = None
                if not t:
                    return None
                got.append((obj, t, vals))
            if len(got) > 1 and not all(g[0] == "file" for g in got):
                return None                          # AND across different objects: not a simple indicator
            for _, t, vals in got:
                out += [(t, v) for v in vals]
    return out or None


def parse_stix(text: str) -> tuple[list[dict], list[dict], dict]:
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise ValueError(f"not valid JSON: {e}")
    objs = doc.get("objects") if isinstance(doc, dict) and doc.get("type") == "bundle" else \
        (doc if isinstance(doc, list) else [doc] if isinstance(doc, dict) else [])
    out, bad = [], []
    stats = {"objects": len(objs), "indicators": 0, "observables": 0, "skipped_patterns": 0}
    for o in objs:
        if not isinstance(o, dict):
            continue
        typ = o.get("type")
        if typ == "indicator":
            stats["indicators"] += 1
            if (o.get("pattern_type") or "stix") != "stix":
                stats["skipped_patterns"] += 1
                bad.append({"row": o.get("id"), "value": str(o.get("pattern"))[:200],
                            "error": f"pattern type {o.get('pattern_type')!r} not supported"})
                continue
            pv = stix_pattern(o.get("pattern") or "")
            if not pv:
                stats["skipped_patterns"] += 1
                bad.append({"row": o.get("id"), "value": str(o.get("pattern"))[:200],
                            "error": "pattern outside the supported subset (equality on IP / domain / URL / e-mail "
                                     "/ file hash)"})
                continue
            ctx = " - ".join(x for x in (o.get("name"), o.get("description")) if x)[:500] or None
            labels = [str(x) for x in (o.get("labels") or o.get("indicator_types") or [])][:10]
            for t, v in pv:
                out.append({"type": t, "value": v, "context": ctx, "ref": o.get("id"), "labels": labels,
                            "valid_from": o.get("valid_from"), "valid_until": o.get("valid_until"),
                            "_row": o.get("id")})
        elif typ in _STIX_OBJ and o.get("value"):
            stats["observables"] += 1
            out.append({"type": _STIX_OBJ[typ], "value": o["value"], "context": None, "ref": o.get("id"),
                        "_row": o.get("id")})
        elif typ == "file" and isinstance(o.get("hashes"), dict):
            stats["observables"] += 1
            for k, v in o["hashes"].items():
                t = _STIX_HASH.get(str(k).lower())
                if t:
                    out.append({"type": t, "value": v, "context": o.get("name"), "ref": o.get("id"),
                                "_row": o.get("id")})
    return out, bad, stats


def parse_any(text: str, fmt: str | None = None, filename: str | None = None) -> tuple[list[dict], list[dict], dict]:
    """Auto: JSON -> STIX; header with a value column -> CSV; else one indicator per line."""
    t = (text or "").lstrip("\ufeff")
    f = (fmt or "").lower()
    fn = (filename or "").lower()
    if f == "stix" or (not f and (fn.endswith(".json") or t.lstrip().startswith(("{", "[")))):
        rows, bad, st = parse_stix(t)
        return rows, bad, {"format": "stix", **st}
    first = t.split("\n", 1)[0].lower()
    if f == "csv" or (not f and re.search(r"(^|[,;\t])\s*(value|indicator|ioc|observable)\s*([,;\t]|$)", first)):
        rows, bad = parse_csv(t)
        return rows, bad, {"format": "csv"}
    rows, bad = parse_text(t)
    return rows, bad, {"format": "text"}


# ================================================================================================ matching
_URL_IN = re.compile(r"\b(?:https?|ftp)://[^\s\"'<>\\]+", re.I)
_IP4_IN = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_EMAIL_IN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}")
_HOST_KEYS = ("host", "hostname", "domain", "server", "remote_host", "dest_host", "query", "dns_query", "site")


def _strings(o, depth=0):
    if depth > 4:
        return
    if isinstance(o, str):
        yield None, o
    elif isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, str):
                yield str(k).lower(), v
            elif isinstance(v, (dict, list)):
                yield from _strings(v, depth + 1)
    elif isinstance(o, list):
        for v in o[:200]:
            yield from _strings(v, depth + 1)


def _domain_keys(host: str) -> list[str]:
    """host and its parent domains (a.b.evil.com -> a.b.evil.com, b.evil.com, evil.com)."""
    parts = host.split(".")
    return [".".join(parts[i:]) for i in range(len(parts) - 1)]


class Matcher:
    """Indicator index: observe(type-ish value) -> matching indicator ids."""

    def __init__(self, indicators: list[dict]):
        self.by: dict[tuple[str, str], list[dict]] = {}
        for x in indicators:
            self.by.setdefault((x["type"], x["value"]), []).append(x)
        self.domains = {v for (t, v) in self.by if t == "domain"}
        self.urls = {v for (t, v) in self.by if t == "url"}

    def ip(self, v: str) -> list[dict]:
        try:
            ip = ipaddress.ip_address(v.strip().strip("[]"))
        except ValueError:
            return []
        return self.by.get(("ipv4" if ip.version == 4 else "ipv6", str(ip)), [])

    def domain(self, host: str) -> list[dict]:
        h = (host or "").lower().rstrip(".")
        if not h or not self.domains:
            return []
        out = []
        for k in _domain_keys(h):
            if k in self.domains:
                out += self.by[("domain", k)]
        return out

    def url(self, u: str) -> list[dict]:
        out = []
        if self.urls:
            try:
                n = normalise("url", u)
            except ValueError:
                n = None
            if n:
                for cand in (n, n.rstrip("/")):
                    out += self.by.get(("url", cand), [])
                    if out:
                        break
        h = url_host(u)
        if h:
            out += self.domain(h) + self.ip(h)
        return out

    def email(self, v: str) -> list[dict]:
        e = v.strip().lower()
        out = list(self.by.get(("email", e), []))
        if "@" in e:
            out += self.domain(e.split("@", 1)[1])
        return out

    def text(self, key: str | None, s: str) -> list[tuple[dict, str]]:
        """Scan one string of a parsed record."""
        hits: list[tuple[dict, str]] = []
        if len(s) > 20000:
            s = s[:20000]
        for u in _URL_IN.findall(s):
            hits += [(x, u) for x in self.url(u)]
        for ip in _IP4_IN.findall(s):
            hits += [(x, ip) for x in self.ip(ip)]
        if ":" in s and len(s) <= 45:
            hits += [(x, s) for x in self.ip(s)]
        for e in _EMAIL_IN.findall(s):
            hits += [(x, e) for x in self.email(e)]
        if key in _HOST_KEYS and " " not in s.strip() and "." in s:
            hits += [(x, s) for x in self.domain(s.strip())]
        return hits


def match_case(con, indicators: list[dict], t0: float | None = None, budget_s: float = ART_BUDGET_S,
               cancelled=None) -> tuple[list[dict], dict]:
    """indicators: [{id, list_uid, list_name, type, value, display, context}] -> (hits, stats).

    hit = {indicator: dict, where: 'item hash' | 'entity' | 'artifact' | 'text', matched, item_ids, artifact_ids}.
    """
    from analyser.api.util import qmarks
    t0 = t0 or time.time()
    stats = {"indicators": len(indicators), "artifacts_scanned": 0, "partial": False, "fts_lookups": 0}
    acc: dict[tuple[int, str, str], dict] = {}

    def add(ind, where, matched, iid=None, aid=None):
        k = (ind["id"], where, matched[:300])
        h = acc.get(k)
        if h is None:
            h = acc[k] = {"indicator": ind, "where": where, "matched": matched[:300], "item_ids": set(),
                          "artifact_ids": set()}
        if iid is not None and len(h["item_ids"]) < MAX_IDS:
            h["item_ids"].add(iid)
        if aid is not None and len(h["artifact_ids"]) < MAX_IDS:
            h["artifact_ids"].add(aid)

    # ---- hashes
    for algo in HASH_TYPES:
        inds = [x for x in indicators if x["type"] == algo]
        if not inds:
            continue
        by = {}
        for x in inds:
            by.setdefault(x["value"], []).append(x)
        vals = list(by)
        for k in range(0, len(vals), 500):
            part = vals[k:k + 500]
            for iid, h in con.execute(f"SELECT id, lower({algo}) FROM items WHERE is_dir=0 AND COALESCE(size,-1)<>0 "
                                      f"AND lower({algo}) IN ({qmarks(len(part))})", part):
                for x in by.get(h, []):
                    add(x, "item hash", h, iid=iid)
    net = [x for x in indicators if x["type"] in NET_TYPES]
    if not net:
        return _hits_out(acc), stats
    m = Matcher(net)
    # ---- entities
    try:
        rows = con.execute("SELECT e.id, e.type, e.value FROM entities e WHERE e.type IN ('ip','url','domain','email')"
                           ).fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    ent_hits: dict[int, list[tuple[dict, str]]] = {}
    for eid, et, ev in rows:
        if et == "ip":
            found = m.ip(ev)
        elif et == "url":
            found = m.url(ev)
        elif et == "domain":
            found = m.domain(ev)
        else:
            found = m.email(ev)
        if found:
            ent_hits[eid] = [(x, ev) for x in found]
    for eid, lst in ent_hits.items():
        iids = [r[0] for r in con.execute("SELECT item_id FROM entity_hits WHERE entity_id=? LIMIT ?", (eid, MAX_IDS))]
        for x, ev in lst:
            for iid in iids or [None]:
                add(x, "entity", ev, iid=iid)
    # ---- parsed records
    try:
        cur = con.execute("SELECT id, item_id, data FROM artifacts ORDER BY id")
        for aid, iid, data in cur:
            stats["artifacts_scanned"] += 1
            if stats["artifacts_scanned"] % 2000 == 0:
                if time.time() - t0 > budget_s:
                    stats["partial"] = True
                    break
                if cancelled and cancelled():
                    break
            if not data or not any(c in data for c in (".", ":", "@")):
                continue
            try:
                d = json.loads(data)
            except ValueError:
                continue
            for key, s in _strings(d):
                if len(s) < 3:
                    continue
                for x, matched in m.text(key, s):
                    add(x, "artifact", matched, iid=iid, aid=aid)
    except Exception:  # noqa: BLE001 - no artifacts table
        pass
    # ---- full-text (phrase) lookups: items and artifacts
    from .watchlists import _fts_ids
    for x in net[:FTS_MAX]:
        if cancelled and cancelled():
            break
        if time.time() - t0 > budget_s * 2:
            stats["partial"] = True
            break
        stats["fts_lookups"] += 1
        phrase = x["value"]
        for iid in _fts_ids(con, phrase)[:MAX_IDS]:
            add(x, "text", x["value"], iid=iid)
        for aid, iid in _fts_artifacts(con, phrase):
            add(x, "text", x["value"], iid=iid, aid=aid)
    if len(net) > FTS_MAX:
        stats["fts_skipped"] = len(net) - FTS_MAX
    return _hits_out(acc), stats


def _fts_artifacts(con, phrase: str) -> list[tuple[int, int]]:
    p = phrase.replace('"', " ").strip()
    if not p:
        return []
    try:
        return con.execute("SELECT a.id, a.item_id FROM fts_artifacts f JOIN artifacts a ON a.id = f.rowid "
                           "WHERE fts_artifacts MATCH ? LIMIT ?", (f'"{p}"', MAX_IDS)).fetchall()
    except Exception:  # noqa: BLE001
        return []


def _hits_out(acc: dict) -> list[dict]:
    out = []
    for h in acc.values():
        h["item_ids"] = sorted(i for i in h["item_ids"] if i is not None)
        h["artifact_ids"] = sorted(h["artifact_ids"])
        out.append(h)
    out.sort(key=lambda h: (h["indicator"]["id"], h["where"], h["matched"]))
    return out
