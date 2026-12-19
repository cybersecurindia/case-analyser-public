# Image read performance (E01 and other compressed images)

Code: `analyser/image/blockcache.py` (new), `analyser/image/container.py` (`Image.read`, `Image.read_uncached`),
tests `tests/test_image_read_cache.py`, benchmark tool `tools/bench_image_read.py`.

## Problem

On an examiner's laptop, a 932 GB NTFS E01 on an external drive was scanned at roughly 380–550 file-system entries
per second. Every read of the image goes through `Image.read`; file-system libraries (libfsntfs, libfsext, libfshfs,
libvshadow, libbde) read through a Python file-like object (`_io.LibyalFileObject` → `RangeSource` → `Image.read`),
so all their metadata reads reach libewf as small reads (1 KiB MFT records, 4 KiB index blocks) at scattered
offsets. An E01 stores data in zlib-compressed 32 KiB chunks and libewf keeps only a few decoded chunks, so each
scattered small read can cost one seek on the evidence disk plus the inflation of a whole chunk — the same chunk
again and again when the directory walk visits MFT records out of MFT order.

Measured on a synthetic test volume (below), the old directory walk issued **214,178** libewf reads, re-read
375 MB from the segment file to deliver 256 MB, and caused **111,604** non-contiguous reads (seeks) of the segment
file for 101,108 entries.

## What was changed

1. **Decoded-block LRU cache** below `Image.read` for EWF, VMDK, VHD/VHDX and QCOW (raw/dd images use the
   operating-system file cache and are unchanged).
   * Granule = one format chunk (E01: the image's chunk size, normally 32 KiB; other formats 64 KiB). Measured:
     32 KiB blocks inflated 215 MB for the walk, 64 KiB 572 MB, 128 KiB 942 MB, 256 KiB 1,666 MB — larger
     granules inflate data nobody asked for, because NTFS index blocks are scattered.
   * Bounded and **shared by every image open in the process**: 256 MiB in the main process, 64 MiB in each ingest
     worker process (workers already run one per core), `CA_IMAGE_CACHE_MB` overrides, `0` disables.
2. **Coalescing**: a read is served from cached blocks; adjacent missing blocks are fetched with one aligned
   read, so 32 reads of 1 KiB inside a chunk become one 32 KiB read.
3. **Read-ahead for sequential streams**: up to 8 interleaved sequential streams are recognised (e.g. libfsntfs
   reading metadata while a file is being read); their window doubles up to 4 MiB. 65,536 sequential 4 KiB reads
   became 65 format reads.
4. **Large reads bypass the cache** (≥ 1 MiB: hashing, file content, the new bulk `$MFT` reads of
   `filesystems/ntfs_mft.py` in 16 MiB blocks) so they neither evict metadata nor cost a copy.
5. Error isolation is unchanged: if a coalesced read fails, the exact requested range is re-read uncached (same
   error or same bytes as before); `hash_stream`'s sector-by-sector zero-fill re-read uses `Image.read_uncached`.

Tried and removed: parallel inflation by a pool of extra libewf handles in threads. The bundled pyewf keeps the
GIL during `read_buffer_at_offset` (a pure-Python thread slowed to half speed while another thread read), so
there was no gain; libewf's single-threaded inflation (~95–190 MB/s on the test VM) stays the limit for sequential
reads and hashing.

## Method

* Volume: 3 GiB NTFS (mkntfs, 4 KiB clusters) filled through ntfs-3g with 100,000 small text files in 1,000
  directories, **created in shuffled order** (so a directory's MFT records are spread over the MFT, as on a
  long-used disk), plus 1.2 GB of large random and text files; 101,108 entries.
* E01 written with `analyser.acquire.ewf_writer` (32 KiB chunks, one 1.3–1.45 GB segment), zlib level 6 and 1.
* `phase` numbers come from a benchmark that counts format-library calls and bytes, `/proc/self/io` and, for the
  "external HDD" model, opens the segment files through a counting file object: every non-contiguous read counts
  as a seek; modelled time = CPU time + seeks × 8 ms + bytes ÷ 120 MB/s (a typical USB 3 hard disk). This is a
  model, not a measurement on a real USB disk.
* The test VM was shared with other jobs (load 5–10 on 4 cores): CPU-bound times vary ±30 % between runs; the
  call / byte / seek counts are exact and repeatable.
* Old directory-by-directory walk forced with `CA_NTFS_WALK=libfsntfs`; "before" = `CA_IMAGE_CACHE_MB=0`
  (identical to the previous code path).

## Results

| E01 level 6 (3 GiB volume, 101,108 entries)          | before                     | after (256 MiB cache)     |
|------------------------------------------------------|----------------------------|---------------------------|
| libfsntfs walk – format reads                        | 214,178                    | 6,547                     |
| libfsntfs walk – segment-file seeks                  | 111,604                    | 6,551                     |
| libfsntfs walk – CPU time (VM, file cached)          | 25.0 s (≈ 4,000 entries/s) | 5.6 s (≈ 18,000 entries/s) |
| libfsntfs walk – modelled on USB HDD                 | ≈ 923 s (≈ 110 entries/s)  | ≈ 59 s (≈ 1,700 entries/s) |
| 400 small files read in full – seeks / modelled HDD  | 730 / 6.3 s                | 294 / 2.7 s               |
| 2,000 random 4 KiB reads – CPU / modelled HDD        | 0.41 ms each / 18.2 s      | 0.46 ms each / 16.8 s     |
| sequential 1 MiB reads                               | 94–96 MB/s                 | unchanged (bypass)        |
| sequential 4 KiB reads (file cached)                 | 65,536 format reads        | 65 format reads, +10–15 % CPU |
| `hash_stream` (8 MiB reads)                          | unchanged (bypass)         | unchanged                 |
| peak RSS of the benchmark process                    | 183 MB                     | 402–533 MB                |

* E01 level 1: same pattern (modelled HDD walk 935 s → 61 s; files 6.5 s → 2.8 s).
* With a 64 MiB cache (smaller than this volume's 100 MB MFT) the old walk still thrashes (≈ 400 s modelled): the
  cache cannot hold the MFT of a large real volume either. The real fix for the scan is the new sequential
  `$MFT` walk (`filesystems/ntfs_mft.py`), which on this E01 reads the MFT in 12 reads of 16 MiB: **6 seeks,
  3.9–5.1 s, ≈ 20,000–26,000 entries/s** (raw image: 2.65 s). Those reads go straight to libewf (bypass).
* Raw image for comparison (OS file cache): libfsntfs walk 4.3 s, sequential 630 MB/s, random 4 KiB 0.08 ms.
* Bytes are identical with and without the cache: `tests/test_image_read_cache.py` compares thousands of reads
  (random sizes, eviction, read-ahead, bypass, error fallback, two images sharing one store) against the source
  bytes and an uncached read, and `hash_stream` md5/sha256 of an E01 against the data written; the images
  validation suite (`tools/validate.py --suites images`) passes (103 checks).

## Limits / what needs real-data validation

* Not measured on a real external USB disk or on Windows: run `tools/bench_image_read.py <image.E01>` on the
  examiner laptop (once with `CA_IMAGE_CACHE_MB=0`) to see real numbers; it is read-only.
* Truly random reads (e.g. scattered small files during full processing) still cost one seek and one chunk each;
  only reads that share chunks get cheaper.
* Sequential throughput and hashing are bounded by libewf's single-threaded zlib inflation (pyewf holds the GIL).
  A pure-Python EWF1 chunk reader with multi-threaded `zlib` inflation could raise this on multi-core machines;
  not done here (needs format-variant validation against libewf).
* Memory: up to 256 MiB in the main process and 64 MiB per worker process for the cache. On a machine with
  little RAM set `CA_IMAGE_CACHE_MB` lower; on a large-RAM machine raising it helps the old walk on big MFTs.
* VMDK/VHDX/QCOW share the same cache (64 KiB granule); only EWF was benchmarked.
