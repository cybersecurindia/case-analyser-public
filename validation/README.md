# Validation suite

* `engine.py` — the suite (demo data set, format corpus, repeatability, integrity); run with `python tools/validate.py`
  or from Examiner › Tools › Court readiness. Methodology: `docs/validation/validation-plan.md`.
* `datasets/demo/ground_truth.json` — reviewed baseline for the demo data set. Regenerate with
  `python tools/validate.py --suites demo --update-baseline`; a person must then compare it with the data set
  (e.g. `demo/DEMO_SCRIPT.md`) and fill in `reviewed_by` / `reviewed_at` before committing.
* `reference/` — external reference-data validation (public DFTT / NIST CFReDS / DFRWS / mobile images vs their
  published answer keys): `python tools/validate_reference.py --list`; see `docs/validation/reference-datasets.md`.
* `known_limitations.json` — limitations printed in every validation report (in addition to the format coverage).
* `reports/` — default output folder of `tools/validate.py` (not committed).

## Custom data sets

`engine.run(out_dir, dataset={"path": folder, "label": "...", "passwords": [...], "ground_truth": {...}})` with
ground truth keys: `files` {relative path: sha256}, `nested` [sha256 of members expected inside containers],
`entities` {type: [values]}, `emails` (count), `keywords` [terms], `keyword_hits` {term: [items, total hits]}.
