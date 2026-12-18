"""Offline local language model (OPTIONAL investigative aid; docs/validation/assistant.md).

AI-GENERATED TEXT - NOT EVIDENCE. The model only drafts summaries / answers from passages of the case that are
retrieved and shown to it; every sentence it writes is checked afterwards against those passages
(analyser/features/assistant.py). The model, its SHA-256 and every generation parameter are recorded with each
answer so the run can be repeated.

Engine
  llama-cpp-python (MIT, https://github.com/abetlen/llama-cpp-python; bundles llama.cpp, MIT) running GGUF models
  on the CPU (GPU offload only when the installed build supports it). The package is OPTIONAL: without it, or
  without an installed model, the assistant is disabled and says why. Nothing is downloaded unless the examiner
  installs a model; models are NOT shipped with the code and live in ``<app>/tools/models/llm/<model id>/``
  (env ``ANALYSER_LLM_MODELS`` overrides).

Licence guard (``CATALOG`` is the allow-list)
  * only models listed in CATALOG can be installed or loaded, and only when their licence is in ALLOWED_LICENCES;
  * every downloaded file must match its pinned SHA-256 (and, when loading, the hashes recorded at install time);
  * Llama / Gemma community licences and the Qwen RESEARCH licence (Qwen2.5-3B, Qwen2.5-72B) are refused by name
    (DENY_MODEL_PATTERNS), even if someone copies such a file into the folder. Qwen2.5 0.5B / 1.5B / 7B Instruct are
    Apache-2.0 (checked on the model cards and LICENSE files of Qwen/Qwen2.5-*-Instruct-GGUF, 2026-12).

Determinism
  temperature 0 + top_k 1 (greedy decoding), fixed seed, fixed context size, fixed thread count recorded. llama.cpp
  on the same build / CPU / thread count is repeatable; a different CPU instruction set or thread count can change
  floating-point rounding and therefore, rarely, a token. The parameters and engine version are stored per run.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

DISCLAIMER = "AI-generated — investigative aid, not evidence"
DISCLAIMER_LONG = ("AI-generated text produced offline by a local language model from passages of this case. It is "
                   "an investigative aid, not evidence: it can omit, misread or invent things. Every sentence is "
                   "checked against the cited passages and unsupported sentences are flagged, but the check is "
                   "lexical, not a proof. Read the cited items before relying on anything here.")

ALLOWED_LICENCES = {"Apache-2.0", "MIT"}
DENY_MODEL_PATTERNS = re.compile(
    r"llama|gemma|qwen2\.?5?[-_]?(3b|72b)|qwen[-_]?research|[-_]nc[-_.]|non[-_]?commercial|cc[-_]by[-_]nc", re.I)

QWEN_ATTRIBUTION = ("Qwen2.5 Instruct by the Qwen team, Alibaba Cloud (https://huggingface.co/Qwen). "
                    "Licensed under the Apache License 2.0; GGUF quantisation published by the Qwen team. "
                    "Qwen2.5 technical report: arXiv:2412.15115.")

# files: [{name, url, sha256, size}] - sha256 = Git LFS oid published by Hugging Face for that revision
_HF = "https://huggingface.co/Qwen/{repo}/resolve/{rev}/{name}"
CATALOG: dict[str, dict] = {
    "qwen2.5-1.5b-instruct-q4_k_m": {
        "name": "Qwen2.5 1.5B Instruct (Q4_K_M)", "version": "2.5", "params": "1.5B", "licence": "Apache-2.0",
        "repo": "Qwen/Qwen2.5-1.5B-Instruct-GGUF", "revision": "91cad51170dc346986eccefdc2dd33a9da36ead9",
        "files": [{"name": "qwen2.5-1.5b-instruct-q4_k_m.gguf", "size": 1117320736,
                   "sha256": "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"}],
        "n_ctx": 8192, "recommended": True, "ram_gb": 2.5,
        "note": "Default. Good balance of speed and quality on a 4-core CPU."},
    "qwen2.5-0.5b-instruct-q4_k_m": {
        "name": "Qwen2.5 0.5B Instruct (Q4_K_M)", "version": "2.5", "params": "0.5B", "licence": "Apache-2.0",
        "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "revision": "9217f5db79a29953eb74d5343926648285ec7e67",
        "files": [{"name": "qwen2.5-0.5b-instruct-q4_k_m.gguf", "size": 491400032,
                   "sha256": "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"}],
        "n_ctx": 8192, "ram_gb": 1.2,
        "note": "Fastest, lowest quality - many sentences will be flagged as unsupported. For slow machines."},
    "qwen2.5-7b-instruct-q4_k_m": {
        "name": "Qwen2.5 7B Instruct (Q4_K_M)", "version": "2.5", "params": "7B", "licence": "Apache-2.0",
        "repo": "Qwen/Qwen2.5-7B-Instruct-GGUF", "revision": "bb5d59e06d9551d752d08b292a50eb208b07ab1f",
        "files": [{"name": "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf", "size": 3993201344,
                   "sha256": "dfce12e3862a5283ccfb88221b48480e58745165de856439950d0f22590580db"},
                  {"name": "qwen2.5-7b-instruct-q4_k_m-00002-of-00002.gguf", "size": 689872288,
                   "sha256": "539cf93f78e887edea1c04e2d7d8cdaca9d01dae9c9025bcb8accbe29df3d72a"}],
        "n_ctx": 8192, "ram_gb": 6.5,
        "note": "Best quality; needs ~6.5 GB RAM and is several times slower on CPU (a GPU build helps)."},
}
for _mid, _e in CATALOG.items():
    for _f in _e["files"]:
        _f["url"] = _HF.format(repo=_e["repo"].split("/", 1)[1], rev=_e["revision"], name=_f["name"])
    _e["attribution"] = QWEN_ATTRIBUTION
DEFAULT_MODEL = "qwen2.5-1.5b-instruct-q4_k_m"

SEED = 1234
DEFAULT_PARAMS = {"temperature": 0.0, "top_k": 1, "top_p": 1.0, "repeat_penalty": 1.0, "seed": SEED}


class LLMError(Exception):
    pass


class LicenceRefused(LLMError):
    pass


# ------------------------------------------------------------------ paths / discovery
def models_dir() -> str:
    env = os.environ.get("ANALYSER_LLM_MODELS")
    if env:
        return env
    try:
        from analyser.runtime import app_dir
        base = app_dir()
    except Exception:  # noqa: BLE001
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "tools", "models", "llm")


def engine_info() -> Optional[dict]:
    """{'name', 'version', 'gpu'} when llama-cpp-python is importable, else None."""
    try:
        import llama_cpp
    except Exception:  # noqa: BLE001
        return None
    gpu = False
    try:
        gpu = bool(llama_cpp.llama_supports_gpu_offload())
    except Exception:  # noqa: BLE001
        pass
    return {"name": "llama-cpp-python", "version": getattr(llama_cpp, "__version__", "?"), "gpu": gpu}


def file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def model_sha(entry_or_record: dict) -> str:
    """One hash naming the whole model: the file SHA-256 for single-file models, else SHA-256 of the sorted
    'name:sha256' lines of all files."""
    files = entry_or_record.get("files") or []
    if isinstance(files, dict):
        files = [{"name": k, "sha256": v} for k, v in files.items()]
    if len(files) == 1:
        return files[0]["sha256"]
    return hashlib.sha256("\n".join(f"{f['name']}:{f['sha256']}" for f in sorted(files, key=lambda x: x["name"]))
                          .encode()).hexdigest()


def _install_record(mid: str) -> Optional[dict]:
    try:
        with open(os.path.join(models_dir(), mid, "install.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_allowed(mid: str, extra_names=()) -> dict:
    for n in (mid, *extra_names):
        if n and DENY_MODEL_PATTERNS.search(str(n)):
            raise LicenceRefused(f"Model '{n}' is not allowed: Llama / Gemma community licences and the Qwen "
                                 f"research licence (Qwen2.5-3B / 72B) are not permitted in this product")
    e = CATALOG.get(mid)
    if e is None:
        raise LicenceRefused(f"Model '{mid}' is not in the allow-list of assistant models")
    if e.get("licence") not in ALLOWED_LICENCES:
        raise LicenceRefused(f"Model '{mid}' has licence {e.get('licence')!r}, which is not allowed")
    return e


def model_status(mid: str) -> dict:
    e = CATALOG[mid]
    rec = _install_record(mid)
    d = {"id": mid, "name": e["name"], "params": e["params"], "licence": e["licence"], "repo": e["repo"],
         "revision": e["revision"], "size": sum(f["size"] for f in e["files"]), "files": [f["name"] for f in e["files"]],
         "pinned_sha256": model_sha(e), "installed": bool(rec), "recommended": bool(e.get("recommended")),
         "note": e.get("note"), "ram_gb": e.get("ram_gb"), "attribution": e["attribution"]}
    if rec:
        d.update(sha256=rec.get("model_sha256"), installed_at=rec.get("installed_at"))
    return d


def installed_models() -> list[str]:
    return [m for m in CATALOG if _install_record(m)]


def capabilities() -> dict:
    eng = engine_info()
    inst = installed_models()
    hint = None
    if not eng:
        hint = ("Install the optional package 'llama-cpp-python' (requirements-optional.txt) to enable the offline "
                "assistant.")
    elif not inst:
        hint = "Install a model below (downloaded once, then everything runs offline)."
    return {"available": bool(eng and inst), "engine": eng, "models": [model_status(m) for m in CATALOG],
            "installed": inst, "default_model": DEFAULT_MODEL if DEFAULT_MODEL in inst else (inst[0] if inst else None),
            "models_dir": models_dir(), "disclaimer": DISCLAIMER, "disclaimer_long": DISCLAIMER_LONG,
            "allowed_licences": sorted(ALLOWED_LICENCES), "hint": hint, "params": DEFAULT_PARAMS}


# ------------------------------------------------------------------ install
_INSTALL_LOCK = threading.Lock()


def install_files(mid: str, paths: dict[str, str], actor: str | None = None, move: bool = False) -> dict:
    """Install model files {file name: local path} after the licence guard and the per-file SHA-256 pin check."""
    e = check_allowed(mid)
    want = {f["name"]: f for f in e["files"]}
    if set(paths) != set(want):
        raise LLMError(f"{mid} needs the files: {', '.join(sorted(want))}")
    hashes = {}
    for name, p in paths.items():
        check_allowed(mid, [name])
        h = file_sha(p)
        if h != want[name]["sha256"]:
            raise LLMError(f"SHA-256 mismatch for {name}: got {h}, expected {want[name]['sha256']} - file refused")
        hashes[name] = h
    dest = os.path.join(models_dir(), mid)
    tmp = dest + ".tmp"
    with _INSTALL_LOCK:
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        for name, p in paths.items():
            (shutil.move if move else shutil.copyfile)(p, os.path.join(tmp, name))
        rec = {"id": mid, "files": hashes, "model_sha256": model_sha(e), "installed_at": time.time(),
               "installed_by": actor, "licence": e["licence"], "repo": e["repo"], "revision": e["revision"],
               "source_urls": [f["url"] for f in e["files"]]}
        with open(os.path.join(tmp, "ATTRIBUTION.txt"), "w", encoding="utf-8") as f:
            f.write(f"{e['name']}\nLicence: {e['licence']}\nSource: https://huggingface.co/{e['repo']} "
                    f"(revision {e['revision']})\nModel SHA-256: {rec['model_sha256']}\n\n{e['attribution']}\n\n"
                    f"{DISCLAIMER_LONG}\n")
        with open(os.path.join(tmp, "install.json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1)
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(tmp, dest)
    unload(mid)
    return rec


def download_model(mid: str, progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None, actor: str | None = None) -> dict:
    e = check_allowed(mid)
    os.makedirs(models_dir(), exist_ok=True)
    total = sum(f["size"] for f in e["files"])
    done = 0
    parts: dict[str, str] = {}
    try:
        for fe in e["files"]:
            part = os.path.join(models_dir(), f"{fe['name']}.download")
            parts[fe["name"]] = part
            req = urllib.request.Request(fe["url"], headers={"User-Agent": "CaseAnalyser-model-download"})
            with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:   # noqa: S310 - pinned https
                while True:
                    if cancelled and cancelled():
                        raise LLMError("Download cancelled")
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
                    done += len(b)
                    if progress:
                        progress(done, total)
        return install_files(mid, parts, actor, move=True)
    finally:
        for p in parts.values():
            try:
                os.remove(p)
            except OSError:
                pass


# ------------------------------------------------------------------ backends
class Backend(Protocol):
    info: dict

    def chat(self, messages: list[dict], max_tokens: int) -> dict:
        """-> {text, prompt_tokens, completion_tokens, seconds}"""


@dataclass
class LlamaBackend:
    id: str
    info: dict
    llm: object
    lock: threading.Lock

    def chat(self, messages: list[dict], max_tokens: int) -> dict:
        p = DEFAULT_PARAMS
        with self.lock:
            try:
                self.llm.reset()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.llm.set_seed(p["seed"])
            except Exception:  # noqa: BLE001
                pass
            t = time.perf_counter()
            r = self.llm.create_chat_completion(messages=messages, max_tokens=max_tokens, temperature=p["temperature"],
                                                top_k=p["top_k"], top_p=p["top_p"],
                                                repeat_penalty=p["repeat_penalty"], seed=p["seed"])
            dt = time.perf_counter() - t
        u = r.get("usage") or {}
        return {"text": (r["choices"][0]["message"].get("content") or "").strip(),
                "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                "seconds": round(dt, 3), "finish_reason": r["choices"][0].get("finish_reason")}

    def count_tokens(self, text: str) -> int:
        return len(self.llm.tokenize(text.encode("utf-8"), add_bos=False, special=True))


_LOADED: dict[str, LlamaBackend] = {}
_LOAD_LOCK = threading.Lock()
_VERIFIED: dict[str, tuple] = {}     # model id -> ((name, size, mtime)...) verified this process


def default_threads() -> int:
    """About the number of physical cores (logical / 2), at most 8. llama.cpp slows down badly when its threads
    outnumber the cores that are actually free (measured: 4 threads on a busy 4-vCPU machine were > 50x slower than 1)."""
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def unload(mid: str | None = None) -> None:
    with _LOAD_LOCK:
        for k in ([mid] if mid else list(_LOADED)):
            lb = _LOADED.pop(k, None)
            _VERIFIED.pop(k, None)
            if lb is not None:
                try:
                    lb.llm.close()        # free native memory now (avoids llama-cpp's noisy __del__ at shutdown)
                except Exception:  # noqa: BLE001
                    pass


atexit.register(unload)


def verify_installed(mid: str) -> dict:
    """Licence guard + per-file hash check of an installed model (cached per process while files are unchanged)."""
    e = check_allowed(mid)
    rec = _install_record(mid)
    if not rec:
        raise LLMError(f"Model '{mid}' is not installed")
    d = os.path.join(models_dir(), mid)
    want = {f["name"]: f["sha256"] for f in e["files"]}
    if rec.get("files") != want:
        raise LicenceRefused(f"Installed model '{mid}' does not match the pinned file hashes")
    stamp = []
    for name in sorted(want):
        p = os.path.join(d, name)
        if not os.path.isfile(p):
            raise LLMError(f"Installed model '{mid}' is missing {name}; reinstall it")
        st = os.stat(p)
        stamp.append((name, st.st_size, st.st_mtime_ns))
    stamp = tuple(stamp)
    if _VERIFIED.get(mid) != stamp:
        for name in sorted(want):
            if file_sha(os.path.join(d, name)) != want[name]:
                raise LicenceRefused(f"Installed model '{mid}' was modified ({name}); reinstall it")
        _VERIFIED[mid] = stamp
    return rec


def load(mid: str | None = None, threads: int | None = None, n_ctx: int | None = None) -> LlamaBackend:
    mid = mid or (DEFAULT_MODEL if _install_record(DEFAULT_MODEL) else (installed_models() or [None])[0])
    if not mid:
        raise LLMError("No assistant model is installed")
    e = check_allowed(mid)
    threads = max(1, int(threads or default_threads()))
    n_ctx = int(n_ctx or e.get("n_ctx") or 4096)
    with _LOAD_LOCK:
        rec = verify_installed(mid)
        lb = _LOADED.get(mid)
        if lb is not None and lb.info["threads"] == threads and lb.info["n_ctx"] == n_ctx:
            return lb
        eng = engine_info()
        if not eng:
            raise LLMError("llama-cpp-python is not installed")
        from llama_cpp import Llama
        first = os.path.join(models_dir(), mid, e["files"][0]["name"])
        gpu_layers = -1 if eng.get("gpu") else 0
        llm = Llama(model_path=first, n_ctx=n_ctx, n_threads=threads, n_threads_batch=threads, seed=SEED,
                    n_gpu_layers=gpu_layers, verbose=False, logits_all=False)
        info = {"model_id": mid, "model_name": e["name"], "model_sha256": rec["model_sha256"],
                "licence": e["licence"], "engine": f"{eng['name']} {eng['version']}", "gpu_layers": gpu_layers,
                "threads": threads, "n_ctx": n_ctx, **DEFAULT_PARAMS}
        lb = LlamaBackend(mid, info, llm, threading.Lock())
        for old in list(_LOADED.values()):      # keep one model in memory
            try:
                old.llm.close()
            except Exception:  # noqa: BLE001
                pass
        _LOADED.clear()
        _LOADED[mid] = lb
        return lb


# Tests / tools may install a fake backend (no model needed): set_backend_factory(lambda mid: FakeBackend())
_FACTORY: Optional[Callable[[Optional[str]], Backend]] = None


def set_backend_factory(fn: Optional[Callable[[Optional[str]], Backend]]) -> None:
    global _FACTORY
    _FACTORY = fn


def backend(mid: str | None = None, threads: int | None = None) -> Backend:
    if _FACTORY is not None:
        return _FACTORY(mid)
    return load(mid, threads)


def available() -> bool:
    return _FACTORY is not None or bool(engine_info() and installed_models())


if __name__ == "__main__":   # python -m analyser.extract.llm [install <id> | import <id> <file>...]
    import sys
    a = sys.argv[1:]
    if a[:1] == ["install"] and len(a) == 2:
        print(json.dumps(download_model(a[1], progress=lambda d, t: print(f"\r{d}/{t}", end="")), indent=1))
    elif a[:1] == ["import"] and len(a) >= 3:
        print(json.dumps(install_files(a[1], {os.path.basename(p): p for p in a[2:]}), indent=1))
    else:
        print(json.dumps(capabilities(), indent=1))
