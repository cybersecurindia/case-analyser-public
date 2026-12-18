"""Google Takeout · My Activity (every product: Search, YouTube, Maps, Chrome, Android, Assistant, Gmail, Play,
Image Search, Discover, Google Pay, Takeout ...) in both export formats:

* ``MyActivity.json`` / ``watch-history.json`` / ``search-history.json`` — array of
  {header, title, titleUrl, subtitles[], description, time (ISO UTC), products[], locationInfos[], details[]}
* ``MyActivity.html`` / ``My Activity.html`` (localised file names) — Material Design Lite 'outer-cell' blocks;
  times are the account's local display time with a zone abbreviation.

Both are streamed (100k+ entries). Searches become ``web.search``, Google Pay money movements
``payment.transaction``, everything else ``activity.event``.
"""
from __future__ import annotations

import html as _html
import re
from urllib.parse import parse_qs, unquote_plus, urlparse

from ._common import art, clip, iter_json, iso, latlng, parse_ts

TEXT_LINES_MAX = 50_000

_SEARCH_VERBS = re.compile(r"^(searched for|searched|search(?:ed)? on|इसके लिए खोजा गया|खोजा गया|खोजा|"
                           r"a recherché|hat gesucht nach|buscaste|pesquisou|cercato)\s*:?\s*", re.I)
_ACTIONS = [
    ("watched", re.compile(r"^(watched|देखा गया|देखा|a regardé|angesehen|viste)", re.I)),
    ("visited", re.compile(r"^(visited|विज़िट किया|विजिट किया|a visité|besucht)", re.I)),
    ("viewed", re.compile(r"^(viewed|looked at|देखी गई|देखा)", re.I)),
    ("used", re.compile(r"^(used|इस्तेमाल किया|उपयोग किया|utilisé|verwendet)", re.I)),
    ("listened", re.compile(r"^(listened to|सुना)", re.I)),
    ("said", re.compile(r"^(said|asked|कहा)", re.I)),
    ("installed", re.compile(r"^(installed|downloaded|इंस्टॉल किया)", re.I)),
    ("directions", re.compile(r"^(directions to|viewed directions|निर्देश)", re.I)),
    ("sent", re.compile(r"^(sent|भेजा)", re.I)),
    ("paid", re.compile(r"^(paid|भुगतान किया)", re.I)),
    ("received", re.compile(r"^(received|प्राप्त)", re.I)),
    ("subscribed", re.compile(r"^(subscribed to)", re.I)),
    ("liked", re.compile(r"^(liked)", re.I)),
    ("commented", re.compile(r"^(commented|replied)", re.I)),
    ("created", re.compile(r"^(created|added|saved)", re.I)),
]
_AMOUNT = re.compile(r"(₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s?([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s?(₹|INR|USD|EUR)")
_COUNTERPARTY = re.compile(r"\b(?:to|from|को|से)\s+(.+?)(?:\s+(?:using|via|with|through)\b|$)", re.I)
_INSTRUMENT = re.compile(r"\b(?:using|via|with|through)\s+(.+)$", re.I)


def _query_of(url: str | None) -> str | None:
    if not url:
        return None
    try:
        qs = parse_qs(urlparse(url).query)
    except ValueError:
        return None
    for k in ("q", "search_query", "query", "keyword", "k", "p"):
        if qs.get(k):
            return qs[k][0]
    return None


def _action(title: str) -> str:
    for name, rx in _ACTIONS:
        if rx.search(title):
            return name
    return "other"


def _coords(urls) -> tuple[float, float] | None:
    for u in urls:
        if not u:
            continue
        m = re.search(r"[?&](?:center|ll|q|query)=(-?\d+\.\d+)(?:,|%2C)(-?\d+\.\d+)", u)
        if m:
            p = latlng(f"{m.group(1)},{m.group(2)}")
            if p:
                return p
        m = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", u)
        if m:
            p = latlng(f"{m.group(1)},{m.group(2)}")
            if p:
                return p
    return None


def build(rec: dict, locator: str):
    """One normalised activity record -> artifact."""
    header = (rec.get("header") or "My Activity").strip()
    title = (rec.get("title") or "").strip()
    url = rec.get("titleUrl")
    ts, basis = parse_ts(rec.get("time"))
    products = [p for p in (rec.get("products") or []) if p]
    product = header if header not in ("My Activity", "") else (products[0] if products else "My Activity")
    subtitles = rec.get("subtitles") or []
    sub_names = [s.get("name") for s in subtitles if isinstance(s, dict) and s.get("name")]
    locs = [x for x in (rec.get("locationInfos") or []) if isinstance(x, dict)]
    details = [d.get("name") for d in (rec.get("details") or []) if isinstance(d, dict) and d.get("name")]
    data = {"source": "My Activity", "header": header, "title": title, "url": url, "products": products,
            "subtitles": sub_names, "channel_url": next((s.get("url") for s in subtitles
                                                          if isinstance(s, dict) and s.get("url")), None),
            "description": rec.get("description"), "details": details,
            "location": [{"name": x.get("name"), "url": x.get("url"), "source": x.get("source")} for x in locs],
            "time_basis": "ISO-8601 UTC (JSON export)" if basis == "utc" else (
                f"display time with {basis}" if basis else None),
            "format": rec.get("_format")}
    p = _coords([x.get("url") for x in locs])
    if p:
        data["lat"], data["lon"] = p
    action = _action(title)
    m = _SEARCH_VERBS.match(title)
    is_search = bool(m) or (action == "other" and _query_of(url) and "search" in (url or "").lower())
    if is_search:
        q = (title[m.end():] if m else "") or _query_of(url) or title
        data.update(query=q.strip(), action="searched", engine=header)
        return art("web.search", ts, f"{header} search: {clip(q, 200)}", data, locator, product)
    data["action"] = action
    pay_ctx = "pay" in (header + " " + " ".join(products)).lower()
    am = _AMOUNT.search(title + " " + (rec.get("description") or "") + " " + " ".join(details))
    if pay_ctx and am:
        cur = am.group(1) or am.group(4)
        amount = (am.group(2) or am.group(3) or "").replace(",", "")
        cp = _COUNTERPARTY.search(title)
        ins = _INSTRUMENT.search(title)
        data.update(amount=amount, currency={"₹": "INR", "Rs": "INR", "Rs.": "INR", "$": "USD", "€": "EUR",
                                             "£": "GBP"}.get(cur, cur),
                    counterparty=(cp.group(1).strip() if cp else None),
                    instrument=(ins.group(1).strip() if ins else None), direction=action)
        return art("payment.transaction", ts, f"Google Pay: {clip(title, 200)}", data, locator, "Google Pay")
    return art("activity.event", ts, f"{header}: {clip(title, 220)}", data, locator, product)


def parse_json_stream(f, limit: int) -> dict:
    arts, lines, n = [], [], 0
    per: dict = {}
    for _k, rec, is_el in iter_json(f):
        if not isinstance(rec, dict):
            continue
        n += 1
        if len(arts) >= limit:
            continue
        rec["_format"] = "json"
        a = build(rec, f"my-activity;entry={n}")
        arts.append(a)
        per[a["data"]["product"]] = per.get(a["data"]["product"], 0) + 1
        if len(lines) < TEXT_LINES_MAX:
            lines.append(f"{iso(a['ts']) or '-'}  {a['title']}")
    return _result(arts, lines, n, per, limit)


def _result(arts, lines, n, per, limit):
    meta = {"takeout_product": "My Activity", "takeout_kind": "my_activity", "activity_entries": n,
            "activity_products": per}
    if n > limit:
        meta["artifacts_capped"] = {"stored": limit, "total": n}
    text = "Google Takeout · My Activity\n" + "\n".join(lines)
    if len(lines) >= TEXT_LINES_MAX:
        text += f"\n… {n - len(lines)} more entries (all stored as artifacts up to the cap)"
    return {"artifacts": arts, "text": text, "meta": meta}


# ------------------------------------------------------------------ HTML
_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<br\s*/?>", re.I)
_HREF = re.compile(r'<a\s[^>]*href="([^"]*)"[^>]*>(.*?)</a>', re.I | re.S)


def _txt(s: str) -> str:
    return " ".join(_html.unescape(_TAG.sub("", s)).replace("\u2003", " ").replace("\xa0", " ").split())


def _cells(block: str):
    """(header, content_html, caption_html) of one outer-cell block."""
    hm = re.search(r'class="[^"]*header-cell[^"]*"[^>]*>(.*?)</div>', block, re.S)
    cells = re.findall(r'class="([^"]*content-cell[^"]*)"[^>]*>(.*?)</div>', block, re.S)
    content = next((c for cls, c in cells if "caption" not in cls and "text-right" not in cls), "")
    caption = next((c for cls, c in cells if "caption" in cls), "")
    return _txt(hm.group(1)) if hm else "", content, caption


def html_record(block: str) -> dict | None:
    header, content, caption = _cells(block)
    if not content and not header:
        return None
    parts = [p for p in _BR.split(content)]
    texts = [_txt(p) for p in parts]
    time_idx = None
    for i in range(len(texts) - 1, -1, -1):
        if texts[i] and parse_ts(texts[i])[0] is not None and re.search(r"\d{1,2}:\d{2}", texts[i]):
            time_idx = i
            break
    rec: dict = {"header": header, "_format": "html"}
    if time_idx is not None:
        rec["time"] = texts[time_idx]
    body = [(parts[i], texts[i]) for i in range(len(parts)) if i != time_idx and texts[i]]
    if body:
        first_html, first_txt = body[0]
        rec["title"] = first_txt
        links = _HREF.findall(first_html)
        if links:
            rec["titleUrl"] = _html.unescape(links[0][0])
        rec["subtitles"] = [{"name": t, "url": (_html.unescape(_HREF.findall(h)[0][0]) if _HREF.findall(h) else None)}
                            for h, t in body[1:]]
    # caption: <b>Products:</b><br>&emsp;Search<br><b>Locations:</b><br>...
    sections: dict = {}
    cur = None
    for piece in _BR.split(caption):
        b = re.search(r"<b>(.*?)</b>", piece, re.S)
        if b:
            cur = _txt(b.group(1)).rstrip(":：").strip()
            rest = piece[b.end():]
            sections.setdefault(cur, [])
            if _txt(rest):
                sections[cur].append(rest)
            continue
        if cur is not None and _txt(piece):
            sections[cur].append(piece)
    keys = list(sections)
    if keys:
        rec["products"] = [_txt(x) for x in sections[keys[0]]]
    for k in keys[1:]:
        vals = sections[k]
        if any("maps" in h or "center=" in h for h in vals) or k.lower().startswith(("location", "स्थान")):
            rec["locationInfos"] = [{"name": _txt(h), "url": (_html.unescape(_HREF.findall(h)[0][0])
                                                               if _HREF.findall(h) else None)} for h in vals]
        elif k.lower().startswith(("detail", "विवरण")):
            rec["details"] = [{"name": _txt(h)} for h in vals]
    return rec


def parse_html_stream(f, limit: int) -> dict:
    arts, lines, n = [], [], 0
    per: dict = {}
    import codecs
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buf = ""
    marker = re.compile(r'<div class="outer-cell')
    eof = False
    while not eof:
        b = f.read(1 << 20)
        if not b:
            eof = True
            buf += dec.decode(b"", final=True)
        else:
            buf += dec.decode(b)
        starts = [m.start() for m in marker.finditer(buf)]
        if not starts:
            if eof:
                break
            buf = buf[-200:]
            continue
        upto = len(starts) if eof else len(starts) - 1
        for i in range(upto):
            s = starts[i]
            e = starts[i + 1] if i + 1 < len(starts) else len(buf)
            rec = html_record(buf[s:e])
            if not rec:
                continue
            n += 1
            if len(arts) >= limit:
                continue
            a = build(rec, f"my-activity-html;entry={n}")
            arts.append(a)
            per[a["data"]["product"]] = per.get(a["data"]["product"], 0) + 1
            if len(lines) < TEXT_LINES_MAX:
                lines.append(f"{iso(a['ts']) or '-'}  {a['title']}")
        buf = buf[starts[upto - 1 if eof else upto]:] if not eof else ""
    return _result(arts, lines, n, per, limit)


def is_activity_record(o) -> bool:
    return isinstance(o, dict) and "header" in o and "time" in o and ("title" in o or "products" in o)


__all__ = ["parse_json_stream", "parse_html_stream", "is_activity_record", "unquote_plus"]
