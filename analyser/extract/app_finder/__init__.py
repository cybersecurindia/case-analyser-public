"""App Finder: heuristic decoder for SQLite databases of apps no built-in parser knows (docs/validation/app-finder.md).

Pure Python, deterministic, bounded (sampled profiling, time budget per database), read-only (databases are opened
``mode=ro&immutable=1`` on a private copy made by the caller). Results are CANDIDATES for the examiner to review;
nothing here is evidence until a candidate is accepted (analyser/features/app_finder.py).

  detect.detect_db(path, vpath)                  -> candidates (kind, confidence, mapping, reasons, sample, profile)
  decode.validate_mapping / iter_rows / decode_rows / decode_recovered / to_artifact
  definition.to_definition(...)                  -> custom artifact definition (analyser/extract/custom format)
"""
from __future__ import annotations

ENGINE_VERSION = "app-finder/1.0"
