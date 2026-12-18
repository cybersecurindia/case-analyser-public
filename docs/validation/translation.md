# Offline machine translation — validation notes

**Machine translation — not a certified translation.** Translations are a reading aid produced offline by an
automatic model. The original text is authoritative; passages relied on in evidence must be translated by a
qualified translator.

## What is implemented

| Part | Where |
|---|---|
| Engine, model allow-list, licence guard, install (pinned SHA-256), sentence segmentation, per-sentence language detection, romanised-Hindi transliteration | `analyser/extract/translate.py` |
| Storage (derived), jobs, API, search indexing, ingest option `translate`, report/export helpers | `analyser/features/translations.py`, `analyser/core/schema_translations.sql` |
| Detail-pane **Translation** tab (side-by-side, sentence aligned), chat messages with translation under each bubble, "Translate (machine)" item action, reusable buttons | `web/src/features/translate/**` |
| Tests | `tests/test_translate.py` |

Engine: CTranslate2 (MIT) + SentencePiece (Apache-2.0), both with Windows/macOS/Linux wheels; CPU only, no network
when translating. Install with `pip install ctranslate2 sentencepiece` (optional dependencies).

## Models and licences (allow-list)

Models are **not shipped**. The examiner installs them on demand (or imports a copied `.argosmodel` on an offline
machine: `POST /api/translations/models/{id}/import {path}`); each package must match the SHA-256 pinned in
`CATALOG`, is extracted with path-traversal checks into `<app>/tools/models/translate/<id>/`, and gets an
`ATTRIBUTION.txt` and `install.json` (per-file SHA-256, re-verified every time the model is loaded).

| Model id | Pair | Package SHA-256 | Licence recorded | Notes |
|---|---|---|---|---|
| argos-hi-en-1.1 | Hindi→English | f99eadf2…1ce43 | MIT OR CC0-1.0 | Argos-trained (OpenNMT) on OPUS CCAligned + WikiMatrix. **The package states no licence**; Argos Translate and its model tooling are MIT/CC0. WikiMatrix data is CC-BY-SA-4.0. Legal review recommended before redistribution. |
| argos-en-hi-1.1 | English→Hindi | 60470a00…1d3f0 | MIT OR CC0-1.0 | as above |
| argos-bn-en-1.9 | Bengali→English | 1fdc080e…6fe | CC-BY-4.0 | derived from OPUS-MT (Tiedemann & Thottingal, EAMT 2020) — attribution required |
| argos-ur-en-1.9 | Urdu→English | 0d722bb7…6d73 | CC-BY-4.0 | derived from OPUS-MT — attribution required |

Rejected / not allowed: **NLLB-200, M2M-100, SeamlessM4T** (CC-BY-NC — non-commercial) and MADLAD; the guard refuses
them by name even if copied into the models folder, and refuses anything not in the allow-list or whose licence is
not in `ALLOWED_LICENCES`. IndicTrans2 (code MIT; the AI4Bharat model cards state MIT — not re-verified here) would add Marathi,
Gujarati, Punjabi, Tamil, Telugu, Kannada, Malayalam, but its checkpoints are 200M–1B parameters, need a different
tokenisation pipeline and are not hosted on an allowed host in this build — not included. **No model is available
here for mr, gu, pa, ta, te, kn, ml, or**: those sentences are marked "Not translated — no model installed".

## Data model and forensic rules

`translations` row per translated item text (`field='content'`) or chat message (`field='message'`, `artifact_id`):
source languages (per sentence), main source language, target, SHA-256 of the exact source text, translation text,
segments `[{s,e,lang,t,ts,te,model,status,via?}]` (source offsets ↔ translation offsets; `via` = the Devanagari the
model was given for romanised Hindi), models (name, version, package SHA-256, licence), engine version, status
(`ok`/`partial`), job, created_at/by. Re-translation keeps the old row (`superseded=1`). Original item data is never
modified. A translation whose source text changed (e.g. after re-processing) is reported `stale`.
Audit: `translation.request`, `translation.run` (counts + translation ids), `translation.cancelled`,
`translation.export`, `translation.auto.skipped`.

Search: the English text is indexed in `fts_translations` and appended, between invisible U+2063 delimiters, to the
item's `fts_items.meta` (and the message's `fts_artifacts.body`), so a normal English query finds translated Hindi
text; `POST /cases/{c}/translations/matches` tells which result items matched **in the translation** (with a snippet).
`sync_fts()` (run by the finalise hook) restores the block when a re-process rewrote the index row.

## Tests

`pytest tests/test_translate.py` — segmentation offsets, per-sentence language (hi, hi-Latn, en, bn, ur, ta, mr),
Hinglish transliteration, alignment invariants (`source[s:e]` ↔ `translation[ts:te]`), untranslated languages,
licence guard (unlisted, NLLB/M2M/Seamless, non-allowed licence), pinned-hash install, tamper detection, zip path
traversal, API run/progress/idempotence/force/supersede, search of translated text (items and chat messages),
"matched in translation", disclaimers in API/export/report blocks, stale detection + fts re-sync, ingest option,
409 without engine. `test_real_model_hindi_to_english` runs the real hi→en package when it is present in
`$CA_MT_TEST_CACHE` or `~/.cache/case-analyser/mt-test/` (skipped otherwise; the suite never downloads).

## Quality (honest observations, hi→en 1.1, beam 4)

Fixed sentences:

| Source | Output |
|---|---|
| मैं कल दिल्ली जाऊँगा। | I will go to Delhi tomorrow. ✔ |
| पुलिस को कुछ मत बताना। | Don't tell the police. ✔ |
| राजेश ने पचास हज़ार रुपये भेजे। | Rajesh sent Rs. fifty thousand. ✔ (greedy decoding gave "Rs. 5,000 to fifty" — beam 4 is used) |
| नकद पैसा … दस हज़ार से कम जमा करना है ताकि बैंक को शक न हो। | Cash money is to deposit less than ten thousand in different branches so that the bank is not suspected. (gist ✔) |
| माल कहाँ है? / अगला माल मई में आएगा। | Where is Mal? / Next Mal will come in May. ✘ (माल "goods" read as a name) |
| सैम और लॉरा को उनका हिस्सा समय पर देना है। | Serve Sam and Laura on their part time. ✘ |
| कल सुबह 10 बजे पैसे लेकर आना भाई | 10 p.m. to get money in the morning. ✘ (am/pm wrong) |
| Raju bhai kal subah 6 baje gate pe gaadi ready rakhna (romanised) | Raju Bhai keep the car raid in the morning at 6 am (partly ✘) |

Summary: formal/declarative Devanagari sentences usually give a usable gist; short colloquial chat lines, slang,
code words, numbers/times and romanised Hindi are frequently wrong or misleading. Romanised Hindi depends on the
rule-based transliteration (shown to the examiner as "→ …") and is clearly worse than Devanagari input. Names and
amounts must always be checked against the source — the side-by-side view exists for that.

## Speed (CPU, this 4-core container, shared with other jobs)

Model load ≈ 4 s (first use per process). Translation ≈ 1,000 source characters/s with 1 thread
(≈ 20 Hindi sentences/s); a 1.1 KB Hindi note takes < 1 s; a 13-message chat ≈ 1 s. Threads default to half the
cores (max 8); `threads` in the run request caps it. Peak memory ≈ 320 MB per process with one loaded model.
