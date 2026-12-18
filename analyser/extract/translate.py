"""Offline machine translation (Indian languages -> English, optional English -> Hindi).

MACHINE TRANSLATION - NOT A CERTIFIED TRANSLATION. Everything produced here is DERIVED data: a reading aid for the
examiner. The source text stays authoritative; every translation records the model (name, version, SHA-256), the
source language per sentence and the sentence alignment so it can be checked by a qualified translator.

Engine
  CTranslate2 (MIT, Windows/macOS/Linux wheels, CPU int8) + SentencePiece (Apache-2.0) running Argos Translate
  model packages (`.argosmodel` = zip with a CTranslate2 model, a SentencePiece model, metadata and README).
  Nothing is downloaded at runtime unless the examiner installs a model; models are NOT shipped with the code.
  Models live in ``<app>/tools/models/translate/<model id>/`` (env ``ANALYSER_TRANSLATE_MODELS`` overrides).

Licence guard (``CATALOG`` is the allow-list)
  * only packages listed in CATALOG can be installed or loaded, and only when their licence is in ALLOWED_LICENCES;
  * the downloaded package must match the pinned SHA-256 (and, when loading, the per-file hashes recorded at
    install time) - a swapped/modified model is refused;
  * models with non-commercial licences are refused by name as a second line of defence (NLLB-200, M2M-100,
    SeamlessM4T are CC-BY-NC: not allowed in this commercial product) even if someone copies them into the folder.

Romanised Hindi (Hinglish) is transliterated to Devanagari with the rule-based scheme below (plus a small lexicon of
very common words) and then translated by the Hindi model. Quality is noticeably lower than for Devanagari input;
the transliteration is stored with the segment so the examiner can see what the model was given.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import urllib.request
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

DISCLAIMER = "Machine translation — not a certified translation"
DISCLAIMER_LONG = ("Machine translation — not a certified translation. Produced offline by an automatic model as a "
                   "reading aid; it may be wrong or incomplete. The original text is authoritative; have relevant "
                   "passages translated by a qualified translator before relying on them.")

# ------------------------------------------------------------------ allow-list
ALLOWED_LICENCES = {"CC0-1.0", "CC-BY-4.0", "MIT", "Apache-2.0", "MIT OR CC0-1.0"}
DENY_MODEL_PATTERNS = re.compile(r"nllb|m2m[-_]?100|seamless|madlad", re.I)   # non-commercial / not allowed

ARGOS_V1_ATTRIBUTION = (
    "Argos Translate model package by Argos Open Technologies, LLC (https://github.com/argosopentech/argos-translate), "
    "trained with OpenNMT on parallel data compiled by OPUS (https://opus.nlpl.eu/): CCAligned (El-Kishky et al., "
    "EMNLP 2020) and WikiMatrix (Schwenk et al., 2019); dictionary data from Wiktionary via Wiktextract; sentence "
    "tokenizer from Stanza (Apache-2.0, not used by this application).")
ARGOS_V1_NOTE = (
    "The package itself states no licence. Argos Translate and its model tooling (argos-translate, onmt-models, "
    "argospm-index) are published under MIT OR CC0-1.0; the WikiMatrix training data is CC-BY-SA-4.0 and CCAligned "
    "is derived from Common Crawl. Recorded as 'MIT OR CC0-1.0' - confirm with legal review before redistribution.")
OPUS_MT_ATTRIBUTION = (
    "Converted by Argos Translate from an OPUS-MT model: J. Tiedemann and S. Thottingal, \"OPUS-MT - Building open "
    "translation services for the World\", EAMT 2020. The original OPUS-MT model is licensed CC-BY 4.0; this packaged "
    "model is derived from it (https://github.com/Helsinki-NLP/Opus-MT).")

# sha256 = SHA-256 of the .argosmodel file as served at `url` (pinned; a different file is refused)
CATALOG: dict[str, dict] = {
    "argos-hi-en-1.1": {"from": "hi", "to": "en", "name": "Argos Translate Hindi→English", "version": "1.1",
                        "url": "https://argos-net.com/v1/translate-hi_en-1_1.argosmodel",
                        "sha256": "f99eadf297073c0f5a320df5d634ebb73e9ab0b819404edf7bd0a0daf6b1ce43",
                        "size": 102381771, "licence": "MIT OR CC0-1.0", "licence_note": ARGOS_V1_NOTE,
                        "format": "argos", "attribution": ARGOS_V1_ATTRIBUTION},
    "argos-en-hi-1.1": {"from": "en", "to": "hi", "name": "Argos Translate English→Hindi", "version": "1.1",
                        "url": "https://argos-net.com/v1/translate-en_hi-1_1.argosmodel",
                        "sha256": "60470a003a9c7339db8c060ed8eafc7cf999ba90dfa5dceebd8d0a4f75f1d3f0",
                        "size": 106752178, "licence": "MIT OR CC0-1.0", "licence_note": ARGOS_V1_NOTE,
                        "format": "argos", "attribution": ARGOS_V1_ATTRIBUTION},
    "argos-bn-en-1.9": {"from": "bn", "to": "en", "name": "OPUS-MT Bengali→English (Argos package)", "version": "1.9",
                        "url": "https://argos-net.com/v1/translate-bn_en-1_9.argosmodel",
                        "sha256": "1fdc080e676a930bae436b82bf856077191b1497c086d3d3d15cf63a7ad476fe",
                        "size": 70704005, "licence": "CC-BY-4.0", "format": "argos",
                        "attribution": OPUS_MT_ATTRIBUTION},
    "argos-ur-en-1.9": {"from": "ur", "to": "en", "name": "OPUS-MT Urdu→English (Argos package)", "version": "1.9",
                        "url": "https://argos-net.com/v1/translate-ur_en-1_9.argosmodel",
                        "sha256": "0d722bb7c4686a58ad1361202b192294cb939518d6f851741e68b36bb2e56d73",
                        "size": 69679858, "licence": "CC-BY-4.0", "format": "argos",
                        "attribution": OPUS_MT_ATTRIBUTION},
}

LANG_NAMES = {"hi": "Hindi", "hi-Latn": "Hindi (romanised)", "bn": "Bengali", "mr": "Marathi", "gu": "Gujarati",
              "pa": "Punjabi", "ta": "Tamil", "te": "Telugu", "kn": "Kannada", "ml": "Malayalam", "ur": "Urdu",
              "or": "Odia", "en": "English", "ne": "Nepali", "sa": "Sanskrit"}
INDIAN = ("hi", "hi-Latn", "bn", "mr", "gu", "pa", "ta", "te", "kn", "ml", "ur", "or")

MAX_SEGMENT_CHARS = 400
MAX_PIECES = 200            # SentencePiece pieces per model input (longer segments are split further)


class TranslateError(Exception):
    pass


class LicenceRefused(TranslateError):
    pass


# ------------------------------------------------------------------ paths / discovery
def models_dir() -> str:
    env = os.environ.get("ANALYSER_TRANSLATE_MODELS")
    if env:
        return env
    try:
        from analyser.runtime import app_dir
        base = app_dir()
    except Exception:  # noqa: BLE001
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "tools", "models", "translate")


def engine_info() -> Optional[dict]:
    """{'name', 'version', 'sentencepiece'} when CTranslate2 + SentencePiece are importable, else None."""
    try:
        import ctranslate2
        import sentencepiece
        return {"name": "ctranslate2", "version": getattr(ctranslate2, "__version__", "?"),
                "sentencepiece": getattr(sentencepiece, "__version__", "?")}
    except Exception:  # noqa: BLE001
        return None


def _file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _install_record(mid: str) -> Optional[dict]:
    p = os.path.join(models_dir(), mid, "install.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_allowed(mid: str, extra_names: Iterable[str] = ()) -> dict:
    """Licence guard. Returns the catalog entry or raises LicenceRefused."""
    for n in (mid, *extra_names):
        if n and DENY_MODEL_PATTERNS.search(str(n)):
            raise LicenceRefused(f"Model '{n}' is not allowed: NLLB / M2M-100 / Seamless / MADLAD models carry "
                                 f"non-commercial or incompatible licences")
    e = CATALOG.get(mid)
    if e is None:
        raise LicenceRefused(f"Model '{mid}' is not in the allow-list of translation models")
    if e.get("licence") not in ALLOWED_LICENCES:
        raise LicenceRefused(f"Model '{mid}' has licence {e.get('licence')!r}, which is not allowed")
    return e


def model_status(mid: str) -> dict:
    e = CATALOG[mid]
    rec = _install_record(mid)
    d = {"id": mid, "from": e["from"], "to": e["to"], "name": e["name"], "version": e["version"],
         "licence": e["licence"], "licence_note": e.get("licence_note"), "attribution": e["attribution"],
         "url": e["url"], "pinned_sha256": e["sha256"], "size": e.get("size"),
         "installed": bool(rec), "downloadable": bool(e["sha256"])}
    if rec:
        d.update(sha256=rec.get("sha256"), installed_at=rec.get("installed_at"), size=rec.get("size"))
    return d


def installed_models() -> list[dict]:
    return [model_status(m) for m in CATALOG if _install_record(m)]


def model_for(src: str, tgt: str = "en") -> Optional[str]:
    """Installed allow-listed model id for a language pair (romanised Hindi uses the Hindi model)."""
    if src == "hi-Latn":
        src = "hi"
    for mid, e in CATALOG.items():
        if e["from"] == src and e["to"] == tgt and _install_record(mid):
            return mid
    return None


def capabilities() -> dict:
    eng = engine_info()
    models = [model_status(m) for m in CATALOG]
    pairs = sorted({f"{m['from']}>{m['to']}" for m in models if m["installed"]})
    return {"available": bool(eng and pairs), "engine": eng, "models": models, "pairs": pairs,
            "models_dir": models_dir(), "disclaimer": DISCLAIMER, "disclaimer_long": DISCLAIMER_LONG,
            "languages": LANG_NAMES, "allowed_licences": sorted(ALLOWED_LICENCES),
            "hint": None if eng else "Install the optional packages 'ctranslate2' and 'sentencepiece' "
                                     "(requirements-optional.txt) to enable offline translation."}


# ------------------------------------------------------------------ install (download on demand)
_INSTALL_LOCK = threading.Lock()


def _safe_extract(z: zipfile.ZipFile, dest: str) -> list[str]:
    root = os.path.realpath(dest)
    names = []
    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        if name.endswith("/"):
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts) or ":" in parts[0]:
            raise TranslateError(f"Unsafe path in model package: {name!r}")
        out = os.path.realpath(os.path.join(dest, *parts))
        if not out.startswith(root + os.sep):
            raise TranslateError(f"Unsafe path in model package: {name!r}")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with z.open(info) as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        names.append("/".join(parts))
    return names


def install_package(mid: str, package_path: str, actor: str | None = None) -> dict:
    """Install a downloaded/copied .argosmodel after the licence guard and SHA-256 pin check."""
    e = check_allowed(mid)
    sha = _file_sha(package_path)
    if not e.get("sha256"):
        raise LicenceRefused(f"Model '{mid}' has no pinned SHA-256 in this build; it cannot be installed")
    if sha != e["sha256"]:
        raise TranslateError(f"SHA-256 mismatch for {mid}: got {sha}, expected {e['sha256']} - package refused")
    dest = os.path.join(models_dir(), mid)
    tmp = dest + ".tmp"
    with _INSTALL_LOCK:
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        with zipfile.ZipFile(package_path) as z:
            names = _safe_extract(z, tmp)
        # argos packages contain one top-level folder; flatten it
        tops = {n.split("/")[0] for n in names}
        if len(tops) == 1 and not os.path.isfile(os.path.join(tmp, next(iter(tops)))):
            inner = os.path.join(tmp, next(iter(tops)))
            for x in os.listdir(inner):
                shutil.move(os.path.join(inner, x), os.path.join(tmp, x))
            os.rmdir(inner)
        meta = {}
        try:
            with open(os.path.join(tmp, "metadata.json"), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            pass
        check_allowed(mid, [str(meta.get("package_name") or ""), str(meta.get("code") or "")])
        if not os.path.isdir(os.path.join(tmp, "model")) or not _spm_path(tmp):
            shutil.rmtree(tmp, ignore_errors=True)
            raise TranslateError(f"{mid}: package does not contain a CTranslate2 model and a SentencePiece model")
        files = {}
        for base, _dirs, fs in os.walk(tmp):
            for fn in fs:
                p = os.path.join(base, fn)
                files[os.path.relpath(p, tmp).replace(os.sep, "/")] = _file_sha(p)
        with open(os.path.join(tmp, "ATTRIBUTION.txt"), "w", encoding="utf-8") as f:
            f.write(f"{e['name']} {e['version']}\nLicence: {e['licence']}\nSource: {e['url']}\n"
                    f"Package SHA-256: {sha}\n\n{e['attribution']}\n\n{e.get('licence_note') or ''}\n\n{DISCLAIMER_LONG}\n")
        rec = {"id": mid, "sha256": sha, "size": os.path.getsize(package_path), "installed_at": time.time(),
               "installed_by": actor, "licence": e["licence"], "files": files, "metadata": meta,
               "source_url": e["url"]}
        with open(os.path.join(tmp, "install.json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1)
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(tmp, dest)
    _LOADED.pop(mid, None)
    return rec


def download_model(mid: str, progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None, actor: str | None = None) -> dict:
    e = check_allowed(mid)
    if not e.get("sha256"):
        raise LicenceRefused(f"Model '{mid}' has no pinned SHA-256 in this build; it cannot be downloaded")
    os.makedirs(models_dir(), exist_ok=True)
    part = os.path.join(models_dir(), f"{mid}.download")
    req = urllib.request.Request(e["url"], headers={"User-Agent": "CaseAnalyser-model-download"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:   # noqa: S310 - fixed https URL
        total = int(r.headers.get("Content-Length") or e.get("size") or 0)
        done = 0
        while True:
            if cancelled and cancelled():
                raise TranslateError("Download cancelled")
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            done += len(b)
            if progress:
                progress(done, total)
    try:
        return install_package(mid, part, actor)
    finally:
        try:
            os.remove(part)
        except OSError:
            pass


def _spm_path(d: str) -> Optional[str]:
    for n in ("sentencepiece.model", "source.spm", "spm.model"):
        p = os.path.join(d, n)
        if os.path.isfile(p):
            return p
    return None


# ------------------------------------------------------------------ loaded models
@dataclass
class LoadedModel:
    id: str
    entry: dict
    record: dict
    translator: object
    sp: object
    threads: int
    device: str = "cpu"     # cpu | cuda (analyser/core/accel.py)

    def info(self) -> dict:
        e = self.entry
        return {"id": self.id, "name": e["name"], "version": e["version"], "sha256": self.record.get("sha256"),
                "licence": e["licence"], "from": e["from"], "to": e["to"], "device": self.device}


_LOADED: dict[str, LoadedModel] = {}
_LOAD_LOCK = threading.Lock()


def default_threads() -> int:
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def load_model(mid: str, threads: int | None = None, verify: bool = True) -> LoadedModel:
    """Load an installed, allow-listed model (licence guard + file hash verification)."""
    e = check_allowed(mid)
    threads = max(1, int(threads or default_threads()))
    with _LOAD_LOCK:
        lm = _LOADED.get(mid)
        if lm is not None and lm.threads == threads:
            return lm
        rec = _install_record(mid)
        if not rec:
            raise TranslateError(f"Model '{mid}' is not installed")
        d = os.path.join(models_dir(), mid)
        check_allowed(mid, [str((rec.get("metadata") or {}).get("package_name") or "")])
        if e.get("sha256") and rec.get("sha256") != e["sha256"]:
            raise LicenceRefused(f"Installed model '{mid}' does not match the pinned package hash")
        if verify:
            for rel, h in (rec.get("files") or {}).items():
                p = os.path.join(d, *rel.split("/"))
                if not os.path.isfile(p) or _file_sha(p) != h:
                    raise LicenceRefused(f"Installed model '{mid}' was modified ({rel}); reinstall it")
        eng = engine_info()
        if not eng:
            raise TranslateError("CTranslate2 / SentencePiece are not installed")
        import ctranslate2
        import sentencepiece
        from analyser.core import accel   # NVIDIA GPU when present and allowed, else CPU
        dev = accel.device_for("ctranslate2")[0]
        try:
            tr = ctranslate2.Translator(os.path.join(d, "model"), device=dev, compute_type="auto",
                                        inter_threads=1, intra_threads=threads)
        except Exception as ex:  # noqa: BLE001 - GPU driver / memory: fall back to the CPU
            if dev == "cpu":
                raise
            accel.gpu_failed("ctranslate2", ex)
            dev = "cpu"
            tr = ctranslate2.Translator(os.path.join(d, "model"), device="cpu", compute_type="auto",
                                        inter_threads=1, intra_threads=threads)
        sp = sentencepiece.SentencePieceProcessor(model_file=_spm_path(d))
        lm = LoadedModel(mid, e, rec, tr, sp, threads, dev)
        _LOADED[mid] = lm
        return lm


def translate_sentences(lm: LoadedModel, sentences: list[str], beam_size: int = 4) -> list[str]:
    if not sentences:
        return []
    toks = []
    for s in sentences:
        p = lm.sp.encode(s, out_type=str)
        toks.append(p[:MAX_PIECES])
    res = lm.translator.translate_batch(toks, beam_size=beam_size, max_decoding_length=MAX_PIECES + 56,
                                        max_batch_size=16)
    out = []
    for r in res:
        hyp = r.hypotheses[0] if r.hypotheses else []
        out.append(lm.sp.decode(hyp).replace("▁", " ").strip())
    return out


# ------------------------------------------------------------------ segmentation / language per segment
_SENT_END = re.compile(r"(?<=[.!?।॥؟۔])[\"'”’)\]]*\s+|\n\s*")
_SOFT = re.compile(r"(?<=[,;:،])\s+")


def segment(text: str) -> list[tuple[int, int]]:
    """Sentence spans (start, end) over `text` (whitespace trimmed; long sentences split at commas/whitespace)."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for m in _SENT_END.finditer(text):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    out = []
    for s, e in spans:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e <= s:
            continue
        out.extend(_split_long(text, s, e))
    return out


def _split_long(text: str, s: int, e: int) -> list[tuple[int, int]]:
    if e - s <= MAX_SEGMENT_CHARS:
        return [(s, e)]
    out = []
    while e - s > MAX_SEGMENT_CHARS:
        window = text[s:s + MAX_SEGMENT_CHARS]
        cut = max((m.end() for m in _SOFT.finditer(window)), default=0)
        if cut < MAX_SEGMENT_CHARS // 3:
            ws = window.rfind(" ")
            cut = ws + 1 if ws > MAX_SEGMENT_CHARS // 3 else MAX_SEGMENT_CHARS
        end = s + cut
        while end > s and text[end - 1].isspace():
            end -= 1
        out.append((s, end))
        s = s + cut
        while s < e and text[s].isspace():
            s += 1
    if e > s:
        out.append((s, e))
    return out


_SCRIPT_LANG = [("hi", 0x0900, 0x097F), ("bn", 0x0980, 0x09FF), ("pa", 0x0A00, 0x0A7F), ("gu", 0x0A80, 0x0AFF),
                ("or", 0x0B00, 0x0B7F), ("ta", 0x0B80, 0x0BFF), ("te", 0x0C00, 0x0C7F), ("kn", 0x0C80, 0x0CFF),
                ("ml", 0x0D00, 0x0D7F), ("ur", 0x0600, 0x06FF), ("ur", 0x0750, 0x077F)]
_LATIN_WORD = re.compile(r"[A-Za-z]+")


def segment_lang(seg: str, doc_lang: str | None = None) -> Optional[str]:
    """Language of one sentence: script first (Devanagari/Bengali/... ), Latin -> Hinglish lexicon vote or English.
    Short segments fall back to the document language for ambiguous cases."""
    from .lang import _HINGLISH, detect_lang
    counts: dict[str, int] = {}
    latin = 0
    for ch in seg:
        o = ord(ch)
        if o < 0x250:
            if ch.isalpha():
                latin += 1
            continue
        for code, lo, hi in _SCRIPT_LANG:
            if lo <= o <= hi:
                counts[code] = counts.get(code, 0) + 1
                break
    if counts:
        code, n = max(counts.items(), key=lambda kv: kv[1])
        if n >= 0.15 * (n + latin):
            if code == "hi" and (doc_lang == "mr" or re.search(r"(आहे|आणि|नाही|आहेत)", seg)):
                return "mr"
            if code == "hi" and doc_lang == "ne":
                return "ne"
            if code == "ur" and doc_lang in ("ar", "fa"):
                return doc_lang
            return code
    if latin < 2:
        return None
    words = [w.lower() for w in _LATIN_WORD.findall(seg)]
    if not words:
        return None
    hing = sum(1 for w in words if w in _HINGLISH or w in _HINGLISH_EXTRA)
    eng = sum(1 for w in words if w in _EN_COMMON)
    if hing >= max(1, 0.25 * len(words)) and hing >= eng:
        return "hi-Latn"
    if len(seg) >= 40:
        g = detect_lang(seg)
        if g:
            return g
    if doc_lang == "hi-Latn" and hing > 0 and hing >= eng:
        return "hi-Latn"
    return "en" if eng or doc_lang in (None, "en", "hi", "hi-Latn") else doc_lang


# ------------------------------------------------------------------ romanised Hindi -> Devanagari
_HINGLISH_EXTRA = {"mujhe", "tujhe", "usne", "maine", "humne", "tumne", "unko", "usko", "isko", "kab", "kahan", "kidhar",
                   "idhar", "udhar", "jaldi", "pehle", "baad", "kyunki", "lekin", "magar", "agar", "toh", "to", "bhi",
                   "sab", "kuch", "koi", "mat", "nai", "na", "haa", "ha", "hu", "hoon", "ho", "tha", "thi", "the",
                   "gaya", "gayi", "aaya", "aayi", "aana", "jana", "jaana", "milna", "milte", "milo", "chahiye",
                   "bolna", "bola", "boli", "dekho", "dekh", "suno", "sun", "pata", "samajh", "kaam", "ghar", "log",
                   "dost", "bahut", "bohot", "zyada", "kam", "abhi", "aaj", "parso", "raat", "din", "shaam",
                   "paisa", "paise", "rupaye", "rupay", "lakh", "hazaar", "hazar", "ke", "ka", "ki", "ko", "se",
                   "par", "pe", "ne", "wo", "woh", "ye", "yeh", "main", "mai", "apna", "apne", "apni", "mera",
                   "meri", "mere", "tera", "teri", "tere", "uska", "uski", "uske", "hamara", "tumhara", "kaun",
                   "kitna", "kitne", "kyon", "karo", "karte", "karta", "karti", "kiya", "diya", "liya", "dena",
                   "de", "do", "lo", "le", "chal", "chalo", "ruk", "ruko", "bhejo", "bhej", "bheja", "maal",
                   "saamaan", "saman", "pakka", "bilkul", "sirf", "sahi", "galat", "jagah", "baat", "baje", "waqt",
                   "samay", "police", "thana"}
_EN_COMMON = set(("the a an and or but if of to in on at by for with from is are was were be been being have has had do "
                  "does did will would can could should may might must shall i you he she it we they me him her us "
                  "them my your his its our their this that these those what which who whom when where why how "
                  "not no yes ok okay please thanks thank hello hi bye call send sent meeting money bank account "
                  "transfer payment number phone tomorrow today tonight morning evening night time date location "
                  "address office car bike delivery package order cash card password otp sir madam bro done sure "
                  "good bad very all any some more most other such only own same so than too just now then there "
                  "here about after before again also back come go get got make made know see take want need").split())

# frequent romanised words whose spelling is too irregular for the rules
_LEXICON = {
    "hai": "है", "hain": "हैं", "hai.": "है", "kya": "क्या", "nahi": "नहीं", "nahin": "नहीं", "nai": "नहीं",
    "mein": "में", "main": "मैं", "mai": "मैं", "aur": "और", "bhai": "भाई", "kal": "कल", "tum": "तुम",
    "hum": "हम", "yaar": "यार", "kar": "कर", "karna": "करना", "rakhna": "रखना", "baje": "बजे", "subah": "सुबह",
    "abhi": "अभी", "theek": "ठीक", "thik": "ठीक", "accha": "अच्छा", "acha": "अच्छा", "achha": "अच्छा",
    "haan": "हाँ", "haa": "हाँ", "kyun": "क्यों", "kyon": "क्यों", "kaise": "कैसे", "paisa": "पैसा", "paise": "पैसे",
    "bolo": "बोलो", "bata": "बता", "batao": "बताओ", "dena": "देना", "lena": "लेना", "wala": "वाला", "wali": "वाली",
    "ji": "जी", "gaadi": "गाड़ी", "gadi": "गाड़ी", "hoga": "होगा", "raha": "रहा", "rahi": "रही", "rahe": "रहे",
    "mujhe": "मुझे", "tujhe": "तुझे", "maine": "मैंने", "humne": "हमने", "tumne": "तुमने", "usne": "उसने",
    "kab": "कब", "kahan": "कहाँ", "pehle": "पहले", "baad": "बाद", "kyunki": "क्योंकि", "lekin": "लेकिन",
    "agar": "अगर", "toh": "तो", "to": "तो", "bhi": "भी", "sab": "सब", "kuch": "कुछ", "koi": "कोई", "mat": "मत",
    "hu": "हूँ", "hoon": "हूँ", "ho": "हो", "tha": "था", "thi": "थी", "the": "थे", "gaya": "गया", "gayi": "गई",
    "aaya": "आया", "aayi": "आई", "aana": "आना", "jana": "जाना", "jaana": "जाना", "chahiye": "चाहिए",
    "dekho": "देखो", "suno": "सुनो", "pata": "पता", "kaam": "काम", "ghar": "घर", "log": "लोग", "dost": "दोस्त",
    "bahut": "बहुत", "bohot": "बहुत", "zyada": "ज़्यादा", "kam": "कम", "aaj": "आज", "raat": "रात", "din": "दिन",
    "shaam": "शाम", "rupaye": "रुपये", "lakh": "लाख", "hazaar": "हज़ार", "hazar": "हज़ार", "ke": "के", "ka": "का",
    "ki": "की", "ko": "को", "se": "से", "par": "पर", "pe": "पे", "ne": "ने", "wo": "वो", "woh": "वो", "ye": "ये",
    "yeh": "यह", "apna": "अपना", "apne": "अपने", "apni": "अपनी", "mera": "मेरा", "meri": "मेरी", "mere": "मेरे",
    "tera": "तेरा", "teri": "तेरी", "tere": "तेरे", "uska": "उसका", "uski": "उसकी", "uske": "उसके",
    "kaun": "कौन", "kitna": "कितना", "kitne": "कितने", "karo": "करो", "karte": "करते", "karta": "करता",
    "karti": "करती", "kiya": "किया", "diya": "दिया", "liya": "लिया", "de": "दे", "do": "दो", "lo": "लो",
    "le": "ले", "chalo": "चलो", "ruko": "रुको", "bhejo": "भेजो", "bheja": "भेजा", "maal": "माल", "saman": "सामान",
    "saamaan": "सामान", "pakka": "पक्का", "bilkul": "बिल्कुल", "sirf": "सिर्फ़", "sahi": "सही", "galat": "ग़लत",
    "jagah": "जगह", "baat": "बात", "waqt": "वक़्त", "samay": "समय", "police": "पुलिस", "thana": "थाना",
    "parso": "परसों", "milna": "मिलना", "milte": "मिलते", "milo": "मिलो", "samajh": "समझ", "na": "ना",
    "batana": "बताना", "bataya": "बताया", "pura": "पूरा", "poora": "पूरा", "puri": "पूरी", "jao": "जाओ", "jaao": "जाओ",
    "aao": "आओ", "aa": "आ", "hua": "हुआ", "hui": "हुई", "rakho": "रखो", "pahunch": "पहुँच", "pahuncha": "पहुँचा",
    "ready": "तैयार", "kisi": "किसी", "kisiko": "किसी को",
}

_L_CONS = [("chh", "छ"), ("ksh", "क्ष"), ("shr", "श्र"), ("gy", "ज्ञ"), ("kh", "ख"), ("gh", "घ"), ("ch", "च"),
           ("jh", "झ"), ("th", "थ"), ("dh", "ध"), ("ph", "फ"), ("bh", "भ"), ("sh", "श"), ("k", "क"), ("g", "ग"),
           ("c", "क"), ("j", "ज"), ("t", "त"), ("d", "द"), ("n", "न"), ("p", "प"), ("b", "ब"), ("m", "म"),
           ("y", "य"), ("r", "र"), ("l", "ल"), ("v", "व"), ("w", "व"), ("s", "स"), ("h", "ह"), ("f", "फ़"),
           ("z", "ज़"), ("q", "क़"), ("x", "क्स")]
_L_VOW = [("aa", "आ", "ा"), ("ai", "ऐ", "ै"), ("au", "औ", "ौ"), ("ee", "ई", "ी"), ("ii", "ई", "ी"),
          ("oo", "ऊ", "ू"), ("uu", "ऊ", "ू"), ("a", "अ", ""), ("i", "इ", "ि"), ("u", "उ", "ु"), ("e", "ए", "े"),
          ("o", "ओ", "ो")]
_VIR = "्"


def _conjunct(a: str, b: str, at_start: bool, at_end: bool) -> bool:
    """Write consonants a+b as a conjunct (virama) rather than with an implicit schwa between them?
    Romanised Hindi drops the schwa at syllable boundaries (kitna = कितना, tumse = तुमसे), so a virama is
    only used for geminates (pakka), clusters with r/y/v (prakash, kyun), s-clusters (rasta, dost) and clusters
    at the start or end of a word."""
    return a == b or b in ("r", "y", "v", "w") or a in ("s", "sh") or at_start or at_end


def latin_to_deva_word(word: str) -> str:
    """Rule-based romanised Hindi -> Devanagari for one word (lexicon first). 'paisa' -> 'पैसा'."""
    w = word.lower()
    if w in _LEXICON:
        return _LEXICON[w]
    out = []
    i, n = 0, len(w)
    prev_cons = False
    prev_lat = ""
    cons_start = None          # offset where the current consonant run started
    while i < n:
        matched = False
        if not prev_cons:
            cons_start = None
        for lat, dev in _L_CONS:
            if w.startswith(lat, i):
                nxt = i + len(lat)
                # nasal before a consonant -> anusvara
                if lat == "n" and prev_cons is False and out and nxt < n and any(w.startswith(c, nxt) for c, _ in _L_CONS) \
                        and not any(w.startswith(v, nxt) for v, _, _ in _L_VOW):
                    out.append("ं")
                    i = nxt
                    matched = True
                    prev_cons = False
                    break
                if prev_cons and _conjunct(prev_lat, lat, cons_start == 0 or i - len(prev_lat) == 0, nxt >= n):
                    out.append(_VIR)
                if cons_start is None:
                    cons_start = i
                out.append(dev)
                prev_lat = lat
                i = nxt
                prev_cons = True
                matched = True
                break
        if matched:
            continue
        for lat, ind, mat in _L_VOW:
            if w.startswith(lat, i):
                nxt = i + len(lat)
                final = nxt >= n
                if prev_cons:
                    if lat == "i" and final:
                        mat = "ी"
                    if lat == "u" and final:
                        mat = "ू"
                    if lat == "a" and final:
                        mat = "ा"        # word-final -a of romanised Hindi is long (rasta = रास्ता, ladka = लड़का)
                    out.append(mat)
                else:
                    out.append(ind)
                i = nxt
                prev_cons = False
                matched = True
                break
        if not matched:
            out.append(w[i])
            prev_cons = False
            i += 1
    return unicodedata.normalize("NFC", "".join(out))


def transliterate_hinglish(text: str) -> str:
    """Romanised Hindi sentence -> Devanagari (common English words are kept in Latin script)."""
    def rep(m):
        w = m.group(0)
        lw = w.lower()
        if lw in _LEXICON:
            return _LEXICON[lw]
        if lw in _EN_COMMON or (w.isupper() and len(w) > 1):
            return w
        return latin_to_deva_word(w)
    return _LATIN_WORD.sub(rep, text)


# ------------------------------------------------------------------ document translation
@dataclass
class Segment:
    s: int                      # start offset in the source text
    e: int                      # end offset (exclusive)
    lang: Optional[str]         # detected source language of the sentence
    t: str = ""                 # translation ('' when not translated)
    ts: int = 0                 # start offset in the translation text
    te: int = 0
    model: Optional[str] = None
    status: str = "ok"          # ok | copied (already target language) | no_model | empty
    via: Optional[str] = None   # transliterated input given to the model (romanised Hindi)

    def as_dict(self) -> dict:
        d = {"s": self.s, "e": self.e, "lang": self.lang, "t": self.t, "ts": self.ts, "te": self.te,
             "model": self.model, "status": self.status}
        if self.via:
            d["via"] = self.via
        return d


@dataclass
class DocTranslation:
    text: str
    segments: list[Segment]
    source_langs: list[str]
    models: list[dict]
    status: str                 # ok | partial (some segments had no model) | none
    chars: int
    seconds: float
    untranslated_langs: list[str] = field(default_factory=list)


def translate_text(text: str, target: str = "en", doc_lang: str | None = None, source_lang: str | None = None,
                   threads: int | None = None, cancelled: Callable[[], bool] | None = None,
                   batch: int = 16) -> DocTranslation:
    """Translate one document/message sentence by sentence. `source_lang` forces the language of every sentence
    (otherwise detected per sentence). Sentences already in the target language are copied unchanged."""
    t0 = time.perf_counter()
    spans = segment(text)
    segs: list[Segment] = []
    for s, e in spans:
        src = text[s:e]
        lang = source_lang if source_lang and source_lang != "auto" else segment_lang(src, doc_lang)
        segs.append(Segment(s, e, lang))
    models: dict[str, LoadedModel] = {}
    missing: set[str] = set()
    pending: dict[str, list[Segment]] = {}
    for sg in segs:
        base = "hi" if sg.lang == "hi-Latn" else sg.lang
        if sg.lang is None or base == target or (target == "hi" and sg.lang == "hi-Latn"):
            sg.status = "copied" if sg.lang else "empty"
            sg.t = text[sg.s:sg.e]
            continue
        mid = model_for(sg.lang, target)
        if mid is None:
            sg.status = "no_model"
            missing.add(sg.lang)
            continue
        if mid not in models:
            models[mid] = load_model(mid, threads)
        sg.model = mid
        pending.setdefault(mid, []).append(sg)
    for mid, lst in pending.items():
        lm = models[mid]
        for k in range(0, len(lst), batch):
            if cancelled and cancelled():
                raise TranslateError("cancelled")
            part = lst[k:k + batch]
            inputs = []
            for sg in part:
                src = text[sg.s:sg.e]
                if sg.lang == "hi-Latn":
                    sg.via = transliterate_hinglish(src)
                    src = sg.via
                inputs.append(src)
            for sg, out in zip(part, translate_sentences(lm, inputs)):
                sg.t = out
                sg.status = "ok"
    # assemble the translation text, keeping paragraph breaks of the source
    buf: list[str] = []
    pos = 0
    prev_end = 0
    for sg in segs:
        gap = text[prev_end:sg.s]
        sep = "" if not buf else ("\n" * min(2, gap.count("\n")) if "\n" in gap else " ")
        if sg.status == "no_model":
            piece = f"[untranslated: {LANG_NAMES.get(sg.lang or '', sg.lang)}]"
        else:
            piece = sg.t
        buf.append(sep)
        pos += len(sep)
        sg.ts, sg.te = pos, pos + len(piece)
        buf.append(piece)
        pos += len(piece)
        prev_end = sg.e
    langs = sorted({sg.lang for sg in segs if sg.lang})
    translated = [sg for sg in segs if sg.status == "ok"]
    status = "none" if not translated else ("partial" if missing else "ok")
    return DocTranslation("".join(buf), segs, langs, [models[m].info() for m in models], status, len(text),
                          round(time.perf_counter() - t0, 3), sorted(missing))


def needs_translation(lang: str | None, target: str = "en") -> bool:
    if not lang:
        return False
    base = "hi" if lang == "hi-Latn" else lang
    return base != target and (lang in INDIAN or target != "en")
