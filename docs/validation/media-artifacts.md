# Media artifacts: thumbnail caches, Live / Motion Photos, media-player history, browser caches

This document covers the media-artifact work that closes gaps against the Magnet AXIOM "Media" artifact category. It
describes what is read, how it is read, how times are handled, what the case-level (derived) results mean, and what
still needs testing on real data. All tests use synthetic inputs generated from the documented formats
(`tests/media_artifacts_samples.py`); no real pictures, caches or personal data are committed.

* Code
  * `analyser/extract/parsers/media_artifacts/` — per-item recognition (`candidate` / `run`, called from
    `parsers/windows/__init__.run`), container hints for sniff (`sniff_hint`) and derived child items (`expand`):
    `thumbcache.py` (thumbcache_*.db, Thumbs.db), `quicklook.py`, `livephoto.py` (Apple content identifiers, Motion
    Photos), `players.py` (VLC / MPC / PotPlayer files, VLC media-library databases).
  * `analyser/extract/parsers/browser_cache/` — shared, reusable cache library (Chromium Simple + sparse + blockfile,
    Firefox cache2, Safari / WebKit Cache.db, body decoding, web-video fragment grouping). Public API in its
    `__init__.py` docstring.
  * `analyser/extract/parsers/windows/media_mru.py` — NTUSER.DAT media-player MRUs (hooked into `registry.parse_ntuser`).
  * `analyser/extract/media.py` — two small additive hooks: the Apple content identifier of stills / movies
    (`meta.apple_content_id`) and the Motion Photo marker (`meta.motion_photo`, artifact `media.motion_photo`).
  * `analyser/extract/sniff.py` (`_media_post`) and `analyser/ingest/containers.py` (`MEDIA_KINDS`) — items holding
    derived objects become document-like containers; their objects are child items.
  * `analyser/features/media_artifacts.py` + `analyser/core/schema_media_artifacts.sql` — ingest-finalise steps and
    the API; UI `web/src/features/media` (More views › Media artifacts).
* Artifact types (`analyser/core/categories.py`, block `# --- media-artifacts ---`): `media.thumbnail`,
  `media.live_photo`, `media.motion_photo`, `media.played`, `web.cache_object`, `web.video_fragment`.
* Allow-list (`analyser/ingest/system_paths.py`, block `# --- media-artifacts ---`): thumbcache / iconcache,
  Thumbs.db, Quick Look cache (it lives under `/private/var/folders`, a system path), player settings files, Chromium
  cache files, Firefox cache2 entries, Cache.db / fsCachedData — extracted from disk images in every profile.
* Tests: `tests/test_media_artifacts.py` (parsers, library), `tests/test_media_artifacts_ingest.py` (CLI ingest of a
  synthetic folder, finalise results, API, idempotence).

## AXIOM "Media" category coverage

| AXIOM artifact (Media / related)              | Case Analyser                                                        | Status |
|-----------------------------------------------|----------------------------------------------------------------------|--------|
| Pictures / Videos (file system, EXIF, GPS)    | existing picture pipeline (EXIF, GPS, thumbnails, fingerprints)      | existing |
| Windows thumbnail cache (thumbcache_*.db)     | Vista, 7, 8, 8.1, 10/11 layouts; thumbnails as child pictures        | new |
| Thumbs.db / ehthumbs.db                       | Catalog names + times; thumbnails as child pictures                  | new |
| Thumbnail of deleted / missing picture        | case-level match: identical SHA-256, recorded name / path, pHash lead | new (derived) |
| macOS Quick Look thumbnail cache              | index.sqlite records + thumbnails.data rendered to PNG               | new |
| iOS / macOS Photos thumbnails, Photos.sqlite  | mobile parsers (other work); Live Photo asset pairs read here        | partial (pairs only) |
| Live Photos                                   | still + movie paired by content identifier and / or Photos.sqlite    | new (derived) |
| Motion Photos (Samsung / Google)              | embedded MP4 exported as a child item                                | new |
| VLC (desktop / Android / iOS)                 | vlc-qt-interface.ini, ml.xspf, medialibrary / legacy / iOS databases | new |
| Windows Media Player                          | RecentFileList / RecentURLList (registry); WMP library DB not read   | partial |
| MPC-HC / MPC-BE                               | registry MRU + MediaHistory (MPC-HC), .ini (portable)                | new |
| PotPlayer, RealPlayer                         | registry / .ini lists (best effort, labelled)                        | best effort |
| Browser cache: Chrome / Edge / Chromium       | Simple Cache (+ sparse media entries) and blockfile                  | new |
| Browser cache: Firefox                        | cache2 entries (the cache2 index is not needed)                      | new |
| Browser cache: Safari / WebKit / CFNetwork     | Cache.db (+ fsCachedData linking)                                    | new |
| Cached pictures / videos                      | decoded bodies as child items (thumbnails, EXIF, hashes, pHash)      | new |
| Web video fragments                           | grouped per resource, contiguous runs concatenated (derived)        | new (derived) |
| Media in chat apps / cloud                    | chat / mobile parsers (other work)                                   | existing / other |
| Icon cache (iconcache_*.db)                   | allow-listed; same CMMM layout is parsed when present                | partial |

## Thumbnail caches

**thumbcache_*.db.** File header `CMMM` + version (20 Vista, 21 Win 7, 26/28/30 Win 8, 31 Win 8.1, 32 Win 10/11)
+ cache type; Vista/7 then first-entry offset, first-free offset, entry count; Win 8+ an unknown field, first-entry
offset, first-free offset. Entries: `CMMM`, entry size, 64-bit entry hash (the cache id), (Vista: 8-byte extension),
identifier size, padding size, data size, (Win 8+: width, height), unknown, data and header checksums, identifier
(UTF-16), padding, data. A damaged entry is skipped by searching for the next `CMMM` (recorded in
`meta.thumbcache.resynchronised_at`). Empty entries (no data) are counted but produce no picture. Checksums are not
verified (CRC-64 variant; not needed to export the bytes, listed below as a limit).

**Thumbs.db.** OLE `Catalog` stream (id, FILETIME, file name) + one stream per thumbnail named by the reversed decimal
id; the per-stream header (header length, ?, data size) is removed. The FILETIME is the SOURCE file's last-modified
time as recorded (artifact time, labelled). Windows 7+ `Thumbs.db` on network shares (streams `256_<hash>`, no
catalog) export their pictures without names.

**Output.** One `media.thumbnail` artifact per entry (cache id, offsets, size, dimensions) and one CHILD PICTURE per
thumbnail, exported byte-for-byte (`<cache id>.jpg|png|bmp`, `thumb_<stream>_<name>.jpg`), with
`meta.thumbnail_cache` holding the cache file, entry and image offsets. The children go through the normal pipeline
(SHA-256, preview, EXIF, perceptual fingerprint).

**Case-level source match (ingest finalise, derived).** For each thumbnail: (1) items with the identical SHA-256
(the same thumbnail elsewhere, e.g. a carved copy); (2) the name recorded by Thumbs.db in the same folder / the path
recorded by Quick Look (file-system path of the same evidence); (3) a perceptual-hash lead: pictures whose 64-bit pHash
is within 6 bits (`THUMB_DISTANCE`). Result per thumbnail (`media_thumb_status`): `source_present` (a non-deleted
match), `source_deleted` (all matches are deleted files: `fs_meta.deleted` or carved), `no_match` (shown first in the
UI: "No matching picture found in the case — the source may have been deleted, moved or not acquired"). Linking a
thumbcache entry to its source path through the Windows Search database (`Windows.edb`, `SystemIndex_*`) is NOT done.

## Quick Look (macOS)

`index.sqlite`: `files` (folder, file_name, version plist with the source's date and size) joined with `thumbnails`
(dimensions, bytes per row, offset / length in `thumbnails.data`, hit count, `last_hit_date` in Mac absolute time).
Per-item: one `media.thumbnail` artifact per thumbnail with source path, size, modified and last-hit time (artifact
time = last hit). At finalise, when `thumbnails.data` sits next to the index in the case, each bitmap is rendered to PNG
(32-bit RGBA rows of `bytesperrow`) and stored in the case store (`media_derived`, kind `quicklook_thumbnail`) with a
preview and fingerprint, then matched like the other thumbnails. **The pixel order (RGBA vs premultiplied BGRA) has
not been checked against real caches;** colours may be swapped, shapes are right. macOS 10.15+ uses a different store
(not read).

## Live Photos and Motion Photos

* Stills: Apple MakerNote (`Apple iOS\0`, big-endian IFD, offsets relative to the MakerNote) tag 0x0011
  ContentIdentifier. JPEG: the first 256 KiB are searched; HEIC: the first 8 MiB (the Exif item normally precedes the
  image data). Movies: `moov/meta` `keys` entry `com.apple.quicktime.content.identifier` and the `ilst` item with that
  key index (fallback: the first UUID after the key name). Stored as `meta.apple_content_id` and in the item text.
* Pairing (finalise): stills and movies with the same identifier; plus `Photos.sqlite` (`ZASSET` / `ZGENERICASSET`,
  `ZKINDSUBTYPE = 2`, `ZDIRECTORY` + `ZFILENAME`; the movie is the same-stem `.MOV` / `.mp4` in that folder). Method is
  recorded (`content_identifier`, `photos_sqlite`, or both). One `media.live_photo` artifact per pair on the still.
  A still with an identifier but no movie in the case is listed with "movie not found".
* Motion Photos: Google `GCamera:MicroVideoOffset` (bytes from the end), the newer `Camera:MotionPhoto` +
  `Container:Directory` item `Length`, and Samsung's `MotionPhoto_Data` marker (the SEF trailer after the video is
  excluded by walking the MP4 boxes). Every candidate offset must point at an `ftyp` box, otherwise nothing is
  exported. The video is exported unchanged as a child item `<still>_motion.mp4`; the still keeps its normal picture
  processing.

## Media-player history (`media.played`)

| Source | Location | Time used |
|---|---|---|
| VLC | `vlc-qt-interface.ini` `[RecentsMRL] list` / `times` | none: `times` are RESUME POSITIONS (ms), shown as such |
| VLC | `ml.xspf` | none (library playlist; "listed, not necessarily played") |
| VLC | medialibrary DB (`Media` + `File`; Android / desktop) | `last_played_date` (unix); entries never played are skipped |
| VLC | legacy Android `media_table`; iOS `ZMLFILE` | resume position / `ZLASTACCESSDATE` |
| Windows Media Player | NTUSER `...\MediaPlayer\Player\RecentFileList`, `RecentURLList` | key last-written, newest entry only |
| MPC-HC | NTUSER `Software\MPC-HC\MPC-HC\Recent File List`, `MediaHistory` | key last-written (newest) / `LastOpened` when a FILETIME |
| MPC-BE | NTUSER `Software\MPC-BE\Recent File List`; `mpc-be*.ini` | key last-written (newest) |
| PotPlayer | NTUSER `Software\DAUM\PotPlayer*\RememberFiles|Playlist`; `PotPlayer*.ini` | none (best effort) |
| RealPlayer | NTUSER `Software\RealNetworks\RealPlayer\<v>\Preferences\MostRecentClips<n>` | key last-written of clip 1 (best effort) |

Records with a time feed the Timeline (and super timeline) like every artifact. The Windows Media Player library
database (`CurrentDatabase_*.wmdb`, ESE) is not read.

## Browser caches (`analyser/extract/parsers/browser_cache`)

* **Chromium Simple Cache** (`<16 hex>_0`): header magic `0xfcfb6d1ba7725c30`, key, stream 1 (body) + EOF record,
  stream 0 (pickled `HttpResponseInfo`: request / response time in µs since 1601, NUL-separated raw headers), optional
  key SHA-256, EOF record. **Sparse** files (`_s`) hold range-request pieces (media); the contiguous prefix from offset
  0 is exported, gaps are recorded. Stream-2 files (`_1`, code cache) are ignored.
* **Chromium blockfile** (`index`, `data_0..3`, `f_XXXXXX`): index hash table + bucket chains -> 256-byte `EntryStore`
  records (key, creation time, stream sizes and `CacheAddr`s); headers and small bodies inside `data_N` blocks, large
  bodies in `f_` files. Multi-file, so it is resolved at finalise: bodies inside block files are stored in the case
  store (`media_derived`, kind `cache_body`, with preview / EXIF / fingerprint for pictures); bodies in `f_` files are
  LINKED to their item (which the pipeline already processed). Entries not reachable from the index (evicted) are not
  scanned for.
* **Firefox cache2** (`cache2/entries/<40 hex>`): `[body][metadata][uint32 BE offset]`; metadata = hash, chunk
  hashes, header (version 1-3, fetch count, last fetched, last modified, frecency, expiry, key size, flags), key,
  element pairs (`response-head`, `request-method`, `alt-data` ...). Sniff confirms the version field before treating a
  40-hex file as an entry.
* **Safari / WebKit / CFNetwork `Cache.db`**: `cfurl_cache_response` (URL, `time_stamp` UTC), `cfurl_cache_blob_data`
  (binary-plist response with the header dictionary), `cfurl_cache_receiver_data` (inline body, or the name of a file
  in `fsCachedData/`, linked at finalise). CFNetwork stores bodies already decoded, so they are never gunzipped again.
* **Bodies**: `Content-Encoding` gzip / deflate / zstd decoded; `br` decoded only when the optional MIT `brotli`
  module is installed, otherwise kept as stored and labelled. The stored bytes are never changed; the decode step is
  recorded in the child's `meta.web_cache.derived`. Child items are made for pictures, video, video segments, audio,
  playlists and documents; scripts, styles, fonts are recorded as artifacts only.
* **Provenance**: every object records the cache file and offsets (`provenance`: body / header offsets, block file +
  offset, index bucket, table + entry id). Times: the cache's own (`request_time`, `response_time`, `last_fetched`,
  `created`, `cached`) as artifact time with `time_basis`; HTTP `Date` / `Last-Modified` are reported separately.
* **Wording**: "present in cache". No result says a page or object was viewed.

**Web-video fragments (finalise, derived).** Cached video pieces (child items with `media_kind` video / video segment,
blockfile bodies) are grouped by URL without range-type parameters (`range`, `bytes`, `sq`, `rn`, ...; numbered
`.ts` / `.m4s` file names collapse to `#`). Order: byte offset (Content-Range, `range=` parameter, sparse offset) or
segment number (`sq=` / file-name number). Concatenation is done only for provably contiguous pieces (byte runs
without gaps; consecutive segment numbers, with an fMP4 init segment first); each run is stored as a derived object
(`video_assembly`) and listed with its pieces and gaps (`web.video_fragment`). Groups of a single piece are not listed
as fragments. An assembled run may not play (e.g. a DASH run without its init segment); the pieces stay the evidence.

## Determinism, idempotence, audit

Same input -> same output: pieces are sorted by deterministic keys; finalise steps record what they processed
(`media_done`, signatures in `media_video_group`) so a repeated ingest adds only new work; the finalise step is
audited (`media_artifacts.finalise` with per-step counts and the version `media-artifacts-1`). Original items are never
modified; the one exception is that a `fsCachedData` item linked from Cache.db gains `meta.web_cache` (a label, derived).

## Limits and what needs real-data validation

* thumbcache: entry / header checksums not verified; Windows Search DB linking not done; iconcache entries are parsed
  only when they use the same `CMMM` layout; real Win 8 / 8.1 files (versions 26-31) not available for testing.
* Thumbs.db: XP "type 1" thumbnails (JPEG without standard tables) are exported as stored and may not render.
* Quick Look: pixel order unverified; macOS 10.15+ cache layout not read.
* Live Photos: HEIC Exif located by search, not by `iloc` (a very large HEIC with Exif after 8 MiB is missed);
  Photos.sqlite column names vary by iOS version (ZASSET / ZGENERICASSET handled; others not).
* Motion Photos: tested with synthetic Google (old / new) and Samsung layouts only.
* Players: PotPlayer and RealPlayer key / section names vary by version (best effort); MPC-HC `LastOpened` format
  assumed FILETIME.
* Browser caches: real Chrome / Edge / Firefox / Safari caches of several versions must be checked (Simple Cache
  format versions 5-9, blockfile 2.x / 3.x, cache2 metadata version 3, Cache.db from macOS / iOS). Evicted blockfile
  entries are not recovered. Partitioned keys (`_dk_` / `O^partitionKey`) are reduced to the resource URL; the full key is
  kept.
* Fragment grouping: YouTube-style parameter lists change; the parameter allow-list may need updating.
