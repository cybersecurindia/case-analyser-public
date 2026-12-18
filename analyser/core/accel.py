"""GPU detection and use (docs/validation/speed.md "GPU").

An NVIDIA GPU with CUDA is used automatically when present, never required:
  * speech-to-text (faster-whisper) and machine translation run on CTranslate2: device 'cuda' (float16 for
    Whisper) when ``ctranslate2.get_cuda_device_count() > 0``, else 'cpu' (int8, as before);
  * ONNX picture models use the CUDAExecutionProvider when the installed onnxruntime offers it (the
    'onnxruntime-gpu' package), else the CPU provider.
Setting: <data_dir>/acceleration.json {"gpu": "auto" | "off"} (Processor: Tools > Processing speed), or the
environment variable ANALYSER_GPU=off|auto (wins). If a model cannot be loaded on the GPU (driver / memory) the CPU
is used and the reason recorded. The device used is reported in the processing log, the job profile and in each
transcript / translation record (results computed on a GPU can differ slightly from CPU results: the device and
compute type are therefore recorded with every derived result).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading

SETTING_FILE = "acceleration.json"
_LOCK = threading.Lock()
_CACHE: dict = {}
_FALLBACK: dict = {}      # lib -> reason the GPU could not be used (set by callers on load failure)


def _settings_path() -> str:
    from analyser import runtime
    return os.path.join(runtime.data_dir(), SETTING_FILE)


def setting() -> str:
    env = (os.environ.get("ANALYSER_GPU") or "").strip().lower()
    if env in ("off", "0", "false", "no", "cpu"):
        return "off"
    if env in ("auto", "on", "1", "true", "yes"):
        return "auto"
    try:
        with open(_settings_path(), encoding="utf-8") as f:
            v = str((json.load(f) or {}).get("gpu") or "auto").lower()
        return "off" if v == "off" else "auto"
    except (OSError, ValueError, AttributeError):
        return "auto"


def set_setting(value: str) -> str:
    v = "off" if str(value).lower() == "off" else "auto"
    p = _settings_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"gpu": v}, f)
    os.replace(tmp, p)
    return v


def _nvidia_smi() -> list[dict]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        cp = subprocess.run([exe, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                            capture_output=True, text=True, timeout=5,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in (cp.stdout or "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 3 and parts[0]:
            try:
                mem = int(float(parts[1]))
            except ValueError:
                mem = None
            out.append({"name": parts[0], "memory_mb": mem, "driver": parts[2]})
    return out


def detect(refresh: bool = False) -> dict:
    """What this computer offers (cached per process)."""
    with _LOCK:
        if _CACHE and not refresh:
            return dict(_CACHE)
        d = {"ctranslate2_cuda_devices": 0, "ctranslate2": None, "onnxruntime": None, "onnx_providers": [],
             "gpus": _nvidia_smi()}
        try:
            import ctranslate2
            d["ctranslate2"] = getattr(ctranslate2, "__version__", "?")
            d["ctranslate2_cuda_devices"] = int(ctranslate2.get_cuda_device_count())
        except Exception:  # noqa: BLE001 - not installed / no CUDA runtime
            pass
        try:
            import onnxruntime as ort
            d["onnxruntime"] = getattr(ort, "__version__", "?")
            d["onnx_providers"] = list(ort.get_available_providers())
        except Exception:  # noqa: BLE001
            pass
        d["cuda_ctranslate2"] = d["ctranslate2_cuda_devices"] > 0
        d["cuda_onnx"] = "CUDAExecutionProvider" in d["onnx_providers"]
        d["available"] = bool(d["cuda_ctranslate2"] or d["cuda_onnx"])
        _CACHE.clear()
        _CACHE.update(d)
        return dict(d)


def device_for(lib: str = "ctranslate2") -> tuple[str, str]:
    """(device, compute_type) for CTranslate2 models (Whisper, translation)."""
    if setting() != "off" and lib not in _FALLBACK and detect().get("cuda_ctranslate2"):
        return "cuda", "float16"
    return "cpu", "int8"


def ort_providers() -> list[str]:
    if setting() != "off" and "onnxruntime" not in _FALLBACK and detect().get("cuda_onnx"):
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


def gpu_failed(lib: str, err: BaseException | str) -> None:
    """A model could not be loaded on the GPU: use the CPU for the rest of this process."""
    _FALLBACK[lib] = f"{type(err).__name__}: {err}"[:300] if isinstance(err, BaseException) else str(err)[:300]


def summary() -> dict:
    d = detect()
    dev, ct = device_for("ctranslate2")
    gpu = (d.get("gpus") or [{}])[0].get("name") if d.get("gpus") else None
    return {"setting": setting(), "gpu": gpu, "speech_translation": f"{dev} ({ct})",
            "picture_models": ort_providers()[0].replace("ExecutionProvider", "").lower(),
            "gpu_fallback": dict(_FALLBACK) or None, "gpu_available": bool(d.get("available"))}
