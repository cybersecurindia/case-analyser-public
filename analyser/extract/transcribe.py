"""Offline speech-to-text for audio and video items (DERIVED data: "Automatic transcript - verify against the audio").

Engine: faster-whisper (MIT) on CTranslate2 (MIT), CPU int8. Whisper weights (MIT, OpenAI) converted to CTranslate2
format by Systran (MIT) are NOT shipped: they are downloaded on demand (or by the installer) from Hugging Face,
pinned to a repository revision and to the SHA-256 of every file (MODELS below), into the first writable of

    env ANALYSER_MODELS  ->  <app>/tools/models  ->  %LOCALAPPDATA%/CaseAnalyser/models (~/.cache/case-analyser/models)

as ``whisper-<size>/{model.bin, config.json, tokenizer.json, vocabulary.txt}``. A model whose files do not match the
pinned hashes is never used. Every transcript records the model name, revision and the SHA-256 of model.bin.

Audio decoding (no system ffmpeg needed): PyAV (BSD-3; wheels bundle FFmpeg shared libraries - see
docs/validation/transcription.md for the licence note) or, when PyAV is not installed or ``ANALYSER_DECODER=ffmpeg``,
an ``ffmpeg`` executable (env ANALYSER_FFMPEG, ``<app>/tools/ffmpeg/[bin/]ffmpeg(.exe)``, PATH). Everything is decoded
to 16 kHz mono float32 in memory; the native is never modified. AMR-NB/AMR-WB (old phone voice notes), Opus/Ogg
(WhatsApp voice notes), AAC/M4A, MP3, WAV, FLAC, WMA and the audio track of MP4/MOV/3GP/MKV/AVI videos are supported
by both decoders' native FFmpeg decoders.

Languages: automatic detection (default) or forced (e.g. 'hi', 'en'). With automatic detection Whisper decides per
30-second window (``multilingual``) so Hindi/English code-switching in one voice note is handled segment by segment.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import types
import urllib.request
from typing import Callable, Optional

SAMPLE_RATE = 16000
NOTICE = "Automatic transcript — verify against the audio"
DEFAULT_MODEL = "small"
MAX_DURATION = 6 * 3600            # seconds of audio transcribed per item (longer recordings are cut, and say so)
REPETITION_PENALTY = float(os.environ.get("ANALYSER_STT_REPETITION_PENALTY", "1.1"))   # damps Whisper repetition loops
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

AUDIO_EXT = {"opus", "ogg", "oga", "m4a", "aac", "mp3", "wav", "amr", "awb", "3ga", "flac", "wma", "aif", "aiff",
             "caf", "mka", "weba", "ac3", "gsm", "spx"}
VIDEO_EXT = {"mp4", "m4v", "mov", "3gp", "3g2", "mkv", "webm", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "mts",
             "m2ts", "vob", "ogv", "asf"}

# Hugging Face repository revisions and per-file SHA-256 (LFS oid for model.bin; computed for the small files).
# Verified 2026-12-18 against https://huggingface.co/api/models/Systran/faster-whisper-<size>/revision/<rev>.
_TOK = ("tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab")
_VOC = ("vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")
MODELS: dict[str, dict] = {
    "tiny": {"repo": "Systran/faster-whisper-tiny", "revision": "d90ca5fe260221311c53c58e660288d3deb8d356",
             "label": "Tiny (75 MB, fastest, lowest accuracy)", "files": [
                 ("model.bin", 75538270, "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1"),
                 ("config.json", 2249, "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8"), _TOK, _VOC]},
    "base": {"repo": "Systran/faster-whisper-base", "revision": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
             "label": "Base (145 MB, fast)", "files": [
                 ("model.bin", 145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
                 ("config.json", 2309, "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"), _TOK, _VOC]},
    "small": {"repo": "Systran/faster-whisper-small", "revision": "536b0662742c02347bc0e980a01041f333bce120",
              "label": "Small (484 MB, recommended)", "files": [
                  ("model.bin", 483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
                  ("config.json", 2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"), _TOK, _VOC]},
    "medium": {"repo": "Systran/faster-whisper-medium", "revision": "08e178d48790749d25932bbc082711ddcfdfbc4f",
               "label": "Medium (1.5 GB, most accurate, slow on CPU)", "files": [
                   ("model.bin", 1527906378, "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae"),
                   ("config.json", 2257, "3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807"), _TOK, _VOC]},
}
LANGUAGES = {"auto": "Detect automatically", "hi": "Hindi", "en": "English", "ur": "Urdu", "bn": "Bengali",
             "pa": "Punjabi", "mr": "Marathi", "gu": "Gujarati", "ta": "Tamil", "te": "Telugu", "kn": "Kannada",
             "ml": "Malayalam", "ne": "Nepali"}


class TranscribeUnavailable(Exception):
    pass


class Cancelled(Exception):
    pass


def is_media(ext: str | None, mime: str | None, category: str | None) -> Optional[str]:
    """'audio' | 'video' | None for an item."""
    ext, mime = (ext or "").lower(), (mime or "").lower()
    if category == "Video" or mime.startswith("video/") or ext in VIDEO_EXT:
        return "video"
    if category == "Audio" or mime.startswith("audio/") or ext in AUDIO_EXT:
        return "audio"
    return None


# ====================================================================== models
def _app_dir() -> str:
    try:
        from analyser.runtime import app_dir
        return app_dir()
    except Exception:  # noqa: BLE001
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def model_dirs() -> list[str]:
    out = []
    env = os.environ.get("ANALYSER_MODELS")
    if env:
        out.append(env)
    out.append(os.path.join(_app_dir(), "tools", "models"))
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        out.append(os.path.join(os.environ["LOCALAPPDATA"], "CaseAnalyser", "models"))
    else:
        out.append(os.path.join(os.path.expanduser("~"), ".cache", "case-analyser", "models"))
    return out


def _writable(d: str) -> bool:
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, f".w{os.getpid()}")
        with open(probe, "wb"):
            pass
        os.remove(probe)
        return True
    except OSError:
        return False


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(4 << 20), b""):
            h.update(b)
    return h.hexdigest()


_VERIFIED: dict[str, tuple] = {}
_VLOCK = threading.Lock()


def _verify_dir(name: str, d: str, deep: bool = False) -> tuple[bool, str]:
    """(ok, reason). Hashes are checked once per (size, mtime) and remembered in .verified.json next to the model."""
    spec = MODELS[name]
    stamp = []
    for fn, size, _sha in spec["files"]:
        p = os.path.join(d, fn)
        if not os.path.isfile(p):
            return False, f"missing {fn}"
        st = os.stat(p)
        if st.st_size != size:
            return False, f"{fn}: size {st.st_size} != {size}"
        stamp.append((fn, st.st_size, int(st.st_mtime)))
    key = json.dumps(stamp)
    marker = os.path.join(d, ".verified.json")
    with _VLOCK:
        if not deep and _VERIFIED.get(d) == (key,):
            return True, "verified"
        if not deep:
            try:
                with open(marker, encoding="utf-8") as f:
                    if json.load(f).get("stamp") == key:
                        _VERIFIED[d] = (key,)
                        return True, "verified"
            except (OSError, ValueError):
                pass
    for fn, _size, sha in spec["files"]:
        got = _sha256_file(os.path.join(d, fn))
        if got != sha:
            return False, f"{fn}: SHA-256 {got} does not match the pinned {sha}"
    with _VLOCK:
        _VERIFIED[d] = (key,)
    try:
        with open(marker, "w", encoding="utf-8") as f:
            json.dump({"stamp": key, "model": name, "revision": spec["revision"], "verified_at": time.time()}, f)
    except OSError:
        pass
    return True, "verified"


def find_model(name: str) -> Optional[str]:
    """Folder of an installed, hash-verified model, else None."""
    if name not in MODELS:
        return None
    for base in model_dirs():
        d = os.path.join(base, f"whisper-{name}")
        if os.path.isfile(os.path.join(d, "model.bin")):
            ok, _ = _verify_dir(name, d)
            if ok:
                return d
    return None


def model_status() -> list[dict]:
    out = []
    for name, spec in MODELS.items():
        d = find_model(name)
        out.append({"name": name, "label": spec["label"], "installed": bool(d), "path": d,
                    "bytes": sum(f[1] for f in spec["files"]), "repo": spec["repo"], "revision": spec["revision"],
                    "sha256": spec["files"][0][2], "default": name == DEFAULT_MODEL})
    return out


def download_model(name: str, progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None, base_url: str = "https://huggingface.co") -> str:
    """Download (resumable per file) and verify a model; returns its folder. Raises on hash mismatch."""
    if name not in MODELS:
        raise ValueError(f"Unknown model {name!r}; one of {', '.join(MODELS)}")
    have = find_model(name)
    if have:
        return have
    spec = MODELS[name]
    base = next((d for d in model_dirs() if _writable(d)), None)
    if base is None:
        raise TranscribeUnavailable("No writable folder for speech models (set ANALYSER_MODELS)")
    d = os.path.join(base, f"whisper-{name}")
    os.makedirs(d, exist_ok=True)
    total = sum(f[1] for f in spec["files"])
    done = 0
    for fn, size, sha in spec["files"]:
        dst = os.path.join(d, fn)
        if os.path.isfile(dst) and os.path.getsize(dst) == size and _sha256_file(dst) == sha:
            done += size
            continue
        part = dst + ".part"
        url = f"{base_url}/{spec['repo']}/resolve/{spec['revision']}/{fn}"
        pos = os.path.getsize(part) if os.path.isfile(part) else 0
        if pos > size:
            os.remove(part)
            pos = 0
        req = urllib.request.Request(url, headers={"User-Agent": "case-analyser-model-download"})
        if pos:
            req.add_header("Range", f"bytes={pos}-")
        with urllib.request.urlopen(req, timeout=60) as r:
            if pos and r.status != 206:
                pos = 0
            with open(part, "ab" if pos else "wb") as f:
                while True:
                    if cancelled and cancelled():
                        raise Cancelled()
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
                    pos += len(b)
                    if progress:
                        progress(done + pos, total)
        got = _sha256_file(part)
        if got != sha:
            os.remove(part)
            raise ValueError(f"{fn} of whisper-{name}: SHA-256 {got} does not match the pinned {sha}; not used")
        os.replace(part, dst)
        done += size
        if progress:
            progress(done, total)
    ok, why = _verify_dir(name, d, deep=True)
    if not ok:
        raise ValueError(f"whisper-{name}: {why}")
    return d


# ====================================================================== decoding
def _ffmpeg_path() -> Optional[str]:
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    env = os.environ.get("ANALYSER_FFMPEG")
    cands = []
    if env:
        cands.append(os.path.join(env, exe) if os.path.isdir(env) else env)
    app = _app_dir()
    cands += [os.path.join(app, "tools", "ffmpeg", "bin", exe), os.path.join(app, "tools", "ffmpeg", exe)]
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    return next((c for c in cands if c and os.path.isfile(c)), None)


def _have_pyav() -> bool:
    try:
        import av  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def decoder_name() -> Optional[str]:
    pref = (os.environ.get("ANALYSER_DECODER") or "").lower()
    ff = _ffmpeg_path()
    if pref == "ffmpeg" and ff:
        return "ffmpeg"
    if _have_pyav():
        return "pyav"
    return "ffmpeg" if ff else None


def decode_audio(path: str, max_seconds: float = MAX_DURATION) -> tuple["object", dict]:
    """16 kHz mono float32 numpy array + info {decoder, duration, codec, truncated}. Raises ValueError if the file
    has no decodable audio stream."""
    import numpy as np
    dec = decoder_name()
    if dec is None:
        raise TranscribeUnavailable("No audio decoder: install PyAV (pip install av) or put ffmpeg in tools/ffmpeg")
    if dec == "ffmpeg":
        cmd = [_ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-map", "0:a:0",
               "-t", str(int(max_seconds)), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
        r = subprocess.run(cmd, capture_output=True, timeout=max(120, max_seconds / 5), creationflags=_NO_WINDOW)
        if r.returncode != 0 and not r.stdout:
            raise ValueError((r.stderr or b"").decode("utf-8", "replace").strip()[-300:] or "ffmpeg failed")
        a = np.frombuffer(r.stdout, dtype=np.float32).copy()
        if not a.size:
            raise ValueError("no audio stream")
        return a, {"decoder": "ffmpeg", "duration": a.size / SAMPLE_RATE, "codec": None,
                   "truncated": a.size >= int(max_seconds * SAMPLE_RATE) - SAMPLE_RATE}
    import av
    chunks, n, codec, truncated = [], 0, None, False
    limit = int(max_seconds * SAMPLE_RATE)
    with av.open(path, mode="r") as c:
        streams = [s for s in c.streams if s.type == "audio"]
        if not streams:
            raise ValueError("no audio stream")
        st = streams[0]
        st.codec_context.thread_type = "AUTO"
        codec = st.codec_context.name
        rs = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)

        def take(frames):
            nonlocal n
            for fr in frames:
                arr = fr.to_ndarray().reshape(-1)
                chunks.append(arr)
                n += arr.size
        try:
            for packet in c.demux(st):
                try:
                    for frame in packet.decode():
                        take(rs.resample(frame))
                except av.error.InvalidDataError:
                    continue           # damaged packet: skip (the gap is preserved by later timestamps)
                if n >= limit:
                    truncated = True
                    break
            if not truncated:
                take(rs.resample(None))
        except av.error.FFmpegError as e:
            if not chunks:
                raise ValueError(f"cannot decode audio: {e}")
    a = np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, dtype=np.float32)
    if not a.size:
        raise ValueError("audio stream decoded to no samples")
    a = a[:limit]
    return a, {"decoder": f"pyav {av.__version__}", "duration": a.size / SAMPLE_RATE, "codec": codec,
               "truncated": truncated}


# ====================================================================== engine
def _import_fw():
    """faster_whisper imports PyAV at module level only for its own decode_audio (never used here: audio is passed
    as an array). Without PyAV a placeholder module lets it import, so an ffmpeg-only installation works."""
    if "av" not in sys.modules and not _have_pyav():
        sys.modules["av"] = types.ModuleType("av")
    import faster_whisper
    return faster_whisper


def engine_info() -> Optional[dict]:
    try:
        from importlib import metadata
        import importlib.util
        if not importlib.util.find_spec("faster_whisper") or not importlib.util.find_spec("ctranslate2"):
            return None
        return {"name": "faster-whisper", "version": metadata.version("faster-whisper"),
                "ctranslate2": metadata.version("ctranslate2")}
    except Exception:  # noqa: BLE001
        return None


def capabilities() -> dict:
    eng = engine_info()
    models = model_status()
    dec = decoder_name()
    hint = None
    if not eng:
        hint = "Speech-to-text engine not installed: pip install faster-whisper"
    elif not dec:
        hint = "No audio decoder: pip install av (PyAV) or place ffmpeg in tools/ffmpeg"
    elif not any(m["installed"] for m in models):
        hint = f"No speech model downloaded yet: download '{DEFAULT_MODEL}' (about 484 MB) once; it is then used offline."
    return {"available": bool(eng and dec and any(m["installed"] for m in models)), "engine": eng, "decoder": dec,
            "models": models, "default_model": DEFAULT_MODEL, "languages": LANGUAGES, "notice": NOTICE,
            "hint": hint, "cpu_count": os.cpu_count() or 1, "default_threads": default_threads()}


def default_threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


_MODEL_CACHE: dict = {}
_MODEL_LOCK = threading.Lock()
_DEVICE: dict = {"device": "cpu", "compute_type": "int8"}   # of the loaded model (analyser/core/accel.py)


def load_model(name: str, threads: int):
    d = find_model(name)
    if not d:
        raise TranscribeUnavailable(f"Speech model '{name}' is not downloaded (or failed verification)")
    key = (d, threads)
    with _MODEL_LOCK:
        m = _MODEL_CACHE.get(key)
        if m is None:
            fw = _import_fw()
            from analyser.core import accel   # NVIDIA GPU (float16) when present and allowed, else CPU int8
            dev, ct = accel.device_for("ctranslate2")
            try:
                m = fw.WhisperModel(d, device=dev, compute_type=ct, cpu_threads=max(1, int(threads)), num_workers=1)
            except Exception as ex:  # noqa: BLE001 - GPU driver / memory: fall back to the CPU
                if dev == "cpu":
                    raise
                accel.gpu_failed("ctranslate2", ex)
                dev, ct = "cpu", "int8"
                m = fw.WhisperModel(d, device=dev, compute_type=ct, cpu_threads=max(1, int(threads)), num_workers=1)
            _DEVICE.update(device=dev, compute_type=ct)
            _MODEL_CACHE.clear()          # keep one model in memory
            _MODEL_CACHE[key] = m
        return m, d


_SCRIPTS = ((0x0900, 0x097F, "Devanagari"), (0x0600, 0x06FF, "Arabic"), (0x0980, 0x09FF, "Bengali"),
            (0x0A00, 0x0A7F, "Gurmukhi"), (0x0A80, 0x0AFF, "Gujarati"), (0x0B80, 0x0BFF, "Tamil"),
            (0x0C00, 0x0C7F, "Telugu"), (0x0C80, 0x0CFF, "Kannada"), (0x0D00, 0x0D7F, "Malayalam"))


def script_of(text: str) -> str:
    """Dominant writing system of a segment (a fact about the output text, used for the per-segment badge)."""
    counts: dict = {}
    for ch in text:
        if not ch.isalpha():
            continue
        o = ord(ch)
        name = "Latin" if o < 0x250 else next((n for a, b, n in _SCRIPTS if a <= o <= b), "Other")
        counts[name] = counts.get(name, 0) + 1
    return max(counts, key=counts.get) if counts else "None"


def fmt_ts(t: float) -> str:
    t = max(0.0, float(t))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:04.1f}" if h >= 1 else f"{int(m):02d}:{s:04.1f}"


def _repetitive(text: str) -> bool:
    """Whisper's typical failure on noise/unclear speech: one token repeated many times (compression ratio > 2.4)."""
    import zlib
    b = text.encode("utf-8")
    return len(b) >= 24 and len(b) / max(1, len(zlib.compress(b))) > 2.4


def detect_language(m, audio, candidates: list[str] | None) -> tuple[str, float, list]:
    """Whisper language identification on up to the first 3 x 30 s of speech; restricted to `candidates` when given
    (default Hindi/English: Whisper otherwise often mislabels Indian-accented speech as another language)."""
    lang, prob, allp = m.detect_language(audio, vad_filter=True, language_detection_segments=3)
    top = [(c, round(float(p), 4)) for c, p in (allp or [])[:5]]
    if candidates:
        cand = [(c, p) for c, p in (allp or []) if c in candidates]
        if cand:
            tot = sum(p for _c, p in cand) or 1.0
            c, p = max(cand, key=lambda x: x[1])
            return c, p / tot, top
    return lang, float(prob), top


def transcribe_audio(audio, model: str = DEFAULT_MODEL, language: str | None = None, threads: int | None = None,
                     beam_size: int = 5, vad: bool = True, progress: Callable[[float, float], None] | None = None,
                     cancelled: Callable[[], bool] | None = None, duration: float | None = None,
                     candidates: list[str] | None = None) -> dict:
    """Transcribe a 16 kHz mono float32 array. language: 'auto' (detect among `candidates`, default hi/en),
    'any' (Whisper's unrestricted detection) or a language code. Returns the transcript dict."""
    threads = int(threads or default_threads())
    req = (language or "auto").lower()
    cands = [c for c in (candidates if candidates is not None else ["hi", "en"]) if c in LANGUAGES or len(c) == 2]
    t0 = time.monotonic()
    m, d = load_model(model, threads)
    spec = MODELS[model]
    dur = duration if duration is not None else len(audio) / SAMPLE_RATE
    detected, top = None, []
    if req in ("auto", "any"):
        lang, lprob, top = detect_language(m, audio, cands if req == "auto" else None)
        detected = {"language": lang, "probability": round(lprob, 3), "candidates": cands if req == "auto" else None,
                    "top": top}
    else:
        lang, lprob = req, 1.0
    segs_iter, info = m.transcribe(audio, language=lang, task="transcribe", beam_size=beam_size,
                                   vad_filter=vad, vad_parameters={"min_silence_duration_ms": 700},
                                   condition_on_previous_text=False, temperature=[0.0, 0.2, 0.4, 0.6],
                                   repetition_penalty=REPETITION_PENALTY)
    segs = []
    for s in segs_iter:
        if cancelled and cancelled():
            raise Cancelled()
        text = (s.text or "").strip()
        if not text:
            continue
        lp = float(s.avg_logprob)
        seg = {"seq": len(segs), "start": round(float(s.start), 2), "end": round(float(s.end), 2), "text": text,
               "avg_logprob": round(lp, 4), "no_speech_prob": round(float(s.no_speech_prob), 4),
               "confidence": round(max(0.0, min(1.0, math.exp(lp))), 3), "script": script_of(text)}
        if _repetitive(text):
            seg["flag"] = "repetitive output - likely not speech (hallucination)"
            seg["confidence"] = min(seg["confidence"], 0.1)
        segs.append(seg)
        if progress:
            progress(min(float(s.end), dur), dur)
    secs = time.monotonic() - t0
    from importlib import metadata
    conf = [s["confidence"] for s in segs]
    scripts: dict = {}
    for s in segs:
        scripts[s["script"]] = round(scripts.get(s["script"], 0) + (s["end"] - s["start"]), 2)
    return {"engine": "faster-whisper", "engine_version": metadata.version("faster-whisper"),
            "ctranslate2": metadata.version("ctranslate2"), "model": f"whisper-{model}", "model_repo": spec["repo"],
            "model_revision": spec["revision"], "model_sha256": spec["files"][0][2], "compute_type": _DEVICE["compute_type"],
            "device": _DEVICE["device"],
            "threads": threads, "beam_size": beam_size, "vad": vad,
            "language_requested": req, "language": lang, "language_probability": round(float(lprob), 3),
            "language_detection": detected,
            "scripts": dict(sorted(scripts.items(), key=lambda x: -x[1])),
            "duration": round(dur, 2), "secs": round(secs, 2), "speed": round(dur / secs, 2) if secs else None,
            "avg_confidence": round(sum(conf) / len(conf), 3) if conf else None,
            "segments": segs, "derived": True, "notice": NOTICE}


def transcribe_file(path: str, model: str = DEFAULT_MODEL, language: str | None = None, threads: int | None = None,
                    progress=None, cancelled=None, **kw) -> dict:
    audio, info = decode_audio(path)
    res = transcribe_audio(audio, model, language, threads, progress=progress, cancelled=cancelled,
                           duration=info["duration"], **kw)
    res["decoder"] = info["decoder"]
    res["audio_codec"] = info.get("codec")
    res["truncated"] = bool(info.get("truncated"))
    return res
