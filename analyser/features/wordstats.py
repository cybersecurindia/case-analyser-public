"""Term statistics / word cloud for a selection of items.

  POST /api/cases/{c}/wordstats   {search?: SearchRequest | item_ids?: [] | entity_id?: int | tag_id?: int,
                                   ngram?: 1|2|3, top?: 1..500, stopwords?: ['en','hi'], extra_stopwords?: [str],
                                   min_length?: int, include_numbers?: bool}
       -> {terms: [{term, count, items}], items_analysed, items_selected, tokens, distinct, truncated, ...}

Text source: the indexed text of each item (file name excluded) - the same text the search engine sees, i.e. derived
data. Tokens: maximal runs of letters / digits / Indic combining marks (Devanagari and other Indic scripts kept
whole), lower-cased (Latin); URLs and e-mail addresses are skipped; stop-words removed before n-grams are formed (n-grams never span a removed word or a
line break). Counts: `count` = occurrences, `items` = number of items containing the term.
Limits: at most MAX_ITEMS items and MAX_CHARS characters per item are analysed (stated in the response).
"""
from __future__ import annotations

import re
import time
from collections import Counter

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import state_of
from analyser.api.util import chunks, int_list, qmarks

router = APIRouter()

MAX_ITEMS = 20_000
MAX_CHARS = 200_000
MAX_TOTAL_CHARS = 60_000_000

_TOKEN = re.compile(r"[^\W_]+(?:[\u0900-\u0DFF\u200c\u200d][^\W_]*)*|[\u0900-\u0DFF][\u0900-\u0DFF\u200c\u200d\w]*",
                    re.U)
_NOISE = re.compile(r"(?i)\b(?:https?://|www\.)\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")   # URLs, e-mail addresses
_SPLIT = re.compile(r"[\n\r]+|[.!?;:।॥]\s")

STOP_EN = set("""a about above after again against all also am an and any are aren't as at be because been before being
below between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each
few for from further had hadn't has hasn't have haven't having he he'd he'll he's her here here's hers herself him
himself his how how's i i'd i'll i'm i've if in into is isn't it it's its itself let's me more most mustn't my myself
no nor not of off on once only or other ought our ours ourselves out over own same shan't she she'd she'll she's
should shouldn't so some such than that that's the their theirs them themselves then there there's these they
they'd they'll they're they've this those through to too under until up very was wasn't we we'd we'll we're we've
were weren't what what's when when's where where's which while who who's whom why why's will with won't would
wouldn't you you'd you'll you're you've your yours yourself yourselves re fw fwd sent subject cc bcc http https www
com org net mailto please thanks thank regards hi hello dear just get got would could will may might also one two
us s t d ll m ve""".split())

# Common Hindi function words (Devanagari) and frequent romanised (Hinglish) forms.
STOP_HI = set("""अंदर अत अदि अप अपना अपनि अपनी अपने अभि अभी आदि आप इंहिं इंहें इंहों इतयादि इत्यादि इन इनका इन्हीं
इन्हें इन्हों इस इसका इसकि इसकी इसके इसमें इसि इसी इसे उंहिं उंहें उंहों उन उनका उनकि उनकी उनके उनको उन्हीं उन्हें
उन्हों उस उसके उसि उसी उसे एक एवं एस एसे ऐसे ओर और कइ कई कर करता करते करना करने करें कहते कहा का काफि काफ़ी
कि किंहें किंहोंने कितना किन्हें किन्हों किया किर किस किसि किसी किसे की कुछ कुल के को कोइ कोई कोन कोनसा कौन
कौनसा गया घर जब जहाँ जहां जा जिंहें जिंहों जितना जिधर जिन जिन्हें जिन्हों जिस जिसे जीधर जेसा जेसे जैसा जैसे जो तक
तब तरह तिंहें तिंहों तिन तिन्हें तिन्हों तिस तिसे तो था थि थी थे दबारा दवारा दिया दुसरा दुसरे दूसरे दो द्वारा न नहिं
नहीं ना निचे निहायत नीचे ने पर पहले पुरा पूरा पे फिर बनि बनी बहि बही बहुत बाद बाला बिलकुल भि भितर भी भीतर मगर
मानो मे में मैं मुझे मेरा मेरी मेरे यदि यह यहाँ यहां यहि यही या यिह ये रखें रवासा रहा रहे ऱ्वासा लिए लिये लेकिन व
वगेरह वरग वर्ग वह वहाँ वहां वहिं वहीं वाले वुह वे वग़ैरह संग सकता सकते सबसे सभि सभी साथ साबुत साभ सारा से सो
हि ही हुअ हुआ हुइ हुई हुए हे हें है हैं हो होता होति होती होते होना होने हम हमें हमारा हमारी हमारे तुम तुम्हें
तुम्हारा आपका आपकी आपके क्या क्यों कैसे कब अब ठीक हाँ हां जी
hai hain ho tha thi the ka ki ke ko se me mein main mai hum tum aap ye yeh woh wo vo kya kyu kyun nahi nahin na
haan han ji bhi aur par pe toh to tha raha rahe rahi kar karo karna kiya diya liye liya ek koi kuch sab abhi ab
""".split())

STOPLISTS = {"en": STOP_EN, "hi": STOP_HI}


def tokenize(text: str) -> list[list[str]]:
    """Segments (sentence-ish) of lower-cased tokens."""
    out = []
    for seg in _SPLIT.split(_NOISE.sub("\n", text)):
        toks = [t.lower() for t in _TOKEN.findall(seg)]
        if toks:
            out.append(toks)
    return out


def _ok(tok: str, stop: set, min_len: int, numbers: bool) -> bool:
    if tok in stop:
        return False
    if not numbers and tok.isdigit():
        return False
    if len(tok) < min_len and not any("\u0900" <= ch <= "\u0dff" for ch in tok):
        return False
    return True


def compute_texts(texts, ngram: int = 1, top: int = 100, stopwords=("en", "hi"), extra=(), min_len: int = 3,
                  numbers: bool = False) -> dict:
    stop = set()
    for s in stopwords or ():
        stop |= STOPLISTS.get(s, set())
    stop |= {str(x).lower().strip() for x in extra or () if str(x).strip()}
    count: Counter = Counter()
    docs: Counter = Counter()
    tokens = 0
    n_items = 0
    for text in texts:
        n_items += 1
        seen = set()
        for seg in tokenize(text or ""):
            run: list[str] = []
            for tok in seg + [None]:
                if tok is not None:
                    tokens += 1
                if tok is not None and _ok(tok, stop, min_len, numbers):
                    run.append(tok)
                    continue
                for i in range(len(run) - ngram + 1):
                    g = " ".join(run[i:i + ngram])
                    count[g] += 1
                    seen.add(g)
                run = []
        docs.update(seen)
    terms = [{"term": t, "count": c, "items": docs[t]} for t, c in
             sorted(count.items(), key=lambda x: (-x[1], -docs[x[0]], x[0]))[:top]]
    return {"terms": terms, "tokens": tokens, "distinct": len(count), "items_analysed": n_items}


def select_ids(con, body: dict) -> tuple[list[int], str]:
    from analyser.api.search import QueryError, matching_ids
    if body.get("item_ids") is not None:
        return int_list(body["item_ids"]), "selected items"
    if body.get("entity_id") is not None:
        eid = int(body["entity_id"])
        r = con.execute("SELECT type, COALESCE(display, value) FROM entities WHERE id=?", (eid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Entity not found: {eid}")
        return [x[0] for x in con.execute("SELECT item_id FROM entity_hits WHERE entity_id=? ORDER BY item_id",
                                          (eid,))], f"items containing {r[0]} {r[1]}"
    if body.get("tag_id") is not None:
        return [x[0] for x in con.execute("SELECT item_id FROM item_tags WHERE tag_id=? ORDER BY item_id",
                                          (int(body["tag_id"]),))], "tagged items"
    req = body.get("search") if isinstance(body.get("search"), dict) else {}
    try:
        return matching_ids(con, req), "search results" if (req.get("q") or req.get("filters")) else "all items"
    except QueryError as e:
        raise HTTPException(400, str(e))


@router.post("/cases/{c}/wordstats")
def wordstats(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    t0 = time.perf_counter()
    try:
        ngram = int(body.get("ngram") or 1)
        top = max(1, min(500, int(body.get("top") or 100)))
        min_len = max(1, min(20, int(body.get("min_length") or 3)))
    except (TypeError, ValueError):
        raise HTTPException(400, "ngram, top and min_length must be numbers")
    if ngram not in (1, 2, 3):
        raise HTTPException(400, "ngram must be 1, 2 or 3")
    sw = body.get("stopwords", ["en", "hi"])
    if not isinstance(sw, list) or any(s not in STOPLISTS for s in sw):
        raise HTTPException(400, f"stopwords must be a list of {', '.join(STOPLISTS)}")
    extra = body.get("extra_stopwords") or []
    if isinstance(extra, str):
        extra = re.split(r"[\s,]+", extra)
    with state_of(request).ro(c) as case:
        con = case.db
        ids, what = select_ids(con, body)
        sel = len(ids)
        ids = ids[:MAX_ITEMS]
        state = {"chars": 0, "cut_items": 0, "stopped": False}

        def texts():
            for part in chunks(ids, 400):
                for (content,) in con.execute(f"SELECT substr(content, 1, {MAX_CHARS + 1}) FROM fts_items "
                                              f"WHERE rowid IN ({qmarks(len(part))})", part):
                    if state["chars"] >= MAX_TOTAL_CHARS:
                        state["stopped"] = True
                        return
                    content = content or ""
                    if len(content) > MAX_CHARS:
                        state["cut_items"] += 1
                        content = content[:MAX_CHARS]
                    state["chars"] += len(content)
                    yield content
        res = compute_texts(texts(), ngram, top, sw, extra, min_len, bool(body.get("include_numbers")))
    res.update(items_selected=sel, selection=what, ngram=ngram, stopwords=sw,
               truncated={"items": max(0, sel - MAX_ITEMS), "long_items": state["cut_items"],
                          "total_chars_limit": state["stopped"]},
               limits={"max_items": MAX_ITEMS, "max_chars_per_item": MAX_CHARS},
               basis="Indexed text of each item (derived data); file names not included.",
               took_ms=round((time.perf_counter() - t0) * 1000, 1))
    return res
