# Offline AI assistant — validation notes

**Status: OPTIONAL investigative aid. AI-generated text is never evidence.** Disabled unless the optional package
`llama-cpp-python` and an allow-listed model are installed.

Code: `analyser/extract/llm.py` (engine, model allow-list, install, determinism), `analyser/features/assistant.py`
(retrieval, prompts, sentence check, runs, notes, API), `analyser/core/schema_assistant.sql`,
UI `web/src/features/assistant/` (route `/cases/:id/assistant`, Tools menu → AI assistant).
Tests: `tests/test_assistant.py` (fake backend; one optional real-model test, `CA_LLM_TEST_MODELS=<models dir>`).

## What it does

* **Ask** — a question in English or Hindi about the case. Passages are retrieved with SQLite FTS5 (bm25) over item
  text, file names, metadata — including stored machine translations, so an English question finds translated Hindi
  text — and artifact records (chat messages, …). Exact duplicates (`is_duplicate`, same SHA-256) and near-duplicates
  (`near_dup_group`, the case's simhash grouping) are collapsed so copies do not fill the context. Up to 16 passages
  of ≤ 700 characters (≈ 9 000 characters in total) are numbered `[S1]…` and given to the model.
* **Summarise** — a conversation (all messages, sampled as evenly spaced runs of 8 consecutive messages when too long),
  a selection of up to 200 items (text shortened to fit), or a person: by identifier (identity resolution of the case)
  or by person profile (`person_id`, when the persons feature is installed: its identifiers matched on the normalised
  identity key). The summary records how much of the material was actually given to the model (`sources_note`).
* **Sentence check** (`verify`, method `lexical-v1`) — the model must end every sentence with the labels it relies on.
  Each sentence is then checked:
  1. at least one cited label, every label one that was actually given (invented labels are flagged);
  2. the cited items / records still exist in the case;
  3. any text in quotation marks occurs in a cited passage (case / whitespace normalised);
  4. every number written with ≥ 2 digits (amounts, phone numbers, dates) occurs in a cited passage (digits compared);
  5. lexical support: the share of the sentence's content words (stop words removed, crude stemming) occurring in the
     cited passages: ≥ 60 % supported, 35–60 % "partly supported", < 35 % flagged.
  Sentences failing 1–4 or with < 35 % support are **flagged**: shown struck through with the reason, excluded from the
  "checked" text, from saved notes and listed separately in the text export.
* **Notes** — the examiner can save a checked answer as a note labelled **"AI-generated summary"** (only sentences that
  passed; flagged ones are stored separately as `excluded`). Nothing here tags items or creates findings.

## Reproducibility / audit

Every run stores: the exact prompt (system + user) and its SHA-256, the raw model output and its SHA-256, the sources
(item / record ids, text, text SHA-256, virtual path), the per-sentence check result, the model id, name and SHA-256
(file hash; for split GGUF files the SHA-256 of the sorted `name:sha256` lines), the engine version and every
generation parameter: temperature 0, top_k 1 (greedy), top_p 1, repeat_penalty 1, seed 1234, n_ctx 8192, threads,
GPU layers, max_tokens 700, retrieval budget, check method and thresholds. Audit actions: `assistant.request`,
`assistant.run` (model hash, parameters, prompt / answer hashes, source ids), `assistant.failed|cancelled`,
`assistant.export` (text SHA-256), `assistant.note.create|delete`.

Greedy decoding with a fixed seed is repeatable on the same build, CPU and thread count (checked: identical output on
two runs, see below). A different CPU instruction set, thread count or llama.cpp build can change floating-point
rounding and therefore, rarely, a token — the stored prompt + parameters allow a re-run but not a bit-identical
guarantee across machines.

## Models (allow-list, `llm.CATALOG`)

| id | licence | size | note |
|---|---|---|---|
| qwen2.5-1.5b-instruct-q4_k_m (default) | Apache-2.0 | 1.12 GB | Qwen/Qwen2.5-1.5B-Instruct-GGUF @91cad511 |
| qwen2.5-0.5b-instruct-q4_k_m | Apache-2.0 | 0.49 GB | Qwen/Qwen2.5-0.5B-Instruct-GGUF @9217f5db |
| qwen2.5-7b-instruct-q4_k_m (2 files) | Apache-2.0 | 4.68 GB | Qwen/Qwen2.5-7B-Instruct-GGUF @bb5d59e0 |

Licences checked on the model cards (`cardData.license`) and the LICENSE files (2026-12): 0.5B, 1.5B, 7B are Apache-2.0.
**Qwen2.5-3B (and 72B) are under the "Qwen RESEARCH LICENSE" (non-commercial) and are refused** (deny pattern), as are
Llama / Gemma community-licence models. Downloads are pinned to a Hugging Face revision and to the Git-LFS SHA-256 of
each file; a mismatching file is refused; installed files are re-hashed at load (cached per process while size and
mtime are unchanged); a modified file is refused. `python -m analyser.extract.llm import <id> <file.gguf>…` installs
from local files on offline machines.

## Limits — what needs real-data validation

* The check is **lexical**: it catches invented citations, numbers and quotes and unrelated sentences, but not a
  sentence that reuses the source's words with a wrong meaning (e.g. swapped payer / payee, negation). The examiner must
  read the cited items. Report wording: "AI-generated summary, checked lexically against the cited items".
* Small models (0.5B, 1.5B) often omit citations or paraphrase; such sentences are flagged (expected) — quality must be
  assessed on real, representative case data (Hinglish chats especially) before relying on the feature operationally.
* Relevance is not checked: an answer sentence that is true to its source but does not answer the question passes
  (seen with Hindi questions on the 1.5B model, e.g. answering "माल गोदाम में है [S1]" to "how much was paid").
* Small models tend to put all citations at the end of a paragraph; the per-sentence rule then flags the uncited
  sentences (by design — the examiner sees them struck through, not silently accepted).
* Dates written out ("March 9, 2024", "9 March 2024") are normalised to ISO before the number check; relative dates
  ("tomorrow") are not resolved — a sentence that turns "tomorrow" into a date is flagged when that date is absent.
* Retrieval is keyword based (FTS5); a question whose words do not occur in the evidence retrieves nothing (the run then
  answers "The sources do not answer this." without calling the model). Romanised Hindi is not transliterated for
  retrieval.
* Context: ≈ 9 000 characters of sources; long conversations / many items are sampled and the summary says so.
* Hindi output quality of the small Qwen models is noticeably lower than English.
* GPU: used only if the installed llama-cpp-python build supports offload (`n_gpu_layers=-1`); not tested here.
* Read-only (portable) cases: requests that store a run are refused by the read-only guard (by design).

## Performance

Measured on the development VM: 4 vCPUs shared with ~20 other build / test jobs (load average 20–30 during the
runs), CPU only, llama-cpp-python 0.3.38 built from source (GGML_NATIVE=OFF). **These numbers are far below what a
dedicated workstation gives** and should be re-measured on the target hardware.

| model | threads | prompt tokens | answer tokens | wall time | tokens/s (answer tokens / wall time incl. prompt) |
|---|---|---|---|---|---|
| Qwen2.5 0.5B Q4_K_M | 1 | 69 | 14 | 8.0 s | 1.8 |
| Qwen2.5 0.5B Q4_K_M | 2 | 69 | 14 | 38.0 s | 0.4 |
| Qwen2.5 0.5B Q4_K_M | 4 | 69 | ≤ 48 | > 500 s (stopped) | — |
| Qwen2.5 1.5B Q4_K_M | 1 | 69 | 24 | 19.0 s | 1.3 |
| Qwen2.5 1.5B Q4_K_M, real question (2 sources) | 1 | ≈ 300 | 28 | 39 s | 0.7 |
| Qwen2.5 1.5B Q4_K_M, conversation summary (5 msgs) | 1 | ≈ 400 | 80 | 64 s | 1.3 |

Model load: 0.5B 2.5 s, 1.5B 7.9 s (first load includes the SHA-256 check of the file, cached afterwards).
On the oversubscribed VM more threads were dramatically slower (llama.cpp threads spin-wait for each other), hence the
default `threads = logical cores / 2` (max 8); the request body accepts `threads`. Determinism: every repeated
generation above produced byte-identical output (temperature 0, top_k 1, seed 1234, same thread count).

Observed quality (synthetic case): the 1.5B model answered the English question correctly with a citation
("Suresh Kumar was paid 45000 for the Kanpur consignment on 12 March. [S1]" → supported). Its conversation summary
mixed up a participant and placed citations only at the end → those sentences were flagged. With a hard "reply only
'The sources do not answer this'" rule the 1.5B model refused an answerable question, so that rule was removed (the
sentence check is the safeguard instead). The 0.5B model answered without citations → flagged. Expect the 7B model to
follow the citation rule far better; it was not benchmarked here (download 4.7 GB, too slow on this VM).
