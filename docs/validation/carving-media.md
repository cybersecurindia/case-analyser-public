# Carving: pictures, video and audio

Scope: `analyser/image/carve/carvers_media.py` (structure-based carvers for pictures other than JPEG/PNG/GIF, video
and audio) and the two scanner additions it needs (`analyser/image/carve/scanner.py`: signatures whose magic is not at
the first byte, exact vectorised pre-filters). Tests: `tests/test_carve_media.py` (samples generated at test time by
`tests/carve_media_samples.py`; no recordings, no personal data, no binary fixtures).

## 1. Principles applied

* The end of every carved file comes from its own structure: box / chunk / element / object sizes, declared file
  sizes, page / frame / packet chains, IFD and directory offsets, sample tables. Nothing is carved to a "maximum
  size". When the end cannot be established the carve is capped (end of the unallocated run, the declared end, or
  the first zero sector) and marked **partial** with the reason in `detail`.
* Every carve is checked a second way: sample tables against the media data (MP4/MOV/3GP), item extents (HEIF),
  CRC-32 of every Ogg page and page sequence numbers, CRC-8 of FLAC frame headers and CRC-16 of the last frame,
  `PreviousTagSize` of every FLV tag, the `movi` chunk chain of AVI, Pillow decode of pictures, frame-count headers
  (Xing/VBRI, STREAMINFO, ASF file properties, FLV `onMetaData.filesize`).
* `valid` = complete structure that checks out; `partial` = the start of a real file whose end is missing,
  overwritten or inconsistent (kept, flagged, reason given); `invalid` = header matched but nothing parses
  (dropped unless `keep_invalid`).
* Carved data is contiguous from the header (no fragment reassembly). Carved files never get a name or a path.

## 2. Coverage

| Type (option) | Result types | Signature (position) | End of file from | Validation | Known limits |
|---|---|---|---|---|---|
| `mp4` | mp4, mov, m4v, 3gp, 3g2 (audio-only movies: m4a / audio/3gpp) | `ftyp` at +4; old QuickTime: `moov` `mdat` `wide` `free` `skip` `pnot` at +4 | top-level box walk (32/64-bit sizes) until a box that is not a top-level type, a second `ftyp`/`moov`, a `wide`/`mdat` after a complete movie (next file, also for ftyp-less QuickTime) or the range end; `mdat` of size 0 (to EOF): end from the sample tables | `moov` required for valid; every track's `stco/co64 + stsc + stsz` chunk ends must lie inside the carved file; up to 256 H.264/HEVC video chunks checked to start with a length-prefixed NAL unit (detects overwritten / fragmented media data) | movie fragments (`moof`) checked by structure only; overwritten audio samples are not detectable; contiguous only |
| `m4a` | m4a | as above (brand `M4A `/`M4B `/`M4P `) | as above | as above | |
| `heic` | heic, heif, avif | `ftyp` at +4 (brands heic/heix/hevc/mif1/msf1/avif) | box walk; `meta`/`iloc` extents | `iloc` extents inside the file; AVIF decoded with Pillow; HEIC structure only (pillow-heif not used: its wheels bundle GPL x265) | overwritten HEVC data inside the file is not detectable |
| `raw` | cr2, nef, arw, dng (TIFF based), cr3 (ISO-BMFF) | `II*\0` / `MM\0*`; `ftyp` brand `crx ` | furthest byte referenced by IFD chain, Exif/GPS/Interop/SubIFDs, out-of-line values, strips, tiles, JPEG previews (CR2: raw IFD from the header) | IFD sanity (entry types, sorted tags), all ranges inside the file; raw data not decoded | maker-note internal offsets not followed; ORF/RW2/PEF/RAF/BigTIFF not carved |
| `tiff` | tiff | `II*\0` / `MM\0*` (not a camera raw) | as above | Pillow decode | a TIFF whose IFD lies in an overwritten area is not carved |
| `bmp` | bmp | `BM` + zero reserved field + DIB header size 12/40/52/56/64/108/124 | file-size field (computed pixel-data size when the field is smaller; BITMAPV5 ICC profile included) | Pillow decode | overwritten pixels inside the declared size not detectable |
| `webp` | webp | `RIFF` (form `WEBP`) | RIFF size | Pillow decode | libwebp decodes some damaged data without error |
| `ico` | ico, cur | `00 00 01 00` / `00 00 02 00` | directory: max(image offset + size) | every entry points at a PNG or DIB header; Pillow decode | |
| `psd` | psd, psb | `8BPS` v1/v2 | section lengths + merged image (raw or RLE byte counts) | Pillow decode | ZIP-compressed merged image: partial (length not stored) |
| `jp2` | jp2, j2k | JP2 signature box; raw codestream `FF4F FF51` | box walk; codestream tile-parts (Psot) to EOC | Pillow decode | |
| `avi` | avi | `RIFF` (form `AVI `) | RIFF size + following OpenDML `RIFF AVIX` continuations | `hdrl/avih`, `movi` chunk chain walked (break = overwritten / fragmented) | |
| `mkv` | mkv, mka, webm (video/audio) | EBML header `1A45DFA3` + DocType matroska/webm | Segment size; unknown-size (live/streamed) Segments and Clusters walked element by element | Tracks + Clusters present; element chain must reach the declared end | unknown-size segment: end = last element (truncation at an element boundary not detectable) |
| `flv` | flv | `FLV\x01` | tag chain (`PreviousTagSize` must match) | `onMetaData.filesize` compared | without `filesize`: end = last tag of an unbroken chain |
| `asf` | wmv, wma | ASF header object GUID | file-properties file size; else header + data + index objects | data object size = packets x packet size; objects must reach the declared size | |
| `mpeg_ps` (off by default) | mpg | `00 00 01 BA` (MPEG-1/2 pack) | pack / PES chain to the program end code | >= 8 packs, audio/video PES present; packs inside a longer stream are not restarted | no end code: end = last packet |
| `mpeg_ts` (off by default) | ts, m2ts | `0x47` every 188 bytes (TS) or at +4 every 192 bytes (M2TS) | sync chain | >= 64 packets (`TS_MIN_PACKETS`), PAT present; no restart inside a stream | no end marker in the format |
| `wav` | wav | `RIFF` (form `WAVE`), `RF64` | RIFF size (RF64: ds64); unfinalised recordings (size 0 / FFFFFFFF): `data` size, else first zero sector (partial) | `fmt ` parsed (channels, rate, block align), `data` present and inside RIFF | overwritten PCM not detectable |
| `aiff` | aiff | `FORM` + `AIFF`/`AIFC` | FORM size | COMM (80-bit rate) + SSND | as WAV |
| `mp3` | mp3 | `ID3` (v2.2-2.4); bare frame sync `FFFB FFFA FFF3 FFF2 FFE3 FFE2` | ID3v2 size + Layer III frame chain (same version / sample rate) + APEv2 / ID3v1 trailer | bare frame sync needs >= 8 frames (`MIN_SYNC_FRAMES`) and must not continue a frame that ends at the offset; Xing/VBRI frame count compared | without Xing/ID3v1: end = end of the unbroken frame chain |
| `aac` | aac | ADTS `FFF1` / `FFF9`; ADTS after an ID3 tag | ADTS frame chain (frame_length) | >= 8 frames, no mid-stream restart | no length field in the format |
| `amr` | amr, awb | `#!AMR\n`, `#!AMR-WB\n` | frame table walk: stop at set padding bits, bad-quality flag (stops at zeros) or a new codec mode after 50 frames | frame types valid | at most one garbage frame may be included after a real end (random byte that looks like a frame) |
| `ogg` | opus, ogg (Vorbis), oga (FLAC), spx, ogv | `OggS` v0 with the BOS flag | page chain to the EOS page of every logical stream; stops at a new BOS (next file) | CRC-32 of every page, sequence numbers (gap = missing pages), codec from the first packet | |
| `flac` | flac | `fLaC` + STREAMINFO (also behind an ID3v2 tag) | metadata blocks + frame chain (sync + header CRC-8 + frame / sample number) + last frame end where the frame CRC-16 holds | STREAMINFO total samples compared | last-frame end is best effort (the CRC candidate nearest the size expected from earlier frames) |

Defaults: every type above except `mpeg_ps` and `mpeg_ts` (`carvers_media.DEFAULT_TYPES`). Transport / program
streams are large, have weak framing and no end marker; enable them for CCTV / DVR / camcorder / set-top-box media.
Maximum sizes per type: `carvers_media.MAX_SIZE` (merged into the core table; option `max_sizes` overrides).

Several types share a magic (`ftyp`, `RIFF`, `II*\0`): one carver classifies the file and returns nothing when its
class is not selected (e.g. `types: ["m4a"]` carves voice recordings but not videos; `types: ["raw"]` camera raws
but not plain TIFFs).

## 3. Scanner additions (analyser/image/carve/scanner.py)

* A signature may carry a 4th element: the position of the magic inside the header (`("mp4", b"ftyp", fn, 4)`).
  The header offset passed to the carver is `match - at`. Three-element signatures are unchanged.
* Sector-aligned mode: the pre-filter compares the first (up to) 4 magic bytes at each signature's position for
  every sector with numpy (exact, not first-byte only). Zero, 0xFF and text sectors no longer reach Python even
  with 0x00-leading magics (ICO, MPEG-PS, JP2, Lotus ...).
* Unaligned mode (`alignment: 1`): a 64 KiB 2-byte-prefix table, a run filter (runs of one byte value never match)
  and a 3-byte prefix index + 4th-byte table replace the regex alternation, whose cost grew with the number of
  signatures. Hits are a superset of the regex hits (overlapping magics are no longer hidden) -
  `test_unaligned_hits_match_regex_path`.
* Weak magics have cheap checks in the carver: MP3/ADTS frame syncs read 4 KiB first and need a chain;
  TS checks four packets before reading more; BMP checks the reserved field and DIB header; QuickTime starts need a
  plausible first box and a `moov`/`mdat` in the chain.

## 4. Scan throughput (512 MiB synthetic image)

Image: 40 % zero, 30 % random, 20 % text, 10 % 0xFF (1 MiB blocks); an ad-hoc script (not in the repository) timed `carve_ranges` on the
whole image (sector-aligned) and on its first 64 MiB (unaligned). Runs were back-to-back on the same, heavily loaded
4-core machine (load average about 20 from other jobs), so absolute numbers are low; the before/after ratio is what
counts. Before = the scanner and types before this work (core types only).

| Run | Throughput |
|---|---|
| A before: old scanner, core types, aligned | 316 MiB/s |
| B new scanner, core types, aligned | 374 MiB/s |
| C new scanner, core + media types, aligned | 333 MiB/s |
| D new scanner, all DEFAULT_TYPES (core + docs + media + misc), aligned | 241 MiB/s |
| F before: old scanner, core types, unaligned (64 MiB) | 30 MiB/s |
| G new scanner, core + media types, unaligned | 41 MiB/s |
| H new scanner, all DEFAULT_TYPES, unaligned | 47 MiB/s |

No file was carved from the filler in any run (no false positives). With the old scanner and all current
signatures the unaligned mode fell to about 3 MiB/s (regex alternation over ~110 magics), the aligned mode to about
a third of its speed (every zero sector matched a 0x00-leading magic's first byte).

## 5. Processing pipeline

Carved media enter the item pipeline like other carved files (`analyser/ingest/carve_ingest.py`):
`test_carved_media_processed_like_other_items` processes a raw image with planted WAV, MP4, Opus, MP3, AMR and a
TIFF camera file and checks: hashes equal the planted files, validation valid, categories Audio / Video / Picture,
WAV duration and MP4 brand/duration metadata, EXIF Make and **GPS position of the carved photo**, and that the
transcription feature selects the carved audio/video (`transcribe.is_media`).

Sniffing additions (`analyser/extract/sniff.py`, additive): `ftyp` brand `crx ` is a Canon CR3 picture (it was
classified as video and would have been sent to transcription), AIFF and JPEG 2000 are recognised (Audio /
Picture), `.cur` icons and `.psb` are recognised. Not changed (owned elsewhere): `analyse.IMAGE_KINDS` has no
jp2/cr3, so carved JPEG 2000 and CR3 files get no thumbnail; HEIC thumbnails need a HEIF decoder that is not
bundled.

## 6. Recommendations for the core JPEG / PNG / GIF carvers

* JPEG Motion Photos (Samsung "MotionPhoto_Data", Google `MicroVideo` / `Container:Directory` XMP): phones append
  an MP4 after the JPEG EOI. The JPEG carve stops at EOI and the appended video starts mid-sector, so neither
  carve recovers the video. Read the XMP offset (or the Samsung trailer) and carve the video, or extend the JPEG
  to the end of the appended item.
* JPEG MPO / MPF (APP2 `MPF`): multi-picture files (dual cameras, depth maps) end after the last image in the MP
  index, not at the first EOI.
* PNG: iOS-optimised `CgBI` PNGs (in iOS backups / app caches) fail Pillow decode and are reported partial;
  accept the CgBI chunk and validate structure + CRCs only.

## 7. Known limitations

* Contiguous carving only: a fragmented video is carved to its declared size and flagged partial when its index
  (sample tables / chunk chain / element chain) shows foreign data; it is not reassembled.
* Overwrites inside opaque payloads (PCM audio, raw sensor data, compressed picture data that the decoder accepts,
  ASF packets) are not detectable by structure.
* Formats without an end marker (MP3 without Xing/ID3v1, ADTS, AMR, TS, PS without end code, FLV without
  `filesize`, live MKV): the end is the end of the unbroken chain; a file truncated exactly at a frame boundary is
  reported valid with the note "no length field in the format".
* Not carved: BigTIFF, Olympus ORF / Panasonic RW2 / Fuji RAF / Pentax PEF, Wave64, CAF, RealMedia, MPEG-1 video
  elementary streams.
