# Technology-assisted review (continuous active learning) — validation notes

Feature `tar`: `analyser/features/tar.py` (API, protocol, statistics, report annex), `analyser/features/tar_model.py`
(features, classifier, statistics), `analyser/core/schema_tar.sql`, UI `web/src/features/tar/` (Tools → Technology-assisted
review, also in More views). Tests: `tests/test_tar.py`.

**Ranking is a review aid; relevance decisions are the examiner's.** Nothing is ever coded by the model. Every document
counted as relevant was coded by a named person (review coding history + TAR decision log + audit log).

## What it does

1. **Project over a frozen scope.** Scope = whole case, saved search, tag, evidence source(s), search, finding folder,
   batch or item list. The matching document ids are snapshotted in `tar_scope`; the SHA-256 of the sorted ids is
   recorded. "Refresh scope" (new evidence) is an explicit, audited event listing added / removed documents.
2. **Coding is ordinary review coding.** Decisions are written with `review.apply_coding` to a review field (default
   Relevance: "Relevant" / "Not relevant"), so the Review screen, batches, productions and `prioritise.py` see them. Coding
   done outside the TAR queue (Review screen, family / duplicate propagation) also trains the model and is reported as such.
3. **CAL protocol.** Before the first model: documents matching an optional seed query, then seeded random order. After
   that the queue serves the top-ranked uncoded document; every `calibration_every`-th position (default 10) is a seeded
   uniformly random uncoded document. The model is retrained (background job) after every `retrain_every` decisions
   (default 10). Each decision records why the document was shown (top-ranked, random calibration, seed search, random
   initial, elusion sample, chosen by examiner, re-code), its rank / score at the time, the model version, coder and time.
4. **"Why ranked".** For any document: contribution of each feature = tf-idf value × model weight (log-odds), split into
   terms that raise and lower the rank.
5. **Elusion test.** A seeded random sample (`random.Random(seed).sample(uncoded ids ascending, n)`) of the uncoded
   documents (optionally only those below rank *k*). Sample documents are withheld from the CAL queue and coded blind (no
   score / rank shown). Estimate: elusion rate k/n with an exact two-sided Clopper-Pearson interval; relevant left =
   rate × eligible population; recall = found / (found + relevant left), its interval from the rate interval. The
   suggested sample size is the smallest n for which a sample with no relevant document would put the lower bound of
   recall at the target. A test becomes "out of date" when other scope documents are coded after it was drawn.
6. **Stopping recommendation.** "Stop supported" only when the latest current, complete elusion test's lower recall
   bound ≥ target (default 75 % at 95 %) AND either the knee criterion (slope ratio ρ ≥ 156 − min(relevant, 150), after
   Cormack & Grossman 2016, at least 150 documents reviewed) or the recent-yield criterion (≤ 2 % relevant in the last
   100 top-ranked documents) is met. Every parameter is shown and configurable per project. The examiner records "stop"
   (reason required) or "resume"; the statistics on screen are stored with the decision.
7. **Record.** Court report (PDF / Word / HTML through the case report builder, annex "Technology-assisted review"; also
   available as include option `tar` in any case report): scope and hash, method and versions, seeds, coders and counts,
   why documents were shown, model history with label / ranking hashes, gain-curve table, elusion tests, stopping criteria
   and decisions, limitations. JSON export of the complete record (scope ids, every model's labels, decisions, samples,
   events) and CSV decision log; file SHA-256 audited (`tar.export`).

## Method

* Tokenisation identical to the case full-text index (`fts_tokenizer.TOKENIZE`: unicode61, remove_diacritics 2, Indic
  combining marks as token characters) — verified by a test that compares with SQLite's own fts5vocab output on
  mixed English / Hindi / accented text. Devanagari words stay whole, the danda (।) separates, é → e, underscore splits.
  English and Hindi stop words removed (shared with `prioritise.py`).
* Features: word unigrams of the first 30,000 characters of extracted text; subject words, file-name words, sender /
  recipient domains, custodian, category, file type. TF-IDF (1 + log tf, smooth idf over all reviewable documents of the
  case), text and metadata blocks L2-normalised and weighted 1.0 / 0.5, then the whole vector. min df 2 (≥ 30 docs),
  max df 90 % (≥ 50 docs), at most 200,000 features, columns in feature-name order.
* Classifier: L2-regularised logistic regression (C = 4), balanced class weights, unpenalised intercept, L-BFGS (pure
  numpy, shared with `prioritise.py`), started from zero every time; columns absent from all training documents are
  dropped before fitting (their optimal weight is exactly 0). Coefficients stored as float32 and used as stored.
* Ranking: score = sigmoid(x·w + b); order by score descending then item id. Scoring uses 4 threads; each row's sum is
  computed identically whatever the split.

## Determinism / reproducibility

* Same documents + same decisions → same feature vectors, same model, same ranking: cold start, no randomness in
  training, sorted label order, deterministic tie-break. Tested: two fits from the same labels (cache cleared), label
  order reversed, and an independent case built from the same synthetic data with the same coding all give the same
  ranking SHA-256.
* Queue sampling (calibration, initial random order) is derived from the project seed and the queue position, so the
  same coding history gives the same queue.
* Each model version stores its training labels, parameters (incl. numpy version), vocabulary / idf fingerprint, model
  hash and ranking hash. `POST /tar/projects/{p}/verify` rebuilds the features from scratch, refits from the stored labels
  and compares the hashes (recorded in the audit log as `tar.verify` and in the report). It refuses if the case's
  documents changed since (new evidence), because the features cannot then be rebuilt identically.
* Floating-point results are reproducible on the same build; a different numpy / CPU could in principle change the last
  bits of a score and so the order of near-ties. The verify step shows whether a ranking was reproduced.

## Performance (synthetic corpus, `TAR_BENCH=1 pytest tests/test_tar.py::test_benchmark_100k -s`)

100,000 documents, 60–200 words each, 20,000-word vocabulary, 13.0 M non-zeros, 3,195 training labels:

| step | measured |
|---|---|
| feature build (once per case / evidence change, cached) | 76–97 s wall (machine shared by ~20 processes) |
| retrain + re-rank all 100k | **0.67–0.77 s CPU (all threads)**; 2.3–2.5 s wall at load average 23 on 4 cores |

The target (< 2 s for 100k on 4 cores) is met in CPU time; wall time on this heavily shared machine was above it. Writing
100k scores to the case database adds roughly 0.3–0.5 s. The feature build is not part of a retrain.

## Limits — what needs real-data validation

* Recall estimates are only as good as the sample: small samples give wide intervals (shown). The direct method treats
  "found" as exact; documents ranked above `min_rank` (if used) are assumed to be reviewed.
* Quality on real Indian-language case data (code-mixed Hinglish, transliteration variants, OCR noise) is untested:
  word unigrams do not match spelling variants ("hawala" / "havala"); `prioritise.py` uses character n-grams for that but
  they cost ~10× memory. Validate on a real, already-reviewed case (known relevant set) before relying on recall figures.
* The knee and yield parameters come from the e-discovery literature on English corpora; they are heuristics, shown as
  such, and never stop a review by themselves.
* Documents with no extracted text are ranked from metadata only.
* Feature build time for very large cases (≥ 1 M documents) and memory (~12 bytes per non-zero) need measurement.
