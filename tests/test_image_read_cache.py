"""Image read cache / read-ahead / parallel EWF decompression (analyser/image/blockcache.py, container.py).

The cache must never change a byte: every read is compared with the source data and with an uncached read."""
from __future__ import annotations

import hashlib
import random

import pytest

from analyser.image.blockcache import BYPASS, BlockCache, block_size_for


def _data(n: int, seed: int = 7) -> bytes:
    r = random.Random(seed)
    out = bytearray()
    while len(out) < n:   # mix of incompressible and compressible runs, like a disk
        if r.random() < 0.5:
            out += r.randbytes(4096)
        else:
            out += (b"record %08d " % r.randrange(10 ** 8)) * 256
    return bytes(out[:n])


class _Src:
    def __init__(self, data: bytes):
        self.data = data
        self.calls = []

    def read(self, off, n):
        self.calls.append((off, n))
        return self.data[off:off + n]


@pytest.mark.parametrize("capacity", [64 * 1024, 1 << 20, 64 << 20])
def test_random_reads_identical(capacity):
    data = _data(3 * 1024 * 1024 + 123)
    src = _Src(data)
    c = BlockCache(src.read, len(data), block=32768, capacity=capacity)
    r = random.Random(1)
    for _ in range(3000):
        off = r.randrange(0, len(data) + 100)
        n = r.choice([1, 17, 512, 1024, 4096, 40000, 300000])
        assert c.read(off, n) == data[off:off + n]
    assert c.cached_bytes <= max(capacity, 32768 * 12)


def test_small_reads_are_coalesced_and_cached():
    data = _data(4 << 20)
    src = _Src(data)
    c = BlockCache(src.read, len(data), block=32768, capacity=8 << 20)
    for off in range(0, 32768, 1024):          # 32 tiny reads inside one chunk -> one backend read
        assert c.read(off, 1024) == data[off:off + 1024]
    assert len(src.calls) == 1 and src.calls[0] == (0, 32768)
    src.calls.clear()
    assert c.read(100_000, 200_000) == data[100_000:300_000]   # spans 8 blocks: one aligned read
    assert all(o % 32768 == 0 for o, _n in src.calls) and len(src.calls) <= 2


def test_sequential_read_ahead_and_bypass():
    data = _data(24 << 20)
    src = _Src(data)
    c = BlockCache(src.read, len(data), block=32768, capacity=64 << 20)
    h = hashlib.sha256()
    for off in range(0, 12 << 20, 4096):
        h.update(c.read(off, 4096))
    assert h.digest() == hashlib.sha256(data[:12 << 20]).digest()
    assert len(src.calls) < 50                 # 3072 reads of 4 KiB -> a few dozen growing read-ahead reads
    assert max(n for _o, n in src.calls) >= 1 << 20
    src.calls.clear()
    assert c.read(12 << 20, BYPASS) == data[12 << 20:(12 << 20) + BYPASS]
    assert src.calls == [(12 << 20, BYPASS)]  # large reads are not cached


def test_backend_error_falls_back_to_exact_read():
    data = _data(1 << 20)

    class Flaky(_Src):
        def read(self, off, n):
            if off <= 500_000 < off + n and n > 4096:   # a "bad" region only fails for whole-block reads
                raise OSError("bad chunk")
            return super().read(off, n)
    src = Flaky(data)
    c = BlockCache(src.read, len(data), block=65536, capacity=8 << 20)
    assert c.read(460_000, 100) == data[460_000:460_100]     # same block as the bad offset -> exact re-read


def test_shared_store_is_bounded_across_images(monkeypatch):
    from analyser.image import blockcache
    monkeypatch.setattr(blockcache, "_shared", blockcache._Store(256 * 1024))
    d1, d2 = _data(2 << 20, 1), _data(2 << 20, 2)
    c1 = BlockCache(_Src(d1).read, len(d1), block=32768)
    c2 = BlockCache(_Src(d2).read, len(d2), block=32768)
    r = random.Random(3)
    for _ in range(500):
        o = r.randrange(0, 2 << 20)
        assert c1.read(o, 3000) == d1[o:o + 3000] and c2.read(o, 3000) == d2[o:o + 3000]
        assert c1.cached_bytes <= 256 * 1024 + 2 * 32768
    c1.clear()
    assert all(k[0] == c2._id for k in blockcache._shared.blocks)


def test_disabled_and_block_size(monkeypatch):
    data = _data(1 << 20)
    src = _Src(data)
    c = BlockCache(src.read, len(data), block=32768, capacity=0)
    assert not c.enabled and c.read(5, 10) == data[5:15] and src.calls == [(5, 10)]
    assert block_size_for(32768) == 32768 and block_size_for(65536) == 65536 and block_size_for(None) == 65536
    monkeypatch.setenv("CA_IMAGE_CACHE_BLOCK_KB", "256")
    assert block_size_for(32768) == 262144


# ----------------------------------------------------------------------------- real E01 through libewf

pyewf = pytest.importorskip("pyewf")


@pytest.fixture(scope="module")
def e01(tmp_path_factory):
    from analyser.acquire.ewf_writer import EwfWriter
    data = _data(12 << 20, seed=3)
    base = str(tmp_path_factory.mktemp("e01") / "cache")
    w = EwfWriter(base, media_size=len(data), compression_level=6, acquired_at=0, system_at=0,
                  segment_size=4 << 20)
    for i in range(0, len(data), 1 << 20):
        w.write(data[i:i + (1 << 20)])
    paths = w.close(hashlib.md5(data).hexdigest(), hashlib.sha1(data).hexdigest())
    return paths[0], data


def test_e01_reads_identical(e01):
    from analyser.image import container
    path, data = e01
    img = container.Image(path)
    try:
        assert img._cache is not None and img._cache.block == img._b.handle.get_chunk_size()
        r = random.Random(5)
        for _ in range(400):
            off = r.randrange(0, len(data))
            n = r.choice([512, 1024, 4096, 65536, 512, 4096, 3 << 20, 9 << 20])
            assert img.read(off, n) == data[off:off + n]
            if r.random() < 0.05:
                assert img.read_uncached(off, n) == data[off:off + n]
        res = img.hash_stream(("md5", "sha256"))
        assert res["md5"] == hashlib.md5(data).hexdigest() and res["complete"]
        assert res["sha256"] == hashlib.sha256(data).hexdigest()
    finally:
        img.close()


def test_e01_cache_off_identical(e01, monkeypatch):
    from analyser.image import blockcache, container
    monkeypatch.setenv("CA_IMAGE_CACHE_MB", "0")
    monkeypatch.setattr(blockcache, "_shared", None)     # the process-wide store reads the setting once
    path, data = e01
    img = container.Image(path)
    try:
        assert img._cache is None
        assert img.read(1234, 77777) == data[1234:1234 + 77777]
    finally:
        img.close()
