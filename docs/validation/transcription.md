# Speech-to-text transcripts and video key frames — validation notes

Feature: `analyser/extract/transcribe.py`, `analyser/extract/video_frames.py`, `analyser/features/transcripts.py`,
tables in `analyser/core/schema_transcripts.sql`, UI `web/src/features/transcripts/` (detail pane › Transcript).
Tests: `tests/test_transcribe.py`.

## What it produces (DERIVED data)

* **Automatic transcript — verify against the audio.** Segments with start/end time (seconds from the start of the
  recording), text, average log-probability, no-speech probability, a model score `exp(avg log-prob)` (0..1; *not* a
  calibrated probability), the writing system of the output (Devanagari/Latin/…) and a flag for repetitive output
  (typical Whisper failure on noise: compression ratio > 2.4 → "likely hallucination", score capped at 0.1).
* The transcript is appended to the item's **indexed text** between marker lines:

  ```
  === Automatic transcript — verify against the audio ===
  [whisper-small (faster-whisper 1.2.1), language hi (0.97), derived - not evidence text]
  [auto-transcript 00:12.0-00:15.5] spoken words …
  === End of automatic transcript ===
  ```

  so keyword search, keyword lists, fuzzy search and the Text tab cover spoken words, and every line carries the
  `auto-transcript` label and its time code. **Bookmark segment** creates a normal *text excerpt* finding over that
  line (UTF-16 offsets, SHA-256 of the excerpt and of the source text — existing findings/report machinery), so a
  report quotes `[auto-transcript 00:12.0-00:15.5] …` and never presents it as original text. (A dedicated
  `transcript` excerpt type was not added: it would have needed changes to findings, reports and exports owned by
  others, while the text excerpt already gives exact, hashed, re-verifiable quotes.)
* Traceability: `transcripts` row per item (item SHA-256 at transcription time, engine + version, model name,
  Hugging Face revision, **SHA-256 of model.bin**, language requested/detected, duration, processing time, decoder,
  threads, beam size, VAD); `items.meta.transcript` flag; audit `transcript.create` (item id, vpath, SHA-256, model,
  model SHA-256), `transcript.run`, `transcript.model_download`, `keyframes.create` (frame SHA-256s),
  `transcript.restore`. The native is copied to a temporary file (SHA-256 re-checked; a mismatch is refused) and is
  never modified.
* Re-analysis of an item (re-process / re-run parsers) rewrites its indexed text; the ingest finalise hook puts the
  transcript block back from the tables when the item's SHA-256 is unchanged (`restore_blocks`).
* **Video key frames**: scene-change detection on the stream's key frames (mean absolute difference of 32×18 grey
  thumbnails ≥ 0.12) plus uniform fill (every 10 s), at most 60 frames (uniform mode widens the interval to cover the
  whole video). JPEGs (≤ 480 px) are stored in the case store (CAS) and listed in `video_keyframes` (time, SHA-256,
  scene score). Strip under the player; click seeks.

## Running it

* Off by default (slow). On demand: detail pane › Transcript › *Transcribe* (one item), or
  `POST /api/cases/{c}/transcripts/run {item_ids | filter:{q,filters}, model, language, threads, keyframes, redo}`
  (job with progress, cancel = `POST /cases/{c}/jobs/{id}/cancel`, checked between segments; one job at a time per
  server; CPU threads capped, default min(4, cores/2)). Works on existing cases (it reads the stored natives).
* Ingest option `transcribe: true` (plus `transcribe_model`, `transcribe_language`, `transcribe_threads`) transcribes
  the evidence's audio/video in the finalise step.
* Languages: `auto` (default) = Whisper language identification on up to 3×30 s of speech **restricted to Hindi and
  English** (unrestricted detection mislabels Indian-accented speech, e.g. as Urdu/Thai/Hungarian); `any` =
  unrestricted; or a fixed code (`hi`, `en`, …).

## Engine, models and licences

| Component | Licence | Notes |
|---|---|---|
| faster-whisper 1.2.1 | MIT | pure Python; Windows OK |
| CTranslate2 4.9.4 | MIT | wheels `win_amd64` for cp312 and cp313 verified (`pip download --only-binary=:all: --platform win_amd64`) |
| Whisper weights (OpenAI), CTranslate2 conversion by Systran | MIT | **not shipped**; downloaded on demand and pinned (below) |
| Silero VAD (bundled in faster-whisper) | MIT | voice-activity filter, ONNX via onnxruntime (MIT) |
| PyAV 19.1 (`av`) | BSD-3-Clause | decoder; wheel bundles FFmpeg shared libraries — see licence note |
| tokenizers (HF) | Apache-2.0 | dependency of faster-whisper |

Models (`analyser/extract/transcribe.py: MODELS`) — Hugging Face `Systran/faster-whisper-<size>` at a fixed revision,
every file pinned by SHA-256 (model.bin = LFS oid; verified 2026-12-18 by downloading tiny/base/small):

| Model | Size | model.bin SHA-256 |
|---|---|---|
| tiny | 75 MB | `dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1` |
| base | 145 MB | `d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9` |
| small (default) | 484 MB | `3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671` |
| medium | 1.5 GB | `9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae` |

Location: first writable of env `ANALYSER_MODELS`, `<app>/tools/models`, `%LOCALAPPDATA%\CaseAnalyser\models`
(`~/.cache/case-analyser/models` elsewhere), as `whisper-<size>/`. Downloads resume per file, are verified before
use and a mismatching file is deleted. Verification is cached in `.verified.json` (size + mtime stamp). Hosts needed
for the download: `huggingface.co` and its CDN (`us.aws.cdn.hf.co` / `cdn-lfs*.hf.co`); afterwards fully offline.
An offline bundle can ship the `whisper-small` folder under `tools/models`.

### FFmpeg licence note (important for distribution)

The PyAV 19.1 `win_amd64` wheel's FFmpeg reports `libavcodec license: LGPL version 3 or later` (configured with
`--enable-version3`, no `--enable-gpl`), **but the wheel also bundles `libx264` and `libx265` DLLs (GPL-2.0+)** and
links avcodec against them (encoders). PyAV 13, 15–18 wheels additionally bundle `libopencore-amr` (Apache-2.0) and
`libmp3lame` (LGPL). Distributing the PyAV wheel therefore distributes GPL components. Options for the release
owner:

1. accept it (GPL obligations for those two DLLs: licence text + source offer); or
2. **ship without PyAV**: install `faster-whisper` with `--no-deps` + its other deps, and put an **LGPL** FFmpeg
   build (e.g. BtbN `ffmpeg-n7.1-latest-win64-lgpl-shared`) into `tools/ffmpeg/`. The code already supports this:
   decoding falls back to the `ffmpeg` executable (`ANALYSER_FFMPEG`, `tools/ffmpeg/[bin/]ffmpeg.exe`, PATH; or force
   with `ANALYSER_DECODER=ffmpeg`), key frames fall back to uniform sampling via `ffmpeg -ss`, and faster-whisper is
   imported with a placeholder `av` module (it only uses PyAV for its own decoder, which is never called — audio is
   passed as an array). The ffmpeg path is a separate process (no linking).

AMR-NB/AMR-WB (old phone voice notes, `.amr`/`.3ga`/`.awb`) are decoded by FFmpeg's native decoders (`amrnb`,
`amrwb`; LGPL) in both paths — no opencore needed. Browsers cannot play AMR: the panel says so; the transcript is
made from the original file.

Note: faster-whisper 1.2.1's own `decode_audio` is incompatible with PyAV 19 (`metadata_errors` argument removed);
irrelevant here because decoding is done by `transcribe.decode_audio`.

## Measurements (2026-12-18, Linux, 4 vCPU, int8, beam 5, VAD on; machine shared with other jobs, load 7–14)

Synthetic speech from espeak-ng (robotic voice — harder than real speech for Hindi).

| Model | English 67 s (auto → en) | Hindi 58 s (forced `hi`) |
|---|---|---|
| tiny | 22–25 s (**≈2.7–3× real time**); "supply room", "Harvard/Harbour Warehouse" errors | 42–50 s (≈1.2×); romanised Hindi ("Kalsham ko pese…"), repetition loops |
| base | 37 s (**≈1.8×**); "supplier", "Harbour Warehouse" correct | 72 s (≈0.8×); romanised, upper case |
| small | 98–170 s (**≈0.4–0.7×**); all words correct | 92–106 s (≈0.6×); Devanagari, key words correct ("कल शाम को पैसे … गोदाम के पीछे") |

Expect roughly 2× these speeds on an idle 4-core machine. Practical guidance: *small* for evidence (≈ real time on
4 idle cores: a 1-minute voice note ≈ 1 minute), *base* for triage of large volumes, *tiny* only for tests.

Accuracy observations:
* English: tiny/base confuse names/places (supplier → "supply room", Harbour → "Harvard"); small was word-correct.
* Hindi: Whisper writes Hindi either in Devanagari or **romanised (Hinglish)** depending on model and audio; search
  for both spellings (fuzzy/transliteration search helps). Automatic detection among Hindi/English chose English for
  robotic espeak Hindi with *small*; on such recordings force `hi`. Unrestricted detection is unreliable for
  Indian-accented speech, hence the Hindi/English restriction by default.
* Repetition loops on unclear audio are damped with `repetition_penalty=1.1` (env
  `ANALYSER_STT_REPETITION_PENALTY`) and flagged per segment when they still occur.
* Timestamps are segment-level (±0.5 s typical), from Whisper; not word-level.

## Tests (`tests/test_transcribe.py`)

* Always: UTF-16 offsets of the indexed block (incl. emoji/Devanagari), strip/restore round trip, model pin
  verification (right sizes + wrong bytes → refused), decoders for opus/aac/mp3/amrnb/amrwb/vorbis/flac/h264/hevc,
  decoding of generated `.opus`/`.m4a`/`.ogg`, no-audio video rejected, key frames (scene changes at 10 s and 20 s
  found; uniform spacing widened), API: status counts, validation, run job over a search filter, search finds English
  and Hindi spoken words, Text tab label, meta flags, audit rows, skip on re-run, bookmark a segment as a text excerpt
  (exact quote with time code), restore after re-analysis, cancel.
* With the real **tiny** model (downloaded once into `$CA_TEST_MODELS` or `~/.cache/case-analyser/test-models`,
  SHA-256 verified; skipped offline) on espeak-ng speech (skipped without espeak-ng): English voice note (.opus) →
  "friday", "money", "passport"; Hindi (.m4a, forced `hi`) → key word in Devanagari or romanised; auto detection
  restricted to hi/en; English in an MP4 audio track.
