"""Hooks that plug the extra volume systems into volume discovery (analyser/image/volumes.py).

* :func:`disk_source` - whole-disk view: MBR VeraCrypt/TrueCrypt system encryption decrypted in place when a case
  password unlocks it (partition discovery then sees the plaintext partitions).
* :func:`expand` - called for a volume without a recognised file system: Linux md member (single-image assembly
  where possible), LVM2 PV (-> logical volumes), Windows LDM partition (-> dynamic volumes), Storage Spaces pool
  member (reported), VeraCrypt/TrueCrypt (decrypted with a case password, or reported "possibly encrypted").
  Child volumes are returned in ``v._volsys_extra`` and are themselves set up (BitLocker / LUKS / nested LVM ...).

Volume ids are deterministic (parent id + suffix: ``.md1``, ``.lv1``, ``.dyn1``) so locators stay valid.
"""
from __future__ import annotations

import collections
import math

from . import ldm, lvm, mdraid, storagespaces, veracrypt
from .raidmap import MappedSource

MAX_DEPTH = 4
LDM_GPT_TYPES = ("5808c8aa-7e8f-42e0-85d2-e1e90434cfb3", "af9b60a0-1431-4f62-bc68-3311714a69ad")


def _secrets(image) -> list[str]:
    seen, out = set(), []
    for k in [*getattr(image, "passwords", []), *getattr(image, "bitlocker_keys", [])]:
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def fast_entropy(b: bytes) -> float:
    n = len(b)
    if not n:
        return 0.0
    return -sum(c / n * math.log2(c / n) for c in collections.Counter(b).values())


veracrypt.entropy = fast_entropy      # the Counter-based version is ~50x faster than the reference loop


# --------------------------------------------------------------------------- disk level

def reset(image) -> None:
    """Per-discovery state (discovery runs once per include_vss flag; ids must be identical each time)."""
    for a in ("_ldm_done", "_md_members", "_md_built"):
        image.__dict__.pop(a, None)


def disk_source(image):
    """The image itself, or a decrypted whole-disk view (VeraCrypt/TrueCrypt MBR system encryption)."""
    reset(image)
    image.volsys_info = getattr(image, "volsys_info", {})
    try:
        s0 = image.read_at(0, 512)
    except Exception:  # noqa: BLE001
        return image
    loader = veracrypt.boot_loader(s0) if len(s0) == 512 else None
    if not loader:
        return image
    info = {"type": "system_encryption", "boot_loader": loader}
    secrets = _vc_secrets(image)
    if secrets:
        ds, h = veracrypt.unlock_system(image, secrets)
        if ds is not None:
            info.update(h)
            info["unlocked"] = True
            image.volsys_info["system_encryption"] = info
            return ds
        info.update(h)
    info["unlocked"] = False
    info["note"] = (f"{loader} boot loader found: the system drive is probably encrypted (MBR system encryption). "
                    + ("None of the case passwords unlocked it." if secrets else "Add the password to the case "
                                                                              "password list to decrypt it."))
    image.volsys_info["system_encryption"] = info
    return image


# --------------------------------------------------------------------------- volume level

def is_ldm_partition(v) -> bool:
    """MBR type 0x42 / GPT LDM partitions: the first dynamic volume often starts at the partition start, so a
    file system is visible there - the partition is still expanded into its dynamic volumes."""
    return v.scheme in ("mbr", "gpt") and ((v.type or "").lower() == "0x42" or (v.type or "").lower() in LDM_GPT_TYPES)


def expand(image, v, setup, depth: int = 0) -> None:
    """Probe a volume that has no recognised file system. ``setup`` = volumes._setup_volume (for children)."""
    if depth > MAX_DEPTH:
        return
    se = (getattr(image, "volsys_info", None) or {}).get("system_encryption")
    if se and not se.get("unlocked") and depth == 0 and v.scheme in ("mbr", "gpt"):
        v.info["system_encryption"] = {k: se.get(k) for k in ("boot_loader", "note", "tried_secrets")}
        v.info["container_label"] = f"{se.get('boot_loader')} system encryption, locked"
        v.error = se.get("note")
        return
    src = v.source
    extra: list = []
    # 1. Windows dynamic disk (needs the whole disk: the database is outside the 0x42 partition on MBR disks)
    if is_ldm_partition(v) and depth == 0:
        done = getattr(image, "_ldm_done", False)
        if not done:
            image._ldm_done = True
            extra += _ldm_children(image, v, setup, depth)
            if extra and v.fs_type:      # the FS seen at the partition start belongs to the first dynamic volume
                v.info["fs_at_partition_start"] = v.fs_type
                v.fs_type = None
                v.label = None
        else:
            v.info["volume_system"] = {"type": "ldm", "note": "LDM partition of this disk; dynamic volumes are "
                                                              "listed under the first LDM partition"}
        _finish(v, extra)
        return
    # 2. md RAID member
    m = mdraid.probe(src)
    if m is not None:
        extra += _md_children(image, v, m, setup, depth)
        _finish(v, extra)
        return
    # 3. LVM2 physical volume
    pv = lvm.probe(src)
    if pv is not None:
        extra += _lvm_children(image, v, [pv], setup, depth)
        _finish(v, extra)
        return
    # 4. Storage Spaces pool member (detection only)
    ss = storagespaces.probe(src, v.type if v.scheme == "gpt" else None)
    if ss is not None:
        v.info["volume_system"] = ss
        v.info["container_label"] = "Storage Spaces pool member"
        v.error = ss["note"]
        return
    # 5. VeraCrypt / TrueCrypt (or other encryption): decrypt with a case password, or report the heuristic
    if not v.encrypted:
        _veracrypt(image, v)
    _finish(v, extra)


def _finish(v, extra: list) -> None:
    if extra:
        v._volsys_extra = getattr(v, "_volsys_extra", []) + extra


def _child(image, parent, vid: str, source, scheme: str, prefix: str, label: str | None, info: dict,
           setup, depth: int, error: str | None = None):
    from .volumes import Volume
    c = Volume(image, vid, source if source is not None else MappedSource([], vid), offset=None,
               size=source.size if source is not None else 0, scheme=scheme, label=label, parent=parent.id,
               index=0)
    c.info.update(info)
    c.info["display_prefix"] = prefix
    if error or source is None:
        c.error = error or "volume cannot be reconstructed"
        c.info["container_label"] = "not reconstructed"
        return [c]
    setup(image, c)
    out = [c]
    if not c.fs_type and (not c.encrypted or c.unlocked):
        expand(image, c, setup, depth + 1)
    out.extend(getattr(c, "_apfs_extra", []))
    out.extend(getattr(c, "_volsys_extra", []))
    c._volsys_extra = []
    return out


def _md_children(image, v, m: mdraid.MdMember, setup, depth: int) -> list:
    """Single-image md: assemble from the members present in THIS image (RAID-1 / degraded RAID-5 ...)."""
    members = [m]
    for other in getattr(image, "_md_members", []):
        if other.array_uuid == m.array_uuid and other.src is not m.src:
            members.append(other)
    image._md_members = getattr(image, "_md_members", []) + [m]
    v.info["container_label"] = f"md RAID member, RAID-{m.info.get('level')}"
    v.info["volume_system"] = {"type": "md_member", **{k: m.info.get(k) for k in (
        "version", "array_uuid", "name", "level", "raid_disks", "role", "state", "events", "checksum_ok")}}
    if getattr(image, "_md_built", set()) and m.array_uuid in image._md_built:
        return []
    src, rep = mdraid.assemble(members)
    if src is None:
        v.error = (f"md RAID member (array {m.array_uuid}, role {m.role} of {m.info['raid_disks']}, "
                   f"RAID-{m.info['level']}): {rep.get('error', 'cannot be assembled from this image alone')}. "
                   "Add the other member images as one array evidence.")
        return []
    image._md_built = getattr(image, "_md_built", set()) | {m.array_uuid}
    n = len(image._md_built)
    name = rep.get("name") or m.array_uuid[:8]
    lvl = rep["level"]
    prefix = f"md {name} RAID-{lvl}" if lvl != "linear" else f"md {name} linear"
    if rep.get("missing_roles"):
        prefix += " degraded"
    return _child(image, v, f"{v.id}.md{n}", src, "md", prefix, rep.get("name") or None,
                  {"volume_system": rep}, setup, depth)


def _lvm_children(image, v, pvs, setup, depth: int) -> list:
    out = []
    v.info["volume_system"] = {"type": "lvm_pv", **pvs[0].to_dict()}
    v.info["container_label"] = "LVM physical volume"
    n = 0
    for vg in lvm.assemble(pvs):
        for lv in sorted(vg.lvs.values(), key=lambda x: x.name):
            if not lv.visible:
                continue
            n += 1
            src = lv.source()
            info = {"volume_system": {**vg.to_dict(), "logical_volume": lv.to_dict()}}
            out += _child(image, v, f"{v.id}.lv{n}", src, "lvm", f"LVM {vg.name}-{lv.name}", lv.name, info,
                          setup, depth, lv.error)
    return out


def _ldm_children(image, v, setup, depth: int) -> list:
    extra = []
    if v.scheme == "gpt":     # GPT: PRIVHEAD is in the last sector of the "LDM metadata" partition
        from .volumes import parse_gpt
        for p in parse_gpt(image) or []:
            if p.ptype.lower() == LDM_GPT_TYPES[0]:
                extra.append((p.offset + p.size) // 512 - 1)
    disk = ldm.probe(image, tuple(extra))
    if disk is None:
        v.info["volume_system"] = {"type": "ldm", "error": "LDM partition but no PRIVHEAD found"}
        return []
    vols, info = ldm.assemble([disk])
    v.info["volume_system"] = info
    v.info["container_label"] = "Windows dynamic disk (LDM)"
    out = []
    for k, dv in enumerate(vols, 1):
        err = None
        if dv.source is None:
            err = "; ".join(dv.report.get("component_errors", [])) or "dynamic volume cannot be reconstructed"
            if any("missing" in e for e in dv.report.get("component_errors", [])):
                err += " - add the other dynamic disk image(s) as one array evidence"
        out += _child(image, v, f"{v.id}.dyn{k}", dv.source, "ldm", f"Dynamic {dv.name} {dv.report['layout']}",
                      dv.name, {"volume_system": dv.report}, setup, depth, err)
    return out


def _vc_secrets(image) -> list[str]:
    """Case passwords worth trying as VeraCrypt passwords: BitLocker recovery keys and .BEK paths are skipped."""
    import re
    rec = re.compile(r"^\d{6}(-\d{6}){7}$")
    return [s for s in _secrets(image) if not rec.match(s.strip()) and not s.strip().lower().endswith(".bek")]


def _veracrypt(image, v) -> None:
    rep = veracrypt.looks_encrypted(v.source)
    if rep is None:
        return
    secrets = _vc_secrets(image)
    if secrets:
        ds, h = veracrypt.unlock_volume(v.source, secrets, f"VeraCrypt {v.id}")
        if ds is not None:
            from .volumes import detect_fs
            v.encrypted = "veracrypt"
            v.unlocked = True
            v.source = ds
            v.info["encryption"] = {"type": "veracrypt", **{k: val for k, val in h.items() if k != "cipher"}}
            v.fs_type = detect_fs(ds)
            return
        rep["tried_secrets"] = len(secrets)
        rep["unsupported"] = {"kdf": veracrypt.UNSUPPORTED_PRFS, "ciphers": veracrypt.UNSUPPORTED_CIPHERS}
    v.info["possibly_encrypted"] = rep
    v.info["container_label"] = "possibly encrypted"
    v.error = rep["note"] + (f" None of the {len(secrets)} case password(s) decrypted it as VeraCrypt/TrueCrypt "
                             "(AES/Camellia; SHA-512/SHA-256/BLAKE2s/RIPEMD-160/Argon2id)." if secrets else "")


# --------------------------------------------------------------------------- multi-image arrays

def array_children(image, members: list, setup) -> list:
    """Volumes of an 'lvm' / 'ldm' array evidence: PVs or dynamic disks from several images."""
    from .volumes import Volume
    reset(image)
    root = Volume(image, "p1", image, offset=0, size=image.size, scheme="array", index=1)
    root.info["display_prefix"] = "Array members"
    out = []
    pvs = [p for p in (lvm.probe(m) for m in members) if p is not None]
    if pvs:
        out = _lvm_children(image, root, pvs, setup, 0)
        return out
    disks = [d for d in (ldm.probe(m) for m in members) if d is not None]
    if disks:
        vols, info = ldm.assemble(disks)
        image.volsys_info = {**getattr(image, "volsys_info", {}), "ldm": info}
        for k, dv in enumerate(vols, 1):
            err = None if dv.source is not None else "; ".join(dv.report.get("component_errors", []))
            out += _child(image, root, f"dyn{k}", dv.source, "ldm", f"Dynamic {dv.name} {dv.report['layout']}",
                          dv.name, {"volume_system": dv.report}, setup, 0, err)
    return out
