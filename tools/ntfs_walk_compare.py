"""Compare the two NTFS listings on an image: the $MFT walk (default) and the libfsntfs directory walk.

    .venv/bin/python tools/ntfs_walk_compare.py IMAGE [--speed-only] [--old-max-seconds N] [--json OUT]

Read-only. For every NTFS volume: entries/s of each walk, then an entry-for-entry comparison keyed by path
(every FileEntry field: name, dir flag, size, allocation/deleted state, all 8 times, MFT ids, attributes, owner
SID, streams, resident flag, orphan flag, link target, note). Owner SIDs that only the MFT walk resolves (libfsntfs
cannot read a non-resident $Secure:$SII index) are counted separately, not as differences.
``--speed-only`` times the MFT walk only (no libfsntfs walk); ``--old-max-seconds`` stops the libfsntfs walk
after N seconds (speed estimate only, no comparison). Exit status 1 when the listings differ.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _digest(d: dict, skip_sid: bool) -> str:
    d = dict(d)
    if skip_sid:
        d.pop("owner_sid", None)
    return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


def _walk(image: str, mode: str, max_s: float = 0.0):
    os.environ["CA_NTFS_WALK"] = mode
    from analyser.image import open_image
    out: dict = {}
    sids: dict = {}
    t = time.time()
    n = 0
    capped = False
    info = []
    for vol in open_image(image).volumes():
        if vol.fs_type != "ntfs":
            continue
        fs = vol.open_fs()
        for e in fs.walk(include_deleted=True):
            n += 1
            d = e.to_dict()
            k = (vol.id, e.path)
            out[k] = (_digest(d, False), _digest(d, True), d)
            sids[k] = d["owner_sid"]
            if max_s and n % 1000 == 0 and time.time() - t > max_s:
                capped = True
                break
        info.append({"volume": vol.id, "walk": fs.info.get("walk"), "stats": fs.info.get("walk_stats")})
        if capped:
            break
    dt = time.time() - t
    return out, sids, {"mode": mode, "entries": n, "seconds": round(dt, 2),
                       "entries_per_s": round(n / dt) if dt > 0 else None, "capped": capped, "volumes": info}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("image")
    ap.add_argument("--speed-only", action="store_true")
    ap.add_argument("--old-max-seconds", type=float, default=0.0)
    ap.add_argument("--json")
    a = ap.parse_args()
    new, new_sid, sn = _walk(a.image, "mft")
    for k in list(new):                       # keep memory small: drop the full dicts except for reporting
        new[k] = new[k][:2] + (None,)
    rep = {"image": a.image, "mft": sn}
    print(json.dumps(sn))
    rc = 0
    if not a.speed_only:
        old, old_sid, so = _walk(a.image, "libfsntfs", a.old_max_seconds)
        rep["libfsntfs"] = so
        print(json.dumps(so))
        if not so["capped"]:
            only_old = sorted(set(old) - set(new))
            only_new = sorted(set(new) - set(old))
            differ, sid_only = [], 0
            for k in set(old) & set(new):
                if old[k][0] == new[k][0]:
                    continue
                if old_sid[k] is None and new_sid[k] and old[k][1] == new[k][1]:
                    sid_only += 1
                    continue
                differ.append(k)
            rep["comparison"] = {"same_entries": len(set(old) & set(new)) - len(differ), "only_libfsntfs": len(only_old),
                                 "only_mft": len(only_new), "differ": len(differ),
                                 "owner_sid_resolved_only_by_mft_walk": sid_only,
                                 "examples": {"only_libfsntfs": [list(x) for x in only_old[:20]],
                                              "only_mft": [list(x) for x in only_new[:20]],
                                              "differ": [list(x) for x in sorted(differ)[:20]]}}
            print(json.dumps(rep["comparison"]))
            rc = 1 if (only_old or only_new or differ) else 0
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep, f, indent=1)
    return rc


if __name__ == "__main__":
    sys.exit(main())
