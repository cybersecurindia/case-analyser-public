"""Hex-viewer data-structure templates (X-Ways-style): decode the bytes at an offset of an item into named fields.

READ-ONLY. The engine and template format are in :mod:`analyser.core.hextemplates`; built-in templates are JSON
files in ``analyser/data/hex_templates``; examiners add their own (same JSON) to ``<data_dir>/hex_templates``
directly or through these endpoints. Template output is an interpretation (investigative aid), labelled so.

  GET    /api/hex-templates                                   list (built-in + user)
  GET    /api/hex-templates/{tid}                             one template (JSON)
  POST   /api/hex-templates/validate        {template}        -> {errors}
  POST   /api/hex-templates                 {template}        save a user template (cannot replace a built-in)
  DELETE /api/hex-templates/{tid}                             delete a user template
  GET    /api/cases/{c}/items/{iid}/hex-template?template=&offset=   decode
  GET    /api/cases/{c}/items/{iid}/hex-template-suggest?offset=     templates whose signatures match there
"""
from __future__ import annotations

import json
import os
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api import content as cm
from analyser.api.state import actor_of, state_of
from analyser.core import hextemplates as H

router = APIRouter()
SUGGEST_BYTES = 65536


def _summary(t: dict) -> dict:
    return {k: t.get(k) for k in ("id", "name", "category", "description", "source", "applies_at", "max_size",
                                  "endian", "version")}


def _audit(action: str, actor: str | None, tid: str) -> None:
    try:
        with open(os.path.join(H.user_dir(True), "audit.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "action": action, "actor": actor, "template": tid}) + "\n")
    except OSError:
        pass


@router.get("/hex-templates")
def list_templates():
    ts = H.all_templates()
    try:
        udir = H.user_dir(False)
    except Exception:  # noqa: BLE001
        udir = None
    return {"templates": [_summary(t) for t in ts], "user_dir": udir,
            "notice": "Templates interpret bytes (investigative aid); they never modify evidence."}


@router.get("/hex-templates/{tid}")
def get_template(tid: str):
    t = H.get_template(tid)
    if t is None:
        raise HTTPException(404, f"Template not found: {tid}")
    return t


@router.post("/hex-templates/validate")
def validate_template(body: dict = Body(...)):
    t = body.get("template")
    return {"errors": H.validate(t)}


@router.post("/hex-templates")
def save_template(request: Request, body: dict = Body(...)):
    t = body.get("template")
    try:
        path = H.save_user_template(t)
    except H.TemplateError as e:
        raise HTTPException(400, str(e)) from e
    _audit("save", actor_of(request), t["id"])
    return {"ok": True, "id": t["id"], "path": path}


@router.delete("/hex-templates/{tid}")
def delete_template(tid: str, request: Request):
    if not H.delete_user_template(tid):
        raise HTTPException(404, f"User template not found: {tid}")
    _audit("delete", actor_of(request), tid)
    return {"ok": True}


def _read(request: Request, c: str, iid: int, offset: int, length: int) -> tuple[bytes, int]:
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Item not found: {iid}")
        src = cm.require(case, r)
        total = src[2]
        data = cm.read_range(case, src, offset, min(total, offset + length)) if offset < total else b""
    return data, total


@router.get("/cases/{c}/items/{iid}/hex-template")
def decode(c: str, iid: int, request: Request, template: str, offset: int = 0):
    t = H.get_template(template)
    if t is None:
        raise HTTPException(404, f"Template not found: {template}")
    offset = max(0, offset)
    data, total = _read(request, c, iid, offset, int(t.get("max_size", 4096)))
    try:
        out = H.apply(t, data, offset)
    except H.TemplateError as e:
        raise HTTPException(400, str(e)) from e
    out["total"] = total
    out["template"]["source"] = t.get("source")
    return out


@router.get("/cases/{c}/items/{iid}/hex-template-suggest")
def suggest(c: str, iid: int, request: Request, offset: int = 0):
    offset = max(0, offset)
    data, _total = _read(request, c, iid, offset, SUGGEST_BYTES)
    out = []
    for t in H.all_templates():
        if not _has_expect(t["fields"]):
            continue
        try:
            r = H.apply(t, data, offset)
        except H.TemplateError:
            continue
        checked = [f for f in r["fields"] if "ok" in f]
        if checked and r["matches"] and not any(f.get("error") for f in checked):
            out.append({**_summary(t), "checked": len(checked)})
    out.sort(key=lambda x: (-x["checked"], x["name"]))
    return {"offset": offset, "suggestions": out}


def _has_expect(fields) -> bool:
    return any("expect" in f for f in fields)   # only templates with a signature / expected value
