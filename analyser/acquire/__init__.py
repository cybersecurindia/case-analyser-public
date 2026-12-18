"""Forensic imaging (Case Processor only) - docs/validation/acquisition.md.

engine.py     acquire(source, request) -> record: read-only source reads with retry / zero-fill, MD5+SHA-1+SHA-256
              while reading, E01 or raw (split) output, verification by re-reading; write_record() -> TXT/PDF/JSON log
ewf_writer.py pure-Python EWF v1 (E01, EnCase 6 layout) writer
sources.py    DeviceSource (physical disk / volume), FileSource, ImageSource (conversion) - all read-only
drives.py     drive / volume listing (Windows ctypes, Linux /sys, macOS diskutil), privilege and mount checks
logical.py    files / folders -> ZIP64 container + per-file hash manifest
log.py        acquisition log text + PDF
"""
