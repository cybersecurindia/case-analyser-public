"""Read-only image read benchmark - run it on the examiner's own machine against a real E01 to see what the disk
and the image format cost (docs/validation/image-read-performance.md).

    python tools/bench_image_read.py D:\\evidence\\disk.E01                 # walk + small files + random + sequential
    python tools/bench_image_read.py disk.E01 --walk-limit 200000 --seq-mb 512
    CA_IMAGE_CACHE_MB=0 python tools/bench_image_read.py disk.E01          # same with the read cache off

Nothing is written to the image or next to it; results are printed as JSON lines. Times include the operating
system's file cache: run twice (or reboot / unplug the drive) to see cold-disk numbers.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--walk-limit", type=int, default=100000, help="stop the file-system walk after N entries")
    ap.add_argument("--files", type=int, default=300, help="small files (< 64 KiB) to read in full")
    ap.add_argument("--random", type=int, default=1000, help="random 4 KiB reads")
    ap.add_argument("--seq-mb", type=int, default=256, help="MiB to read sequentially (1 MiB reads)")
    a = ap.parse_args()

    from analyser.image import open_image
    from analyser.image.blockcache import default_cache_bytes
    img = open_image(a.image)
    calls = {"n": 0, "bytes": 0}
    raw = img._b.read

    def counted(o, n):
        calls["n"] += 1
        calls["bytes"] += n
        return raw(o, n)
    img._b.read = counted
    cache = getattr(img, "_cache", None)

    def out(phase, t0, c0, **kw):
        dt = time.time() - t0
        rec = {"phase": phase, "seconds": round(dt, 3), "format_reads": calls["n"] - c0[0],
               "format_MB": round((calls["bytes"] - c0[1]) / 1e6, 1), **kw}
        print(json.dumps(rec), flush=True)
        return dt

    print(json.dumps({"image": os.path.basename(a.image), "format": img.format, "media_size": img.size,
                      "segments": len(img.segments), "cache_MB": (default_cache_bytes() >> 20) if cache else 0,
                      "cache_block": cache.block if cache else None}), flush=True)
    vols = [v for v in img.volumes() if v.open_fs() is not None]
    if not vols:
        print(json.dumps({"error": "no readable file system"}))
        return 1
    vol = max(vols, key=lambda v: v.size)
    fs = vol.open_fs()
    small = []
    t0, c0 = time.time(), (calls["n"], calls["bytes"])
    n = 0
    for e in fs.walk():
        n += 1
        if not e.is_dir and e.size and e.size < 65536 and len(small) < 200000:
            small.append(e)
        if n >= a.walk_limit:
            break
    dt = out("walk", t0, c0, volume=vol.id, fs=fs.fs_type, entries=n)
    print(json.dumps({"walk_entries_per_s": round(n / dt) if dt else None}), flush=True)

    r = random.Random(1)
    sample = r.sample(small, min(a.files, len(small)))
    t0, c0 = time.time(), (calls["n"], calls["bytes"])
    h = hashlib.sha256()
    for e in sample:
        with e.open() as f:
            h.update(f.read())
    dt = out("small_files", t0, c0, files=len(sample))
    print(json.dumps({"ms_per_small_file": round(dt / max(1, len(sample)) * 1000, 2)}), flush=True)

    t0, c0 = time.time(), (calls["n"], calls["bytes"])
    for _ in range(a.random):
        img.read(r.randrange(0, max(1, img.size - 4096)) & ~511, 4096)
    dt = out("random_4KiB", t0, c0, reads=a.random)
    print(json.dumps({"ms_per_random_read": round(dt / max(1, a.random) * 1000, 3)}), flush=True)

    t0, c0 = time.time(), (calls["n"], calls["bytes"])
    off, end = img.size // 3, min(img.size, img.size // 3 + a.seq_mb * 1048576)
    while off < end:
        off += len(img.read(off, 1048576)) or 1
    dt = out("sequential_1MiB", t0, c0)
    print(json.dumps({"sequential_MB_per_s": round(a.seq_mb * 1.048576 / dt, 1) if dt else None}), flush=True)
    img.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
