"""Speech-to-text transcripts and video key frames (analyser/extract/transcribe.py, video_frames.py,
analyser/features/transcripts.py).

* pipeline tests with a stand-in engine (always run): indexed text block + UTF-16 offsets, search finds spoken words,
  a transcript segment bookmarked as a text excerpt, restore after re-analysis, API status/run/cancel, audit;
* engine tests with the real Whisper 'tiny' model (downloaded once, SHA-256 verified, cached in
  $CA_TEST_MODELS or ~/.cache/case-analyser/test-models; skipped without network) on speech generated offline with
  espeak-ng in English and Hindi (skipped when espeak-ng is not installed);
* key frames on a video generated with PyAV (scene changes at 10 s and 20 s).
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.extract import transcribe as T
from analyser.features import transcripts as TX

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
av = pytest.importorskip("av")
np = pytest.importorskip("numpy")
ESPEAK = shutil.which("espeak-ng")
EN_TEXT = "The meeting with the supplier is on Friday at the harbour warehouse. Bring the money and the passport."
HI_TEXT = "कल शाम को पैसे लेकर आना। पुलिस को मत बताना।"


# ------------------------------------------------------------------ media generation
def espeak(text: str, voice: str, path: str, speed: int = 145) -> str:
    subprocess.run([ESPEAK, "-v", voice, "-s", str(speed), "-w", path, text], check=True, capture_output=True)
    return path


def tone_wav(path: str, secs: float = 3.0, sr: int = 16000) -> str:
    import wave
    t = np.arange(int(secs * sr)) / sr
    pcm = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return path


def encode_audio(src_wav: str, dst: str, codec: str) -> str:
    """Re-encode a WAV with PyAV (e.g. libopus in .opus/.ogg like WhatsApp voice notes, aac in .m4a)."""
    import wave
    with wave.open(src_wav) as w:
        sr, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    rate = 48000 if codec in ("libopus", "opus") else sr
    out = av.open(dst, "w")
    st = out.add_stream(codec, rate=rate)
    st.codec_context.layout = "mono"
    fmt = st.codec_context.format
    rs = av.AudioResampler(format=fmt.name if fmt else "s16", layout="mono", rate=rate)
    fr = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
    fr.sample_rate = sr
    for f in rs.resample(fr) + rs.resample(None):
        for p in st.encode(f):
            out.mux(p)
    for p in st.encode(None):
        out.mux(p)
    out.close()
    return dst


def make_video(path: str, wav: str | None = None, secs: int = 30, fps: int = 10) -> str:
    """Three solid-colour scenes (0-10 s red, 10-20 s green, 20-30 s blue) with a moving bar; optional speech track."""
    c = av.open(path, "w")
    v = c.add_stream("mpeg4", rate=fps)
    v.codec_context.width, v.codec_context.height, v.codec_context.pix_fmt = 320, 240, "yuv420p"
    v.codec_context.gop_size = 25
    a = None
    if wav:
        import wave
        with wave.open(wav) as w:
            sr, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        a = c.add_stream("aac", rate=sr)
        a.codec_context.layout = "mono"
    colours = [(200, 30, 30), (30, 200, 30), (30, 30, 200)]
    for i in range(fps * secs):
        img = np.zeros((240, 320, 3), np.uint8)
        img[:] = colours[(i // (fps * 10)) % 3]
        x = (i * 3) % 280
        img[100:140, x:x + 40] = 255
        for p in v.encode(av.VideoFrame.from_ndarray(img, format="rgb24")):
            c.mux(p)
    for p in v.encode():
        c.mux(p)
    if a is not None:
        fr = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate = sr
        for p in a.encode(fr):
            c.mux(p)
        for p in a.encode(None):
            c.mux(p)
    c.close()
    return path


# ------------------------------------------------------------------ unit: helpers
def test_block_offsets_are_utf16_and_strip_roundtrip():
    segs = [{"seq": 0, "start": 0.0, "end": 2.5, "text": "नमस्ते 😀 hello"}, {"seq": 1, "start": 2.5, "end": 75.0,
                                                                            "text": "second line"}]
    res = {"model": "whisper-tiny", "engine": "faster-whisper", "engine_version": "1", "language": "hi",
           "language_probability": 0.9}
    base = "metadata text 😀"
    content, start, end = TX.build_block(base, res, segs)
    u16 = content.encode("utf-16-le", "surrogatepass")
    assert TX.HEAD in content and content.endswith(TX.END) and end == len(u16) // 2
    for s in segs:
        line = u16[2 * s["text_start"]: 2 * s["text_end"]].decode("utf-16-le")
        assert line.startswith(f"[{TX.LINE_TAG} ") and line.endswith(s["text"])
    assert "01:15.0" in content
    assert TX.strip_block(content) == base
    assert TX.strip_block(base) == base
    assert T.script_of("नमस्ते दोस्त") == "Devanagari" and T.script_of("hello there") == "Latin"
    assert T._repetitive("आपाँ" + "वा" * 60) and not T._repetitive(EN_TEXT)
    assert T.is_media("opus", None, None) == "audio" and T.is_media("mp4", None, None) == "video"
    assert T.is_media("amr", "audio/amr", "Audio") == "audio" and T.is_media("pdf", "application/pdf", "Document") is None


def test_model_pins_and_verification(tmp_path, monkeypatch):
    for name, m in T.MODELS.items():
        assert m["repo"] == f"Systran/faster-whisper-{name}" and len(m["revision"]) == 40
        assert [f[0] for f in m["files"]] == ["model.bin", "config.json", "tokenizer.json", "vocabulary.txt"]
        assert all(len(f[2]) == 64 and f[1] > 0 for f in m["files"])
    monkeypatch.setenv("ANALYSER_MODELS", str(tmp_path))
    monkeypatch.setattr(T, "model_dirs", lambda: [str(tmp_path)])
    d = tmp_path / "whisper-tiny"
    d.mkdir()
    for fn, size, _sha in T.MODELS["tiny"]["files"]:     # right sizes, wrong content -> never used
        with open(d / fn, "wb") as f:
            f.truncate(size)
    T._VERIFIED.clear()
    assert T.find_model("tiny") is None
    ok, why = T._verify_dir("tiny", str(d))
    assert not ok and "does not match the pinned" in why
    caps = T.capabilities()
    assert caps["notice"] == T.NOTICE and not any(m["installed"] for m in caps["models"])
    assert caps["default_model"] == "small"


def test_decoders_cover_voice_note_codecs():
    names = av.codecs_available
    for c in ("opus", "aac", "mp3", "amrnb", "amrwb", "vorbis", "flac", "pcm_s16le", "h264", "hevc", "mpeg4"):
        assert c in names, c
    assert T.decoder_name() in ("pyav", "ffmpeg")


def test_decode_formats(tmp_path):
    wav = tone_wav(str(tmp_path / "tone.wav"), 3.0)
    for name, codec in (("tone.opus", "libopus"), ("tone.m4a", "aac"), ("tone.ogg", "libopus")):
        p = encode_audio(wav, str(tmp_path / name), codec)
        a, info = T.decode_audio(p)
        assert abs(info["duration"] - 3.0) < 0.2, (name, info)
        assert a.dtype == np.float32 and float(np.abs(a).max()) > 0.1
    v = make_video(str(tmp_path / "noaudio.mp4"), None, secs=3)
    with pytest.raises(ValueError):
        T.decode_audio(v)


def test_keyframes_scene_and_uniform(tmp_path):
    from analyser.extract import video_frames as VF
    v = make_video(str(tmp_path / "scenes.mp4"), None, secs=30)
    r = VF.extract_keyframes(v, "scene", interval=10, max_frames=60)
    ts = [f["t"] for f in r["frames"]]
    assert r["backend"] == "pyav" and ts[0] == 0.0
    assert any(9.0 <= t <= 10.6 for t in ts) and any(19.0 <= t <= 20.6 for t in ts), ts
    assert all(f["jpeg"][:2] == b"\xff\xd8" and f["width"] == 320 for f in r["frames"])
    u = VF.extract_keyframes(v, "uniform", interval=5, max_frames=4)
    assert len(u["frames"]) == 4 and [round(f["t"]) for f in u["frames"]] == [0, 8, 15, 22]   # widened to cover 30 s
    assert VF.probe(v)["duration"] == pytest.approx(30, abs=0.5)


# ------------------------------------------------------------------ case + API with a stand-in engine
def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


FAKE_SEGS = [("We meet at the harbour warehouse on Friday.", 0.0, 3.2, -0.2),
             ("कल शाम को पैसे लेकर आना", 3.2, 6.0, -0.9),
             ("Bring the passport.", 6.0, 8.0, -0.4)]


def fake_transcribe(audio, model="small", language=None, threads=None, progress=None, cancelled=None,
                    duration=None, candidates=None, **kw):
    segs = []
    for i, (text, s, e, lp) in enumerate(FAKE_SEGS):
        if cancelled and cancelled():
            raise T.Cancelled()
        segs.append({"seq": i, "start": s, "end": e, "text": text, "avg_logprob": lp, "no_speech_prob": 0.01,
                     "confidence": round(float(np.exp(lp)), 3), "script": T.script_of(text)})
    spec = T.MODELS[model]
    return {"engine": "faster-whisper", "engine_version": "test", "ctranslate2": "test", "model": f"whisper-{model}",
            "model_repo": spec["repo"], "model_revision": spec["revision"], "model_sha256": spec["files"][0][2],
            "compute_type": "int8", "threads": threads, "beam_size": 5, "vad": True, "language_requested": language,
            "language": "en", "language_probability": 0.88, "language_detection": None, "scripts": {},
            "duration": duration, "secs": 0.1, "speed": 10.0, "avg_confidence": 0.6, "segments": segs,
            "derived": True, "notice": T.NOTICE}


@pytest.fixture(scope="module")
def media_case(tmp_path_factory):
    base = tmp_path_factory.mktemp("stt")
    src, ws = base / "Phone", base / "ws"
    (src / "WhatsApp" / "Media" / "WhatsApp Voice Notes").mkdir(parents=True)
    (src / "DCIM").mkdir()
    wav = tone_wav(str(base / "tone.wav"), 8.0)
    encode_audio(wav, str(src / "WhatsApp" / "Media" / "WhatsApp Voice Notes" / "PTT-20240501-WA0001.opus"), "libopus")
    encode_audio(wav, str(src / "rec.m4a"), "aac")
    make_video(str(src / "DCIM" / "VID_0001.mp4"), wav, secs=30)
    (src / "notes.txt").write_text("nothing about warehouses here", encoding="utf-8")
    cid = _run("create-case", "--workspace", str(ws), "--name", "STT", "--examiner", "DC Test").strip()
    _run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--no-ocr", "--custodian", "Ravi Mehta")
    app = create_app(str(ws))
    with TestClient(app) as client:
        yield {"client": client, "cid": cid, "db": str(ws / f"{cid}.case" / "case.db"), "ws": str(ws)}


def _con(mc):
    con = sqlite3.connect(mc["db"])
    con.row_factory = sqlite3.Row
    return con


def _ids(mc):
    con = _con(mc)
    try:
        return {r["name"]: r["id"] for r in con.execute("SELECT id, name FROM items WHERE is_dir=0")}
    finally:
        con.close()


def _wait(client, cid, job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/cases/{cid}/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def test_status_and_validation(media_case, monkeypatch):
    c, cid = media_case["client"], media_case["cid"]
    s = c.get(f"/api/cases/{cid}/transcripts/status").json()
    assert s["media_items"] == 3 and s["video_items"] == 1 and s["transcribed"] == 0
    assert s["notice"] == T.NOTICE and {m["name"] for m in s["models"]} == set(T.MODELS)
    assert c.post(f"/api/cases/{cid}/transcripts/run", json={"model": "huge"}).status_code == 400
    ids = _ids(media_case)
    assert c.post(f"/api/cases/{cid}/transcripts/run", json={"item_ids": [ids["notes.txt"]]}).status_code == 400
    monkeypatch.setattr(T, "find_model", lambda name: None)
    r = c.post(f"/api/cases/{cid}/transcripts/run", json={"item_ids": [ids["rec.m4a"]], "model": "base"})
    assert r.status_code == 409 and "not downloaded" in r.json()["detail"]


def test_run_job_transcribes_indexes_and_keyframes(media_case, monkeypatch):
    c, cid = media_case["client"], media_case["cid"]
    monkeypatch.setattr(T, "find_model", lambda name: "/fake")
    monkeypatch.setattr(T, "transcribe_audio", fake_transcribe)
    monkeypatch.setattr(T, "engine_info", lambda: {"name": "faster-whisper", "version": "test"})
    r = c.post(f"/api/cases/{cid}/transcripts/run", json={"filter": {"q": "", "filters": {}}, "threads": 2,
                                                          "keyframe_method": "scene"}).json()
    assert r["items"] == 3
    j = _wait(c, cid, r["job_id"])
    assert j["status"] == "done", j
    assert j["result"]["transcribed"] == 3 and j["result"]["keyframed"] == 1 and not j["result"]["errors"]
    ids = _ids(media_case)
    vid = ids["VID_0001.mp4"]
    t = c.get(f"/api/cases/{cid}/items/{vid}/transcript", params={"q": "warehouse passport"}).json()
    assert t["notice"] == T.NOTICE and t["derived"] and t["media"] == "video"
    tr = t["transcript"]
    assert tr["model"] == "whisper-small" and tr["model_sha256"] == T.MODELS["small"]["files"][0][2]
    assert tr["indexed"] and not tr["stale"] and tr["segments"] == 3 and tr["detail"]["threads"] == 2
    assert t["hits"] == [0, 2] and [s["script"] for s in t["segments"]] == ["Latin", "Devanagari", "Latin"]
    assert len(t["keyframes"]) >= 3
    img = c.get(f"/api/cases/{cid}/items/{vid}/keyframes/0")
    assert img.status_code == 200 and img.content[:2] == b"\xff\xd8" and img.headers["x-derived"] == "video-keyframe"
    # the spoken words are searchable (English and Hindi) and the Text tab shows the labelled block
    for q in ("warehouse", "पैसे", "auto-transcript"):
        hits = c.post(f"/api/cases/{cid}/search", json={"q": q, "page_size": 50}).json()
        names = {h["name"] for h in hits["items"]}
        assert {"VID_0001.mp4", "rec.m4a", "PTT-20240501-WA0001.opus"} <= names, (q, names)
        assert "notes.txt" not in names
    text = c.get(f"/api/cases/{cid}/items/{vid}/text").json()["text"]
    assert T.NOTICE in text and "[auto-transcript 00:03.2-00:06.0] कल शाम को पैसे लेकर आना" in text
    con = _con(media_case)
    try:
        meta = json.loads(con.execute("SELECT meta FROM items WHERE id=?", (vid,)).fetchone()[0])
        assert meta["transcript"]["model"] == "whisper-small" and meta["transcript"]["derived"]
        assert meta["keyframes"]["count"] == len(t["keyframes"])
        acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'transcript.%' OR "
                                          "action='keyframes.create'")]
        assert acts.count("transcript.create") == 3 and "transcript.run" in acts and "keyframes.create" in acts
        det = json.loads(con.execute("SELECT detail FROM audit WHERE action='transcript.create' AND target=?",
                                     (str(vid),)).fetchone()[0])
        assert det["sha256"] and det["vpath"].endswith("VID_0001.mp4") and det["model_sha256"]
    finally:
        con.close()
    # a second run skips what is done
    r2 = c.post(f"/api/cases/{cid}/transcripts/run", json={"item_ids": [vid]}).json()
    assert _wait(c, cid, r2["job_id"])["result"]["skipped"] == 1


def test_bookmark_segment_as_text_excerpt(media_case):
    c, cid = media_case["client"], media_case["cid"]
    iid = _ids(media_case)["rec.m4a"]
    seg = c.get(f"/api/cases/{cid}/items/{iid}/transcript").json()["segments"][1]
    f = c.post(f"/api/cases/{cid}/findings", json={
        "target": {"kind": "excerpt", "item_id": iid,
                   "excerpt": {"type": "text", "start": seg["text_start"], "end": seg["text_end"]}},
        "title": "Voice note segment", "comment": T.NOTICE}).json()
    ex = f["excerpt"]
    assert ex["text"] == "[auto-transcript 00:03.2-00:06.0] कल शाम को पैसे लेकर आना"


def test_restore_after_reanalysis(media_case):
    iid = _ids(media_case)["rec.m4a"]
    from analyser.core.case import Case
    case = Case(os.path.dirname(media_case["db"]))
    try:
        con = case.db
        con.execute("UPDATE fts_items SET content='' WHERE rowid=?", (iid,))     # what a re-analysis does
        con.commit()
        assert TX.restore_blocks(case) == 1
        con.commit()
        content = con.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()[0]
        assert content.startswith(TX.HEAD) and "warehouse" in content
        assert TX.restore_blocks(case) == 0
        s = con.execute("SELECT text_start, text_end, text FROM transcript_segments WHERE item_id=? AND seq=0",
                        (iid,)).fetchone()
        piece = content.encode("utf-16-le")[2 * s[0]: 2 * s[1]].decode("utf-16-le")
        assert piece.endswith(s[2])
    finally:
        case.close()


def test_cancel(media_case, monkeypatch):
    c, cid = media_case["client"], media_case["cid"]
    def slow(audio, *a, cancelled=None, **kw):
        for _ in range(200):
            if cancelled and cancelled():
                raise T.Cancelled()
            time.sleep(0.02)
        return fake_transcribe(audio, *a, **kw)

    monkeypatch.setattr(T, "find_model", lambda name: "/fake")
    monkeypatch.setattr(T, "transcribe_audio", slow)
    monkeypatch.setattr(T, "engine_info", lambda: {"name": "faster-whisper", "version": "test"})
    r = c.post(f"/api/cases/{cid}/transcripts/run", json={"redo": True, "keyframes": False}).json()
    time.sleep(0.6)
    c.post(f"/api/cases/{cid}/jobs/{r['job_id']}/cancel")
    j = _wait(c, cid, r["job_id"])
    assert j["status"] == "cancelled"


# ------------------------------------------------------------------ real engine (Whisper tiny)
@pytest.fixture(scope="module")
def tiny(tmp_path_factory):
    if not T.engine_info():
        pytest.skip("faster-whisper not installed")
    cache = os.environ.get("CA_TEST_MODELS") or os.path.join(os.path.expanduser("~"), ".cache", "case-analyser",
                                                                "test-models")
    old = os.environ.get("ANALYSER_MODELS")
    os.environ["ANALYSER_MODELS"] = cache
    try:
        if not T.find_model("tiny"):
            try:
                T.download_model("tiny")
            except Exception as e:  # noqa: BLE001 - offline machine
                pytest.skip(f"cannot download the tiny model: {e}")
        yield T.find_model("tiny")
    finally:
        if old is None:
            os.environ.pop("ANALYSER_MODELS", None)
        else:
            os.environ["ANALYSER_MODELS"] = old


@pytest.mark.skipif(not ESPEAK, reason="espeak-ng not installed")
def test_tiny_english_voice_note(tiny, tmp_path):
    wav = espeak(EN_TEXT, "en", str(tmp_path / "en.wav"))
    note = encode_audio(wav, str(tmp_path / "PTT-WA0002.opus"), "libopus")
    r = T.transcribe_file(note, model="tiny", language="auto", threads=4)
    text = " ".join(s["text"] for s in r["segments"]).lower()
    assert r["language"] == "en" and r["model"] == "whisper-tiny" and r["notice"] == T.NOTICE
    assert r["model_sha256"] == T.MODELS["tiny"]["files"][0][2] and r["audio_codec"] == "opus"
    for w in ("friday", "money", "passport"):
        assert w in text, text
    assert all(0 <= s["start"] < s["end"] <= r["duration"] + 0.5 for s in r["segments"])
    assert all(0 < s["confidence"] <= 1 for s in r["segments"])


@pytest.mark.skipif(not ESPEAK, reason="espeak-ng not installed")
def test_tiny_hindi_forced_and_detected(tiny, tmp_path):
    wav = espeak(HI_TEXT, "hi", str(tmp_path / "hi.wav"), speed=120)
    m4a = encode_audio(wav, str(tmp_path / "hi.m4a"), "aac")
    r = T.transcribe_file(m4a, model="tiny", language="hi", threads=4)
    text = " ".join(s["text"] for s in r["segments"]).lower()
    assert r["language"] == "hi" and r["language_requested"] == "hi"
    # synthetic espeak Hindi: the tiny model writes it in Devanagari or in romanised Hindi - key words either way
    assert any(w in text for w in ("कल", "शाम", "पुलिस", "kal", "sham", "pulis", "prulis")), text
    d = T.transcribe_file(m4a, model="tiny", language="auto", threads=4)       # detection restricted to hi/en
    assert d["language"] in ("hi", "en") and d["language_detection"]["candidates"] == ["hi", "en"]


@pytest.mark.skipif(not ESPEAK, reason="espeak-ng not installed")
def test_tiny_video_audio_track(tiny, tmp_path):
    wav = espeak(EN_TEXT, "en", str(tmp_path / "en.wav"))
    v = make_video(str(tmp_path / "clip.mp4"), wav, secs=12)
    r = T.transcribe_file(v, model="tiny", threads=4)
    assert "passport" in " ".join(s["text"] for s in r["segments"]).lower()
    assert r["audio_codec"] == "aac"
