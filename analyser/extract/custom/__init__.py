"""Custom (examiner-defined) artifacts: declarative parsers for apps the built-in parsers do not know.

Modules: defs (schema, validation, SHA-256), timeconv (timestamp presets), sqlsafe (read-only SQL), paths (JSON /
XML selectors), engine (match + parse + artifacts), sandbox (child process with timeout), library (shared
<data_dir>/custom_artifacts/), examples (shipped examples), hook (analyse() ingest hook). Case storage, the re-run
job and the API live in analyser/features/custom_artifacts.py. Reference: docs/CUSTOM_ARTIFACTS.md.
"""
