"""Physical images found inside Oxygen Forensic backups (analyser/ingest/logical/oxygen.py) -> disk-image evidence.

A physical extraction saved by Oxygen holds ONE raw image file inside the backup ZIP (public description, see
docs/validation/oxygen-backup.md). Ingest indexes that member like any other file and flags it with
``meta.oxygen_physical_image``; disk images are not opened automatically inside a container. These endpoints let the
examiner list the flagged members and, as a deliberate and audited action, copy one out of the case into
``<case>/exports/oxygen_physical_images/`` (SHA-256 verified against the indexed hash when the case has one) and
register the copy as disk-image evidence (the normal "Add disk image" path: analyser/api/routes/cases.py).

  GET  /api/cases/{c}/oxygen/physical-images
        -> {items: [{id, vpath, name, size, sha256, signature, note, available, extracted_path}], note}
  POST /api/cases/{c}/oxygen/physical-images/{item_id}/extract   body {add_as_image?: bool, label?, custodian?,
        options?} -> {path, sha256, size, verified, evidence_id?, job_id?}
        audit ``oxygen.physical_image.extract`` (+ the usual ``evidence.add`` of the image registration)

Content is read from the case store, else the original evidence file, else (members not stored in the case) from the
Oxygen backup itself: the parent backup must then be the evidence file on disk; standard ZIP encryption is opened
with the evidence's case passwords. Extraction is synchronous (large images take minutes).
"""
from __future__ import annotations

import hashlib
import json
import os
import zipfile

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of

router = APIRouter()
NOTE = ("Physical images inside Oxygen backups are found by signature / size (heuristic). The Oxygen backup format "
        "is reverse-engineered from public descriptions: compare the image with Oxygen's own extraction report.")
OUT_DIR = ("exports", "oxygen_physical_images")


def _meta(row) -> dict:
    try:
        m = json.loads(row["meta"] or "{}")
    except (TypeError, ValueError):
        return {}
    return m if isinstance(m, dict) else {}


def _target(case_path: str, row) -> str:
    from analyser.api.content import safe_filename
    return os.path.join(case_path, *OUT_DIR, f"item{row['id']}-{safe_filename(row['name'])}")


@router.get("/cases/{c}/oxygen/physical-images")
def list_images(c: str, request: Request):
    from analyser.api.content import locate
    out = []
    with state_of(request).ro(c) as case:
        rows = case.db.execute("SELECT * FROM items WHERE meta LIKE '%oxygen_physical_image%' ORDER BY id").fetchall()
        for r in rows:
            img = _meta(r).get("oxygen_physical_image")
            if not isinstance(img, dict):
                continue
            t = _target(case.path, r)
            out.append({"id": r["id"], "vpath": r["vpath"], "name": r["name"], "size": r["size"],
                        "sha256": r["sha256"], "status": r["status"], "signature": img.get("signature"),
                        "note": img.get("note"), "zip_path": img.get("zip_path"),
                        "available": locate(case, r) is not None or _parent_backup(case, r) is not None,
                        "extracted_path": t if os.path.isfile(t) else None})
    return {"items": out, "note": NOTE}


def _parent_backup(case, row) -> tuple[str, str, list] | None:
    """(OFB path on disk, member name, case passwords) when the parent Oxygen backup is a real evidence file."""
    from analyser.api.content import source_path
    if not row["parent_id"]:
        return None
    p = case.db.execute("SELECT * FROM items WHERE id=?", (row["parent_id"],)).fetchone()
    if p is None:
        return None
    path = source_path(case.db, p)
    member = (_meta(row).get("oxygen_physical_image") or {}).get("zip_path") or _meta(row).get("oxygen_zip_path")
    if not path or not member:
        return None
    ev = case.db.execute("SELECT options FROM evidence WHERE id=?", (row["evidence_id"],)).fetchone()
    try:
        pws = list((json.loads(ev[0] or "{}") or {}).get("passwords") or []) if ev else []
    except (TypeError, ValueError):
        pws = []
    return path, member, pws


def _chunks_from_backup(path: str, member: str, pws: list):
    from analyser.ingest.logical.oxygen import _Members
    with open(path, "rb") as f, zipfile.ZipFile(f) as zf:
        zi = zf.getinfo(member)
        mem = _Members(f, zf, pws)
        rd, close, _aes, why = mem.opener(zi)
        if rd is None:
            raise HTTPException(409, f"The image member is encrypted: {why}")
        try:
            while True:
                b = rd(1 << 20)
                if not b:
                    break
                yield b
        finally:
            close()


@router.post("/cases/{c}/oxygen/physical-images/{item_id}/extract")
def extract(c: str, item_id: int, request: Request, body: dict = Body(default={})):
    from analyser.api.content import iter_range, locate
    from analyser.edition import LICENCE_MESSAGE, licence_ok
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    body = body or {}
    st = state_of(request)
    actor = actor_of(request)
    with st.ro(c) as case:
        row = case.db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Item not found")
        img = _meta(row).get("oxygen_physical_image")
        if not isinstance(img, dict):
            raise HTTPException(400, "This item is not flagged as a physical image inside an Oxygen backup")
        case_path = case.path
        src = locate(case, row)
        backup = None if src is not None else _parent_backup(case, row)
        if src is None and backup is None:
            raise HTTPException(404, "The image content is not stored in the case and the Oxygen backup is not "
                                     "reachable on disk")
        expected = row["sha256"] if row["stored"] or src is not None else None
        target = _target(case_path, row)
        name = row["name"]
    os.makedirs(os.path.dirname(target), exist_ok=True)
    chunks = iter_range(case_path, src, 0, src[2]) if src is not None else _chunks_from_backup(*backup)
    h = hashlib.sha256()
    md5 = hashlib.md5()
    size = 0
    tmp = target + ".part"
    try:
        with open(tmp, "wb") as out:
            for b in chunks:
                out.write(b)
                h.update(b)
                md5.update(b)
                size += len(b)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    sha = h.hexdigest()
    verified = (sha == expected) if expected else None
    if verified is False:
        os.remove(target)
        raise HTTPException(409, f"SHA-256 of the extracted image ({sha}) differs from the indexed item ({expected}); "
                                 "nothing was registered")
    res: dict = {"path": target, "sha256": sha, "md5": md5.hexdigest(), "size": size, "verified": verified,
                 "source": "case store / evidence file" if src is not None else "Oxygen backup on disk"}
    with st.rw(c) as case:
        case.audit("oxygen.physical_image.extract", actor, f"item:{item_id}",
                   {"item": item_id, "name": name, "path": target, "sha256": sha, "md5": res["md5"], "size": size,
                    "verified_against_index": verified, "source": res["source"], "signature": img.get("signature")})
    if body.get("add_as_image"):
        from analyser.api.routes.cases import EvidenceIn, add_evidence_ep
        r = add_evidence_ep(c, EvidenceIn(path=target, kind="image",
                                          label=(body.get("label") or f"{name} (physical image from Oxygen backup)"),
                                          custodian=body.get("custodian"), options=body.get("options") or {}),
                            request)
        res.update({k: v for k, v in r.items() if k in ("evidence_id", "job_id", "queued", "verify_job_id")})
    return res
