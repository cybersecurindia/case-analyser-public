# Face clustering — validation notes

**Status: OPTIONAL investigative aid — NOT identification, not evidence of identity.** Disabled unless OpenCV
(`opencv-python-headless`, already present as a dependency of rapidocr) and the two face models are installed.

Code: `analyser/extract/face_embed.py` (models, licence guard, detection + embedding, clustering),
`analyser/features/faces.py` (indexing job, clusters, labels, review, similar faces, crops, Excel export, API),
`analyser/core/schema_faces.sql`, UI `web/src/features/faces/` (route `/cases/:id/faces`, More views / Tools → Faces).
Tests: `tests/test_faces.py`.

## What it does

1. **Detect** faces in every case picture (`items.category = 'Picture'`; the native from the case store, else its
   stored thumbnail — recorded per face as `source`) with **YuNet 2023mar** (score ≥ 0.90, NMS 0.30) on the picture
   scaled to ≤ 1280 px (EXIF orientation applied). Faces whose shorter side is < 36 working pixels are counted
   (`too_small`) but not embedded — too small to compare.
2. **Align** each face on its 5 landmarks (OpenCV `alignCrop`, 112×112) and compute a 128-d **SFace 2021dec**
   embedding, stored L2-normalised with the model tag (`sface-2021dec:<sha256 prefix>`); embeddings of a different model
   are never compared.
3. **Cluster** (deterministic, numpy only, no HDBSCAN): k = 10 nearest neighbours of every face (ties → lower id);
   keep **mutual** neighbour pairs with cosine ≥ threshold (default **0.40**, range 0.25–0.80); connected components
   (union-find in index order); each component of ≤ 400 faces is then split by **exact average-linkage**
   agglomerative clustering at the same threshold (stops when the best average similarity between two groups is below
   it), which undoes chaining. Larger components are kept unrefined and counted (`unrefined_components`). Clusters of
   ≥ 2 faces are stored largest first; the representative face is the one closest to the centroid; `cohesion` = mean
   cosine to the centroid.
4. **Review**: the examiner names a cluster (free label; or links a person profile when the persons feature is
   installed — absence is handled: the link is refused with a message and a label is used), confirms / rejects single
   faces ("not this person"). **Re-clustering** (new threshold or new pictures) creates a new clustering; labels and
   per-face reviews are carried to the new cluster that holds at least half of the old labelled cluster's non-rejected
   faces (and is not labelled already); the carried link is recorded (`carried_from`).
5. **Find similar faces** to any face: cosine ranking over all faces, banded **strong ≥ 0.50**, **possible ≥ 0.363**,
   weak below. 0.363 is the OpenCV Zoo SFace "same identity" threshold measured on LFW (adult celebrity photos); it is
   **not calibrated** for phone pictures, CCTV, children or the population of any case.

## Audit / exports

Audited: `faces.request`, `faces.index` (counts, models with SHA-256 and licences, detection parameters),
`faces.cluster` (threshold, k, method, model, counts, labels carried, previous clustering), `faces.cluster.label`
(before / after), `faces.member.review`, `faces.similar` (every similar-face query, with threshold and result count),
`faces.export` (file SHA-256), `faces.cancelled`. The Excel export (`exports/face-clusters-*.xlsx`) has a Clusters and
a Faces sheet (item id, path, SHA-256, date, similarity, band, examiner review, face box, face size, analysed from)
and a "Source & integrity" sheet with the caveat, both models (name, SHA-256, licence), detection parameters,
clustering method, threshold, k, counts and the audit-chain head.

## Models / licences

| model | file | SHA-256 | licence |
|---|---|---|---|
| YuNet 2023mar (Shiqi Yu, OpenCV Zoo) | face_detection_yunet_2023mar.onnx (232 589 B) | 8f2383e4…52fa4 | MIT |
| SFace 2021dec (Zhong et al.; OpenCV Zoo) | face_recognition_sface_2021dec.onnx (38 696 353 B) | 0ba9fbfa…34e79 | Apache-2.0 |

Licences verified from `opencv_zoo/models/face_detection_yunet/LICENSE` (MIT) and
`opencv_zoo/models/face_recognition_sface/LICENSE` (Apache-2.0); downloads pinned to the Hugging Face mirrors
`opencv/face_detection_yunet@3cc26e7f`, `opencv/face_recognition_sface@3d708243` and to the SHA-256 above (a mismatching
or modified file is refused). InsightFace / ArcFace / buffalo / antelope / glint / FaceNet / VGGFace weights are refused
by name (non-commercial or unclear licences). Note for legal review: SFace was trained on public face datasets
(see the SFace paper); the weights are published under Apache-2.0 but dataset terms were not reviewed here.

## Accuracy limits and bias (state these in any report)

* Published face-recognition models, including small ones like SFace (MobileFaceNet), perform **unevenly across skin
  tones, ages and genders**; error rates for South-Asian faces, children and older people have not been measured for
  this model by us.
* Accuracy drops sharply for small (< ~64 px), blurred, side-on (> ~45°), occluded (masks, helmets, sunglasses),
  low-light or heavily compressed faces (WhatsApp re-encodes), screenshots of screens and printed photos.
* Two different people (relatives especially) can land in one cluster; one person is often split across several
  clusters (age, beard, glasses). Thresholds trade one error for the other.
* Faces in videos are not analysed (pictures only); thumbnails yield small faces.
* **Every match needs human verification on the original pictures.** A cluster label is the examiner's decision.

## Tests (synthetic only — no pictures of real people)

* Clustering with stubbed embeddings: three synthetic "identities" (random 128-d centres + noise) and 5 outliers →
  3 pure, complete clusters + 5 singletons, identical on repeat; a chain of points is split by average linkage; ties and
  tiny inputs.
* Licence guard and pinned-hash refusal (tampered file).
* Real models (when installed): load, run on non-face synthetic images (0 faces), embedding deterministic.
* API with a fake engine on synthetic solid-colour PNGs: index → clusters → label → person link (when the persons
  feature exists) / refused when absent → reject a face → similar faces ranked → crop → re-cluster carries the label
  and the rejection → Excel source sheet has caveat, model SHA-256 and threshold → audit actions present.

## Needs real-data validation

* Precision / recall of clusters at 0.35 / 0.40 / 0.45 on a consented, representative South-Asian photo set
  (phone photos, WhatsApp-compressed images, group photos), including children and older adults.
* Behaviour on very large cases (> 100 000 faces): similarity search is a brute-force matrix product (≈ 50 MB of
  embeddings per 100 000 faces); clustering's kNN step is O(N²).

## Performance (shared 4-core VM, load average ≈ 22 from other jobs — expect 3–5× faster on an idle machine)

* Detection (YuNet) incl. decode and scaling: 640×480 ≈ 81 ms, 1920×1080 ≈ 347 ms, 4000×3000 ≈ 815 ms per picture.
* Embedding (SFace fp32): ≈ 76 ms per face.
* Clustering 5 000 faces: ≈ 1.5 s.
