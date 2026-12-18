"""Logical evidence containers: a folder tree stored in one (segmented) file.

* ``ad1``          — AccessData AD1 "custom content images" (FTK Imager), own parser (analyser/ingest/logical/ad1.py)
* ``ewf_logical``  — EnCase logical evidence files L01/Lx01 via libewf's file-entry API (ewf_logical.py)

Both expand into ordinary container children (analyser/ingest/containers.py ChildSink), so every existing
processing step (type detection, extraction, nested archives, ...) applies to their members. Per-member stored
hashes are re-computed and compared (meta.ad1_hash_check / meta.l01_hash_check = match | mismatch | not_stored);
a mismatch makes the member a problem item (status 'corrupt', bucket "Stored hash mismatch").
Format notes and validation status: docs/validation/logical-images.md.
"""
