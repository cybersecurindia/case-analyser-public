"""Face detection with landmarks + face embeddings (OPTIONAL investigative aid; docs/validation/faces.md).

INVESTIGATIVE AID - NOT IDENTIFICATION. Two faces with similar embeddings MAY show the same person; every match must
be verified by a person looking at the pictures. Accuracy drops sharply for small, blurred, side-on, masked or
low-light faces, for children and old pictures, and published face-recognition models are known to perform unevenly
across skin tones, ages and genders. Nothing here names anyone.

Models (download on demand, pinned SHA-256, never shipped with the code; ``<app>/tools/models/faces/``,
env ``ANALYSER_FACE_MODELS`` overrides):
  * YuNet 2023mar (MIT, Shiqi Yu, OpenCV Zoo) - face boxes + 5 landmarks, so the face can be aligned;
  * SFace 2021dec (Apache-2.0, Yaoyao Zhong / OpenCV Zoo; MobileFaceNet trained with the SFace loss) -
    128-dimensional embedding of the aligned 112x112 face.
Run with OpenCV's FaceDetectorYN / FaceRecognizerSF (opencv-python-headless, Apache-2.0 - already installed as a
dependency of rapidocr). InsightFace / ArcFace pretrained weights are NOT allowed (non-commercial licence) and are
refused by name.

Similarity = cosine of the L2-normalised embeddings. Reference point (OpenCV Zoo SFace demo, LFW): cosine >= 0.363
"same identity". That threshold was set on adult celebrity photos (LFW) - it is NOT calibrated for CCTV, phone
screenshots or the population of any case; treat every score as a ranking aid only.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import time
import urllib.request
from typing import Callable, Optional

DISCLAIMER = "Face matching — investigative aid, not identification; every match needs human verification"
DISCLAIMER_LONG = (
    "Face clusters and similar-face results are produced by an automatic face-recognition model. They are an "
    "investigative aid for finding pictures to look at, NOT an identification and not evidence of identity. "
    "Accuracy drops for small, blurred, side-on, masked or poorly lit faces, children and old photographs, and "
    "face-recognition models perform unevenly across skin tones, ages and genders. Different people can be grouped "
    "together and one person can be split over several clusters. Every match must be verified by a person "
    "comparing the original pictures; never rely on a score alone.")

EMB_DIM = 128
DET_SCORE = 0.90             # YuNet score threshold
DET_NMS = 0.30
MAX_SIDE = 1280              # pictures are scaled down to this longest side for detection
MIN_FACE_PX = 36             # faces smaller than this (shorter box side, working pixels) are not embedded
SAME_PERSON_REF = 0.363      # OpenCV Zoo SFace cosine threshold on LFW (reference only)
BANDS = ((0.50, "strong"), (0.363, "possible"), (0.0, "weak"))

_HF = "https://huggingface.co/opencv/{repo}/resolve/{rev}/{name}"
MODELS: dict[str, dict] = {
    "detector": {"name": "YuNet face detector (2023mar)", "file": "face_detection_yunet_2023mar.onnx",
                 "repo": "face_detection_yunet", "revision": "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310",
                 "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4", "size": 232589,
                 "licence": "MIT", "attribution": "YuNet, Copyright (c) 2020 Shiqi Yu; OpenCV Zoo "
                 "(https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet), MIT licence."},
    "embedder": {"name": "SFace face recognition (2021dec)", "file": "face_recognition_sface_2021dec.onnx",
                 "repo": "face_recognition_sface", "revision": "3d7082438a6e4551e840c9b2bb60b71e8da4b524",
                 "sha256": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79", "size": 38696353,
                 "licence": "Apache-2.0", "attribution": "SFace (Zhong et al., 'SFace: Sigmoid-Constrained "
                 "Hypersphere Loss for Robust Face Recognition', IEEE TIP 2021, arXiv:2205.12010), contributed by "
                 "Yaoyao Zhong, ONNX conversion by Chengrui Wang; OpenCV Zoo "
                 "(https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface), Apache-2.0."},
}
for _m in MODELS.values():
    _m["url"] = _HF.format(repo=_m["repo"], rev=_m["revision"], name=_m["file"])
ALLOWED_LICENCES = {"MIT", "Apache-2.0"}
DENY_MODEL_PATTERNS = re.compile(r"insightface|arcface|buffalo|antelope|glint|inswapper|ms1m|facenet|vggface", re.I)


class FaceError(Exception):
    pass


class LicenceRefused(FaceError):
    pass


def models_dir() -> str:
    env = os.environ.get("ANALYSER_FACE_MODELS")
    if env:
        return env
    try:
        from analyser.runtime import app_dir
        base = app_dir()
    except Exception:  # noqa: BLE001
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "tools", "models", "faces")


def engine_info() -> Optional[dict]:
    try:
        import cv2
        import numpy  # noqa: F401
        if not (hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")):
            return None
        return {"name": "opencv", "version": cv2.__version__}
    except Exception:  # noqa: BLE001
        return None


def file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def check_allowed(name: str) -> None:
    if DENY_MODEL_PATTERNS.search(name or ""):
        raise LicenceRefused(f"Model '{name}' is not allowed: InsightFace / ArcFace / FaceNet / VGGFace pretrained "
                             f"weights carry non-commercial or unclear licences")


_VERIFIED: dict[str, tuple] = {}


def model_path(kind: str, verify: bool = True) -> Optional[str]:
    m = MODELS[kind]
    check_allowed(m["file"])
    if m["licence"] not in ALLOWED_LICENCES:
        raise LicenceRefused(f"{m['name']}: licence {m['licence']} not allowed")
    p = os.path.join(models_dir(), m["file"])
    if not os.path.isfile(p):
        return None
    if verify:
        st = os.stat(p)
        stamp = (st.st_size, st.st_mtime_ns)
        if _VERIFIED.get(p) != stamp:
            if file_sha(p) != m["sha256"]:
                raise LicenceRefused(f"{m['file']} does not match its pinned SHA-256; delete it and reinstall")
            _VERIFIED[p] = stamp
    return p


def model_info() -> dict:
    return {k: {"name": m["name"], "file": m["file"], "sha256": m["sha256"], "licence": m["licence"],
                "revision": m["revision"]} for k, m in MODELS.items()}


def model_tag() -> str:
    """Short identifier stored with every embedding: embeddings from different models must never be compared."""
    return "sface-2021dec:" + MODELS["embedder"]["sha256"][:16]


def capabilities() -> dict:
    eng = engine_info()
    models = []
    for k, m in MODELS.items():
        p = os.path.join(models_dir(), m["file"])
        models.append({"kind": k, "name": m["name"], "licence": m["licence"], "size": m["size"], "url": m["url"],
                       "sha256": m["sha256"], "installed": os.path.isfile(p), "attribution": m["attribution"]})
    inst = all(x["installed"] for x in models)
    hint = None
    if not eng:
        hint = "Install the optional package 'opencv-python-headless' (requirements-optional.txt) to enable faces."
    elif not inst:
        hint = "Install the face models below (about 39 MB, downloaded once; everything then runs offline)."
    return {"available": bool(eng and inst), "engine": eng, "models": models, "models_dir": models_dir(),
            "hint": hint, "disclaimer": DISCLAIMER, "disclaimer_long": DISCLAIMER_LONG,
            "params": {"det_score": DET_SCORE, "det_nms": DET_NMS, "max_side": MAX_SIDE, "min_face_px": MIN_FACE_PX,
                       "same_person_reference": SAME_PERSON_REF, "bands": [list(b) for b in BANDS]}}


_DL_LOCK = threading.Lock()


def download_models(progress: Callable[[int, int], None] | None = None, actor: str | None = None) -> dict:
    os.makedirs(models_dir(), exist_ok=True)
    total = sum(m["size"] for m in MODELS.values())
    done = 0
    out = {}
    with _DL_LOCK:
        for k, m in MODELS.items():
            check_allowed(m["file"])
            dest = os.path.join(models_dir(), m["file"])
            if os.path.isfile(dest) and file_sha(dest) == m["sha256"]:
                done += m["size"]
                out[k] = m["sha256"]
                continue
            part = dest + ".download"
            req = urllib.request.Request(m["url"], headers={"User-Agent": "CaseAnalyser-model-download"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:   # noqa: S310 - pinned
                    while True:
                        b = r.read(1 << 20)
                        if not b:
                            break
                        f.write(b)
                        done += len(b)
                        if progress:
                            progress(done, total)
                h = file_sha(part)
                if h != m["sha256"]:
                    raise FaceError(f"SHA-256 mismatch for {m['file']}: got {h} - download refused")
                os.replace(part, dest)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            out[k] = m["sha256"]
    _ENGINE.clear()
    return {"models": out, "installed_at": time.time(), "installed_by": actor}


def import_model(path: str) -> str:
    """Copy a locally obtained model file into the models folder if its SHA-256 matches a pinned model."""
    import shutil
    h = file_sha(path)
    for m in MODELS.values():
        if m["sha256"] == h:
            os.makedirs(models_dir(), exist_ok=True)
            shutil.copyfile(path, os.path.join(models_dir(), m["file"]))
            _ENGINE.clear()
            return m["file"]
    raise FaceError("The file does not match any allowed face model (pinned SHA-256)")


# ------------------------------------------------------------------ engine
class FaceEngine:
    def __init__(self):
        import cv2
        det = model_path("detector")
        emb = model_path("embedder")
        if not (det and emb):
            raise FaceError("Face models are not installed")
        self.cv2 = cv2
        self.det = cv2.FaceDetectorYN.create(det, "", (320, 320), DET_SCORE, DET_NMS, 5000)
        self.rec = cv2.FaceRecognizerSF.create(emb, "")
        self.lock = threading.Lock()

    def detect_embed(self, im) -> tuple[list[dict], dict]:
        """PIL image -> ([{x, y, w, h, score, landmarks, size_px, embedding(np.float32[128], unit length)}], info).
        Box / landmark coordinates are fractions of the (orientation-corrected) picture."""
        import numpy as np
        from PIL import Image, ImageOps
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:  # noqa: BLE001
            pass
        rgb = im.convert("RGB")
        W, H = rgb.size
        scale = min(1.0, MAX_SIDE / max(W, H))
        if scale < 1.0:
            rgb = rgb.resize((max(1, round(W * scale)), max(1, round(H * scale))), Image.BILINEAR)
        w, h = rgb.size
        bgr = np.ascontiguousarray(np.asarray(rgb)[:, :, ::-1])
        out = []
        small = 0
        with self.lock:
            self.det.setInputSize((w, h))
            _n, faces = self.det.detect(bgr)
            if faces is None:
                faces = np.zeros((0, 15), np.float32)
            order = sorted(range(len(faces)), key=lambda i: (round(float(faces[i][0])), round(float(faces[i][1]))))
            for i in order:
                f = faces[i]
                bw, bh = float(f[2]), float(f[3])
                if min(bw, bh) < MIN_FACE_PX:
                    small += 1
                    continue
                crop = self.rec.alignCrop(bgr, f)
                e = self.rec.feature(crop).reshape(-1).astype(np.float32)
                n = float(np.linalg.norm(e))
                if not n:
                    continue
                x0, y0 = max(0.0, float(f[0])), max(0.0, float(f[1]))
                x1, y1 = min(float(w), float(f[0]) + bw), min(float(h), float(f[1]) + bh)
                out.append({"x": round(x0 / w, 4), "y": round(y0 / h, 4), "w": round((x1 - x0) / w, 4),
                            "h": round((y1 - y0) / h, 4), "score": round(float(f[14]), 3),
                            "landmarks": [[round(float(f[4 + 2 * j]) / w, 4), round(float(f[5 + 2 * j]) / h, 4)]
                                          for j in range(5)],
                            "size_px": int(round(min(bw, bh) / scale)), "embedding": e / n})
        return out, {"work_size": [w, h], "orig_size": [W, H], "too_small": small}


_ENGINE: dict[str, FaceEngine] = {}
_E_LOCK = threading.Lock()


def engine() -> FaceEngine:
    with _E_LOCK:
        e = _ENGINE.get("e")
        if e is None:
            if not engine_info():
                raise FaceError("OpenCV (opencv-python-headless) is not installed")
            e = FaceEngine()
            _ENGINE["e"] = e
        return e


def available() -> bool:
    try:
        return bool(engine_info() and model_path("detector", verify=False) and model_path("embedder", verify=False))
    except FaceError:
        return False


def band(sim: float) -> str:
    for t, name in BANDS:
        if sim >= t:
            return name
    return "weak"


# ------------------------------------------------------------------ clustering (numpy only, deterministic)
def knn(emb, k: int = 10, block: int = 2048):
    """Top-k neighbours (excluding self) of every row: (idx[N,k], sim[N,k]); ties broken by lower index."""
    import numpy as np
    n = emb.shape[0]
    k = max(0, min(k, n - 1))
    idx = np.zeros((n, k), np.int64)
    sim = np.zeros((n, k), np.float32)
    if k == 0:
        return idx, sim
    for s in range(0, n, block):
        S = emb[s:s + block] @ emb.T
        for r in range(S.shape[0]):
            S[r, s + r] = -np.inf
        part = np.argpartition(-S, k - 1, axis=1)[:, :k] if k < n else np.argsort(-S, axis=1)[:, :k]
        for r in range(S.shape[0]):
            cand = part[r]
            vals = S[r, cand]
            o = np.lexsort((cand, -vals))
            idx[s + r] = cand[o]
            sim[s + r] = vals[o]
    return idx, sim


def _average_linkage(E, threshold: float) -> list[list[int]]:
    """Exact average-linkage agglomerative clustering of a small set; stops when the best average cosine
    similarity between two clusters falls below threshold. Ties: lowest (i, j)."""
    import numpy as np
    m = E.shape[0]
    S = (E @ E.T).astype(np.float64)
    np.fill_diagonal(S, -np.inf)
    sizes = np.ones(m)
    alive = np.ones(m, bool)
    members = [[i] for i in range(m)]
    while True:
        flat = int(np.argmax(S))
        i, j = divmod(flat, m)
        if not np.isfinite(S[i, j]) or S[i, j] < threshold:
            break
        a, b = min(i, j), max(i, j)
        na, nb = sizes[a], sizes[b]
        S[a, :] = (na * S[a, :] + nb * S[b, :]) / (na + nb)
        S[:, a] = S[a, :]
        S[a, a] = -np.inf
        S[b, :] = -np.inf
        S[:, b] = -np.inf
        sizes[a] = na + nb
        alive[b] = False
        members[a] += members[b]
        members[b] = []
    return [sorted(members[i]) for i in range(m) if alive[i]]


REFINE_MAX = 400


def cluster(emb, threshold: float, k: int = 10) -> dict:
    """Deterministic face clustering:
      1. k-nearest-neighbour graph; keep MUTUAL neighbour pairs with cosine >= threshold (limits chaining);
      2. connected components (union-find, edges in index order);
      3. each component up to REFINE_MAX faces is split with exact average-linkage at the same threshold.
    Returns {clusters: [[row indices]] (size >= 2, largest first), singletons, unrefined_components}."""
    import numpy as np
    n = emb.shape[0]
    if n == 0:
        return {"clusters": [], "singletons": 0, "unrefined": 0}
    idx, sim = knn(emb, k)
    nbr = [set(idx[i][sim[i] >= threshold].tolist()) for i in range(n)]
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for i in range(n):
        for j in sorted(nbr[i]):
            if j > i and i in nbr[j]:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    comps: dict[int, list[int]] = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    out, unrefined = [], 0
    for root in sorted(comps):
        c = comps[root]
        if len(c) < 2:
            continue
        if len(c) <= REFINE_MAX:
            for sub in _average_linkage(emb[c], threshold):
                if len(sub) >= 2:
                    out.append([c[x] for x in sub])
        else:
            unrefined += 1
            out.append(c)
    out.sort(key=lambda g: (-len(g), g[0]))
    clustered = sum(len(g) for g in out)
    return {"clusters": out, "singletons": n - clustered, "unrefined": unrefined}


def to_blob(v) -> bytes:
    import numpy as np
    return np.asarray(v, dtype="<f4").tobytes()


def from_blob(b: bytes):
    import numpy as np
    return np.frombuffer(b, dtype="<f4")


def crop_jpeg(data: bytes, box: dict, size: int = 128, margin: float = 0.25) -> bytes:
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:  # noqa: BLE001
        pass
    im = im.convert("RGB")
    W, H = im.size
    x, y, w, h = box["x"] * W, box["y"] * H, box["w"] * W, box["h"] * H
    side = max(w, h) * (1 + 2 * margin)
    cx, cy = x + w / 2, y + h / 2
    l, t = max(0, int(cx - side / 2)), max(0, int(cy - side / 2))
    r, b = min(W, int(cx + side / 2)), min(H, int(cy + side / 2))
    c = im.crop((l, t, max(r, l + 1), max(b, t + 1)))
    c.thumbnail((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    c.save(buf, "JPEG", quality=85)
    return buf.getvalue()
