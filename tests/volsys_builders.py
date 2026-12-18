"""Synthetic test images for the volume systems (md RAID, LVM2, Windows LDM, VeraCrypt, hardware RAID).

Everything is generated in memory from fixed seeds (deterministic, no real data). The writers are written
independently of the readers in analyser/image (they follow the published layouts directly); where a reference
tool exists in the development environment (mdadm --examine, cryptsetup tcryptDump, pyvslvm) the tests also
cross-check against it.
"""
from __future__ import annotations

import hashlib
import struct
import uuid
import zlib

SECTOR = 512


def prng(seed: str, n: int) -> bytes:
    out = bytearray()
    k = 0
    while len(out) < n:
        out += hashlib.sha256(f"{seed}:{k}".encode()).digest()
        k += 1
    return bytes(out[:n])


# ============================================================================ FAT16

def fat16(files: dict[str, bytes], size: int = 4 << 20, label: str = "SYNTH") -> bytes:
    """FAT16 volume (1 sector/cluster) with 8.3 files in the root directory, contiguous clusters."""
    total = size // SECTOR
    reserved, nfats, root_entries = 1, 2, 512
    root_secs = root_entries * 32 // SECTOR
    clusters = total - reserved - root_secs
    fatsz = -(-((clusters + 2) * 2) // SECTOR)
    clusters = total - reserved - root_secs - nfats * fatsz
    assert 4085 <= clusters < 65525
    bs = bytearray(SECTOR)
    bs[0:3] = b"\xEB\x3C\x90"
    bs[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, SECTOR, 1, reserved, nfats, root_entries, total if total < 65536 else 0,
                     0xF8, fatsz, 63, 255, 0, total if total >= 65536 else 0)
    bs[36] = 0x80
    bs[38] = 0x29
    struct.pack_into("<I", bs, 39, 0x12345678)
    bs[43:54] = label.encode().ljust(11)[:11]
    bs[54:62] = b"FAT16   "
    bs[510:512] = b"\x55\xaa"
    img = bytearray(size)
    img[0:SECTOR] = bs
    fat = bytearray(fatsz * SECTOR)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
    root = bytearray(root_secs * SECTOR)
    vol = bytearray(32)
    vol[0:11] = label.encode().ljust(11)[:11]
    vol[11] = 0x08
    root[0:32] = vol
    data0 = reserved + nfats * fatsz + root_secs
    nxt = 2
    for i, (name, data) in enumerate(sorted(files.items())):
        stem, _, ext = name.upper().partition(".")
        n = max(1, -(-len(data) // SECTOR))
        first = nxt if data else 0
        if data:
            for c in range(nxt, nxt + n):
                struct.pack_into("<H", fat, c * 2, c + 1 if c < nxt + n - 1 else 0xFFFF)
            off = (data0 + nxt - 2) * SECTOR
            img[off:off + len(data)] = data
            nxt += n
        e = bytearray(32)
        e[0:11] = (stem.ljust(8)[:8] + ext.ljust(3)[:3]).encode()
        e[11] = 0x20
        struct.pack_into("<HHHHHHHI", e, 14, 0x6000, 0x5A21, 0x5A21, 0, 0x6000, 0x5A21, first, len(data))
        root[(i + 1) * 32:(i + 2) * 32] = e
    for k in range(nfats):
        off = (reserved + k * fatsz) * SECTOR
        img[off:off + len(fat)] = fat
    off = (reserved + nfats * fatsz) * SECTOR
    img[off:off + len(root)] = root
    return bytes(img)


def sample_files(tag: str, n: int = 4) -> dict[str, bytes]:
    return {f"F{tag[:4].upper()}{i}.BIN": prng(f"{tag}-{i}", 3000 + 7919 * i) for i in range(n)}


def mbr(parts: list[tuple[int, int, int]], size: int) -> bytearray:
    """Disk with an MBR: parts = [(type, start_lba, count)]."""
    d = bytearray(size)
    for i, (t, lba, cnt) in enumerate(parts):
        e = 446 + 16 * i
        d[e + 4] = t
        struct.pack_into("<II", d, e + 8, lba, cnt)
    d[510:512] = b"\x55\xaa"
    return d


# ============================================================================ RAID writers (inverse mappings)

def raid_split(level: str, data: bytes, n: int, chunk: int, layout: str = "left-symmetric",
               near: int = 2) -> list[bytearray]:
    """Distribute ``data`` over n member data areas like md / a hardware controller would."""
    nchunks = -(-len(data) // chunk)
    data = data + b"\0" * (nchunks * chunk - len(data))
    ch = [data[i * chunk:(i + 1) * chunk] for i in range(nchunks)]
    if level == "0":
        rows = -(-nchunks // n)
        mem = [bytearray(rows * chunk) for _ in range(n)]
        for c, b in enumerate(ch):
            mem[c % n][(c // n) * chunk:(c // n + 1) * chunk] = b
        return mem
    if level == "1":
        return [bytearray(data) for _ in range(n)]
    if level == "10":
        rows = -(-(nchunks * near) // n)
        mem = [bytearray(rows * chunk) for _ in range(n)]
        for c, b in enumerate(ch):
            for k in range(near):
                p = c * near + k
                mem[p % n][(p // n) * chunk:(p // n + 1) * chunk] = b
        return mem
    if level == "5":
        dd = n - 1
        rows = -(-nchunks // dd)
        mem = [bytearray(rows * chunk) for _ in range(n)]
        for r in range(rows):
            if layout.startswith("left"):
                pd = dd - (r % n)
            else:
                pd = r % n
            par = 0
            for i in range(dd):
                c = r * dd + i
                b = ch[c] if c < nchunks else b"\0" * chunk
                if layout.endswith("symmetric") and not layout.endswith("asymmetric"):
                    disk = (pd + 1 + i) % n
                else:
                    disk = i + 1 if i >= pd else i
                mem[disk][r * chunk:(r + 1) * chunk] = b
                par ^= int.from_bytes(b, "little")
            mem[pd][r * chunk:(r + 1) * chunk] = par.to_bytes(chunk, "little")
        return mem
    raise ValueError(level)


# ============================================================================ md superblocks

def md_sb_v1(*, array_uuid: bytes, name: str, level: int, layout: int, chunk_sectors: int, raid_disks: int,
             size_sectors: int, data_offset: int, data_size: int, super_offset: int, dev_number: int,
             roles: list[int], events: int = 10, dev_uuid: bytes | None = None) -> bytes:
    sb = bytearray(4096)
    struct.pack_into("<IIII", sb, 0, 0xA92B4EFC, 1, 0, 0)
    sb[16:32] = array_uuid
    sb[32:64] = name.encode().ljust(32, b"\0")
    struct.pack_into("<Q", sb, 64, 1700000000)
    struct.pack_into("<iI", sb, 72, level, layout)
    struct.pack_into("<QII", sb, 80, size_sectors, chunk_sectors, raid_disks)
    struct.pack_into("<QQQQ", sb, 128, data_offset, data_size, super_offset, 0)
    struct.pack_into("<I", sb, 160, dev_number)
    sb[168:184] = dev_uuid or hashlib.md5(array_uuid + bytes([dev_number])).digest()
    struct.pack_into("<QQQ", sb, 192, 1700000100, events, 0xFFFFFFFFFFFFFFFF)
    max_dev = max(len(roles), 1)
    struct.pack_into("<I", sb, 220, max_dev)
    for i, r in enumerate(roles):
        struct.pack_into("<H", sb, 256 + 2 * i, r)
    nbytes = 256 + 2 * max_dev
    s = sum(struct.unpack_from(f"<{nbytes // 4}I", sb, 0))
    if nbytes % 4:
        s += struct.unpack_from("<H", sb, nbytes - 2)[0]
    s = ((s & 0xFFFFFFFF) + (s >> 32)) & 0xFFFFFFFF
    struct.pack_into("<I", sb, 216, s)
    return bytes(sb)


def md_array(level: str, payload: bytes, n: int, *, chunk: int = 65536, layout: int = 2, version: str = "1.2",
             name: str = "synth:0", seed: str = "md") -> tuple[list[bytes], bytes]:
    """md array members (bytes) holding ``payload`` as the array content. Returns (members, array_uuid)."""
    lname = {"0": 0, "1": 1, "5": 5, "10": 10}[level]
    lay_name = {0: "left-asymmetric", 1: "right-asymmetric", 2: "left-symmetric", 3: "right-symmetric"}[layout] \
        if level == "5" else "left-symmetric"
    md_layout = layout if level == "5" else (0x102 if level == "10" else 0)
    areas = raid_split(level, payload, n, chunk, lay_name)
    area = max(len(a) for a in areas)
    area = -(-area // chunk) * chunk
    auuid = hashlib.md5(seed.encode()).digest()
    members = []
    if version == "1.2":
        data_off = 2048 * SECTOR        # 1 MiB
        total = data_off + area
        sb_off = 4096
    elif version == "0.90":
        data_off = 0
        total = -(-(area + 128 * 1024) // 65536) * 65536
        sb_off = (total & ~(65536 - 1)) - 65536
    else:
        raise ValueError(version)
    for k, a in enumerate(areas):
        d = bytearray(total)
        d[data_off:data_off + len(a)] = a
        if version == "1.2":
            sb = md_sb_v1(array_uuid=auuid, name=name, level=lname, layout=md_layout, chunk_sectors=chunk // SECTOR,
                          raid_disks=n, size_sectors=area // SECTOR, data_offset=data_off // SECTOR,
                          data_size=area // SECTOR, super_offset=sb_off // SECTOR, dev_number=k,
                          roles=list(range(n)))
        else:
            sb = md_sb_v090(auuid, lname, md_layout, chunk, n, area // 1024, k)
        d[sb_off:sb_off + len(sb)] = sb
        members.append(bytes(d))
    return members, auuid


def md_sb_v090(auuid: bytes, level: int, layout: int, chunk: int, n: int, size_kb: int, k: int) -> bytes:
    w = [0] * 1024
    w[0], w[1], w[2], w[3] = 0xA92B4EFC, 0, 90, 0
    u = struct.unpack("<IIII", auuid)
    w[5], w[13], w[14], w[15] = u
    w[6] = 1700000000
    w[7] = level & 0xFFFFFFFF
    w[8], w[9], w[10] = size_kb, n, n
    w[32] = 1700000100
    w[34] = w[35] = n
    w[39], w[40] = 10, 0
    w[64], w[65] = layout, chunk
    for i in range(n):
        base = 128 + 32 * i
        w[base:base + 5] = [i, 9, i, i, 6]
    w[992:997] = [k, 9, k, k, 6]
    s = sum(w)
    w[38] = ((s & 0xFFFFFFFF) + (s >> 32)) & 0xFFFFFFFF
    return struct.pack("<1024I", *w)


# ============================================================================ LVM2

INITIAL_CRC = 0xF597A6CF


def _lcrc(b: bytes) -> int:
    return zlib.crc32(b, INITIAL_CRC ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


def lvm_uuid(seed: str) -> str:
    alpha = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    h = hashlib.sha256(seed.encode()).digest()
    return "".join(alpha[b % 62] for b in h[:32])


def dash(u: str) -> str:
    return "-".join((u[0:6], u[6:10], u[10:14], u[14:18], u[18:22], u[22:26], u[26:32]))


def lvm_pv(size: int, pv_uuid: str, metadata_text: str, pe_start_sectors: int = 2048) -> bytearray:
    """PV with label in sector 1, one metadata area at 4096 (size up to pe_start), metadata text at +512."""
    d = bytearray(size)
    mda_off, mda_size = 4096, pe_start_sectors * SECTOR - 4096
    lab = bytearray(SECTOR)
    lab[0:8] = b"LABELONE"
    struct.pack_into("<QII", lab, 8, 1, 0, 32)
    lab[24:32] = b"LVM2 001"
    p = 32
    lab[p:p + 32] = pv_uuid.encode()
    struct.pack_into("<Q", lab, p + 32, size)
    p += 40
    struct.pack_into("<QQQQ", lab, p, pe_start_sectors * SECTOR, 0, 0, 0)
    p += 32
    struct.pack_into("<QQQQ", lab, p, mda_off, mda_size, 0, 0)
    struct.pack_into("<I", lab, 16, _lcrc(bytes(lab[20:SECTOR])))
    d[SECTOR:2 * SECTOR] = lab
    text = metadata_text.encode() + b"\0"
    h = bytearray(SECTOR)
    h[4:20] = b" LVM2 x[5A%r0N*>"
    struct.pack_into("<IQQ", h, 20, 1, mda_off, mda_size)
    struct.pack_into("<QQII", h, 40, SECTOR, len(text) - 1, _lcrc(text[:-1]), 0)
    struct.pack_into("<I", h, 0, _lcrc(bytes(h[4:SECTOR])))
    d[mda_off:mda_off + SECTOR] = h
    d[mda_off + SECTOR:mda_off + SECTOR + len(text)] = text
    return d


# ============================================================================ Windows LDM

def _vn(v: int) -> bytes:
    b = v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")
    return bytes([len(b)]) + b


def _vs(s: str | bytes) -> bytes:
    b = s.encode("latin-1") if isinstance(s, str) else s
    return bytes([len(b)]) + b


def ldm_vblk_body(kind: str, **f) -> tuple[int, int, bytes]:
    """(type, flags, body from 0x18) laid out as the LDM VBLK readers expect."""
    if kind == "disk":                       # DSK3: objid, name, guid string
        return 0x34, 0, _vn(f["id"]) + _vs(f["name"]) + _vs(f["guid"]) + _vs("") + b"\0" * 12
    if kind == "vol":                        # VOL5
        body = _vn(f["id"]) + _vs(f["name"]) + _vs(f.get("vtype", "gen")) + _vs("")
        body += b"ACTIVE".ljust(14, b"\0") + b"\0" * 7       # state (14) + fixed to 0x2D
        body += _vn(f["children"]) + b"\0" * 16              # children; fixed to 0x3D
        body += _vn(f["size"]) + b"\0" * 4 + bytes([f.get("ptype", 7)]) + uuid.UUID(f["guid"]).bytes
        body += b"\0" * 8
        return 0x51, 0, body
    if kind == "comp":                       # CMP3
        flags = 0x10 if f.get("chunk") else 0
        body = _vn(f["id"]) + _vs(f["name"]) + _vs("ACTIVE") + bytes([f["ctype"]]) + b"\0" * 4
        body += _vn(f["children"]) + b"\0" * 16 + _vn(f["parent"])
        if flags:
            body += b"\0" + _vn(f["chunk"]) + _vn(f["columns"])
        return 0x32, flags, body + b"\0" * 8
    if kind == "part":                       # PRT3
        flags = 0x08 if "index" in f else 0
        body = _vn(f["id"]) + _vs(f["name"]) + b"\0" * 12 + struct.pack(">QQ", f["start"], f["voff"])
        body += _vn(f["size"]) + _vn(f["parent"]) + _vn(f["disk"])
        if flags:
            body += bytes([1, f["index"]])
        return 0x33, flags, body + b"\0" * 8
    raise ValueError(kind)


def ldm_disk(size_sectors: int, disk_guid: str, records: list[tuple[str, dict]], *, group: str = "SynthDg0",
             logical_start: int = 63, vblk_size: int = 128, into: bytearray | None = None) -> bytearray:
    """MBR dynamic disk: partition 0x42 over the disk, database in the last 2048 sectors."""
    size = size_sectors * SECTOR
    d = into if into is not None else bytearray(size)
    d[0:SECTOR] = mbr([(0x42, 63, size_sectors - 63)], SECTOR)
    cfg = size_sectors - 2048
    ph = bytearray(SECTOR)
    ph[0:8] = b"PRIVHEAD"
    struct.pack_into(">HH", ph, 0x0C, 2, 11)
    ph[0x30:0x30 + len(disk_guid)] = disk_guid.encode()
    ph[0xB0:0xB0 + 36] = str(uuid.UUID(hashlib.md5(group.encode()).hexdigest())).encode()
    ph[0xF0:0xF0 + len(group)] = group.encode()
    struct.pack_into(">QQQQ", ph, 0x11B, logical_start, cfg - logical_start, cfg, 2048)
    d[6 * SECTOR:7 * SECTOR] = ph
    d[(cfg + 1856) * SECTOR:(cfg + 1857) * SECTOR] = ph
    d[(cfg + 2047) * SECTOR:(cfg + 2048) * SECTOR] = ph
    vm = bytearray(SECTOR)
    first = SECTOR // vblk_size
    vblks = []
    for kind, f in records:
        typ, flags, body = ldm_vblk_body(kind, **f)
        payload = bytearray(b"\0\0" + bytes([flags, typ]) + struct.pack(">I", len(body)) + body)  # from 0x10
        room = vblk_size - 16
        parts = [payload[i:i + room] for i in range(0, len(payload), room)]
        grp = len(vblks) + 1000
        for r, chunk in enumerate(parts):
            v = bytearray(vblk_size)
            v[0:4] = b"VBLK"
            struct.pack_into(">IIHH", v, 4, first + len(vblks), grp, r, len(parts))
            v[16:16 + len(chunk)] = chunk
            vblks.append(v)
    last = first + len(vblks) - 1
    vm[0:4] = b"VMDB"
    struct.pack_into(">III", vm, 4, last, vblk_size, SECTOR)
    struct.pack_into(">HH", vm, 0x12, 4, 10)
    base = (cfg + 17) * SECTOR
    d[base:base + SECTOR] = vm
    blob = b"".join(vblks)
    d[base + SECTOR:base + SECTOR + len(blob)] = blob
    toc = bytearray(SECTOR)
    toc[0:8] = b"TOCBLOCK"
    d[(cfg + 1) * SECTOR:(cfg + 2) * SECTOR] = toc
    return d


# ============================================================================ VeraCrypt

def veracrypt_volume(payload: bytes, password: str, *, pim: int = 1, prf: str = "sha512", cipher: str = "aes",
                     keyfiles: list | None = None, seed: str = "vc", hidden: bytes | None = None,
                     hidden_password: str | None = None) -> bytes:
    """A VeraCrypt (format 5) volume with ``payload`` as content. Optionally a hidden volume (64 KiB header)."""
    data_off = 131072
    size = data_off + len(payload) + 131072
    out = bytearray(prng(seed + "-fill", size))
    hdr, mk = _vc_header(password, pim, prf, cipher, keyfiles, seed, len(payload), data_off, len(payload), 0)
    out[0:512] = hdr
    _vc_encrypt_into(out, payload, data_off, mk, cipher)
    if hidden is not None:
        hoff = data_off + len(payload) - len(hidden) - 4096
        hoff -= hoff % 512
        hh, hmk = _vc_header(hidden_password, pim, prf, cipher, None, seed + "-h", len(hidden), hoff, len(hidden),
                             len(hidden))
        out[65536:65536 + 512] = hh
        _vc_encrypt_into(out, hidden, hoff, hmk, cipher)
    # backup header = same parameters, different salt (re-encrypted) at size - 128 KiB
    bh, _ = _vc_header(password, pim, prf, cipher, keyfiles, seed + "-b", len(payload), data_off, len(payload), 0, mk)
    out[size - 131072:size - 131072 + 512] = bh
    return bytes(out)


def _vc_header(password, pim, prf, cipher, keyfiles, seed, vol_size, area_start, area_size, hidden_size, mk=None,
               system=False):
    from analyser.image import veracrypt as vc
    salt = prng(seed + "-salt", 64)
    mk = mk or prng(seed + "-mk", 64)
    h = bytearray(448)
    h[0:4] = b"VERA"
    struct.pack_into(">HH", h, 4, 5, 0x010B)
    struct.pack_into(">QQ", h, 92 - 64, 0, 0)
    struct.pack_into(">QQQQ", h, 92 - 64, hidden_size, vol_size, area_start, area_size)
    struct.pack_into(">II", h, 124 - 64, 1 if system else 0, 512)
    h[256 - 64:256 - 64 + 64] = mk
    struct.pack_into(">I", h, 72 - 64, zlib.crc32(bytes(h[256 - 64:448])) & 0xFFFFFFFF)
    struct.pack_into(">I", h, 252 - 64, zlib.crc32(bytes(h[0:252 - 64])) & 0xFFFFFFFF)
    pw = vc.apply_keyfiles(password.encode(), keyfiles or [])
    if system and prf in ("sha256", "blake2s"):
        it = pim * 2048 if pim else 200000
    else:
        it = 15000 + pim * 1000 if pim else 500000
    dk = hashlib.pbkdf2_hmac({"sha512": "sha512", "sha256": "sha256", "blake2s": "blake2s256"}[prf], pw, salt, it, 192)
    enc = vc._Cipher(cipher, dk[:64]).encrypt(bytes(h), 0)
    return salt + enc, mk


def _vc_encrypt_into(out: bytearray, payload: bytes, area_start: int, mk: bytes, cipher: str) -> None:
    from analyser.image import veracrypt as vc
    c = vc._Cipher(cipher, mk)
    for k in range(0, len(payload), 512):
        unit = (area_start + k) // 512
        out[area_start + k:area_start + k + 512] = c.encrypt(payload[k:k + 512], unit)


def ldm_set(volumes: dict[str, tuple[str, bytes]], ndisks: int = 3, size_sectors: int = 40 * 2048,
            chunk: int = 65536) -> tuple[list[bytearray], list[str]]:
    """Dynamic disk group with volumes {name: (layout, fs_bytes)}; layout in simple / spanned / striped /
    mirrored / raid5. Returns (disk images, disk GUIDs). Data placed contiguously per disk from logical start."""
    import uuid as _u
    guids = [str(_u.UUID(int=0x1000 + i)) for i in range(ndisks)]
    disks = [bytearray(size_sectors * SECTOR) for _ in range(ndisks)]
    recs: list = [("disk", {"id": i + 1, "name": f"Disk{i + 1}", "guid": g}) for i, g in enumerate(guids)]
    alloc = [0] * ndisks
    oid = [100]

    def nid():
        oid[0] += 1
        return oid[0]

    def place(dk, data):
        st = alloc[dk]
        alloc[dk] += -(-len(data) // SECTOR)
        off = (63 + st) * SECTOR
        disks[dk][off:off + len(data)] = data
        return st

    for name, (layout, fs) in volumes.items():
        size = len(fs) // SECTOR
        if layout == "simple":
            comps = [(2, [(0, fs, 0)], 0)]
        elif layout == "spanned":
            h = len(fs) // 2
            comps = [(2, [(0, fs[:h], 0), (1, fs[h:], h // SECTOR)], 0)]
        elif layout == "striped":
            m = raid_split("0", fs, 2, chunk)
            comps = [(1, [(0, m[0], 0), (1, m[1], 0)], chunk // SECTOR)]
        elif layout == "mirrored":
            comps = [(2, [(0, fs, 0)], 0), (2, [(1, fs, 0)], 0)]
        elif layout == "raid5":
            m = raid_split("5", fs, ndisks, chunk, "left-asymmetric")
            comps = [(3, [(k, m[k], 0) for k in range(ndisks)], chunk // SECTOR)]
        else:
            raise ValueError(layout)
        v = nid()
        recs.append(("vol", {"id": v, "name": name, "children": len(comps), "size": size,
                             "guid": str(_u.UUID(int=v)), "vtype": "raid5" if layout == "raid5" else "gen"}))
        for ctype, parts, ch in comps:
            c = nid()
            f = {"id": c, "name": name + "-01", "ctype": ctype, "children": len(parts), "parent": v}
            if ch:
                f.update(chunk=ch, columns=len(parts))
            recs.append(("comp", f))
            for i, (dk, data, voff) in enumerate(parts):
                st = place(dk, data)
                pf = {"id": nid(), "name": f"Disk{dk + 1}-{len(recs):02d}", "start": st, "voff": voff,
                      "size": -(-len(data) // SECTOR), "parent": c, "disk": dk + 1}
                if ch:
                    pf["index"] = i
                recs.append(("part", pf))
    for i, g in enumerate(guids):
        ldm_disk(size_sectors, g, recs, into=disks[i])
    return disks, guids


def veracrypt_system_disk(fs: bytes, password: str, *, pim: int = 1, prf: str = "sha256", seed: str = "vcsys",
                          partial: int | None = None) -> bytes:
    """MBR disk with VeraCrypt system encryption: boot loader marker in sector 0, header in sector 62, partition 1
    (at LBA 2048) encrypted with data-unit numbers = absolute drive sectors. ``partial``: only the first N bytes
    of the partition are encrypted (encryption in progress)."""
    start = 2048 * SECTOR
    disk = mbr([(0x07, 2048, len(fs) // SECTOR)], start + len(fs) + 65536)
    disk[0:3] = b"\xEB\x58\x90"
    disk[3:12] = b"VeraCrypt"
    disk[start:start + len(fs)] = fs
    area = len(fs) if partial is None else partial
    hdr, mk = _vc_header(password, pim, prf, "aes", None, seed, len(fs), start, area, 0, system=True)
    disk[62 * SECTOR:63 * SECTOR] = hdr
    _vc_encrypt_into(disk, fs[:area], start, mk, "aes")
    return bytes(disk)


def ext_like(size: int = 8 << 20, bpg: int = 504, seed: str = "ext") -> bytes:
    """Structural stand-in for an ext2 volume (1 KiB blocks, no sparse_super): random filler, primary superblock
    and a backup superblock at the start of every block group - spread over the volume so that RAID parameter
    tests can tell stripe orders apart. Not a mountable file system."""
    d = bytearray(prng(seed, size))
    nblocks = size // 1024

    def sb(off):
        s = bytearray(1024)
        struct.pack_into("<IIIIIII", s, 0, 2048, nblocks, 0, 0, 0, 1, 0)
        struct.pack_into("<I", s, 32, bpg)
        struct.pack_into("<H", s, 56, 0xEF53)
        struct.pack_into("<I", s, 100, 0)
        d[off:off + 1024] = s
    sb(1024)
    for g in range(1, -(-(nblocks - 1) // bpg)):
        sb((1 + g * bpg) * 1024)
    return bytes(d)
