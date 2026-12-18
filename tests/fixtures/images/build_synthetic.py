#!/usr/bin/env python3
"""Rebuild the synthetic disk-image fixtures + ground truth (Linux, root, FUSE).

Tools: mkfs.ntfs + ntfs-3g (ntfs-3g), mkfs.vfat + mtools (dosfstools, mtools), mkfs.exfat + mount.exfat-fuse
(exfatprogs, exfat-fuse), mkfs.ext4 + debugfs (e2fsprogs), sfdisk (fdisk), ewfacquire (ewf-tools), gzip.

Ground truth is written from the data this script puts on the disks (never from analyser.image), so the
tests compare the parser against independent expectations.

    sudo python3 tests/fixtures/images/build_synthetic.py
Outputs (gzip -9, next to this file): synth_mbr.raw.gz, synth_gpt_fat32.raw.gz, synth_mbr.E01 (+ .gz),
synth_truth.json.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MiB = 1024 * 1024
T_FIXED = "2023-05-06 07:08:09"          # UTC (container TZ=UTC); FAT stores local == UTC here
T_EPOCH = 1683356889


def run(*cmd, **kw):
    print("+", " ".join(cmd))
    return subprocess.run(cmd, check=True, **kw)


def blob(seed: int, n: int) -> bytes:
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Truth:
    def __init__(self):
        self.entries = []

    def add(self, path, data=None, *, is_dir=False, deleted=False, streams=None, mtime=T_EPOCH, recoverable=True,
            orphan=False, **extra):
        e = {"path": path, "is_dir": is_dir, "deleted": deleted, "orphan": orphan}
        if not is_dir:
            e["size"] = len(data)
            e["sha256"] = sha(data) if recoverable else None
        if streams:
            e["streams"] = {k: sha(v) for k, v in streams.items()}
        if mtime is not None:
            e["mtime"] = mtime
        e.update(extra)
        self.entries.append(e)


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def touch_all(root):
    for dp, dns, fns in os.walk(root, topdown=False):
        for n in fns + dns:
            run("touch", "-h", "-d", T_FIXED + " UTC", os.path.join(dp, n))


# ----------------------------------------------------------------------------------- NTFS

def build_ntfs(img, size, tmp, truth: Truth):
    with open(img, "wb") as f:
        f.truncate(size)
    run("mkfs.ntfs", "-F", "-q", "-f", "-L", "SYNTH_NTFS", "-s", "512", "-c", "4096", img)
    mnt = os.path.join(tmp, "ntfs_mnt")
    os.makedirs(mnt, exist_ok=True)
    run("ntfs-3g", "-o", "streams_interface=windows", img, mnt)
    try:
        docs = os.path.join(mnt, "Users/Ravi/Documents")
        os.makedirs(docs)
        report = blob(1, 10_000)
        notes = b"Meeting notes: transfer at 10:00\r\n" * 40
        zone = b"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://example.invalid/\r\n"
        small = b"tiny resident file\n"
        secret = blob(2, 20_480)
        old_child = b"old folder child content\n" * 20
        orphan = b"orphaned file content - parent will be made unresolvable\n" * 10
        write(os.path.join(docs, "report.docx"), report)
        write(os.path.join(docs, "notes.txt"), notes)
        with open(os.path.join(docs, "notes.txt:Zone.Identifier"), "wb") as f:
            f.write(zone)
        write(os.path.join(mnt, "Users/Ravi/small.txt"), small)
        write(os.path.join(mnt, "Users/Ravi/deleted_secret.txt"), secret)
        write(os.path.join(mnt, "Users/Ravi/OldDir/child.txt"), old_child)
        write(os.path.join(mnt, "Tmp/orphan_me.txt"), orphan)
        # sparse file: 1 byte at 3 MiB
        with open(os.path.join(mnt, "sparse.bin"), "wb") as f:
            f.seek(3 * MiB)
            f.write(b"Z")
        sparse = b"\0" * (3 * MiB) + b"Z"
        touch_all(mnt)
        run("sync")
        os.remove(os.path.join(mnt, "Users/Ravi/deleted_secret.txt"))
        shutil.rmtree(os.path.join(mnt, "Users/Ravi/OldDir"))
        os.remove(os.path.join(mnt, "Tmp/orphan_me.txt"))
        run("sync")
    finally:
        run("fusermount", "-u", mnt)
    # make orphan_me.txt unresolvable: patch the parent sequence in its $FILE_NAME (raw MFT record bytes; the
    # 2-byte update-sequence fixups are at sector ends and are not touched)
    data = bytearray(open(img, "rb").read())
    needle = "orphan_me.txt".encode("utf-16-le")
    hits = 0
    i = data.find(needle)
    while i != -1:
        fn_start = i - 66   # $FILE_NAME content: parent ref (8) ... name length @64, namespace @65, name @66
        if data[fn_start + 64] == len("orphan_me.txt"):
            data[fn_start + 6:fn_start + 8] = (0x7777).to_bytes(2, "little")
            hits += 1
        i = data.find(needle, i + 1)
    assert hits >= 1, "orphan patch failed"
    open(img, "wb").write(bytes(data))
    t = truth
    for d in ("/Users", "/Users/Ravi", "/Users/Ravi/Documents", "/Tmp"):
        t.add(d, is_dir=True)
    t.add("/Users/Ravi/Documents/report.docx", report)
    t.add("/Users/Ravi/Documents/notes.txt", notes, streams={"Zone.Identifier": zone})
    t.add("/Users/Ravi/small.txt", small, resident=True)
    t.add("/sparse.bin", sparse)
    t.add("/Users/Ravi/deleted_secret.txt", secret, deleted=True)
    t.add("/Users/Ravi/OldDir", is_dir=True, deleted=True)
    t.add("/Users/Ravi/OldDir/child.txt", old_child, deleted=True)
    t.add("/[Orphaned files]/orphan_me.txt", orphan, deleted=True, orphan=True)


# ----------------------------------------------------------------------------------- FAT (mtools)

def build_fat(img, size, fat_bits, label, truth: Truth, tmp, cluster_sectors=None):
    with open(img, "wb") as f:
        f.truncate(size)
    cmd = ["mkfs.vfat", "-F", str(fat_bits), "-n", label]
    if cluster_sectors:
        cmd += ["-s", str(cluster_sectors)]
    run(*cmd, img)
    src = os.path.join(tmp, f"fat{fat_bits}_src")
    os.makedirs(src, exist_ok=True)
    files = {
        "Docs/Long File Name Letter.txt": b"Dear Sir,\r\nplease find attached.\r\n" * 30,
        "Docs/A.TXT": b"short 8.3 name\r\n",
        "Docs/Sub Folder/deep.bin": blob(3 + fat_bits, 5000),
        "Photos/holiday photo 2023.jpg": b"\xff\xd8\xff\xe0" + blob(4 + fat_bits, 30_000),
        "GONE.TXT": b"this 8.3 file will be deleted\r\n" * 50,
        "Docs/deleted long name report.pdf": b"%PDF-1.4\n" + blob(5 + fat_bits, 9000),
    }
    for rel, data in files.items():
        write(os.path.join(src, rel), data)
    touch_all(src)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1", TZ="UTC")
    for d in ("Docs", "Docs/Sub Folder", "Photos"):
        run("mmd", "-i", img, "::/" + d, env=env)
    for rel in files:
        run("mcopy", "-m", "-i", img, os.path.join(src, rel), "::/" + rel, env=env)
    for rel in ("GONE.TXT", "Docs/deleted long name report.pdf"):
        run("mdel", "-i", img, "::/" + rel, env=env)
    for d in ("/Docs", "/Docs/Sub Folder", "/Photos"):
        truth.add(d, is_dir=True, mtime=None)
    for rel, data in files.items():
        deleted = rel in ("GONE.TXT", "Docs/deleted long name report.pdf")
        p = "/" + rel
        if rel == "GONE.TXT":
            p = "/_ONE.TXT"   # first character of a deleted 8.3 name is lost
        truth.add(p, data, deleted=deleted)


# ----------------------------------------------------------------------------------- exFAT

def build_exfat(img, size, truth: Truth, tmp):
    with open(img, "wb") as f:
        f.truncate(size)
    run("mkfs.exfat", "-L", "SYNTHEXFAT", img)
    mnt = os.path.join(tmp, "exfat_mnt")
    os.makedirs(mnt, exist_ok=True)
    loop = subprocess.run(["losetup", "-f", "--show", img], check=True, capture_output=True, text=True).stdout.strip()
    try:
        run("mount.exfat-fuse", loop, mnt)
        try:
            keep = b"exFAT keep me\n" * 100
            fragmented_a = blob(7, 40_000)
            gone = blob(8, 12_345)
            write(os.path.join(mnt, "folder/keep.txt"), keep)
            write(os.path.join(mnt, "folder/to be deleted.bin"), gone)
            write(os.path.join(mnt, "Ünïcödé name.dat"), fragmented_a)
            touch_all(mnt)
            run("sync")
            os.remove(os.path.join(mnt, "folder/to be deleted.bin"))
            run("sync")
        finally:
            run("fusermount", "-u", mnt)
    finally:
        run("losetup", "-d", loop)
    truth.add("/folder", is_dir=True)
    truth.add("/folder/keep.txt", keep)
    truth.add("/Ünïcödé name.dat", fragmented_a)
    truth.add("/folder/to be deleted.bin", gone, deleted=True)


# ----------------------------------------------------------------------------------- ext4

def build_ext4(img, size, truth: Truth, tmp):
    src = os.path.join(tmp, "ext_src")
    a = b"ext4 file a\n" * 100
    b = blob(9, 70_000)
    gone = blob(10, 5000)
    write(os.path.join(src, "home/ravi/a.txt"), a)
    write(os.path.join(src, "home/ravi/big.bin"), b)
    write(os.path.join(src, "home/ravi/gone.bin"), gone)
    os.symlink("a.txt", os.path.join(src, "home/ravi/link_to_a"))
    touch_all(src)
    with open(img, "wb") as f:
        f.truncate(size)
    run("mkfs.ext4", "-q", "-F", "-L", "synth_ext4", "-b", "1024", "-d", src, "-E", "lazy_itable_init=0", img)
    run("debugfs", "-w", "-R", "rm /home/ravi/gone.bin", img)
    for d in ("/home", "/home/ravi"):
        truth.add(d, is_dir=True)
    truth.add("/home/ravi/a.txt", a)
    truth.add("/home/ravi/big.bin", b)
    truth.add("/home/ravi/link_to_a", b"a.txt", link_target="a.txt")
    truth.add("/[Orphaned files]/inode-*", gone, deleted=True, orphan=True, recoverable=False)


# ----------------------------------------------------------------------------------- disks

def build_disks(out_dir):
    tmp = tempfile.mkdtemp(prefix="synth_")
    truth = {}
    parts = {}
    t = Truth()
    build_ntfs(os.path.join(tmp, "ntfs.img"), 12 * MiB, tmp, t)
    truth["p1"] = t.entries
    t = Truth()
    build_ext4(os.path.join(tmp, "ext4.img"), 4 * MiB, t, tmp)
    truth["p2"] = t.entries
    t = Truth()
    build_fat(os.path.join(tmp, "fat16.img"), 9 * MiB, 16, "SYNTHFAT16", t, tmp, cluster_sectors=4)
    truth["p5"] = t.entries
    t = Truth()
    build_exfat(os.path.join(tmp, "exfat.img"), 8 * MiB, t, tmp)
    truth["p6"] = t.entries
    t = Truth()
    build_fat(os.path.join(tmp, "fat12.img"), 2 * MiB, 12, "SYNTHFAT12", t, tmp)
    truth["p7"] = t.entries
    # MBR: p1 NTFS (0x07), p2 Linux (0x83), p3 extended (0x0f) with logical p5 FAT16 (0x06), p6 exFAT (0x07),
    # p7 FAT12 (0x01)
    layout = [("ntfs.img", "7"), ("ext4.img", "83"), ("fat16.img", "6"), ("exfat.img", "7"), ("fat12.img", "1")]
    disk = os.path.join(tmp, "synth_mbr.raw")
    total = 1 * MiB + sum(os.path.getsize(os.path.join(tmp, f)) + 1 * MiB for f, _ in layout) + 1 * MiB
    with open(disk, "wb") as f:
        f.truncate(total)
    sizes = [os.path.getsize(os.path.join(tmp, f)) // 512 for f, _ in layout]
    script = "label: dos\nunit: sectors\n"
    script += f"{disk}1 : start=2048, size={sizes[0]}, type=7\n"
    p2 = 2048 + sizes[0] + 2048
    script += f"{disk}2 : start={p2}, size={sizes[1]}, type=83\n"
    ext_start = p2 + sizes[1] + 2048
    ext_size = total // 512 - ext_start - 2048
    script += f"{disk}3 : start={ext_start}, size={ext_size}, type=f\n"
    cur = ext_start
    for n, (s, (_f, typ)) in enumerate(zip(sizes[2:], layout[2:]), start=5):
        cur += 2048
        script += f"{disk}{n} : start={cur}, size={s}, type={typ}\n"
        cur += s
    subprocess.run(["sfdisk", "--no-reread", "--no-tell-kernel", disk], input=script.encode(), check=True)
    dump = subprocess.run(["sfdisk", "-J", disk], capture_output=True, check=True, text=True).stdout
    ptable = json.loads(dump)["partitiontable"]["partitions"]
    with open(disk, "r+b") as d:
        for (fname, _t), p in zip(layout, [x for x in ptable if x["type"] not in ("f", "5")]):
            with open(os.path.join(tmp, fname), "rb") as s:
                data = s.read()
            assert len(data) // 512 <= p["size"], (fname, p)
            d.seek(p["start"] * 512)
            d.write(data)
    meta = {"partitions": ptable}

    # GPT disk with FAT32
    t = Truth()
    fat32 = os.path.join(tmp, "fat32.img")
    build_fat(fat32, 34 * MiB, 32, "SYNTHFAT32", t, tmp, cluster_sectors=1)
    gdisk = os.path.join(tmp, "synth_gpt_fat32.raw")
    with open(gdisk, "wb") as f:
        f.truncate(36 * MiB)
    subprocess.run(["sfdisk", "--no-reread", "--no-tell-kernel", gdisk],
                   input=f"label: gpt\nunit: sectors\nstart=2048, size={34 * MiB // 512}, "
                         f"type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=\"Synth data\"\n".encode(), check=True)
    with open(gdisk, "r+b") as d, open(fat32, "rb") as s:
        d.seek(2048 * 512)
        d.write(s.read())
    gtruth = {"p1": t.entries}

    # EWF (E01) of the MBR disk with acquisition metadata, MD5 + SHA1
    ewf_base = os.path.join(tmp, "synth_mbr")
    run("ewfacquire", "-u", "-t", ewf_base, "-f", "encase6", "-c", "best", "-d", "sha1",
        "-C", "CASE-2023-001", "-D", "Synthetic test disk", "-e", "Test Examiner", "-E", "EV-01",
        "-N", "built by build_synthetic.py", "-m", "fixed", "-M", "physical", "-S", "1.4GiB", disk)

    with open(disk, "rb") as f:
        mbr_bytes = f.read()
    with open(gdisk, "rb") as f:
        gpt_bytes = f.read()
    out = {"synth_mbr.raw": {"size": len(mbr_bytes), "md5": hashlib.md5(mbr_bytes).hexdigest(),
                             "sha1": hashlib.sha1(mbr_bytes).hexdigest(), "sha256": sha(mbr_bytes),
                             "volumes": truth, "layout": meta,
                             "fs": {"p1": "ntfs", "p2": "ext", "p5": "fat", "p6": "exfat", "p7": "fat"}},
           "synth_gpt_fat32.raw": {"size": len(gpt_bytes), "sha256": sha(gpt_bytes), "volumes": gtruth,
                                   "fs": {"p1": "fat"}}}
    for name, data in (("synth_mbr.raw", mbr_bytes), ("synth_gpt_fat32.raw", gpt_bytes)):
        with gzip.open(os.path.join(out_dir, name + ".gz"), "wb", compresslevel=9) as g:
            g.write(data)
    shutil.copy(ewf_base + ".E01", os.path.join(out_dir, "synth_mbr.E01"))
    with open(os.path.join(out_dir, "synth_truth.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, sort_keys=True)
    shutil.rmtree(tmp)


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("run as root (needs loop devices + FUSE)")
    os.environ["TZ"] = "UTC"
    build_disks(sys.argv[1] if len(sys.argv) > 1 else HERE)
