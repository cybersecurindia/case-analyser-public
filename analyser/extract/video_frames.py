"""Video key frames: a strip of representative still frames (DERIVED reading aid) for the item viewer.

Two methods (both read the native from a temporary copy; nothing is modified):
  * scene   - decode the video's own key frames (I-frames; fast, no full decode) plus a uniform sample, measure the
              change between consecutive samples (mean absolute difference of 32x18 grey thumbnails, 0..1) and keep
              the first frame, every sample after a scene change (score >= SCENE_THRESHOLD) and fill the gaps longer
              than `interval` seconds uniformly, up to `max_frames`;
  * uniform - one frame every `interval` seconds (default 10 s), at most `max_frames` (default 60; the interval is
              widened for long videos so frames cover the whole duration).

Backends: PyAV (seek + decode) or, without PyAV, the ffmpeg executable (uniform only; one seek per frame).
Each frame is returned as a JPEG (longest side THUMB_PX) with its presentation time in seconds; the feature module
stores the JPEGs in the case store (CAS) and records (item, time, SHA-256) in `video_keyframes`.
"""
from __future__ import annotations

import io
import subprocess
from typing import Callable, Optional

from .transcribe import _NO_WINDOW, _ffmpeg_path, _have_pyav

THUMB_PX = 480
SCENE_THRESHOLD = 0.12
DEFAULT_INTERVAL = 10.0
DEFAULT_MAX = 60
MAX_SAMPLES = 1200          # frames decoded for scene detection (beyond: sample spacing widens)


def _jpeg(img, px: int = THUMB_PX) -> tuple[bytes, int, int]:
    img = img.convert("RGB")
    img.thumbnail((px, px))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    return buf.getvalue(), img.width, img.height


def _sig(img):
    g = img.convert("L").resize((32, 18))
    return g.tobytes()


def _diff(a, b) -> float:
    if a is None or b is None:
        return 1.0
    return sum(abs(x - y) for x, y in zip(a, b)) / (255.0 * len(a))


def probe(path: str) -> dict:
    """{duration, width, height, fps, codec, has_video, has_audio} (PyAV) - empty dict when unknown."""
    if not _have_pyav():
        return {}
    import av
    try:
        with av.open(path) as c:
            v = next((s for s in c.streams if s.type == "video"), None)
            a = next((s for s in c.streams if s.type == "audio"), None)
            dur = None
            if v is not None and v.duration and v.time_base:
                dur = float(v.duration * v.time_base)
            if not dur and c.duration:
                dur = c.duration / 1_000_000
            return {"duration": round(dur, 3) if dur else None, "has_video": v is not None, "has_audio": a is not None,
                    "width": v.codec_context.width if v is not None else None,
                    "height": v.codec_context.height if v is not None else None,
                    "fps": round(float(v.average_rate), 3) if v is not None and v.average_rate else None,
                    "codec": v.codec_context.name if v is not None else None}
    except Exception:  # noqa: BLE001
        return {}


def _uniform_times(duration: float, interval: float, max_frames: int) -> list[float]:
    if not duration or duration <= 0:
        return [0.0]
    step = max(interval, duration / max(1, max_frames))
    out, t = [], 0.0
    while t < duration and len(out) < max_frames:
        out.append(round(t, 3))
        t += step
    return out


def _frame_at(c, stream, t: float):
    """First decoded frame at or after t (seek to the previous key frame, then decode forward)."""
    tb = stream.time_base
    try:
        c.seek(int(t / tb) if tb else int(t * 1_000_000), stream=stream if tb else None, backward=True, any_frame=False)
    except Exception:  # noqa: BLE001
        c.seek(0)
    last = None
    for frame in c.decode(stream):
        ft = float(frame.pts * tb) if frame.pts is not None and tb else None
        last = frame
        if ft is None or ft >= t - 0.05:
            return frame, (ft if ft is not None else t)
    return (last, t) if last is not None else (None, t)


def _pyav(path: str, method: str, interval: float, max_frames: int, cancelled) -> tuple[list[dict], dict]:
    import av
    info = probe(path)
    dur = info.get("duration") or 0.0
    frames: list[dict] = []
    with av.open(path) as c:
        vs = next((s for s in c.streams if s.type == "video"), None)
        if vs is None:
            raise ValueError("no video stream")
        vs.codec_context.thread_type = "AUTO"
        if method == "scene":
            # 1) samples: the stream's key frames (skip non-key frames: no full decode)
            vs.codec_context.skip_frame = "NONKEY"
            samples = []
            tb = vs.time_base
            for frame in c.decode(vs):
                if cancelled and cancelled():
                    break
                t = float(frame.pts * tb) if frame.pts is not None and tb else (len(samples) * 1.0)
                img = frame.to_image()
                samples.append((t, img if len(samples) < MAX_SAMPLES else None, _sig(img)))
                if len(samples) >= MAX_SAMPLES:
                    break
            vs.codec_context.skip_frame = "DEFAULT"
            samples.sort(key=lambda x: x[0])
            chosen: list[tuple[float, object, float]] = []
            prev = None
            for t, img, sig in samples:
                score = _diff(prev, sig)
                prev = sig
                if not chosen or score >= SCENE_THRESHOLD:
                    chosen.append((t, img, round(score, 3)))
            # 2) fill gaps longer than the interval uniformly
            if dur:
                have = sorted(t for t, _i, _s in chosen)
                extra = []
                for t in _uniform_times(dur, interval, max_frames * 2):
                    if not any(abs(t - h) < interval / 2 for h in have):
                        extra.append(t)
                for t in extra:
                    if len(chosen) + 1 > max_frames * 2:
                        break
                    fr, ft = _frame_at(c, vs, t)
                    if fr is not None:
                        chosen.append((ft, fr.to_image(), None))
            chosen.sort(key=lambda x: x[0])
            if len(chosen) > max_frames:      # keep the strongest scene changes + the first frame, evenly
                first, rest = chosen[0], chosen[1:]
                scenes = sorted([x for x in rest if x[2] is not None], key=lambda x: -x[2])[: max_frames - 1]
                if len(scenes) < max_frames - 1:
                    fill = [x for x in rest if x[2] is None]
                    k = max_frames - 1 - len(scenes)
                    stepf = max(1, len(fill) // max(1, k))
                    scenes += fill[::stepf][:k]
                chosen = sorted([first] + scenes, key=lambda x: x[0])
            for t, img, score in chosen:
                if img is None:
                    continue
                jpg, w, h = _jpeg(img)
                frames.append({"t": round(max(0.0, t), 3), "jpeg": jpg, "width": w, "height": h, "score": score})
        else:
            for t in _uniform_times(dur, interval, max_frames):
                if cancelled and cancelled():
                    break
                fr, ft = _frame_at(c, vs, t)
                if fr is None:
                    continue
                jpg, w, h = _jpeg(fr.to_image())
                frames.append({"t": round(max(0.0, ft), 3), "jpeg": jpg, "width": w, "height": h, "score": None})
    # drop exact duplicate timestamps
    seen, out = set(), []
    for f in frames:
        if f["t"] in seen:
            continue
        seen.add(f["t"])
        out.append(f)
    return out, info


def _ffmpeg(path: str, interval: float, max_frames: int, cancelled) -> tuple[list[dict], dict]:
    from PIL import Image
    ff = _ffmpeg_path()
    if not ff:
        raise RuntimeError("no video decoder (PyAV or ffmpeg)")
    # duration from ffmpeg's banner
    r = subprocess.run([ff, "-hide_banner", "-nostdin", "-i", path], capture_output=True, timeout=60,
                       creationflags=_NO_WINDOW)
    import re
    m = re.search(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or b"")
    dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0
    out = []
    for t in _uniform_times(dur, interval, max_frames):
        if cancelled and cancelled():
            break
        p = subprocess.run([ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path,
                            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                           capture_output=True, timeout=120, creationflags=_NO_WINDOW)
        if not p.stdout:
            continue
        jpg, w, h = _jpeg(Image.open(io.BytesIO(p.stdout)))
        out.append({"t": t, "jpeg": jpg, "width": w, "height": h, "score": None})
    return out, {"duration": dur or None}


def extract_keyframes(path: str, method: str = "scene", interval: float = DEFAULT_INTERVAL,
                      max_frames: int = DEFAULT_MAX, cancelled: Optional[Callable[[], bool]] = None) -> dict:
    """{method, backend, frames: [{t, jpeg, width, height, score}], info}. Raises ValueError without a video stream."""
    method = method if method in ("scene", "uniform") else "scene"
    interval = max(1.0, float(interval or DEFAULT_INTERVAL))
    max_frames = max(1, min(240, int(max_frames or DEFAULT_MAX)))
    if _have_pyav():
        frames, info = _pyav(path, method, interval, max_frames, cancelled)
        backend = "pyav"
    else:
        frames, info = _ffmpeg(path, interval, max_frames, cancelled)
        backend, method = "ffmpeg", "uniform"
    return {"method": method, "backend": backend, "interval": interval, "max_frames": max_frames,
            "frames": frames, "info": info, "derived": True}
