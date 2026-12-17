"""Lightweight language guess: Unicode script counts + Latin stopword voting."""
from __future__ import annotations

import re
from typing import Optional

_SCRIPTS = [
    ("hi", 0x0900, 0x097F), ("bn", 0x0980, 0x09FF), ("pa", 0x0A00, 0x0A7F), ("gu", 0x0A80, 0x0AFF),
    ("or", 0x0B00, 0x0B7F), ("ta", 0x0B80, 0x0BFF), ("te", 0x0C00, 0x0C7F), ("kn", 0x0C80, 0x0CFF),
    ("ml", 0x0D00, 0x0D7F), ("si", 0x0D80, 0x0DFF), ("th", 0x0E00, 0x0E7F), ("ar", 0x0600, 0x06FF),
    ("ar", 0x0750, 0x077F), ("he", 0x0590, 0x05FF), ("ru", 0x0400, 0x04FF), ("el", 0x0370, 0x03FF),
    ("ja", 0x3040, 0x30FF), ("zh", 0x4E00, 0x9FFF), ("ko", 0xAC00, 0xD7AF), ("am", 0x1200, 0x137F),
    ("ka", 0x10A0, 0x10FF), ("hy", 0x0530, 0x058F), ("my", 0x1000, 0x109F), ("km", 0x1780, 0x17FF),
]

_STOP = {
    "en": "the and of to in is that it for was on are with as be this have from at by not you or",
    "es": "el la de que y en los se del las un por con una para es al lo como más pero sus",
    "fr": "le la les de des et en un une du est que pour qui dans pas au sur avec ce il",
    "de": "der die und in den von zu das mit sich des auf für ist im dem nicht ein eine als auch",
    "it": "il di che la e per un in del una sono non con della le gli si al ma",
    "pt": "de que o a do da em um para é com não uma os no se na por mais as dos",
    "nl": "de het een en van in is dat op te zijn met voor niet aan er ook als",
    "tr": "ve bir bu da de için ile çok ne ama olarak daha gibi en kadar sonra",
    "id": "yang dan di ini itu dengan untuk tidak dari dalam akan pada juga ke ada",
    "sw": "na ya wa kwa ni za katika la kuwa hii",
}
_STOPSETS = {k: set(v.split()) for k, v in _STOP.items()}
_W = re.compile(r"[^\W\d_]+", re.UNICODE)


SCRIPT_SHARE = 0.15      # a non-Latin script owning >= 15% of letters decides the language
MIN_LETTERS = 20
_HINGLISH = {"hai", "kya", "nahi", "nahin", "hain", "mein", "aur", "bhai", "kal", "tum", "hum", "yaar", "kar",
             "karna", "rakhna", "baje", "subah", "abhi", "theek", "thik", "accha", "acha", "haan", "kyun", "kaise",
             "paisa", "paise", "bolo", "bata", "dena", "lena", "wala", "wali", "ji", "gaadi", "hoga", "raha", "rahi"}


def _script_of(o: int) -> Optional[str]:
    for code, lo, hi in _SCRIPTS:
        if lo <= o <= hi:
            return code
    return None


def detect_lang(text: str) -> Optional[str]:
    """Script-first language guess.

    1. Any non-Latin script with >= 15% of the letters wins (Devanagari -> 'hi', Arabic -> 'ar'/'ur'/'fa',
       Cyrillic -> 'ru'/'uk', CJK -> 'zh'/'ja', ...). Combining marks of a script count as its letters.
    2. Latin text: stopword voting, accepted only with clear evidence (>= 4 hits, >= 4% of words and
       1.5x the runner-up); Hinglish is recognised; otherwise 'en' when ASCII-dominant.
    3. Too little text -> None.
    """
    if not text:
        return None
    sample = text[:20000]
    counts: dict[str, int] = {}
    latin = ascii_letters = 0
    for ch in sample:
        o = ord(ch)
        if o < 0x250:
            if ch.isalpha():
                latin += 1
                if o < 128:
                    ascii_letters += 1
            continue
        code = _script_of(o)
        if code:
            counts[code] = counts.get(code, 0) + 1
    letters = latin + sum(counts.values())
    if letters < MIN_LETTERS:
        return None
    if counts:
        code, n = max(counts.items(), key=lambda kv: kv[1])
        if code == "ja" or code == "zh":
            n = counts.get("ja", 0) + counts.get("zh", 0)
        if n >= SCRIPT_SHARE * letters:
            if code in ("zh", "ja"):
                return "ja" if counts.get("ja", 0) > 0.1 * n else "zh"
            if code == "ar":
                if any(c in sample for c in "ےںٹڈڑ"):
                    return "ur"
                if any(c in sample for c in "پچژگ"):
                    return "fa"
            if code == "ru" and any(c in sample for c in "іїєґ"):
                return "uk"
            if code == "hi" and re.search(r"(आहे|आणि|नाही)", sample):
                return "mr"
            return code
    words = [w.lower() for w in _W.findall(sample[:8000]) if ord(w[0]) < 0x250]
    if not words:
        return None
    hing = sum(1 for w in words if w in _HINGLISH)
    scores = sorted(((sum(1 for w in words if w in st), k) for k, st in _STOPSETS.items()), reverse=True)
    (best, lang), (second, lang2) = scores[0], scores[1]
    if hing >= max(4, 0.06 * len(words)) and hing > best:
        return "hi-Latn"
    if best >= 4 and best >= 0.04 * len(words):
        if best >= 1.5 * max(second, 1):
            return lang
        # close call between related non-English languages (es/pt/it): take the leader on strong evidence
        if "en" not in (lang, lang2) and best >= 0.08 * len(words) and best > second:
            return lang
    if ascii_letters >= 0.8 * latin:
        return "en"
    return None
