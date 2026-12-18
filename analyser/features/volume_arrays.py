"""RAID / multi-disk arrays as evidence: group member images, test hardware-RAID parameters (Process tools).

Read-only toward evidence: member images are opened read-only; the only file written is the small array
descriptor (``<case>/arrays/<name>.caarray``, see analyser/image/arrays.py), which the examiner then adds as a disk
image in the Process wizard (Sources > "Add as disk image"). Creating a descriptor is audited.

  POST /api/process/arrays/scan        {paths: [image, ...]}
       -> {images: [{path, format, size, error?, members: [...]}], groups: [{kind, id, name, members, complete,
          missing, note}]}   (md superblocks grouped by array UUID, LVM PVs by VG UUID, LDM disks by disk group)
  POST /api/process/arrays/test-raid   {members: [{image, offset?, size?} | null], levels?, chunks?, layouts?,
                                        offsets?, max_candidates?, top?}
       -> ranked hardware-RAID parameter candidates (heuristic aid; see raidmap.test_parameters)
  GET  /api/cases/{c}/process/arrays   -> {arrays: [{path, name, kind, members, created, created_by}]}
  POST /api/cases/{c}/process/arrays   {name, kind: auto|md|raid|lvm|ldm, members: [...], raid?: {...}}
       -> {path, descriptor, probe}  (audit ``array.descriptor.create``)

Reader edition: blocked (paths under /process and /cases/{c}/process are in edition.READER_BLOCKED).
"""
from __future__ import annotations

import datetime as _dt
import os
import re

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of

router = APIRouter()

MAX_IMAGES = 32


def _open(path: str):
    from analyser.image import open_image
    return open_image(path)


def _windows(img) -> list[tuple[str, int, int, str]]:
    """(volume id, offset, size, type) for the whole disk and every MBR/GPT partition (no file-system probing)."""
    from analyser.image import volumes as V
    out = [("disk", 0, img.size, "")]
    parts = V.parse_gpt(img)
    if parts is None:
        try:
            parts = V.parse_mbr(img, img.sector_size or 512)
        except Exception:  # noqa: BLE001
            parts = None
    for p in parts or []:
        if 0 < p.offset < img.size:
            out.append((f"p{p.index}", p.offset, min(p.size, img.size - p.offset), p.ptype))
    return out


def scan_images(paths: list[str]) -> dict:
    from analyser.image import ldm, lvm, mdraid
    from analyser.image._io import RangeSource
    images, groups = [], {}
    for path in paths:
        rec = {"path": path, "members": []}
        try:
            img = _open(path)
        except Exception as e:  # noqa: BLE001
            rec["error"] = f"{type(e).__name__}: {e}"
            images.append(rec)
            continue
        try:
            rec.update(format=img.format, size=img.size)
            for vid, off, size, ptype in _windows(img):
                src = img if vid == "disk" else RangeSource(img, off, size, name=vid)
                base = {"image": os.path.abspath(path), "volume": None if vid == "disk" else vid, "offset": off,
                        "size": size, "partition_type": ptype}
                m = mdraid.probe(src)
                if m is not None:
                    d = {**base, "kind": "md", "group": m.array_uuid, "role": m.role, "state": m.info.get("state"),
                         "level": m.info.get("level"), "raid_disks": m.info.get("raid_disks"),
                         "name": m.info.get("name"), "events": m.info.get("events"), "version": m.info.get("version")}
                    rec["members"].append(d)
                    groups.setdefault(("md", m.array_uuid), []).append(d)
                    continue
                pv = lvm.probe(src)
                if pv is not None:
                    vgs = lvm.assemble([pv])
                    for vg in vgs:
                        d = {**base, "kind": "lvm", "group": str(vg.uuid), "name": vg.name, "pv_uuid": pv.uuid,
                             "pvs_in_vg": len(vg.pv_meta)}
                        rec["members"].append(d)
                        groups.setdefault(("lvm", str(vg.uuid)), []).append(d)
                    continue
                if vid == "disk":
                    dd = ldm.probe(img)
                    if dd is not None:
                        d = {**base, "kind": "ldm", "group": dd.ph.group_id or dd.ph.group_name,
                             "name": dd.ph.group_name, "disk_guid": dd.ph.disk_id,
                             "disks_in_group": len(dd.db.disks)}
                        rec["members"].append(d)
                        groups.setdefault(("ldm", d["group"]), []).append(d)
        finally:
            img.close()
        images.append(rec)
    out = []
    for (kind, gid), mem in sorted(groups.items()):
        g = {"kind": kind, "id": gid, "name": next((m.get("name") for m in mem if m.get("name")), "") or gid,
             "members": mem}
        if kind == "md":
            n = max(m.get("raid_disks") or 0 for m in mem)
            roles = {m["role"] for m in mem if m.get("role") is not None}
            g["missing"] = [r for r in range(n) if r not in roles]
            g["complete"] = not g["missing"]
            lvl = mem[0].get("level")
            g["note"] = ("all members present" if g["complete"] else
                         f"RAID-{lvl}: roles {g['missing']} missing" + (" - can be assembled degraded"
                                                                       if lvl in ("1", "5", "6", "10") and
                                                                       len(g["missing"]) == 1 else ""))
        elif kind == "lvm":
            n = max(m.get("pvs_in_vg") or 0 for m in mem)
            g["complete"] = len({m.get("pv_uuid") for m in mem}) >= n
            g["missing"] = max(0, n - len({m.get("pv_uuid") for m in mem}))
        else:
            n = max(m.get("disks_in_group") or 0 for m in mem)
            g["complete"] = len({m.get("disk_guid") for m in mem}) >= n
            g["missing"] = max(0, n - len({m.get("disk_guid") for m in mem}))
        g["suggested_descriptor"] = {"name": g["name"], "kind": kind,
                                     "members": [{"image": m["image"], "volume": m["volume"], "offset": m["offset"],
                                                  "size": m["size"]} for m in mem]}
        out.append(g)
    return {"images": images, "groups": out,
            "note": "Grouping is by metadata recorded on the member disks (md array UUID, LVM volume-group UUID, "
                    "LDM disk group). Hardware RAID members carry no such metadata: use the parameter test."}


@router.post("/process/arrays/scan")
def api_scan(body: dict = Body(...)):
    paths = [str(p) for p in (body.get("paths") or []) if str(p).strip()]
    if not paths:
        raise HTTPException(400, "paths: give at least one image path")
    if len(paths) > MAX_IMAGES:
        raise HTTPException(400, f"at most {MAX_IMAGES} images per scan")
    for p in paths:
        if not os.path.isfile(p):
            raise HTTPException(400, f"image file not found: {p}")
    return scan_images(paths)


class _View:
    def __init__(self, img, off: int, size: int | None):
        self.img, self.off = img, off
        self.size = max(0, img.size - off if size is None else min(size, img.size - off))

    def read_at(self, o: int, n: int) -> bytes:
        if o >= self.size or n <= 0:
            return b""
        return self.img.read(self.off + o, min(n, self.size - o))


@router.post("/process/arrays/test-raid")
def api_test_raid(body: dict = Body(...)):
    from analyser.image import raidmap
    specs = body.get("members") or []
    if not 2 <= len(specs) <= 8:
        raise HTTPException(400, "members: give 2 to 8 member images (null for a missing member)")
    imgs, members = [], []
    try:
        for s in specs:
            if not s:
                members.append(None)
                continue
            p = s.get("image") if isinstance(s, dict) else str(s)
            if not p or not os.path.isfile(p):
                raise HTTPException(400, f"image file not found: {p}")
            img = _open(p)
            imgs.append(img)
            members.append(_View(img, int((s.get("offset") if isinstance(s, dict) else 0) or 0),
                                 s.get("size") if isinstance(s, dict) else None))
        kw = {}
        for k in ("levels", "chunks", "layouts", "offsets"):
            if body.get(k):
                kw[k] = [int(x) if k in ("chunks", "offsets") else str(x) for x in body[k]]
        res = raidmap.test_parameters(members, max_candidates=min(int(body.get("max_candidates") or 5000), 20000),
                                      top=min(int(body.get("top") or 10), 50), **kw)
        res["members"] = [s if s else None for s in specs]
        return res
    finally:
        for img in imgs:
            img.close()


def _arrays_dir(case_path: str, create: bool = False) -> str:
    d = os.path.join(case_path, "arrays")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


@router.get("/cases/{c}/process/arrays")
def api_list(c: str, request: Request):
    from analyser.image import arrays
    d = _arrays_dir(state_of(request).case_path(c))
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.endswith(arrays.EXT):
                p = os.path.join(d, n)
                try:
                    desc = arrays.load(p)
                except Exception as e:  # noqa: BLE001
                    out.append({"path": p, "error": str(e)})
                    continue
                out.append({"path": p, "name": desc.get("name"), "kind": desc.get("kind"),
                            "members": desc.get("members"), "raid": desc.get("raid"),
                            "created": desc.get("created"), "created_by": desc.get("created_by")})
    return {"arrays": out}


@router.post("/cases/{c}/process/arrays")
def api_create(c: str, request: Request, body: dict = Body(...)):
    from analyser.image import arrays
    from analyser.ingest.image_ingest import probe
    st = state_of(request)
    cpath = st.case_path(c)
    name = str(body.get("name") or "").strip() or "array"
    kind = str(body.get("kind") or "auto").lower()
    if kind not in ("auto", "md", "raid", "lvm", "ldm"):
        raise HTTPException(400, "kind must be auto, md, raid, lvm or ldm")
    members = []
    for m in body.get("members") or []:
        if not m or not (m.get("image") if isinstance(m, dict) else None):
            members.append({"image": None, "label": (m or {}).get("label") if isinstance(m, dict) else None})
            continue
        if not os.path.isfile(m["image"]):
            raise HTTPException(400, f"image file not found: {m['image']}")
        members.append({k: m.get(k) for k in ("image", "volume", "offset", "size", "label") if m.get(k) is not None})
    if len([m for m in members if m.get("image")]) < 1 or len(members) < 2 and kind in ("md", "raid"):
        raise HTTPException(400, "an array needs at least two members (one may be missing for RAID-1/5/10)")
    desc = {"name": name, "kind": kind, "members": members,
            "created": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "created_by": actor_of(request)}
    if kind == "raid":
        r = body.get("raid") or {}
        lvl = str(r.get("level", "5")).replace("raid", "")
        if lvl not in ("0", "1", "4", "5", "6", "10", "linear"):
            raise HTTPException(400, "raid.level must be 0, 1, 4, 5, 6, 10 or linear")
        desc["raid"] = {"level": lvl, "chunk": int(r.get("chunk") or 65536),
                        "layout": str(r.get("layout") or "left-symmetric"),
                        "start_offset": int(r.get("start_offset") or 0), "near": int(r.get("near") or 2)}
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:60] or "array"
    path = os.path.join(_arrays_dir(cpath, True), slug + arrays.EXT)
    k = 2
    while os.path.exists(path):
        path = os.path.join(_arrays_dir(cpath), f"{slug}-{k}{arrays.EXT}")
        k += 1
    arrays.write(path, desc)
    try:
        info = probe(path, {})
    except Exception as e:  # noqa: BLE001 - keep the descriptor; report why it does not open (yet)
        info = {"error": f"{type(e).__name__}: {e}"}
    st.audit(cpath, "array.descriptor.create", actor_of(request), os.path.basename(path),
             {"kind": kind, "name": name, "members": [m.get("image") for m in members], "raid": desc.get("raid")})
    return {"path": path, "descriptor": desc, "probe": info}
