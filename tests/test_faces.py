"""Face clustering (analyser/extract/face_embed.py, analyser/features/faces.py).

No pictures of real people are used. The clustering and the API are tested with stubbed embeddings (a fake engine
that turns synthetic solid-colour pictures into embeddings of three made-up "identities"); the real models are only
checked to load and run deterministically on non-face synthetic images, and only when they are installed
(tools/models/faces or ANALYSER_FACE_MODELS) - nothing is downloaded by the test suite."""
from __future__ import annotations

import io
import json
import os
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.extract import face_embed as FE

T0 = 1_700_000_000
RNG_SEED = 7


def _identities(n_ids=3, per=12, noise=0.35, seed=RNG_SEED):
    rng = np.random.default_rng(seed)
    base = rng.normal(size=(n_ids, FE.EMB_DIM))
    X, y = [], []
    for k in range(n_ids):
        for _ in range(per):
            v = base[k] + noise * rng.normal(size=FE.EMB_DIM) * np.linalg.norm(base[k]) / np.sqrt(FE.EMB_DIM)
            X.append(v / np.linalg.norm(v))
            y.append(k)
    return np.asarray(X, np.float32), y


# ------------------------------------------------------------------ clustering
def test_cluster_recovers_identities_deterministically():
    X, y = _identities()
    rng = np.random.default_rng(1)
    out = rng.normal(size=(5, FE.EMB_DIM))
    X = np.vstack([X, (out / np.linalg.norm(out, axis=1, keepdims=True)).astype(np.float32)])
    y = y + [-1] * 5
    a = FE.cluster(X, 0.40)
    b = FE.cluster(X.copy(), 0.40)
    assert a == b
    assert len(a["clusters"]) == 3 and a["singletons"] == 5
    for g in a["clusters"]:
        assert len({y[i] for i in g}) == 1 and len(g) == 12          # pure and complete


def test_average_linkage_splits_a_chain():
    # a chain of points: neighbours are similar, the ends are not -> mutual-kNN joins it, average linkage splits it
    ang = np.linspace(0, 2.2, 30)
    X = np.zeros((30, FE.EMB_DIM), np.float32)
    X[:, 0], X[:, 1] = np.cos(ang), np.sin(ang)
    res = FE.cluster(X, 0.80, k=4)
    assert len(res["clusters"]) >= 2
    for g in res["clusters"]:
        sub = X[g]
        assert float((sub @ sub.T).mean()) >= 0.80 - 1e-6


def test_knn_tie_break_and_small_inputs():
    X = np.eye(4, FE.EMB_DIM, dtype=np.float32)
    idx, sim = FE.knn(X, 2)
    assert idx[0].tolist() == [1, 2]                                  # equal similarity -> lower index first
    assert FE.cluster(np.zeros((0, FE.EMB_DIM), np.float32), 0.4)["clusters"] == []
    assert FE.cluster(X[:1], 0.4)["singletons"] == 1


def test_bands_and_licence_guard():
    assert FE.band(0.7) == "strong" and FE.band(0.4) == "possible" and FE.band(0.1) == "weak"
    for bad in ("w600k_r50_insightface.onnx", "arcface_r100.onnx", "buffalo_l.zip", "facenet512.onnx"):
        with pytest.raises(FE.LicenceRefused):
            FE.check_allowed(bad)
    assert {m["licence"] for m in FE.MODELS.values()} <= FE.ALLOWED_LICENCES
    for m in FE.MODELS.values():
        assert m["revision"] in m["url"] and len(m["sha256"]) == 64


def test_tampered_model_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_FACE_MODELS", str(tmp_path))
    (tmp_path / FE.MODELS["detector"]["file"]).write_bytes(b"not the model")
    with pytest.raises(FE.LicenceRefused, match="pinned SHA-256"):
        FE.model_path("detector")
    with pytest.raises(FE.FaceError):
        FE.import_model(str(tmp_path / FE.MODELS["detector"]["file"]))


# ------------------------------------------------------------------ real models (optional, non-face images only)
def _real_models():
    try:
        return FE.engine_info() and FE.model_path("detector") and FE.model_path("embedder")
    except FE.FaceError:
        return False


@pytest.mark.skipif(not _real_models(), reason="face models / OpenCV not installed")
def test_real_models_load_and_run_on_non_face_images():
    eng = FE.engine()
    w, h = 640, 480
    grad = Image.fromarray(np.tile(np.linspace(0, 255, w, dtype=np.uint8), (h, 1)), "L").convert("RGB")
    t = time.perf_counter()
    faces, info = eng.detect_embed(grad)
    ms = (time.perf_counter() - t) * 1000
    assert faces == [] and info["work_size"] == [w, h]
    assert ms < 5000
    rng = np.random.default_rng(0)
    crop = rng.integers(0, 255, (112, 112, 3), dtype=np.uint8)
    e1 = eng.rec.feature(crop).reshape(-1)
    e2 = eng.rec.feature(crop.copy()).reshape(-1)
    assert e1.shape == (FE.EMB_DIM,) and np.array_equal(e1, e2)       # deterministic


# ------------------------------------------------------------------ API with a stubbed engine
class FakeEngine:
    """Synthetic picture -> one 'face' whose embedding depends on the red channel (identity) and blue (noise)."""
    def __init__(self):
        X, y = _identities(per=4)
        self.X, self.y = X, y

    def detect_embed(self, im):
        r, g, b = im.convert("RGB").getpixel((0, 0))
        if r == 0:
            return [], {"too_small": 1, "work_size": list(im.size), "orig_size": list(im.size)}
        ident, k = r // 50 - 1, b // 10
        v = self.X[ident * 4 + k]
        return [{"x": 0.25, "y": 0.2, "w": 0.5, "h": 0.6, "score": 0.97, "landmarks": [[0.4, 0.4]] * 5,
                 "size_px": 64, "embedding": v}], {"too_small": 0, "work_size": list(im.size),
                                                    "orig_size": list(im.size)}


def _png(rgb):
    buf = io.BytesIO()
    Image.new("RGB", (96, 96), rgb).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    fake = FakeEngine()
    monkeypatch.setattr(FE, "engine", lambda: fake)
    monkeypatch.setattr(FE, "available", lambda: True)
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    case = Case.create(ws, "Faces", "", "QA")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1,'Phone','/x',?, 'done')", (T0,))
    iid = 0
    for ident in range(3):
        for k in range(4):
            iid += 1
            data = _png(((ident + 1) * 50, 0, k * 10))
            sha = case.cas.put_bytes(data, ext="png")
            db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category, size, mtime, status, "
                       "sha256, stored, meta) VALUES (?,1,?,?,'png',0,'Picture',?,?,'ok',?,1,'{}')",
                       (iid, f"ev1:/DCIM/IMG_{iid:03}.png", f"IMG_{iid:03}.png", len(data), T0 + iid, sha))
    iid += 1
    data = _png((0, 0, 0))
    sha = case.cas.put_bytes(data, ext="png")
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category, size, mtime, status, sha256, "
               "stored, meta) VALUES (?,1,'ev1:/DCIM/black.png','black.png','png',0,'Picture',?,?,'ok',?,1,'{}')",
               (iid, len(data), T0, sha))
    db.commit()
    cid = os.path.basename(case.path).removesuffix(".case")
    path = case.path
    case.close()
    return {"ws": ws, "cid": cid, "path": path}


def _wait(client, c, jid):
    for _ in range(400):
        j = client.get(f"/api/cases/{c}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_api_index_cluster_label_review_similar_export(env):
    with TestClient(create_app(env["ws"])) as client:
        c, h = env["cid"], {"X-Examiner": "QA"}
        st = client.get(f"/api/cases/{c}/faces/status").json()
        assert st["pictures"] == 13 and st["faces"] == 0 and "not identification" in st["disclaimer"]
        r = client.post(f"/api/cases/{c}/faces/index", json={"threshold": 0.4}, headers=h).json()
        j = _wait(client, c, r["job_id"])
        assert j["status"] == "done", j
        st = client.get(f"/api/cases/{c}/faces/status").json()
        assert st["scanned"] == 13 and st["faces"] == 12 and st["too_small"] == 1
        assert st["clustering"]["threshold"] == 0.4 and st["clustering"]["models"]["embedder"]["licence"] == "Apache-2.0"
        cl = client.get(f"/api/cases/{c}/faces/clusters").json()
        assert cl["total"] == 3 and all(x["size"] == 4 and x["pictures"] == 4 for x in cl["items"])
        k1 = cl["items"][0]
        det = client.get(f"/api/cases/{c}/faces/clusters/{k1['id']}").json()
        assert len(det["members"]) == 4 and det["members"][0]["vpath"].startswith("ev1:/DCIM/")
        items1 = {m["item_id"] for m in det["members"]}
        # name the cluster; link to a person profile when that feature exists
        u = client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}", json={"label": "Suspect A"}, headers=h).json()
        assert u["label"] == "Suspect A"
        if st["persons_feature"]:
            con0 = Case(env["path"])
            con0.db.execute("INSERT INTO persons(id, name, status, created_at) VALUES (7, 'Person Seven', 'active', 0)")
            con0.db.commit()
            con0.close()
            u = client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}", json={"person_id": 7}, headers=h).json()
            assert u["person"]["name"] == "Person Seven" and u["label"] == "Suspect A"
            assert client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}", json={"person_id": 999},
                              headers=h).status_code == 404
        import analyser.features.faces as FF
        orig = FF.persons_feature
        FF.persons_feature = lambda con: False
        try:
            assert client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}", json={"person_id": 7},
                              headers=h).status_code == 400
        finally:
            FF.persons_feature = orig
        f0 = det["members"][0]["face_id"]
        f3 = det["members"][3]["face_id"]
        assert client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}/members/{f3}", json={"status": "rejected"},
                          headers=h).json()["status"] == "rejected"
        assert client.put(f"/api/cases/{c}/faces/clusters/{k1['id']}/members/{f3}", json={"status": "bad"},
                          headers=h).status_code == 400
        # similar faces: same identity first, ranked, banded
        sim = client.get(f"/api/cases/{c}/faces/similar", params={"face_id": f0, "min_sim": 0.0}).json()
        top3 = [x["item_id"] for x in sim["items"][:3]]
        assert set(top3) <= items1 and sim["items"][0]["band"] in ("strong", "possible")
        assert sim["items"] == sorted(sim["items"], key=lambda x: -x["sim"])
        assert sim["items"][0]["cluster"]["label"] == "Suspect A"
        # faces of one picture + crop
        it = client.get(f"/api/cases/{c}/faces/item/{det['members'][0]['item_id']}").json()
        assert len(it["faces"]) == 1 and it["faces"][0]["cluster"]["label"] == "Suspect A"
        crop = client.get(f"/api/cases/{c}/faces/{f0}/crop", params={"size": 64})
        assert crop.status_code == 200 and crop.headers["content-type"] == "image/jpeg"
        # re-cluster with another threshold: label and review are carried over
        r = client.post(f"/api/cases/{c}/faces/cluster", json={"threshold": 0.45}, headers=h).json()
        assert _wait(client, c, r["job_id"])["status"] == "done"
        cl2 = client.get(f"/api/cases/{c}/faces/clusters", params={"labelled": "1"}).json()
        assert cl2["items"][0]["label"] == "Suspect A" and cl2["items"][0]["carried_from"] == k1["id"]
        assert cl2["items"][0]["rejected"] == 1
        assert client.post(f"/api/cases/{c}/faces/cluster", json={"threshold": 2}, headers=h).status_code == 400
        # export
        ex = client.post(f"/api/cases/{c}/faces/export", json={}, headers=h).json()
        assert ex["clusters"] == 3 and ex["faces"] == 12 and len(ex["sha256"]) == 64
    from openpyxl import load_workbook
    wb = load_workbook(os.path.join(env["path"], "exports", ex["file"]))
    src = {r[0]: r[1] for r in wb["Source & integrity"].iter_rows(values_only=True)}
    assert "NOT an identification" in src["IMPORTANT"] and src["Cosine threshold"] == "0.45"
    assert FE.MODELS["embedder"]["sha256"] in src["Face embedding model"]
    con = Case(env["path"]).db
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'faces.%' ORDER BY id")]
    for a in ("faces.request", "faces.index", "faces.cluster", "faces.cluster.label", "faces.member.review",
              "faces.similar", "faces.export"):
        assert a in acts, (a, acts)
    det = json.loads(con.execute("SELECT detail FROM audit WHERE action='faces.cluster' ORDER BY id DESC").fetchone()[0])
    assert det["threshold"] == 0.45 and det["labels_carried"] == 1


def test_index_refused_without_models(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_FACE_MODELS", str(tmp_path / "none"))
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    case = Case.create(ws, "F", "", "QA")
    cid = os.path.basename(case.path).removesuffix(".case")
    case.close()
    with TestClient(create_app(ws)) as client:
        cap = client.get("/api/faces/capabilities").json()
        assert cap["available"] is False and cap["hint"]
        assert client.post(f"/api/cases/{cid}/faces/index", json={}).status_code == 409
        assert client.get(f"/api/cases/{cid}/faces/clusters").json()["items"] == []
